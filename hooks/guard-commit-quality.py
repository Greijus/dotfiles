#!/usr/bin/env python3
"""PreToolUse(Bash) gate: a `git commit` Claude runs passes the disguise, flood and duplication rules.

The rules live in commit_checks.py, shared with the git commit-msg hook and the Stop check, so the
three doors cannot disagree. Scoped to the repos next to dotfiles; a merge in progress is skipped
(its lane commits were checked one by one). Fails open on anything it cannot read.
"""

import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HOOKS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    try:
        payload = json.load(sys.stdin)
        command = payload.get("tool_input", {}).get("command", "")
        cwd = payload.get("cwd") or "."
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except (json.JSONDecodeError, AttributeError, ValueError):
        return

    rulings = _load("guard_operator_rulings", "guard-operator-rulings.py")
    checks = _load("commit_checks", "commit_checks.py")
    for directory, arguments in rulings.commits(tokens, cwd):
        try:
            if not checks.is_guarded(directory) or checks.in_sequencer(directory):
                continue
            if "--no-verify" in arguments or "-n" in arguments:
                rulings.history.deny(
                    "Blocked: --no-verify skips the commit checks every other commit meets. It is the "
                    "operator's override, not Claude's: fix what the check reports, or survey for its clearance."
                )
                return
            everything, _, pathspecs, _ = rulings.commit_shape(arguments)
            change = checks.Change(
                directory,
                rulings.staged_diff(directory, arguments),
                "worktree" if everything or pathspecs else "index",
                list(rulings.messages(directory, arguments)),
            )
            messages = checks.blocking(change)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            continue
        if messages:
            rulings.history.deny("Blocked by the commit checks (dotfiles hooks/commit_checks.py):\n\n" + "\n\n".join(messages))


if __name__ == "__main__":
    main()
