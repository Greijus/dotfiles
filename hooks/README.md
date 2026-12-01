# hooks

Rules the harness **enforces**, rather than rules a session is asked to remember.

A skill is read-time advice: it shapes what gets written when it happens to load, and has no
purchase on a session that skipped it. A hook runs whether or not anything read anything. So the
split is the one `clean-code` § Enforce it, don't document it names — anything mechanically
checkable moves here, and prose keeps the judgement calls.

| Hook | Event | What it does |
|---|---|---|
| `block-history-damage.py` | `PreToolUse` · Bash | **Refuses** the two operations that damage history irreversibly: a commit carrying the forbidden co-author trailer (inline `-m`, or hidden in a `-F` message file), and a squash merge. Both are absolute in CLAUDE.md, and both are a two-token check. |
| `require-testlock.py` | `PreToolUse` · Bash | **Refuses** checkout work (`flutter test/build/run/install/pub/analyze/…`, `dart test/run/pub`, `gradlew`) and device work (`flutter run/install/drive/attach`, any `adb` that is not read-only) unless it runs inside `testlock run`, or this session holds a live `testlock` lease. Parallel sessions otherwise collide on the one device and on a checkout's `build/`. See `device-verification` § Sharing the device and the checkout. |
| `guard-operator-rulings.py` | `PreToolUse` · Bash | **Refuses** a `git commit` whose diff removes or rewrites a line tagged `operator ruling <id> <YYYY-MM-DD>` unless the body carries `Operator ruling changed: <id>, asked <YYYY-MM-DD>` for each such id. Reversing a recorded ruling is the operator's call. See `clean-code` § A ruling becomes a test that names it. |
| `guard-store-rules.py` | `PreToolUse` · Bash | **Refuses** a `git commit` that adds a store user-identity field to source (Play's obfuscated account and profile IDs, `applicationUserName`, StoreKit's app account token) unless the body carries `Store rule cleared: <what it is for>, asked <YYYY-MM-DD>`. Those fields are hashed user IDs read for fraud detection, not storage. See `CLAUDE.md` § What NOT to Do. |
| `allow-scratchpad-rm.py` | `PermissionRequest` · Bash | **Approves** the `rm -rf` prompt when the whole command only deletes inside a session scratchpad (`/tmp/claude-<uid>/<project>/<session>/scratchpad`). The `ask` rules on `rm -r*` outrank any `allow` rule, so a hook is the only way to make that one exception. |
| `guard-commit-quality.py` | `PreToolUse` · Bash | **Refuses** a `git commit` Claude runs that breaks a commit check — disguise, flood or duplication (§ The commit checks) — unless the body carries that check's clearance line. |
| `git-commit-msg.py` | git `commit-msg` | The same checks, plus the ruling and store rules, on **every** commit in a repo next to dotfiles, the operator's included. `install.py` puts a shim in each such repo's `.git/hooks/`. |
| `review-before-stop.sh` | `Stop` | One self-review pass against `checklist.md` before the turn ends, plus the commit checks on the working tree, so the tree is handed over clean instead of refused at the commit. |
| `check-wiring.py` | `SessionStart` | Says so, to the session and the operator, when this machine has drifted from `settings.hooks.json` or a sibling repo lacks its shim. Silent when complete. |
| `usage-budget.py` | status line · `PreToolUse` · `UserPromptSubmit` · `Stop` | **Refuses** `Agent`/`Task`/`Workflow` spawns at ≥ 80% of the subscription usage window and injects a slow-down note. At ≥ 90% it tells the session to park the work and schedule its own resume after the reset, holding the `Stop` once to make sure. See `wind-down` § Automatic wind-down. |

## Tokenize, don't grep

`block-history-damage.py` parses the command with `shlex` and acts only on a `git` token in
**command position**. The first draft grepped the command string and produced two false positives
within a minute: it refused a heredoc that merely *described* these rules, then refused its own
test harness, whose JSON payload contained the forbidden text inside quotes. A regex cannot tell
shell syntax from quoted data.

