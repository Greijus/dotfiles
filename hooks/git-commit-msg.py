#!/usr/bin/env python3
"""git commit-msg hook: every commit in a dotfiles-sibling repo, whoever makes it, passes the checks.

Claude's PreToolUse guards only see the commits Claude runs, and the operator commits by hand. This
is the same rule set (commit_checks.py: disguise, flood, duplication, operator rulings, store
fields) at the one point every commit passes through. install.py puts a shim in each sibling repo's
`.git/hooks/commit-msg` that calls this and then any hook the repo already had.

Skipped while a merge, cherry-pick or revert is in progress: those replay commits already checked.
Known hole, accepted: `--amend` is checked against the commit being amended, so only what the
amend adds is read. `git commit --no-verify` skips every commit-msg hook — the operator's override.
"""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("commit_checks", HOOKS / "commit_checks.py")
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


def main(argv):
    directory = "."
    try:
        if len(argv) < 2 or not checks.is_guarded(directory) or checks.in_sequencer(directory):
            return 0
        body = re.sub(r"(?m)^#.*\n?", "", Path(argv[1]).read_text(errors="replace"))
        try:
            base = checks.git(directory, "rev-parse", "--verify", "-q", "HEAD").strip()
        except RuntimeError:
            base = checks.EMPTY_TREE
        diff = checks.git(directory, "diff", "--cached", "-U0", "--no-color", "--no-ext-diff", "-M", base)
        messages = checks.blocking(checks.Change(directory, diff, "index", [body]), legacy=True)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"commit checks skipped: {error}", file=sys.stderr)
        return 0
    if not messages:
        return 0
    print("Commit refused by the dotfiles commit checks:\n\n" + "\n\n".join(messages), file=sys.stderr)
    print("\nYour message is kept in .git/COMMIT_EDITMSG. Override once: git commit --no-verify", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
