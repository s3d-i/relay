# Antigravity

Pinned: Antigravity CLI 1.6.3 (`agy --version`). relay does not check the build at runtime.
After an upgrade, re-verify the facts below against Antigravity's hooks and customization docs.

## Install

Run on the machine that runs Antigravity; the hooks file holds absolute paths.

```sh
python3 -m research_relay install --repo /path/to/project --agent antigravity
python3 -m research_relay on      --repo /path/to/project --mode autoresearch --agent antigravity --window 1000000
```

`install`:

- installs the skill at `<project>/.agent/skills/research-relay` as a real directory with a copy
  of `SKILL.md` and symlinks to `agents`, `assets`, `references`, and `scripts` (Antigravity's
  skill scanner skips symlinked skill directories and symlinked `SKILL.md` files, and using
  `.agent/skills` avoids colliding with Codex's symlink in `.agents/skills`);
- merges relay's `"research-relay"` entry into `<project>/.agents/hooks.json`, keeping foreign
  named hooks and refusing to overwrite an unreadable or non-JSON file;
- adds `.gitignore` rules for `/.agent/skills/research-relay`, `/.agents/hooks.json`, and
  `/artifacts/private/`.

The command is `python3 <abs-relay-checkout>/skills/research-relay/scripts/relay.py hook --agent antigravity --repo <abs-project>`.
Hooks run with their process cwd set to `<project>/.agents` and no project env var, so paths are
absolute and `--repo` names the project the hooks belong to. Timeout 5 s. Events: `SessionStart`,
`PreInvocation` (no `Stop` hook is registered, avoiding an extra subprocess on every turn).
`install --print` shows the JSON without writing; `install --uninstall` removes relay's skill
directory and hook entries, deleting `.agents/hooks.json` only when nothing else is left in it.

`--window`: Antigravity transcripts log token counts per `PLANNER_RESPONSE` step, not the model's
context window, so the policy supplies it. Without `--window` there are no context reminders and
`--mode autoresearch` refuses to start.

`--compact-limit`: only when Antigravity's own compaction ceiling sits below `--window`.

## Verified facts (1.6.3)

Checked against Antigravity's built-in `agy-customizations` docs (`docs/hooks.md`, `docs/skills.md`)
and live CLI (`agy -p`) and T3 Code ACP (`agy acp`) sessions whose hooks logged their payloads and
transcripts.

- Hook payloads on stdin use camelCase (`hookEventName`, `conversationId`, `cwd`,
  `workspacePaths`, `transcriptPath`, `modelName`, `lastUserInput`, `invocationNum`,
  `initialNumSteps`).
- `SessionStart` and `PreInvocation` accept
  `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` on stdout and deliver the text
  to the model as `SYSTEM_MESSAGE` steps. `PostToolUse` expects `{}` and cannot inject context.
- `PreInvocation` fires before every model call (`invocationNum` 0, 1, ...), including after tool
  calls and on tool-free turns. relay emits the human-feedback provenance guidance once on the
  first `PreInvocation` and checks context usage on every `PreInvocation`.
- Usage: the last `PLANNER_RESPONSE` line in `transcriptPath` (`transcript_full.jsonl` in CLI
  sessions). `used = input_tokens + cache_read_tokens + output_tokens`, `window = None`,
  `observed_at = created_at`. `input_tokens` counts uncached input tokens only, so adding
  `cache_read_tokens` gives the full prompt size. If a large tool output pushes the last
  `PLANNER_RESPONSE` past the 256 KiB tail of `transcript_full.jsonl`, relay falls back to the
  sibling compact `transcript.jsonl`. Both files are flushed before the next `PreInvocation`.
- Antigravity has no `PreCompact` hook: in `autoresearch` mode compaction cannot be blocked by
  hook (`relay on` and `relay status` warn about this). To compensate, `--agent antigravity`
  defaults `--warn-fraction` to `0.5` (500,000 tokens on a 1M window; use `--warn-fraction 0.6`
  for 600,000), `SessionStart` states that compaction is not hook-blocked, and a sharp drop in
  observed usage (>= 25% of ceiling and < 50% of prior usage) injects a suspected-compaction
  recovery and closeout notice.
- Antigravity hook payloads carry no guaranteed `agent_id` field, and subagents run as separate
  conversations with their own `conversationId` and `transcriptPath`. relay checks deterministic
  subagent signals first before touching session files or transcripts: payload keys
  (`parentConversationId`, `agentId`, `isSubagent`, `role == "subagent"`), `RELAY_ROLE=subagent`,
  and `T3CODE_THREAD_ID` starting with `thread:delegated-task:` (set by T3 Code in `agy acp`
  delegated children). When none of those are present, relay falls back to structured initial-step
  transcript inspection (skipping `SYSTEM_SDK` hook steps: native subagents start with a non-SDK
  `SYSTEM_MESSAGE` and no `USER_INPUT`, while external-orchestrator worker briefs lead with
  `[relay:subagent]` or `<subagent_reminder>` inside `<user_request>`; cached as `is_subagent` in
  `sessions/antigravity/<sha256[:24]>.json`) so `PreInvocation` injects 0 tokens into subagents
  without false-positiving on main-thread prose. Because `SessionStart` can fire before step 0 is
  written when no env/payload signal is present, relay prefixes `SessionStart` with a one-line
  main-thread guard.
- `.agents/hooks.json` and real skill directories under `.agent/skills/` are loaded even when
  listed in `.gitignore`.

## Instructions for the main thread

- Reminders arrive before model invocations as injected system messages. Follow
  [SKILL.md, Context reminders](../SKILL.md#4-context-reminders).
- In auto-research mode: start every worker with fresh context using the workspace's configured
  delegation tool (when none is configured: Claude Code non-fork subagent; Codex `spawn_agent` with
  `fork_turns: "none"`; Antigravity `invoke_subagent`/`swarm` without `fork`); do not run `/compact`
  (compaction is not hook-blocked on Antigravity); follow [auto-research](autoresearch.md).