`python3 hooks/test_block_history_damage.py` covers both directions — 20 cases, and the **allow**
cases are the ones that matter. A gate that blocks legitimate work gets switched off, and then it
protects nothing.

## The testlock gate knows whose lease it is

`testlock` stamps `$CLAUDE_CODE_SESSION_ID` into every lock; the hook compares it with the
payload's `session_id`. A lease only counts while it is unexpired and not a `run` lock (a
`run` lock means a command is already going — a second bare one would collide). A subagent
shares its parent's session id, so an orchestrator's lease covers its agents: agents in their
own worktrees never share a checkout lock anyway, but only one of them should drive the device.

Read-only adb (`devices`, `logcat`, `pull`, `shell`/`exec-out` with `screencap`, `dumpsys`,
`getprop`, `pm list`, `settings get`, …) stays free, so a waiting session can still look.
Known holes, accepted: a command hidden in `bash -c`, a script or a Makefile, and a
multi-line command whose later line runs flutter (newlines tokenize as whitespace — the
price of not misreading heredocs). The operator can switch the gate off with
`TESTLOCK_ENFORCE=0` in the environment Claude Code starts in.

## The machine budget is the script's job, not the hook's

`testlock run` also rations **slots** — cores/2 heavy runs machine-wide, refused while free memory
or load says the machine is full, run under `nice`, with `flutter test` capped at its share of
the cores. The hook does not check slots: it only forces commands through `testlock run`, and
the script takes the slot from there. Known hole, accepted: a bare `flutter build` under a
session lease takes no slot (`testlock run slots -- …` is the wrapper for that case).

`python3 hooks/test_require_testlock.py` — 43 cases, both directions.

## The ruling guard reads the diff the commit will make

`guard-operator-rulings.py` runs `git diff -U0` for what the commit takes — the index, the
tracked tree for `-a`, the named paths for a pathspec commit, `HEAD^` as the base for `--amend`
— in the directory that `cd` and `git -C` lead to. Only a removed tagged line counts, and not
one re-added verbatim (a move or a re-indent). The tag needs an id and a date, so prose that
merely mentions an operator ruling never trips it. Messages are read from `-m`, `-F`, a reused
commit (`-C`/`-c`) and, on `--amend`, HEAD. Known hole, accepted: a `git add` in the same
command as the commit has not run yet when the hook reads the index — one command per call.
*Why:* pray-app `3cb6230d` reversed the R9-4 ruling and pinned the reversal in a test, unasked.

`python3 hooks/test_guard_operator_rulings.py` — 21 cases on throwaway repos, both directions.

## The store guard catches the field, not the principle

