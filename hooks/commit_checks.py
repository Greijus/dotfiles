#!/usr/bin/env python3
"""What a commit takes, checked for disguise, flood and duplication, plus the ruling and store rules.

One rule set, four doors, so a rule cannot drift between them:

    guard-commit-quality.py   PreToolUse: a `git commit` Claude runs.
    git-commit-msg.py         git commit-msg: every commit in a dotfiles-sibling repo, whoever makes it.
    review-before-stop.sh     Stop: the working tree, before Claude hands it over (`--worktree`).
    --range A..B              an orchestrator's gate on landed lanes, where rebases ran no hook.

Each rule refuses unless the commit body carries its clearance line (see CLEARANCE). Scoped to the
repos that are siblings of this dotfiles repo (CLAUDE.md § Project Layout): work repos elsewhere
on the machine are never touched. Fails open on anything it cannot read.
"""

import importlib.util
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

HOOKS = Path(__file__).resolve().parent
DOTFILES = HOOKS.parent
GUARDED_ROOT = Path(os.environ.get("CLAUDE_GUARDED_ROOT") or DOTFILES.parent)  # override: tests only
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
FLOOD_LIMIT = int(os.environ.get("CLAUDE_FLOOD_MAX_ADDED", "800"))

SOURCE = re.compile(
    r"\.(?:dart|py|ts|tsx|js|jsx|mjs|kt|kts|java|swift|c|cc|cpp|h|hpp|go|rs|sh|m|mm)$", re.IGNORECASE
)
TEST = re.compile(r"(?:^|/)(?:test|tests|__tests__|integration_test|spec)/|_test\.|(?:^|/)test_[^/]*$|\.(?:spec|test)\.")
GENERATED = re.compile(
    r"\.(?:g|freezed|gr|mocks|config)\.dart$|\.pb\w*\.dart$|(?:^|/)generated/|app_localizations[^/]*\.dart$"
    r"|\.min\.js$"
)
PROMPT = re.compile(r"(?:^|/)[^/]*prompt[^/]*$", re.IGNORECASE)
SNAPSHOT = re.compile(r"(?:^|/)(?:snapshots|goldens|__snapshots__)/|\.(?:snap|golden)$", re.IGNORECASE)

SKIP = re.compile(
    r"\bskip:\s*(?:true\b|['\"])|@Skip\b|\b(?:it|test|describe|context)\.skip\b|\bx(?:it|describe|test)\s*\("
    r"|\bpytest\.mark\.skip|\bunittest\.skip|\bpytest\.skip\(|\bDISABLED_\w|@(?:Ignore|Disabled)\b"
)
SUPPRESS = re.compile(
    r"//\s*ignore(?:_for_file)?\s*:|#\s*noqa\b|#\s*type:\s*ignore|#\s*pylint:\s*disable|eslint-disable"
    r"|@ts-(?:ignore|nocheck|expect-error)|@SuppressWarnings\b|@Suppress\(|\bNOLINT|coverage:ignore"
    r"|#\s*pragma\s+(?:warning\s+disable|(?:GCC|clang)\s+diagnostic\s+ignored)|#\s*shellcheck\s+disable"
)
TODO = re.compile(r"\b(?:TODO|FIXME|HACK)\b")
ISSUE_LINK = re.compile(r"#\d+|issues/\d+|https?://")

CLEARANCE = {
    "disguise": re.compile(
        r"^Disguise cleared:\s*(skip|suppress|todo|test-deleted|snapshot)\s*,\s*\S.*,\s*asked\s+\d{4}-\d{2}-\d{2}\s*$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "flood": re.compile(r"^Flood cleared:\s*\S.*$", re.IGNORECASE | re.MULTILINE),
    "duplication": re.compile(r"^Duplication cleared:\s*\S.*$", re.IGNORECASE | re.MULTILINE),
}


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HOOKS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(directory, *args, stdin=None):
    result = subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(directory), *args],
        capture_output=True, text=True, timeout=30, check=False, input=stdin,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return result.stdout


