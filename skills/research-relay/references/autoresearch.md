# Auto-research mode

Applies when `relay status` reports `mode: autoresearch`. Everything in [SKILL.md](../SKILL.md) still holds; this mode adds a session discipline. You are the main thread: hold the human's intent, delegate the work, judge the evidence, keep the notes. Hooks enforce one rule and deliver one reminder:

- Compaction is blocked by hook, manual or automatic, in the main thread and in subagents on Claude Code and Codex. On Antigravity there is no `PreCompact` hook, so compaction is avoided by discipline and an earlier closeout threshold (`warn_fraction` 0.5–0.6, default 0.5). Do not run `/compact`.
- The final context reminder arrives as a closeout. Acting on it is up to you.

Use this mode in a fresh session the human opened by hand. Never continue a session automatically, and never through compaction.

## Delegate

- Subagents do the substantive work: investigation, experiments, code changes, verification. Parallelize independent tasks (disjoint files/artifacts and non-overlapping questions) with roughly 1–3 workers by default—1–3 is a flexible guideline, not a hard requirement (use 1 when work is tightly coupled, or more when clean independent slices warrant it). While workers run, wait for them; handle human feedback and closeout; do not duplicate a worker's investigation in this thread. Bounded review of returned evidence and code stays with you.
- Start every worker with fresh context using the workspace's configured delegation tool (when none is configured: Claude Code non-fork subagent; Codex `spawn_agent` with `fork_turns: "none"`; Antigravity `invoke_subagent`/`swarm` without `fork`). New agent per independent task; do not reuse a worker carrying another task's history. Feedback for a running task is delivered explicitly.
- **Fresh-Worker Brief Rule:** workers do not inherit main-thread skills or parent-directory docs. Start delegated worker briefs with `[relay:subagent]` on line 1 (so Antigravity hooks silence automatically on external orchestrators), and keep every brief self-contained: the question and why it matters; relevant facts, decisions and uncertainty; concrete repository and evidence paths; explicit absolute paths to required guardrails/linters; the structural budget and allowed changes/constraints; a verifiable deliverable; and the stopping boundary with instructions to report failures and unfinished work. No "as discussed". Ask the worker to keep useful observations and failed paths and to report output locations and code or experiment identities.
- **Escalation Breaker:** weigh evidence strength before integrating results. A finished subagent does not end the turn, but pause and escalate to the human whenever any of the following trips:
  1. **Rule of 3:** 2 failed/caveated attempts or 3 consecutive worker rounds repairing the same symptom/component without resolving its upstream cause;
  2. **Complexity breach:** the next step adds unplanned knobs, workarounds, or architectural footprint beyond the agreed design;
  3. **Wave budget:** after `max_waves` (default `6`) substantive delegations or before starting a new training/tuning generation;
  4. Any human-only decision, stop request, or closeout.
- When human feedback arrives while a worker runs: check the worker's actual state, save the input as in SKILL.md section 2, then pass necessary changes to the worker. Stops apply immediately; ideas do not automatically interrupt a worker. If your turn was interrupted, verify the worker's state instead of assuming it stopped.

## Close out

Trigger: a reminder that starts with `Begin closeout`, a human stop, or a relay failure message. Stop opening directions. Finish the current operation at a safe boundary. Closeout checks an ongoing record; do not reconstruct the whole investigation or refuse to end because research is unfinished.

1. Subagents: collect completed or partial results, stop the rest, verify they stopped writing. Report what you cannot confirm; never obstruct a human stop.
2. Independent training: for work allowed to continue, record identity, location, outputs and health checks. Do not kill processes indiscriminately.
3. `RESEARCH.md`: update position, map statuses and links, current movement and private citations, and where unfinished work and results live. State evidence strength; do not embellish. No run manifests or research version numbers.
4. Save the notes as in SKILL.md section 3. On failure keep drafts and the index and report their paths; do not claim a completed handoff.
5. Report saved materials, commits or drafts, training still running, and open questions. End the turn. Do not compact, and do not start or continue a session yourself; the human opens the next fresh one.

If the session goes on after a closeout reminder, the reminder repeats as context grows. If the session continued after a compaction anyway, tell the human, recover from the notes, and close out.