`guard-store-rules.py` reuses the ruling guard's reading of the commit and its diff, so it covers
`-a`, a pathspec, `--amend`, `cd` and `git -C` the same way. Only added lines of source count:
documents may name the fields, and a line moved within the diff passes. The clearance needs both a
purpose and a date. **What it cannot catch:** repurposing or disguising any other field, which is why
the principle also sits in `CLAUDE.md` and `checklist.md`. Known holes, accepted: a commit made by a
script (the release runner's own commits touch no source), a commit that predates the guard, and a
new store's field until it is added to `FIELD`.
*Why:* pray-app `R26-1.1` stored a plan in Play's account ID for a badge, then encoded it.

`python3 hooks/test_guard_store_rules.py` — 19 cases on throwaway repos, both directions.

## The commit checks: one rule set, four doors

`commit_checks.py` holds the rules; every door calls it, so no two doors can disagree:

| Door | Sees | Who it catches |
|---|---|---|
| `guard-commit-quality.py` (PreToolUse) | a `git commit` Claude runs | Claude and every spawned lane |
| `git-commit-msg.py` (git hook, via the shim) | every commit in a dotfiles-sibling repo | the operator's own commits too |
| `review-before-stop.sh` (Stop) | the working tree, untracked files included | Claude, before handing the tree over |
| `commit_checks.py --range A..B` | a span of history | an orchestrator after landing lanes: rebases run no hook |

| Rule | Refuses | Clearance line in the commit body |
|---|---|---|
| **disguise** (disfraz) — work that looks done and isn't | a skipped/disabled test; a suppressed warning; a TODO/FIXME/HACK with no `#123` or URL; a deleted test file (a rename passes); a prompt file and its `snapshots/`/`goldens/` changed in one commit | `Disguise cleared: <skip\|suppress\|todo\|test-deleted\|snapshot>, <why>, asked <YYYY-MM-DD>` — one per kind |
| **flood** (diluvio) | more than 800 added lines of code in one commit — tests, generated files and docs not counted (`CLAUDE_FLOOD_MAX_ADDED`) | `Flood cleared: <why this cannot be split>` |
| **duplication** | a run of ≥ 5 meaningful added lines (≥ 150 chars) that already exists elsewhere in the tree's non-test code | `Duplication cleared: <why the copies must stay separate>` |

Only *new* problems block: duplication the tree already has, a big file that already exists, a
suppression that merely moved — none of these trip a check, so no allowlist is needed. Lines a
diff removes and re-adds count as moved. Code moved from one file to another is not a clone,
because the tree read is the one the commit produces.

**Scope:** repos whose main checkout sits next to dotfiles (and their worktrees). Work repos
elsewhere on the machine are never checked, and their own hooks are never touched. The ruling and
store guards keep their own PreToolUse hooks and apply everywhere, as before.

**Calibration** (pray-app, last 150 commits, 2026-11-30): disguise 4 hits, flood 1, duplication 1
— each a real call nobody had recorded (a prompt changed with its own snapshot; five parity tests
deleted; an `ignore: avoid_print`; a mood tile restyled instead of reusing the shared tile). A
4-line window added a false positive (an implementation repeating its interface's parameters),
hence 5 lines, and `required …,` lines count as trivial.

Known holes, accepted: `git commit --no-verify` skips the git door — the operator's override only,
since the PreToolUse door refuses it from Claude;
`--amend` at the git door reads only what the amend adds; a merge, cherry-pick or revert in
progress is skipped (it replays commits already checked); weakening a lint config
(`analysis_options.yaml`) is not read; tests are exempt from flood and duplication.

`python3 hooks/test_commit_checks.py` — 31 cases, every door, both directions, on a throwaway
HOME and workspace with the shim really installed.

## The Stop hook is deliberately scoped

It fires only when the **working tree changed since the last review in this session** — keyed on
`git status --porcelain` plus HEAD, per session id, under `$TMPDIR/claude-stop-review/`. So it
stays silent on conversational turns and on a clean tree, and costs one extra round-trip per batch
of real edits rather than one per turn. It honours `stop_hook_active`, so the re-prompted turn
always completes.

## The usage budget reads what only the status line sees

No hook event carries `rate_limits`. Only the status line's stdin does, and only on a claude.ai
subscription after the session's first response. So `usage-budget.py statusline` is the status
line command, and it writes the 5-hour and 7-day readings to `~/.cache/claude-usage/usage.json`.
The hook half reads that file. The file is shared across the machine, so every parallel session
slows down together, because they all draw on the one limit.

- **Level** comes from the fuller of the windows whose `resets_at` is still ahead. A passed reset
  makes that reading dead, so a stale record never gates work after the window rolls over.
- **Refusing spawns is the only lever that saves tokens.** The notes are just instruction. The
  record moves only when the status line refreshes, and one fan-out can jump from 80% past 90%
  between readings. That's why the spawn gate starts at the lower threshold.
- **Once per session per window:** the PreToolUse note and the Stop hold. They are keyed on
  `resets_at` under `$TMPDIR/claude-usage-budget/`, so a new window can park the session again.
  The Stop hold honours `stop_hook_active`.
- **Back to full speed after the reset.** The gates lift by themselves, because the old reading
  is dead. But the slow-down note is still in the session's context, so the first tool call or
  prompt after the reset carries an explicit "full speed again" note. Only sessions that were
  slowed get it, and only once. If the 5-hour window resets while the 7-day window is still
  ≥ 80%, the session stays slowed, which is correct.
- **The restart** is the session's own one-shot `CronCreate` after the reset. It fires only while
  the session is open and idle, which is exactly the parked state. The fallback is the built-in
  "Continue automatically at usage limit" in `/config`. A `claude -p --resume` watchdog was left
  out on purpose: it runs unattended, and it needs a permission mode that never prompts.

Tunable: `CLAUDE_USAGE_SLOWDOWN` (80), `CLAUDE_USAGE_WINDDOWN` (90). `CLAUDE_USAGE_BUDGET=0` turns
the gates off, and the status line keeps printing.

`python3 hooks/test_usage_budget.py` — 35 cases, both directions.

## The scratchpad approval says yes only to the whole command

`allow-scratchpad-rm.py` answers a prompt that is already on its way, and it cannot see which
part of the command raised it. Approving means approving everything in the command. So it
approves only a command made of nothing but `rm` (and `cd`), joined by `&&` or `;`, with every
target under a scratchpad. A cleanup chained after `git checkout` or `npm ci` still prompts.
Give the cleanup its own Bash call and it goes through.

It fails closed. `$`, backticks, `~`, redirections, backslashes, newlines, `..`, a glob above
`scratchpad/`, `|`, `||`, `&` and subshells all mean no answer, so the normal prompt appears.
Known hole, accepted: a symlink that a session planted inside its own scratchpad. `rm -rf link`
removes the link, not where it points, but `rm -rf link/` may follow it.

`python3 hooks/test_allow_scratchpad_rm.py` covers 34 cases, both directions. The prompt cases
matter most here: a false approval removes a safeguard, while a missed one costs a single prompt.

## checklist.md holds judgement calls only

An item earns its place only while no tool can catch it. **The day a lint, a CI step or a test can
check something on that list, move it there and delete the line** — otherwise this becomes another
document nobody's tooling reads, which is the exact failure it exists to prevent.

## Per-machine setup

One command, from the dotfiles repo, on every machine — and again after pulling a change that
adds a hook or a new project:

```bash
python3 hooks/install.py          # --check to change nothing and list what is missing
```

It links `~/.claude/skills` and `~/.claude/hooks` into this repo, adds to `~/.claude/settings.json`
every entry in [settings.hooks.json](settings.hooks.json) that is missing (never removing or
rewriting one; the old file stays as `settings.json.bak`), and puts the commit-msg shim in every
git repo next to dotfiles, keeping any hook a repo already had as `commit-msg.local`, still run.
**`settings.hooks.json` is the single source of truth for the wiring** — add a hook there, not in
this README. `check-wiring.py` re-audits at every session start, because a hook listed here and
missing from `settings.json` protects nothing: on 2026-11-30 three guards had never been wired on
one machine, and nothing had noticed.

`python3 hooks/test_commit_checks.py` covers the installer too (idempotent, keeps an existing hook).

The usage-budget `PreToolUse` entry has no matcher. It has to see every tool, so it can deliver
the note on the first call after a threshold is crossed. It exits silently below 80%.

No `if:` filter on the `PreToolUse` entry, on purpose: an `if` of `Bash(git *)` would miss a
compound command that reaches git after a `cd`, and the script already exits immediately on
anything that is not a commit or a merge. A blocker that silently fails to fire is worse than the
cost of running it.

Verify with `/hooks`, or by attempting a squash merge on a throwaway branch — it should be refused
before git runs.