def is_guarded(directory):
    """True for a repo (or any of its worktrees) whose main checkout sits next to dotfiles."""
    try:
        common = Path(git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        own = Path(git(DOTFILES, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False
    main_checkout = common.parent if common.name == ".git" else common
    return common != own and main_checkout.parent.resolve() == GUARDED_ROOT.resolve()


def in_sequencer(directory):
    """A merge, cherry-pick or revert in progress: it replays commits that were already checked."""
    for head in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        try:
            git(directory, "rev-parse", "-q", "--verify", head)
            return True
        except RuntimeError:
            pass
    return False


def is_code(path):
    return bool(SOURCE.search(path)) and not GENERATED.search(path)


@dataclass
class FileChange:
    path: str
    status: str = "M"
    added: list = field(default_factory=list)  # (new line number, text)
    removed: list = field(default_factory=list)


def parse_diff(diff):
    """FileChanges from a `git diff -U0 -M` text."""
    changes, current, line_number, in_hunk = [], None, 0, False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            current, in_hunk = FileChange(path=line.split(" b/", 1)[-1]), False
            changes.append(current)
        elif current is None:
            continue
        elif not in_hunk and line.startswith("rename to "):
            current.path, current.status = line[len("rename to "):], "R"
        elif not in_hunk and line.startswith("--- "):
            if line == "--- /dev/null":
                current.status = "A"
            else:
                current.path = line[4:].removeprefix("a/")
        elif not in_hunk and line.startswith("+++ "):
            if line == "+++ /dev/null":
                current.status = "D"
            else:
                current.path = line[4:].removeprefix("b/")
        elif line.startswith("@@"):
            in_hunk = True
            line_number = int(re.match(r"@@ -\S+ \+(\d+)", line).group(1))
        elif in_hunk and line.startswith("+"):
            current.added.append((line_number, line[1:]))
            line_number += 1
        elif in_hunk and line.startswith("-"):
            current.removed.append(line[1:])
    return changes


@dataclass
class Change:
    """What one commit (or the working tree, or a range) takes."""
    directory: str
    diff: str
    tree: str  # "index", "worktree", or a revision
    bodies: list = field(default_factory=list)

    @property
    def files(self):
        return parse_diff(self.diff)

    def read_tree(self):
        """{path: text} for every code file in the tree the change produces."""
        if self.tree == "worktree":
            paths = git(self.directory, "ls-files", "-co", "--exclude-standard", "-z").split("\0")
            root = Path(git(self.directory, "rev-parse", "--show-toplevel").strip())
            texts = {}
            for path in filter(is_code, filter(None, paths)):
                try:
                    texts[path] = (root / path).read_text(errors="replace")
                except OSError:
                    pass
            return texts
        listing = (
            git(self.directory, "ls-files", "-s", "-z") if self.tree == "index"
            else git(self.directory, "ls-tree", "-r", "-z", self.tree)
        )
        blobs = {}
        for entry in filter(None, listing.split("\0")):
            meta, path = entry.split("\t", 1)
            if is_code(path):
                blobs[path] = meta.split()[1] if self.tree == "index" else meta.split()[2]
        return _read_blobs(self.directory, blobs)


def _read_blobs(directory, blobs):
    if not blobs:
        return {}
    process = subprocess.run(
        ["git", "-C", str(directory), "cat-file", "--batch"],
        input="\n".join(blobs.values()).encode() + b"\n", capture_output=True, timeout=60, check=True,
    )
    output, texts, offset = process.stdout, {}, 0
    for path in blobs:
        header_end = output.index(b"\n", offset)
        size = int(output[offset:header_end].split()[2])
        texts[path] = output[header_end + 1 : header_end + 1 + size].decode(errors="replace")
        offset = header_end + 1 + size + 1
    return texts


def fresh_lines(file_change):
    """Added lines that are not a line the same diff removed (a move or a re-indent)."""
    removed = {text.strip() for text in file_change.removed}
    return [(number, text) for number, text in file_change.added if text.strip() not in removed]


def check_disguise(change):
    """{kind: [where]} for work that would look done without being done."""
    found = {}
    files = change.files
    for file_change in files:
        path = file_change.path
        if file_change.status == "D" and TEST.search(path) and is_code(path):
            found.setdefault("test-deleted", []).append(path)
        if not is_code(path):
            continue
        for number, text in fresh_lines(file_change):
            where = f"{path}:{number}: {text.strip()[:80]}"
            if TEST.search(path) and SKIP.search(text):
                found.setdefault("skip", []).append(where)
            if SUPPRESS.search(text):
                found.setdefault("suppress", []).append(where)
            if TODO.search(text) and not ISSUE_LINK.search(text):
                found.setdefault("todo", []).append(where)
    touched = [f.path for f in files if f.status != "D"]
    prompts = [p for p in touched if PROMPT.search(p) and is_code(p) and not TEST.search(p)]
    snapshots = [p for p in touched if SNAPSHOT.search(p)]
    if prompts and snapshots:
        found["snapshot"] = prompts + snapshots[:3] + ([f"… {len(snapshots) - 3} more"] if len(snapshots) > 3 else [])
    return found


def check_flood(change):
    """Added lines of non-test, non-generated code, per file, when they pass the limit."""
    counts = {
        f.path: len(f.added) for f in change.files if is_code(f.path) and not TEST.search(f.path) and f.added
    }
    total = sum(counts.values())
    if total <= FLOOD_LIMIT:
        return {}
    biggest = sorted(counts.items(), key=lambda item: -item[1])[:5]
    return {"flood": [f"{total} added lines of code (limit {FLOOD_LIMIT})"] + [f"{p}: +{n}" for p, n in biggest]}


def check_duplication(change):
    duplication = _load("duplication", "duplication.py")
    added = {
        f.path: {number for number, _ in fresh_lines(f)}
        for f in change.files
        if is_code(f.path) and not TEST.search(f.path) and f.added
    }
    if not added:
        return {}
    clones = duplication.new_clones(change.read_tree(), added, TEST)
    return {"duplication": clones} if clones else {}


def check_rulings(change):
    rulings = _load("guard_operator_rulings", "guard-operator-rulings.py")
    changed = rulings.changed_rulings(change.diff)
    asked = {m.group(1) for body in change.bodies for m in rulings.ASKED.finditer(body)}
    unasked = {ruling: path for ruling, path in changed.items() if ruling not in asked}
    return rulings.reason(unasked) if unasked else None


def check_store(change):
    store = _load("guard_store_rules", "guard-store-rules.py")
    fields = store.added_fields(change.diff)
    if fields and not any(store.CLEARED.search(body) for body in change.bodies):
        return store.reason(fields)
    return None


HINTS = {
    "skip": "a test was skipped or disabled — a skipped test is a passing test that proves nothing",
    "suppress": "a warning was suppressed — CLAUDE.md: fix it, do not suppress it",
    "todo": "a TODO/FIXME/HACK has no linked issue — CLAUDE.md: link it (#123 or a URL)",
    "test-deleted": "a test file was deleted — weakening the suite is the operator's call",
    "snapshot": "a prompt and its snapshots/goldens change in one commit — clean-code § A prompt edit is a "
    "behaviour change: a snapshot regenerated with the rule it pins is not evidence",
    "flood": "one commit adds more code than anyone can review",
    "duplication": "new code repeats code already in the tree — CLAUDE.md: no copy-paste, extract the shared rule",
}
CLEAR_WITH = {
    "flood": "Flood cleared: <why this cannot be split>",
    "duplication": "Duplication cleared: <why the copies must stay separate>",
}


def blocking(change, quality=True, legacy=False):
    """Messages for every rule this change breaks and its body does not clear."""
    messages = []
    if legacy:
        messages += [m for m in (check_rulings(change), check_store(change)) if m]
    if not quality:
        return messages
    cleared = {m.group(1).lower() for body in change.bodies for m in CLEARANCE["disguise"].finditer(body)}
    for kind, where in check_disguise(change).items():
        if kind not in cleared:
            line = f"Disguise cleared: {kind}, <why>, asked <YYYY-MM-DD>"
            messages.append(_message(kind, where, line))
    for rule, check in (("flood", check_flood), ("duplication", check_duplication)):
        if any(CLEARANCE[rule].search(body) for body in change.bodies):
            continue
        for kind, where in check(change).items():
            messages.append(_message(kind, where, CLEAR_WITH[rule]))
    return messages


def _message(kind, where, clearance):
    listed = "\n".join(f"    {item}" for item in where[:8]) + (f"\n    … {len(where) - 8} more" if len(where) > 8 else "")
    return f"[{kind}] {HINTS[kind]}:\n{listed}\n  Fix it, or once that is the agreed call, put in the commit body: {clearance}"


def worktree_change(directory):
    """The working tree against HEAD, untracked files included, for the Stop check."""
    directory = git(directory, "rev-parse", "--show-toplevel").strip()
    try:
        base = git(directory, "rev-parse", "--verify", "-q", "HEAD").strip()
    except RuntimeError:
        base = EMPTY_TREE
    diff = git(directory, "diff", "-U0", "--no-color", "--no-ext-diff", "-M", base)
    for path in filter(None, git(directory, "ls-files", "-o", "--exclude-standard", "-z").split("\0")):
        if is_code(path):
            result = subprocess.run(
                ["git", "-C", str(directory), "diff", "-U0", "--no-index", "--", "/dev/null", path],
                capture_output=True, text=True, timeout=10, check=False,
            )
            diff += result.stdout
    return Change(directory, diff, "worktree")


def range_change(directory, revision_range):
    directory = git(directory, "rev-parse", "--show-toplevel").strip()
    start, end = revision_range.split("..", 1)
    diff = git(directory, "diff", "-U0", "--no-color", "--no-ext-diff", "-M", start, end or "HEAD")
    bodies = [git(directory, "log", "--format=%B", revision_range)]
    return Change(directory, diff, end or "HEAD", bodies)


def main(argv):
    """`--worktree [dir]` or `--range A..B [dir]`: print what would be refused; exit 1 if anything."""
    if len(argv) < 2 or argv[1] not in {"--worktree", "--range"}:
        print(__doc__)
        return 2
    if argv[1] == "--worktree":
        directory = argv[2] if len(argv) > 2 else "."
        change = worktree_change(directory)
        messages = blocking(change, legacy=True) if is_guarded(directory) else []
    else:
        directory = argv[3] if len(argv) > 3 else "."
        messages = blocking(range_change(directory, argv[2]), legacy=True)
    print("\n\n".join(messages))
    return 1 if messages else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
