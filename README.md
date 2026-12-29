# relay

relay keeps the notes of an open research problem as a rhizome, and keeps agent sessions
feeding it. It is a small Python tool (3.10+, stdlib only) that hooks into Claude Code,
Codex Desktop or Antigravity and keeps the notes on a separate Git branch. It is a personal tool,
not a release.

## The rhizome

relay is for open problems with many subproblems, where understanding advances in pieces: an
observation, a hypothesis, a proposition, a human decision, a shift of focus. Such work does
not fit a log of what happened or a tree of documents. relay borrows Deleuze and Guattari's
rhizome instead: things of any kind connected in any direction, with many ways in and no
centre.

| Rhizome | In relay |
|---|---|
| Any point connects to any other, whatever its kind. | A material links directly to whatever it bears on: an observation to a hypothesis, a human decision to a failed run, a note to a commit. There are no document kinds and no fixed relation vocabulary. |
| No single right reading. | A reader follows the links the question at hand needs and composes their own reading. |
| A map, not a tracing. | `RESEARCH.md` is a map to enter by: vision, position, problem map, current movement, open for the human. It keeps no change log and no session summaries. |
| Broken at one spot, it starts up again from another. | A session ends, a context is compacted, a route is abandoned. A fresh agent enters at `RESEARCH.md`, chooses what to read, and continues. That restart is the relay. |

It has a core and an optional mode:

- **Rhizome (the core).** A `<user>/relay-notes` branch in its own worktree holds
  `RESEARCH.md` (the entry point), linked materials, and Git-ignored private human inputs.
  Hooks turn moments in a session (start, first prompt, context growth, compaction) into
  prompts to enter the notes or to connect what is new into them. Nothing is blocked.
- **Auto-research (a mode on top).** A session discipline for long unattended work: compaction
  is blocked, subagents must start with fresh context, the main thread delegates and waits for
  the human, and the final context reminder is a closeout that ends the session before the
  wall.

## How it works

`relay on` writes a multi-harness v3 policy for the repository to
`<git-common-dir>/research-relay/policy.json` (protected by `policy.lock` and atomic rename).
Every hook call resolves the effective configuration for its own harness (`built-in harness
defaults <- defaults <- agents.<harness>`). If the policy is absent, globally `active: false`,
or explicitly `agents.<harness>.active: false`, the hook returns `{}` and the agent behaves as
usual. Per-session state sits under `<git-common-dir>/research-relay/sessions/<agent>/<sha256[:24]>.json`.

| Event | Rhizome | Auto-research adds | Enforced? |
|---|---|---|---|
| SessionStart | Injects where the notes are, that reminders will come, and a prompt to bring back items open for the human for a day or more. After `compact`: how to recover from the notes. `compact` and `clear` reset reminder state and mark `fresh_after`. | The mode's rules. After `compact`: it should have been blocked; tell the human and close out. | Injection by hook; acting on it is instruction-only |
| UserPromptSubmit | First prompt of a session: the human-feedback provenance guidance. | | Instruction-only |
| PostToolUse / PreInvocation | Reads the tail of the transcript (last 256 KiB) for context usage and injects a checkpoint or the final reminder (plus one-shot feedback guidance on the first `PreInvocation`). | At or past the final threshold the reminder is the closeout: collect and stop workers, preserve the notes, end the turn. | Delivery by hook; acting on it is instruction-only |
| PreCompact | | Blocks compaction, manual or automatic, also in subagents. Fails closed: an unreadable repository/policy or an internal error still blocks. | Hook |
| PostCompact | Resets reminder state and records `fresh_after` without injecting text, so pre-compaction transcript tails cannot re-trigger reminders and a subsequent `SessionStart(compact)` never duplicates recovery text. | | State reset by hook |

An event from a subagent (`agent_id` / `parentConversationId` / `isSubagent` / `role=subagent`,
`RELAY_ROLE=subagent`, `T3CODE_THREAD_ID=thread:delegated-task:*`, or subagent transcript header)
gets the `PreCompact` block and nothing else: reminders and session state belong to the main
thread. Events with no `session_id` run `PreCompact` enforcement only and touch no session file.
A session already open when its effective policy is switched on or changed is told at its next
prompt, tool call, or invocation.

### Context reminders

The ceiling is the context window, or the agent's own compaction limit when that is lower
(`--compact-limit`). Against it:

