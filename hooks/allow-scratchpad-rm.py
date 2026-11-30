#!/usr/bin/env python3
"""PermissionRequest(Bash) auto-approval: a recursive delete inside a session scratchpad.

settings.json keeps `ask` rules on `rm -r`/`rm -rf`, and an `ask` rule outranks every
`allow` rule, so an allow rule cannot carve out the scratchpad. This hook can: it runs
when the prompt is about to be shown and answers it.

It approves only when the WHOLE command is nothing but `rm` (optionally after `cd`) and
every target lies under /tmp/claude-<uid>/<project>/<session>/scratchpad. Anything else in
the command, or any doubt, prints nothing and the normal prompt appears. So a cleanup
chained after `git checkout` or `npm ci` still prompts: the hook cannot see why the
prompt was raised, and approving it would approve the whole chain.

Fails closed: characters the tokenizer cannot follow safely (newlines, `$`, backticks,
`~`, redirections, backslashes) and any `..` segment mean no answer.
"""

import json
import os
import re
import shlex
import sys

SEPARATORS = {"&&", ";"}
UNSAFE_CHARACTERS = set("\n\r`$<>~\\")
GLOB_CHARACTERS = set("*?[")


def scratchpad_pattern():
    root = re.escape(f"/tmp/claude-{os.getuid()}")
    return re.compile(rf"{root}/[^/*?\[]+/[^/*?\[]+/scratchpad(/|$)")


def allow():
    json.dump(
        {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}},
        sys.stdout,
    )
    sys.exit(0)


def tokenize(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def simple_commands(tokens):
    """Split on `&&` and `;` only; any other operator ends the approval (returns None)."""
    commands, current = [], []
    for token in tokens:
        if token in SEPARATORS:
            if current:
                commands.append(current)
            current = []
        elif set(token) <= set(";&|()"):
            return None
        else:
            current.append(token)
    if current:
        commands.append(current)
    return commands


def in_scratchpad(path, directory, pattern):
    if ".." in path.split("/"):
        return False
    absolute = path if path.startswith("/") else os.path.join(directory, path)
    absolute = os.path.normpath(absolute)
    match = pattern.match(absolute)
    return bool(match) and not (GLOB_CHARACTERS & set(absolute[: match.end()]))


def rm_targets(words):
    """The paths of an `rm` command, or None when it is not a plain `rm`."""
    if not words or os.path.basename(words[0]) != "rm":
        return None
    targets, options_done = [], False
    for word in words[1:]:
        if not options_done and word == "--":
            options_done = True
        elif not options_done and word.startswith("-"):
            continue
        else:
            targets.append(word)
    return targets or None


def approvable(command, directory):
    if not command.strip() or UNSAFE_CHARACTERS & set(command):
        return False
    try:
        commands = simple_commands(tokenize(command))
    except ValueError:
        return False
    if not commands:
        return False
    pattern = scratchpad_pattern()
    removed_anything = False
    for words in commands:
        if words[0] == "cd":
            if len(words) != 2 or ".." in words[1].split("/"):
                return False
            directory = os.path.normpath(os.path.join(directory, words[1]))
            continue
        targets = rm_targets(words)
        if targets is None or not all(in_scratchpad(t, directory, pattern) for t in targets):
            return False
        removed_anything = True
    return removed_anything


def main():
    try:
        payload = json.load(sys.stdin)
        command = payload.get("tool_input", {}).get("command", "")
        directory = payload.get("cwd") or os.getcwd()
    except (json.JSONDecodeError, AttributeError):
        return
    if payload.get("tool_name", "Bash") == "Bash" and isinstance(command, str) and approvable(command, directory):
        allow()


if __name__ == "__main__":
    main()
