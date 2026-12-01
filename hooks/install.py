#!/usr/bin/env python3
"""Wire this dotfiles repo into a machine: the one step a new machine needs, and safe to re-run.

    python3 hooks/install.py           apply whatever is missing, say what changed
    python3 hooks/install.py --check   change nothing; list what is missing, exit 1 if anything

1. `~/.claude/skills` and `~/.claude/hooks` are symlinks into this repo (no symlink: nothing loads).
2. `~/.claude/settings.json` carries every hook entry and the status line in settings.hooks.json —
   the single source of truth. Entries are added, never removed or rewritten; a different status
   line is reported, not replaced. The old file is kept as settings.json.bak.
3. Every git repo next to this one (CLAUDE.md § Project Layout) gets the commit-msg shim, so the
   operator's own commits pass the same checks as Claude's. A hook the repo already had is kept as
   commit-msg.local and still runs. Repos anywhere else on the machine are never touched.

check-wiring.py runs `audit()` at every session start, so a machine that drifts says so.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DOTFILES = Path(__file__).resolve().parent.parent
GUARDED_ROOT = Path(os.environ.get("CLAUDE_GUARDED_ROOT") or DOTFILES.parent)  # override: tests only
CANONICAL = DOTFILES / "hooks" / "settings.hooks.json"
SHIM_MARKER = "# dotfiles commit checks (hooks/install.py)"
SHIM = f"""#!/bin/sh
{SHIM_MARKER}
guard="$HOME/.claude/hooks/git-commit-msg.py"
if [ -x "$guard" ]; then
  "$guard" "$@" || exit $?
else
  echo "dotfiles commit checks missing at $guard: run dotfiles/hooks/install.py" >&2
fi
local_hook="$(dirname "$0")/commit-msg.local"
if [ -x "$local_hook" ]; then exec "$local_hook" "$@"; fi
exit 0
"""


def claude_home():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _commands(entries):
    return {hook.get("command") for entry in entries or [] for hook in entry.get("hooks", [])}


def missing_settings(settings):
    """(event, canonical entry) pairs absent from settings, plus a status-line problem if any."""
    canonical = json.loads(CANONICAL.read_text())
    present = settings.get("hooks", {})
    missing = [
        (event, entry)
        for event, entries in canonical["hooks"].items()
        for entry in entries
        if not _commands([entry]) <= _commands(present.get(event))
    ]
    status = settings.get("statusLine")
    status_problem = None
    if status is None:
        missing.append(("statusLine", canonical["statusLine"]))
    elif status.get("command") != canonical["statusLine"]["command"]:
        status_problem = f"statusLine is {status.get('command')!r}, not the usage-budget one: left as is"
    return missing, status_problem


def sibling_repos():
    """(name, hooks directory or a problem string) for every git repo next to dotfiles."""
    own = _common_dir(DOTFILES)
    for directory in sorted(GUARDED_ROOT.iterdir()):
        common = _common_dir(directory) if directory.is_dir() else None
        if common is None or common == own or common.parent != directory.resolve():
            continue  # not a repo, dotfiles itself or one of its worktrees, or a linked worktree
        custom = _git(directory, "config", "--local", "core.hooksPath")
        if custom:
            yield directory.name, f"core.hooksPath is {custom}: add the shim there by hand"
        else:
            yield directory.name, common / "hooks"


def _git(directory, *args):
    result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def _common_dir(directory):
    found = _git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(found).resolve() if found else None


def shim_state(hooks_directory):
    hook = hooks_directory / "commit-msg"
    if hook.exists() and SHIM_MARKER in hook.read_text(errors="replace"):
        return "ok"
    if hook.exists() and (hooks_directory / "commit-msg.local").exists():
        return "conflict"
    return "missing"


def audit():
    """Every way this machine differs from what the dotfiles expect, as readable lines."""
    problems = []
    home = claude_home()
    for name in ("skills", "hooks"):
        link = home / name
        if not link.is_symlink() or link.resolve() != (DOTFILES / name).resolve():
            problems.append(f"{link} is not a symlink to {DOTFILES / name}")
    settings_file = home / "settings.json"
    settings = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    missing, status_problem = missing_settings(settings)
    problems += [f"settings.json lacks {event}: {', '.join(sorted(_commands([entry])) or [entry.get('command', '')])}"
                 for event, entry in missing]
    problems += [status_problem] if status_problem else []
    for name, hooks_directory in sibling_repos():
        if isinstance(hooks_directory, str):
            problems.append(f"{name}: {hooks_directory}")
        elif shim_state(hooks_directory) != "ok":
            problems.append(f"{name}: no commit-msg shim, so hand-made commits skip the commit checks")
    return problems


def install():
    changes, home = [], claude_home()
    home.mkdir(parents=True, exist_ok=True)
    for name in ("skills", "hooks"):
        link = home / name
        if not link.exists() and not link.is_symlink():
            link.symlink_to(DOTFILES / name)
            changes.append(f"linked {link} -> {DOTFILES / name}")
    settings_file = home / "settings.json"
    settings = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    missing, _ = missing_settings(settings)
    if missing:
        if settings_file.exists():
            shutil.copy2(settings_file, settings_file.with_suffix(".json.bak"))
        for event, entry in missing:
            if event == "statusLine":
                settings["statusLine"] = entry
            else:
                settings.setdefault("hooks", {}).setdefault(event, []).append(entry)
            changes.append(f"settings.json: added {event} {sorted(_commands([entry])) or entry.get('command')}")
        settings_file.write_text(json.dumps(settings, indent=2) + "\n")
    for name, hooks_directory in sibling_repos():
        if isinstance(hooks_directory, str) or shim_state(hooks_directory) != "missing":
            continue
        hooks_directory.mkdir(parents=True, exist_ok=True)
        hook = hooks_directory / "commit-msg"
        if hook.exists():
            hook.rename(hooks_directory / "commit-msg.local")
            changes.append(f"{name}: kept its own commit-msg as commit-msg.local")
        hook.write_text(SHIM)
        hook.chmod(0o755)
        changes.append(f"{name}: installed the commit-msg shim")
    return changes


def main(argv):
    if "--check" not in argv:
        print("\n".join(install()) or "nothing to change")
    problems = audit()
    print("\n".join(f"still wrong: {p}" for p in problems) if problems else "wiring complete")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