```
final reminder = min(0.75 * ceiling, ceiling - 100000)     --warn-fraction, --reserve
checkpoint     = every 0.2 * ceiling tokens of growth      --checkpoint-fraction, 0 turns them off
```

| Ceiling | Final reminder | Checkpoint every |
|---|---|---|
| 1,000,000 | 750,000 | 200,000 |
| 760,000 | 570,000 | 152,000 |
| 600,000 | 450,000 | 120,000 |
| 200,000 | 100,000 | 40,000 |

A checkpoint asks the agent to record what the notes do not yet hold and to continue. The
final reminder fires once; after it a reminder repeats at every further checkpoint step. A
compaction or `/clear` starts the count over, and so does a drop in usage of more than a tenth
of the ceiling below the final threshold (a rewind). A ceiling of 100,000 or less leaves no
room above the default reserve: lower `--reserve`.

The window comes from `--window`, else from the transcript. Codex reports it; Claude Code and
Antigravity do not, so without `--window` those sessions get no reminders and are told so.

relay does not create agents, check handoff quality, or verify that the notes are current. That
discipline lives in the skill text and in the injected reminders.

## Install and run

Clone relay anywhere. Commands run as `python3 <relay-checkout>/skills/research-relay/scripts/relay.py ...`
or, from the checkout, `python3 -m research_relay ...`. Below, `relay` stands for either.

```sh
relay install     --repo /path/to/project --agent claude   # or --agent codex | antigravity
relay on          --repo /path/to/project --agent claude --window 1000000
relay on          --repo /path/to/project --agent antigravity --window 1000000 --mode autoresearch
relay on          --repo /path/to/project --agent codex --compact-limit 600000 --mode rhizome
relay status      --repo /path/to/project                  # [--agent <name>] [--limit 20 | --all-sessions]
relay off         --repo /path/to/project                  # [--agent <name>]
relay sessions gc --repo /path/to/project                  # [--dry-run | --apply] [--days 30] [--worker-days 7]
```

`install` symlinks the skill into the project, adds `.gitignore` rules for the symlink, the
hooks file and `/artifacts/private/`, and writes or merges the hooks file. It replaces relay's
earlier entries, including those for events it no longer uses, and never removes hooks it did
not write, also inside a group it shares with relay's. `--print` only prints the hooks JSON.
`--uninstall` removes the link and relay's hook entries, and deletes the hooks file only when
nothing else is left in it; foreign hooks,
ignore rules, notes and policy stay. A foreign skill at the link's place is left alone, and
relay hooks still installed for the other agent are named. After an upgrade, run `install`
again: `status` reports `current: false` while the hooks file holds an older command.

A hook reads the policy of the project it was installed in: `CLAUDE_PROJECT_DIR` for Claude
Code, `hook --repo <project>` in the Codex and Antigravity commands. Without either, or when that
path is no longer a repository (the project moved), it falls back to the payload's `cwd`.

