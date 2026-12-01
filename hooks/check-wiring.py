#!/usr/bin/env python3
"""SessionStart: say so when this machine has drifted from what the dotfiles expect.

A hook listed in hooks/README.md but missing from settings.json protects nothing, and nothing else
notices: on 2026-11-30 three of the guards had never been wired on one of the two machines. This
runs install.audit() (read-only) and, when anything is off, tells both the session and the
operator to run `python3 <dotfiles>/hooks/install.py`. Silent when the wiring is complete.
"""

import importlib.util
import json
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parent


def main():
    try:
        sys.stdin.read()
        spec = importlib.util.spec_from_file_location("install", HOOKS / "install.py")
        install = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(install)
        problems = install.audit()
    except Exception as error:  # noqa: BLE001 — a broken check must never block a session
        problems = [f"the wiring check itself failed: {error}"]
    if not problems:
        return
    command = f"python3 {HOOKS / 'install.py'}"
    listed = "\n".join(f"- {problem}" for problem in problems)
    print(json.dumps({
        "systemMessage": f"dotfiles wiring incomplete ({len(problems)}): run {command}",
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": (
                f"The dotfiles guards are not fully wired on this machine, so some rules are not enforced:\n"
                f"{listed}\nTell the operator once, early, that `{command}` fixes it (it only adds)."
            ),
        },
    }))


if __name__ == "__main__":
    main()
