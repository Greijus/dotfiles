#!/usr/bin/env python3
"""Slow down at 80% of the usage limit, park the work at 90%, resume after the reset.

Claude Code hands subscription usage (`rate_limits`) to the status line only — no hook
event carries it. So this one script plays both parts:

  usage-budget.py statusline   status line command: records usage machine-wide, prints the line
  usage-budget.py              hook (PreToolUse, UserPromptSubmit, Stop): reads that record

Levels, from the fuller of the 5-hour and 7-day windows still open:

  slow-down  (>= CLAUDE_USAGE_SLOWDOWN, default 80)  Agent/Task/Workflow spawns refused,
             a budget note injected once per session and on every prompt
  wind-down  (>= CLAUDE_USAGE_WINDDOWN, default 90)  the session is told to park the work
             (wind-down § Automatic wind-down) and to schedule its own resume with
             CronCreate after the reset; the Stop hook holds the turn open once to make sure
  normal     a session that was slowed or parked is told, once, that it is back to full
             speed — otherwise the earlier note keeps it slow after the gates have lifted

Hooks cannot make a session spend fewer tokens; refusing a fan-out is the one lever that
actually saves them. The rest is instruction. The record lags: it moves only when the
status line refreshes, which is why the spawn gate starts at the lower threshold.

CLAUDE_USAGE_BUDGET=0 in the environment Claude Code starts in switches the gates off; the
status line still prints, but records nothing.
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

WINDOWS = {"five_hour": "5h", "seven_day": "7d"}
SPAWN_TOOLS = {"Agent", "Task", "Workflow"}
LEVELS = ["normal", "slow-down", "wind-down"]
RESUME_SLACK_SECONDS = 180


def usage_file():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "claude-usage" / "usage.json"


def session_file(session_id):
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id or "unknown")
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    return Path(base) / "claude-usage-budget" / safe


def threshold(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def write_json_atomically(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(data))
    os.replace(temporary, path)


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def open_windows(record, now):
    """Windows whose reset is still ahead — a passed reset means that reading is dead."""
    windows = {}
    for key, window in (record.get("windows") or {}).items():
        if not isinstance(window, dict) or window.get("used_percentage") is None:
            continue
        resets_at = window.get("resets_at")
        if resets_at is not None and resets_at <= now:
            continue
        windows[key] = window
    return windows


def assess(record, now):
    """(level, used_percentage, resets_at, window key) for the fullest open window."""
    windows = open_windows(record, now)
    if not windows:
        return "normal", None, None, None
    key, worst = max(windows.items(), key=lambda item: item[1]["used_percentage"])
    used = worst["used_percentage"]
    if used >= threshold("CLAUDE_USAGE_WINDDOWN", 90):
        level = "wind-down"
    elif used >= threshold("CLAUDE_USAGE_SLOWDOWN", 80):
        level = "slow-down"
    else:
        level = "normal"
    return level, used, worst.get("resets_at"), key


def local_clock(epoch):
    return time.strftime("%H:%M %a %d %b", time.localtime(epoch)) if epoch else "unknown"


def resume_cron(resets_at):
    """One-shot cron expression a few minutes after the reset, in local time."""
    moment = time.localtime(resets_at + RESUME_SLACK_SECONDS)
    return f"{moment.tm_min} {moment.tm_hour} {moment.tm_mday} {moment.tm_mon} *"


# --- status line -----------------------------------------------------------------


def statusline(payload, now, record=True):
    limits = payload.get("rate_limits") or {}
    windows = {
        key: {"used_percentage": limits[key].get("used_percentage"),
              "resets_at": limits[key].get("resets_at")}
        for key in WINDOWS
        if isinstance(limits.get(key), dict)
    }
    if windows and record:
        write_json_atomically(usage_file(), {"updated": now, "windows": windows})

    model = (payload.get("model") or {}).get("display_name") or ""
    directory = os.path.basename((payload.get("workspace") or {}).get("current_dir") or "")
    parts = [p for p in (model, directory) if p]
    for key, label in WINDOWS.items():
        window = windows.get(key)
        if window and window["used_percentage"] is not None:
            text = f"{label} {window['used_percentage']:.0f}%"
            if window.get("resets_at"):
                text += f" (resets {time.strftime('%H:%M', time.localtime(window['resets_at']))})"
            parts.append(text)
    level = assess({"windows": windows}, now)[0]
    if level != "normal":
        parts.append(f"[{level}]")
    return " · ".join(parts)


# --- hooks -----------------------------------------------------------------------


def notice(level, used, resets_at, key):
    window = WINDOWS.get(key, key)
    if level == "slow-down":
        return (
            f"Usage budget: {window} window at {used:.0f}% (resets {local_clock(resets_at)}). "
            "Slow-down mode: no subagents or workflows (they are refused), no broad re-reads, "
            "terse replies, smallest step that moves the task. Finish what is in flight rather "
            "than starting new threads."
        )
    return (
        f"Usage budget: {window} window at {used:.0f}% (resets {local_clock(resets_at)}). "
        "Wind-down mode: finish the current atomic step only, then park the work per the "
        "wind-down skill § Automatic wind-down (no commit, no stash, no push), schedule the "
        f'resume with CronCreate (cron "{resume_cron(resets_at)}", recurring false) if '
        "resets_at is known, and end the turn."
        if resets_at else
        f"Usage budget: {window} window at {used:.0f}%. Wind-down mode: finish the current "
        "atomic step only, then park the work per the wind-down skill § Automatic wind-down "
        "(no commit, no stash, no push) and end the turn."
    )


def emit(data):
    json.dump(data, sys.stdout)
    sys.exit(0)


def context(event, text):
    emit({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


FULL_SPEED = (
    "Usage budget: the window has reset and usage is back under the slow-down threshold. "
    "Full speed again — the earlier slow-down / wind-down instructions no longer apply: "
    "subagents and workflows are allowed, work at normal pace and depth. If work was parked, "
    "resume it from the RESUME block / park note."
)


def hook(payload, now):
    event = payload.get("hook_event_name")
    level, used, resets_at, key = assess(read_json(usage_file()), now)
    state_path = session_file(payload.get("session_id"))

    if level == "normal":
        # A session told to slow down keeps doing so until told otherwise.
        if event in ("PreToolUse", "UserPromptSubmit") and state_path.exists():
            state_path.unlink(missing_ok=True)
            context(event, FULL_SPEED)
        return

    state = read_json(state_path)
    if state.get("episode") != resets_at:
        state = {"episode": resets_at}

    def remember(**changes):
        state.update(changes)
        write_json_atomically(state_path, state)

    if event == "PreToolUse":
        if payload.get("tool_name") in SPAWN_TOOLS:
            emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"Refused: usage at {used:.0f}% ({level}). No new subagents or workflows "
                    "until the window resets — do the step inline, or park it."
                ),
            }})
        if LEVELS.index(level) > LEVELS.index(state.get("notified", "normal")):
            remember(notified=level)
            context("PreToolUse", notice(level, used, resets_at, key))

    elif event == "UserPromptSubmit":
        remember(notified=max(level, state.get("notified", "normal"), key=LEVELS.index))
        context("UserPromptSubmit", notice(level, used, resets_at, key))

    elif event == "Stop":
        if payload.get("stop_hook_active") or level != "wind-down" or state.get("parked"):
            return
        remember(parked=True, notified="wind-down")
        emit({"decision": "block", "reason": notice(level, used, resets_at, key)})


def main():
    enabled = os.environ.get("CLAUDE_USAGE_BUDGET", "1") != "0"
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        payload = {}
    now = time.time()
    if sys.argv[1:] == ["statusline"]:
        print(statusline(payload, now, record=enabled))
    elif enabled:
        hook(payload, now)


if __name__ == "__main__":
    main()
