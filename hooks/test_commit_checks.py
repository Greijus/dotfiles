#!/usr/bin/env python3
"""Cases the commit checks must get right, in both directions, through every door.

Run: python3 hooks/test_commit_checks.py

Each case builds a throwaway HOME and workspace, runs install.py into them, then makes a real
`git commit` through the installed commit-msg shim (the operator's door). A few cases knock on the
other doors: Claude's PreToolUse guard, the Stop check, and the installer itself. The allow cases
matter as much as the deny ones: a gate that blocks legitimate work gets switched off.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HOOKS = Path(__file__).resolve().parent
# Assembled, so this file never reads as the thing it tests.
SKIP = "skip" + ": true"
IGNORE = "// " + "ignore: avoid_print"
TO_DO = "TO" + "DO"
SHARED = "\n".join(
    f"  final total{index} = items.where((item) => item.weight > {index}).fold(0, (sum, item) => sum + item.value);"
    for index in range(8)
)


class Workspace:
    def __init__(self, root):
        self.root = root
        self.home = root / "home"
        self.guarded = root / "workspace"
        self.repo = self.guarded / "app"
        self.env = {**os.environ, "HOME": str(self.home), "CLAUDE_GUARDED_ROOT": str(self.guarded)}
        self.env.pop("CLAUDE_CONFIG_DIR", None)
        self.home.mkdir()
        self.repo.mkdir(parents=True)
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.write("lib/totals.dart", f"int totals(List items) {{\n{SHARED}\n  return 0;\n}}\n")
        self.write("test/totals_test.dart", "void main() {\n  test('adds', () {});\n}\n")
        self.write("lib/prayer_prompt.dart", "const rule = 'be kind';\n")
        self.write("test/snapshots/prompt.txt", "be kind\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "seed")
        self.install_output = self.run([sys.executable, str(HOOKS / "install.py")]).stdout

    def run(self, command, stdin=None):
        return subprocess.run(command, cwd=self.repo, env=self.env, input=stdin, capture_output=True, text=True)

    def git(self, *args):
        return self.run(["git", *args])

    def write(self, path, text):
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text(text)

    def commit(self, *messages):
        self.git("add", "-A")
        arguments = [part for message in messages for part in ("-m", message)]
        result = self.git("commit", "-q", *arguments)
        return "allow" if result.returncode == 0 else "deny"


def case_clean_change(w):
    w.write("lib/totals.dart", "int totals(List items) => 0;\n")
    return "allow", w.commit("refactor: simpler")


def case_skipped_test(w):
    w.write("test/totals_test.dart", f"void main() {{\n  test('adds', () {{}}, {SKIP});\n}}\n")
    return "deny", w.commit("test: x")


def case_skip_word_outside_tests(w):
    w.write("lib/options.dart", f"final options = {{{SKIP}}};\n")
    return "allow", w.commit("feat: x")


def case_skipped_test_cleared(w):
    w.write("test/totals_test.dart", f"void main() {{\n  test('adds', () {{}}, {SKIP});\n}}\n")
    return "allow", w.commit("test: x", "Disguise cleared: skip, flaky on CI until #12, asked 2026-11-30")


def case_clearance_without_date(w):
    w.write("test/totals_test.dart", f"void main() {{\n  test('adds', () {{}}, {SKIP});\n}}\n")
    return "deny", w.commit("test: x", "Disguise cleared: skip, flaky")


def case_suppressed_warning(w):
    w.write("lib/log.dart", f"void log(String text) {{\n  {IGNORE}\n  print(text);\n}}\n")
    return "deny", w.commit("feat: x")


def case_todo_without_issue(w):
    w.write("lib/log.dart", f"// {TO_DO}: batch these\nvoid log() {{}}\n")
    return "deny", w.commit("feat: x")


def case_todo_with_issue(w):
    w.write("lib/log.dart", f"// {TO_DO}(#42): batch these\nvoid log() {{}}\n")
    return "allow", w.commit("feat: x")


def case_todo_in_a_document(w):
    w.write("notes.md", f"{TO_DO}: write more\n")
    return "allow", w.commit("docs: x")


def case_deleted_test(w):
    (w.repo / "test/totals_test.dart").unlink()
    return "deny", w.commit("test: drop")


def case_renamed_test(w):
    w.git("mv", "test/totals_test.dart", "test/sum_test.dart")
    return "allow", w.commit("test: rename")


def case_prompt_with_its_snapshot(w):
    w.write("lib/prayer_prompt.dart", "const rule = 'be very kind';\n")
    w.write("test/snapshots/prompt.txt", "be very kind\n")
    return "deny", w.commit("feat: kinder")


def case_prompt_alone(w):
    w.write("lib/prayer_prompt.dart", "const rule = 'be very kind';\n")
    return "allow", w.commit("feat: kinder")


def case_flood(w):
    w.write("lib/big.dart", "".join(f"final value{n} = {n};\n" for n in range(900)))
    return "deny", w.commit("feat: big")


def case_flood_cleared(w):
    w.write("lib/big.dart", "".join(f"final value{n} = {n};\n" for n in range(900)))
    return "allow", w.commit("feat: big", "Flood cleared: one generated table, reviewed as data")


def case_large_test_file(w):
    w.write("test/big_test.dart", "".join(f"final value{n} = {n};\n" for n in range(900)))
    return "allow", w.commit("test: big")


def case_generated_file(w):
    w.write("lib/model.g.dart", "".join(f"final value{n} = {n};\n" for n in range(900)))
    return "allow", w.commit("build: regenerate")


def case_copy_paste(w):
    w.write("lib/report.dart", f"int report(List items) {{\n{SHARED}\n  return 1;\n}}\n")
    return "deny", w.commit("feat: report")


def case_copy_paste_cleared(w):
    w.write("lib/report.dart", f"int report(List items) {{\n{SHARED}\n  return 1;\n}}\n")
    return "allow", w.commit("feat: report", "Duplication cleared: the two diverge next round, R4-1.2")


def case_moved_code(w):
    w.write("lib/totals.dart", "int totals(List items) => 0;\n")
    w.write("lib/report.dart", f"int report(List items) {{\n{SHARED}\n  return 1;\n}}\n")
    return "allow", w.commit("refactor: move")


def case_operator_ruling_removed(w):
    w.write("test/rule_test.dart", "// operator ruling R9-4 2026-08-20: \"wall clock\"\n")
    w.commit("test: pin")
    w.write("test/rule_test.dart", "// nothing\n")
    return "deny", w.commit("test: unpin")


def case_store_field(w):
    w.write("lib/billing.dart", "final applicationUser" + "Name = plan;\n")
    return "deny", w.commit("feat: x")


def case_repo_outside_the_workspace(w):
    outside = w.root / "elsewhere"
    outside.mkdir()
    subprocess.run(["git", "init", "-q", str(outside)], check=True)
    hook = w.guarded / "app/.git/hooks/commit-msg"
    (outside / ".git/hooks/commit-msg").write_text(hook.read_text())
    (outside / ".git/hooks/commit-msg").chmod(0o755)
    (outside / "log.dart").write_text(f"{IGNORE}\n")
    for args in (["add", "."], ["-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "-m", "x"]):
        result = subprocess.run(["git", "-C", str(outside), *args], env=w.env, capture_output=True)
    return "allow", "allow" if result.returncode == 0 else "deny"


def case_existing_hook_still_runs(w):
    hooks = w.repo / ".git/hooks"
    (hooks / "commit-msg").rename(hooks / "kept")
    (hooks / "commit-msg").write_text("#!/bin/sh\necho ran > \"$(dirname \"$0\")/local-ran\"\n")
    (hooks / "commit-msg").chmod(0o755)
    w.run([sys.executable, str(HOOKS / "install.py")])
    w.write("lib/log.dart", "void log() {}\n")
    verdict = w.commit("feat: x")
    return "allow", verdict if (hooks / "local-ran").exists() and (hooks / "commit-msg.local").exists() else "lost"


def case_install_is_idempotent(w):
    again = w.run([sys.executable, str(HOOKS / "install.py")]).stdout
    settings = json.loads((w.home / ".claude/settings.json").read_text())
    entries = sum(len(v) for v in settings["hooks"].values())
    expected = sum(len(v) for v in json.loads((HOOKS / "settings.hooks.json").read_text())["hooks"].values())
    ok = "nothing to change" in again and "wiring complete" in again and entries == expected
    return "allow", "allow" if ok else f"deny: {again!r} {entries}/{expected}"


def case_wiring_check_silent_when_complete(w):
    output = w.run([sys.executable, str(HOOKS / "check-wiring.py")], stdin="{}").stdout
    return "allow", "allow" if output == "" else "deny"


def case_wiring_check_reports_a_missing_hook(w):
    settings_file = w.home / ".claude/settings.json"
    settings = json.loads(settings_file.read_text())
    settings["hooks"]["PreToolUse"] = settings["hooks"]["PreToolUse"][:1]
    settings_file.write_text(json.dumps(settings))
    output = w.run([sys.executable, str(HOOKS / "check-wiring.py")], stdin="{}").stdout
    return "deny", "deny" if "guard-operator-rulings" in output else "allow"


def case_claude_commit_is_guarded(w):
    w.write("lib/log.dart", f"{IGNORE}\n")
    w.git("add", "-A")
    payload = json.dumps({"tool_input": {"command": 'git commit -m "feat: x"'}, "cwd": str(w.repo)})
    output = w.run([sys.executable, str(HOOKS / "guard-commit-quality.py")], stdin=payload).stdout
    return "deny", "deny" if '"deny"' in output else "allow"


def case_claude_may_not_skip_the_checks(w):
    w.write("lib/log.dart", "void log() {}\n")
    w.git("add", "-A")
    payload = json.dumps({"tool_input": {"command": 'git commit --no-verify -m "feat: x"'}, "cwd": str(w.repo)})
    output = w.run([sys.executable, str(HOOKS / "guard-commit-quality.py")], stdin=payload).stdout
    return "deny", "deny" if '"deny"' in output else "allow"


def case_claude_clean_commit_passes(w):
    w.write("lib/log.dart", "void log() {}\n")
    w.git("add", "-A")
    payload = json.dumps({"tool_input": {"command": 'git commit -m "feat: x"'}, "cwd": str(w.repo)})
    output = w.run([sys.executable, str(HOOKS / "guard-commit-quality.py")], stdin=payload).stdout
    return "allow", "deny" if '"deny"' in output else "allow"


def case_stop_check_sees_untracked_files(w):
    w.write("lib/log.dart", f"{IGNORE}\n")
    result = w.run([sys.executable, str(HOOKS / "commit_checks.py"), "--worktree", str(w.repo)])
    return "deny", "deny" if result.returncode == 1 and "[suppress]" in result.stdout else "allow"


CASES = [value for name, value in sorted(globals().items()) if name.startswith("case_")]


def main():
    failures = 0
    for case in CASES:
        with tempfile.TemporaryDirectory() as root:
            workspace = Workspace(Path(root))
            expected, actual = case(workspace)
            if actual != expected:
                failures += 1
                print(f"FAIL {case.__name__}: expected {expected}, got {actual}")
    print(f"{len(CASES) - failures}/{len(CASES)} passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
