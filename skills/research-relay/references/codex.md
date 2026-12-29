# Codex

Pinned: `codex-cli` 0.179.0 (`codex --version`). relay does not check the build at runtime.
After an upgrade, re-verify the facts below against https://learn.chatgpt.com/docs/hooks and the
`openai/codex` release notes.

## Install

Run on the machine that runs Codex; the hooks file holds absolute paths.

```sh
python3 -m research_relay install --repo /path/to/project --agent codex
python3 -m research_relay on      --repo /path/to/project --agent codex --compact-limit 600000
```

`install`:

- symlinks `skills/research-relay` to `<project>/.agents/skills/research-relay` (invoke with
  `$research-relay`; skill metadata is in `agents/openai.yaml`);
- writes `<project>/.codex/hooks.json` (`plugin_hooks` was removed in `0.179.0`) with relay's five
  events, merging them into an existing file and refusing to overwrite a foreign file it cannot
  merge;
- adds `.gitignore` rules for the symlink, `/.codex/hooks.json`, and `/artifacts/private/`.

The command is `python3 <abs-relay-checkout>/skills/research-relay/scripts/relay.py hook --agent codex --repo <abs-project>`.
Hooks run with the session cwd and Codex sets no project env var, so the paths are absolute,
and `--repo` names the project the hooks belong to. Timeout 5 s. Events: `SessionStart`,
`UserPromptSubmit`, `PostToolUse`, `PreCompact`, `PostCompact`. `install --print` shows the JSON
without writing; `install --uninstall` removes the skill link and relay's entries, and deletes the
hooks file only when nothing else is left in it.

Trust: open the project in the app and trust the hooks once through `/hooks`. relay does not
check or grant trust. A session opened before the hooks file existed may not have loaded it;
open a fresh one.

`--compact-limit` and `--compact-limit-scope`: Codex compacts automatically at
`model_auto_compact_token_limit`, which can sit below the window the rollout reports. Pass that
value so reminders are computed against it. relay does not read Codex's configuration (`-c`,
project, profile, or user files) and warns while Codex is active without `--compact-limit`.
`--compact-limit-scope` defaults to `total`; passing `body_after_prefix` records that Codex counts
only token growth after the carried prefix and emits a status warning because relay compares total
context usage against absolute thresholds.

## Verified facts (0.179.0)

Checked against https://learn.chatgpt.com/docs/hooks, the `openai/codex` 0.179.0 release and hook
schemas, and rollout JSONL files.

- Hook event names and output shapes match Claude Code's, except `PreCompact` blocking, which
  uses `{"continue": false, "stopReason": reason, "systemMessage": reason}`.
- `PostCompact` resets reminder state and stamps `fresh_after` without emitting output, preventing
  stale pre-compaction rollout tails from re-triggering reminders and avoiding duplicate recovery
  text when `SessionStart` with `source: "compact"` also arrives.
- Usage: the last `event_msg` in the rollout with `payload.type == "token_count"` (or
  `token_usage_record` when present) and a non-null `info`. `used = info.last_token_usage.total_tokens`,
  `window = info.model_context_window`. relay reads the last 256 KiB of the rollout and ignores
  observations older than or duplicating `last_observed_at`, or at/before `fresh_after`. The
  `token_count` for a model request is written after that request's tool output, so at
  `PostToolUse` the reading can lag by one request.
- `spawn_agent` in multi-agent V2 takes `message`, `task_name` and optional `agent_type`, `model`,
  `reasoning_effort`, `fork_turns` (`"none"` starts without parent history; `"all"` is the
  default).
- Subagent detection checks deterministic signals first — payload `agent_id`,
  `RELAY_ROLE=subagent`, and `T3CODE_THREAD_ID` starting with `thread:delegated-task:` — and falls
  back to rollout head inspection (`session_meta.payload.thread_source == "subagent"` or top-level
  `session_meta.thread_source == "subagent"`), caching `is_subagent` in
  `sessions/codex/<sha256[:24]>.json`. Subagents receive `PreCompact` enforcement only.

## Instructions for the main thread

- Reminders arrive as additional context after a tool call. Follow
  [SKILL.md, Context reminders](../SKILL.md#4-context-reminders).
- In auto-research mode: spawn every worker with `spawn_agent` and `fork_turns: "none"`
  (omission inherits history); do not run `/compact`; follow
  [auto-research](autoresearch.md).
