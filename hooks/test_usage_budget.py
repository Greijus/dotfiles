#!/usr/bin/env python3
"""Cases the usage budget must get right, in both directions.

Run: python3 hooks/test_usage_budget.py

The quiet cases matter most. Below the threshold, after a reset, or with no reading at
all, every hook must stay silent — a budget gate that refuses work at 40% gets switched
off, and then it parks nothing.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "usage-budget.py"
NOW = time.time()
LATER = int(NOW + 3600)


def run(arguments, payload, environment):
    result = subprocess.run(
        [sys.executable, str(HOOK), *arguments],
        input=json.dumps(payload), capture_output=True, text=True, env=environment, check=True,
    )
    return result.stdout


def limits(five_hour, seven_day=10, resets_at=LATER):
    return {"rate_limits": {
        "five_hour": {"used_percentage": five_hour, "resets_at": resets_at},
        "seven_day": {"used_percentage": seven_day, "resets_at": resets_at + 86400},
    }}


def record(environment, used, resets_at=LATER):
    run(["statusline"], {"model": {"display_name": "Opus"}, **limits(used, resets_at=resets_at)},
        environment)


def tool(environment, name, session="s1"):
    payload = {"hook_event_name": "PreToolUse", "session_id": session, "tool_name": name}
    return json.loads(run([], payload, environment) or "null")


def stop(environment, session="s1", active=False):
    payload = {"hook_event_name": "Stop", "session_id": session, "stop_hook_active": active}
    return json.loads(run([], payload, environment) or "null")


def prompt(environment, session="s1"):
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": session}
    return json.loads(run([], payload, environment) or "null")


def decision(output):
    return ((output or {}).get("hookSpecificOutput") or {}).get("permissionDecision")


def context(output):
    return ((output or {}).get("hookSpecificOutput") or {}).get("additionalContext") or ""


def main():
    failures = []

    def check(name, condition):
        print(("ok    " if condition else "FAIL  ") + name)
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory() as root:
        def fresh():
            directory = tempfile.mkdtemp(dir=root)
            return {**os.environ, "XDG_CACHE_HOME": directory, "TMPDIR": directory}

        environment = fresh()
        check("no reading: Agent allowed", tool(environment, "Agent") is None)
        check("no reading: Stop silent", stop(environment) is None)
        line = run(["statusline"], {"model": {"display_name": "Opus"}}, environment)
        check("no rate_limits: line still prints", line.strip() == "Opus")

        environment = fresh()
        record(environment, 42)
        check("42%: Agent allowed", tool(environment, "Agent") is None)
        check("42%: Bash silent", tool(environment, "Bash") is None)
        check("42%: prompt silent", prompt(environment) is None)
        check("42%: Stop silent", stop(environment) is None)
        line = run(["statusline"], limits(42), environment)
        check("status line shows both windows", "5h 42%" in line and "7d 10%" in line)

        environment = fresh()
        record(environment, 83)
        check("83%: Agent refused", decision(tool(environment, "Agent")) == "deny")
        check("83%: Task refused", decision(tool(environment, "Task")) == "deny")
        check("83%: Workflow refused", decision(tool(environment, "Workflow")) == "deny")
        first = tool(environment, "Bash")
        check("83%: first Bash gets slow-down note", "Slow-down" in context(first))
        check("83%: Bash not refused", decision(first) is None)
        check("83%: second Bash silent", tool(environment, "Bash") is None)
        check("83%: other session notified too", "Slow-down" in context(tool(environment, "Read", "s2")))
        check("83%: every prompt gets the note", "Slow-down" in context(prompt(environment)))
        check("83%: Stop does not block", stop(environment) is None)
        check("83%: status line tags it", "[slow-down]" in run(["statusline"], limits(83), environment))

        record(environment, 91)
        check("91%: Bash gets wind-down note", "Wind-down" in context(tool(environment, "Bash")))
        check("91%: note carries the resume cron", "CronCreate" in context(tool(environment, "Edit", "s3")))
        blocked = stop(environment)
        check("91%: Stop blocks once", (blocked or {}).get("decision") == "block")
        check("91%: Stop reason names the skill", "wind-down" in (blocked or {}).get("reason", ""))
        check("91%: second Stop lets it end", stop(environment) is None)
        check("91%: stop_hook_active never loops", stop(environment, "s4", active=True) is None)

        environment = fresh()
        record(environment, 95, resets_at=int(NOW - 60))
        check("reset passed: Agent allowed", tool(environment, "Agent") is None)
        check("reset passed: Stop silent", stop(environment) is None)

        environment = fresh()
        record(environment, 85)
        tool(environment, "Bash")
        record(environment, 3, resets_at=LATER + 18000)
        lifted = tool(environment, "Agent")
        check("after reset: Agent allowed again", decision(lifted) is None)
        check("after reset: slowed session told full speed", "Full speed" in context(lifted))
        check("after reset: told only once", tool(environment, "Bash") is None)
        check("after reset: never-slowed session silent", tool(environment, "Bash", "s9") is None)

        environment = fresh()
        record(environment, 85, resets_at=int(NOW + 2))
        prompt(environment)
        time.sleep(2.5)
        check("reset passed, no new reading: prompt told full speed",
              "Full speed" in context(prompt(environment)))

        environment = fresh()
        record(environment, 95)
        stop(environment)
        record(environment, 92, resets_at=LATER + 18000)
        check("new window: parks again", (stop(environment) or {}).get("decision") == "block")

        environment = {**fresh(), "CLAUDE_USAGE_SLOWDOWN": "50"}
        record(environment, 60)
        check("threshold override honoured", decision(tool(environment, "Agent")) == "deny")

        environment = fresh()
        record(environment, 95)
        off = {**environment, "CLAUDE_USAGE_BUDGET": "0"}
        check("kill switch: Agent allowed", tool(off, "Agent") is None)
        check("kill switch: line still prints", "5h" in run(["statusline"], limits(95), off))

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
