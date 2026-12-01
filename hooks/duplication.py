"""New copy-paste: windows of added code that already exist elsewhere in the tree.

A window is WINDOW consecutive *significant* lines (whitespace collapsed; blank lines, comments,
imports and bare punctuation dropped) holding at least MIN_CHARS characters. A window counts as
new only when every one of its lines was added by the change, so duplication the tree already
had never blocks a commit: only fresh copies do — a ratchet that needs no allowlist.

Tests are skipped on both sides: setup repeated across test files is normal and cheap.
Code that moved (cut from one file, pasted into another) is not a clone, because the tree read
is the one the change produces, where the old copy is gone.
"""

import os
import re
from collections import defaultdict

# Calibrated on pray-app's last 150 commits (2026-11-30): 5/150 caught the one real clone (a tile
# restyled instead of reusing the shared tile) and nothing else; 4/120 added a false positive.
WINDOW = int(os.environ.get("CLAUDE_DUPLICATION_WINDOW", "5"))
MIN_CHARS = int(os.environ.get("CLAUDE_DUPLICATION_MIN_CHARS", "150"))
TRIVIAL = re.compile(
    r"^(?:[\s(){}\[\];,.:]*|(?://|#|/\*|\*|\"\"\"|''').*|(?:import|export|package|from|part|library|using)\b.*"
    r"|@override|else|return;?|break;|\} else \{|\}\);?|\]\)?,?|\),?|\);"
    r"|required\b[^=]*,)$"  # a parameter list an implementation must repeat from its interface
)


def significant_lines(text):
    """(line number, normalized text) for the lines that carry meaning."""
    lines = []
    for number, raw in enumerate(text.splitlines(), start=1):
        normalized = " ".join(raw.split())
        if len(normalized) >= 4 and not TRIVIAL.match(normalized):
            lines.append((number, normalized))
    return lines


def new_clones(texts, added, test_pattern):
    """['path:a-b repeats other:c-d', …] for each region of added code that already exists."""
    occurrences = defaultdict(list)
    candidates = []
    for path, text in texts.items():
        if test_pattern.search(path):
            continue
        lines = significant_lines(text)
        fresh = added.get(path, set())
        for start in range(len(lines) - WINDOW + 1):
            window = lines[start : start + WINDOW]
            body = "\n".join(normalized for _, normalized in window)
            if len(body) < MIN_CHARS:
                continue
            location = (path, window[0][0], window[-1][0])
            occurrences[body].append(location)
            if fresh and all(number in fresh for number, _ in window):
                candidates.append((body, location))

    matches = defaultdict(list)  # (path, other path) -> [(first, last, other first, other last)]
    for body, location in candidates:
        others = [other for other in occurrences[body] if other != location]
        if others:
            matches[(location[0], others[0][0])].append((location[1], location[2], others[0][1], others[0][2]))

    clones, reported = [], set()
    for (path, other_path), spans in matches.items():
        for first, last, other_first, other_last in _merge(sorted(spans)):
            if (other_path, other_first, path) in reported:
                continue  # two fresh copies of each other: report the pair once
            reported.add((path, first, other_path))
            clones.append(f"{path}:{first}-{last} repeats {other_path}:{other_first}-{other_last}")
    return sorted(clones)


def _merge(spans):
    """Overlapping or touching windows of one clone become one region."""
    merged = []
    for first, last, other_first, other_last in spans:
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1], merged[-1][3] = max(merged[-1][1], last), max(merged[-1][3], other_last)
        else:
            merged.append([first, last, other_first, other_last])
    return merged