`on --agent <name>` updates only `agents.<name>` inside the v3 policy (migrating an existing v2
file on write while preserving other harnesses' entries). A bare `on` (without `--agent`) updates
`defaults` (`--mode rhizome`) and sets top-level `active: true` while keeping per-agent entries.
Options: `--mode`, `--agent`, `--window N`, `--compact-limit N`,
`--compact-limit-scope {total,body_after_prefix}`, `--warn-fraction F`, `--reserve N`,
`--checkpoint-fraction F`; `previous_mode` is printed when the target's mode changed.
`--mode autoresearch` requires `--agent`, plus `--window` for Claude Code and Antigravity.
`off --agent <name>` sets `agents.<name>.active = false` without disabling other harnesses; a
bare `off` sets top-level `active: false`. Existing v2 and pre-mode policy files remain
readable without rewriting disk, and foreign `agent` policies never leak `autoresearch`
compaction blocks or `context_window`/`compact_limit` across harnesses.

`status` prints the policy, `active`, `mode`, `agents` (effective per-harness settings),
`warnings`, `hooks` per agent (`installed` and `current`), `session_summary` (`total`, `workers`,
`legacy`, `shown`), bounded `sessions` (at most `--limit 20` recent main sessions by default, or
`--all-sessions` to include workers and all legacy `sessions/*.json` files; corrupt session JSON
files are skipped with a warning), and `notes`; exit 0 when active, 2 when not. Pass
`--agent <name>` to inspect one harness's effective status and sessions. `sessions gc` defaults
to `--dry-run` and removes unlocked session JSON files older than `--days` (default 30, or
`--worker-days 7` for `is_subagent: true`) when `--apply` is given, preserving malformed JSON
files and `.lock` files.

The runtime does not verify the host. Correctness rests on the pinned versions below and on
you having trusted the hooks once. If you upgrade an app, re-check the facts in its reference
doc.

### Claude Code, pinned 2.1.299

- Skill link: `<project>/.claude/skills/research-relay`. Invoke with `/research-relay`.
- Hooks: merged into `<project>/.claude/settings.local.json`; other keys are kept. No hook trust
  step beyond Claude Code's workspace trust.
- Command: `python3 "$CLAUDE_PROJECT_DIR/.claude/skills/research-relay/scripts/relay.py" hook --agent claude`.
  No absolute paths, so the file works on every machine. The hook takes its repository from
  `CLAUDE_PROJECT_DIR`.
- Pass `--window`; Claude Code does not report it.
- Upgrading from an older relay: `install` used to write `"autoCompactEnabled": false` into
  that file. relay no longer writes or removes it; `status` warns while it is there. Delete it
  to let Claude Code compact in rhizome mode.
- Details: [references/claude-code.md](skills/research-relay/references/claude-code.md).

### Codex, pinned codex-cli 0.179.0

- Skill link: `<project>/.agents/skills/research-relay`. Invoke with `$research-relay`.
- Hooks: `<project>/.codex/hooks.json` (`SessionStart`, `UserPromptSubmit`, `PostToolUse`,
  `PreCompact`, `PostCompact`; `plugin_hooks` was removed in `0.179.0`). Run `install` on the
  machine that runs Codex; the command holds absolute paths because Codex sets no project env var.
- Trust the hooks once in the app through `/hooks`. relay does not check trust.
- Pass `--compact-limit` with Codex's `model_auto_compact_token_limit` when that is below the
  window (`--compact-limit-scope` defaults to `total`; `body_after_prefix` emits a status warning
  because absolute thresholds do not match growth-after-prefix limits).
- Details: [references/codex.md](skills/research-relay/references/codex.md).

### Antigravity, pinned CLI 1.6.3

- Skill directory: `<project>/.agent/skills/research-relay` (`SKILL.md` copied as a regular file,
  with `scripts` and `references` symlinked back to the relay checkout because Antigravity's skill
  scanner skips symlinks).
- Hooks: merged under `"research-relay"` in `<project>/.agents/hooks.json` (`SessionStart` and
  `PreInvocation`; no `Stop` hook is registered). Run `install` on the machine that runs
  Antigravity; the command holds absolute paths because Antigravity sets no project env var.
- Pass `--window`; Antigravity transcripts log token usage (`PLANNER_RESPONSE`) but not the
  context window.
- Antigravity has no `PreCompact` hook: `--agent antigravity` defaults `--warn-fraction` to `0.5`
  (500,000 tokens on a 1,000,000 window; pass `--warn-fraction 0.6` for 600,000) so closeout fires
  before automatic compaction. In `autoresearch` mode, `SessionStart` states that compaction is not
  hook-blocked, and a sharp drop in observed token usage triggers a suspected-compaction closeout
  notice.
- Subagent events silence via payload keys, `RELAY_ROLE=subagent`, and
  `T3CODE_THREAD_ID=thread:delegated-task:*` before structured transcript-head inspection.
- Details: [references/antigravity.md](skills/research-relay/references/antigravity.md).

Then open a fresh chat in the project and invoke the skill ([SKILL.md](skills/research-relay/SKILL.md)):
it reads the notes, aligns with you, and checks `relay status` for the mode. The auto-research
discipline is in [references/autoresearch.md](skills/research-relay/references/autoresearch.md).

## Notes workflow

```sh
relay notes init   --repo /path/to/project                 # [--from <ref> | --fresh]
relay notes status --repo /path/to/project
relay notes links  --repo /path/to/project --path RESEARCH.md
relay notes commit --repo /path/to/project --path RESEARCH.md --path artifacts/x.md -m "..."
```

The notes commands work whether relay is on or off.

`init` creates the branch `<user>/relay-notes`, where `<user>` is `git config user.name` made
ref-safe (bare `relay-notes` when no name is set). If other notes branches exist, local or
remote-tracking, named `relay-notes` or `*/relay-notes`, it stops and lists them: you decide
between `--from <ref>`, which starts your branch at that commit, and `--fresh`, which starts
from an empty tree. With no candidates it starts empty. It then adds a worktree at
`<git-common-dir>/research-relay/notes`, appends `/artifacts/private/` to `info/exclude`, and
writes a template `RESEARCH.md` only if none exists. `status` shows the worktree, its `home`
repository, uncommitted changes, the branch's `upstream` and `remote_url`,
`private_inputs_ignored` and `tracked_private_artifacts`. `links` lists one file's outgoing
links and backlinks. `commit` commits explicit file paths only (rejecting directory paths and
`artifacts/private/`), refuses when unrelated files are staged, verifies the final staged path
set before committing, and never pushes.

### Notes in another repository

A code repository, public perhaps, can keep its notes in another repository, private, on a
branch you choose. Run on each machine:

```sh
relay notes attach --repo /path/to/project --to /path/to/notes-home   # [--branch <name>/relay-notes]
relay notes detach --repo /path/to/project
```

`attach` writes a pointer to `<project's git-common-dir>/research-relay/home.json`. The path in
it is relative to that directory, so it holds wherever the workspace is mounted. From then on,
every notes command run with `--repo <project>` works on the home's branch. That branch's
worktree, its lock and the private-input exclude belong to the home. The project keeps its own
policy and session state: install and switch relay on in the project, where the sessions start.
Several projects can share one home and branch, or each take its own branch there.

- The branch defaults to the home's `<user>/relay-notes`. `--branch` must end in `relay-notes`
  (`s3d-i/beatmap/relay-notes`), which keeps notes branches recognizable and rules out a code
  branch. It is recorded, so a later `user.name` change does not move the notes.
- The home's own branch gets `research-relay/notes`; any other gets
  `research-relay/branches/<branch>`. With a chosen branch, `init`'s candidates are only remote
  copies of that branch.
- `attach` refuses while the project still holds notes the home would not get: a notes worktree
  of its own, or a local notes branch (or its upstream) with commits the home's branch lacks.
  Move them first. `git worktree remove` deletes ignored files, so copy `artifacts/private/`
  by hand. It also refuses a home that is itself attached elsewhere. A home that pins its own
  branch is fine, and its projects default to that branch.
- Moving an attached project to another home checks the earlier home the same way: uncommitted
  notes there, or commits its branch holds that the new one lacks, stop the move. `notes detach`
  first leaves them where they are on purpose.
- `--to` may name a linked worktree of the home; the pointer records the home's main checkout.
- What may stay is reported: local notes branches already in the home, and remote notes
  branches with their URL. relay cannot tell whether a remote is public; delete such a branch
  yourself if it is. `status` repeats these warnings until they are gone.
- Hooks tell the session where the notes are, and tell an open session when they moved.
- The agent's sandbox must be able to write the home's notes worktree.

Original human wording (prompts, answers, option selections) stays in
`artifacts/private/human-inputs/<session-id>.md` in the notes worktree, which Git ignores.
Shareable notes carry the decision, the agent's interpretation and a citation. The aim is
epistemic durability: a fresh agent should understand what we are asking, why we got here,
and which grounds deserve another look. Conventions: [convention.md](skills/research-relay/references/convention.md).

## Limits

- Enforced by hooks, in auto-research mode only: the compaction block. Delivered by hooks: the
  reminders. Instruction-only: keeping the notes current, delegation discipline (fresh-context
  workers included), provenance rules, and acting on a reminder.
- Usage is read at hook boundaries. A reminder arrives at the first `PostToolUse` (or
  `PreInvocation` on Antigravity) after its threshold, not mid-thought; on Claude Code and Codex
  a long tool-free stretch gets none, and on Codex the reading can lag by one model request.
- One v3 policy file per repository, with shared `defaults` and per-harness overrides under
  `agents.<name>`. Changing the window or threshold mid-session re-evaluates `final_sent` on the
  next fresh observation.
- `relay off` is silent: an open session is not told that the rules stopped applying.
- Notes are shared by every session in the repository, and in every project attached to the
  same branch, and relay does not arbitrate between writers; the skill asks for one writer of
  `RESEARCH.md` at a time.
- A hook that is not loaded, not trusted, times out or receives unparseable input enforces
  nothing, the compaction block included. `relay status` checks the file, not the app.
- relay never pushes. Push the notes branch yourself only to a private remote, to share it between machines;
  the notes of a public repository stay local, or move to a private home with `notes attach`.
  Private inputs are not in Git; back them up yourself.

Development: `python3 -m unittest discover -s tests` and `python3 scripts/check_skill.py`.
