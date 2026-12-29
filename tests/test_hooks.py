import json
import os
import subprocess
import sys
import unittest

from base import HERMETIC_ENV_KEYS, ROOT, RepoCase
from research_relay import hooks, policy
from research_relay.backends import antigravity, claude, codex


# Hook subprocesses must not inherit project or subagent env vars from an outer harness running the suite.
ENV = {key: value for key, value in os.environ.items() if key not in HERMETIC_ENV_KEYS}


def codex_lines(used, window=100000):
    return [
        {"type": "session_meta", "payload": {"id": "t1", "cwd": "/x"}},
        {"type": "event_msg", "timestamp": "2026-09-30T00:00:00Z",
         "payload": {"type": "token_count", "info": None}},
        {"type": "event_msg", "timestamp": "2026-09-30T00:00:01Z", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": used - 1, "output_tokens": 1, "total_tokens": used},
            "total_token_usage": {"total_tokens": used * 9}, "model_context_window": window}}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "done"}},
    ]


def claude_lines(used, timestamp="2026-09-30T00:00:01Z"):
    usage = {"input_tokens": 10, "cache_read_input_tokens": used - 30,
             "cache_creation_input_tokens": 10, "output_tokens": 10}
    return [
        {"type": "user", "message": {"role": "user", "content": "hi"}},
        {"type": "assistant", "timestamp": timestamp,
         "message": {"role": "assistant", "usage": usage}},
        # A subagent's record in the same file is not the main thread's usage.
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "usage": {"input_tokens": 7}}},
        {"type": "progress", "data": {}},
    ]


def antigravity_lines(used):
    return [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-09-30T00:00:00Z"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-09-30T00:00:01Z",
         "input_tokens": 20, "cache_read_tokens": used - 30, "output_tokens": 10},
        {"step_index": 2, "source": "MODEL", "type": "GENERIC", "created_at": "2026-09-30T00:00:02Z"},
    ]


CASES = {"codex": (codex, codex_lines), "claude": (claude, claude_lines)}
# With a 100000 window and a 10000 reserve: final reminder at 75000, a checkpoint every 20000.
WINDOW, RESERVE, FINAL, STEP = 100000, 10000, 75000, 20000


class HookCase(RepoCase):
    def setUp(self):
        super().setUp()
        self.on("rhizome")
        self.transcript = self.repo.parent / "transcript.jsonl"

    def on(self, mode, **kw):
        last = None
        for agent in ("codex", "antigravity", "claude"):
            opts = {"warn_fraction": 0.75, **kw} if agent == "antigravity" and "warn_fraction" not in kw else kw
            last = policy.enable(self.runtime, mode, agent, WINDOW, reserve=RESERVE, **opts)
        return last

    def write(self, lines):
        self.transcript.write_text("".join(json.dumps(line) + "\n" for line in lines))

    def hook(self, backend, event, **kw):
        return hooks.handle({"hook_event_name": event, "session_id": "s1", "cwd": str(self.repo),
                             "transcript_path": str(self.transcript), **kw}, backend)

    def text(self, backend, event, **kw):
        out = self.hook(backend, event, **kw)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], event)
        return out["additionalContext"]

    def start(self, backend, session_id, source="startup"):
        return self.text(backend, "SessionStart", session_id=session_id, source=source)


class HookTests(HookCase):
    def test_precompact_allowed_in_rhizome_blocked_in_autoresearch(self):
        for backend in (codex, claude):
            self.assertEqual(self.hook(backend, "PreCompact", trigger="auto"), {})
        self.on("autoresearch")
        for trigger in ("auto", "manual"):
            result = self.hook(codex, "PreCompact", trigger=trigger)
            self.assertFalse(result["continue"])
            self.assertIn("blocks compaction", result["stopReason"])
            result = self.hook(claude, "PreCompact", trigger=trigger, agent_id="worker-1")
            self.assertEqual(result["decision"], "block")
            self.assertNotIn("continue", result)
        self.assertFalse((self.runtime / "sessions").exists())  # enforcement keeps no state

    def test_unrelated_repo_and_missing_policy_return_empty(self):
        other = self.repo.parent / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        plain = self.repo.parent / "plain"
        plain.mkdir()
        for cwd in (other, plain):
            for backend in (codex, claude):
                self.assertEqual(self.hook(backend, "PreCompact", cwd=str(cwd)), {})
                self.assertEqual(self.hook(backend, "PostToolUse", cwd=str(cwd)), {})

    def test_installed_repo_wins_over_a_cwd_in_another_repo(self):
        # The session cd'd into another repository; the hook still belongs to the one that installed it.
        self.on("autoresearch")
        other = self.repo.parent / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        payload = {"hook_event_name": "PreCompact", "session_id": "s1", "cwd": str(other), "trigger": "auto"}
        self.assertEqual(hooks.handle(payload, claude), {})  # older hook commands: the cwd decides
        self.assertEqual(hooks.handle(payload, claude, str(self.repo))["decision"], "block")
        self.write(claude_lines(FINAL))
        payload.update(hook_event_name="PostToolUse", transcript_path=str(self.transcript))
        self.assertIn("Begin closeout", hooks.handle(payload, claude, str(self.repo))
                      ["hookSpecificOutput"]["additionalContext"])
        self.assertFalse((other / ".git/research-relay").exists())

    def test_installed_repo_that_moved_falls_back_to_the_cwd(self):
        # A Codex command still names the project's old path; the session runs in its new one.
        self.on("autoresearch")
        payload = {"hook_event_name": "PreCompact", "session_id": "s1", "cwd": str(self.repo), "trigger": "auto"}
        moved = str(self.repo.parent / "moved away")
        self.assertEqual(hooks.handle(payload, codex, moved)["continue"], False)
        out = hooks.handle({**payload, "hook_event_name": "SessionStart", "source": "startup"}, codex, moved)
        self.assertIn(f"--repo '{self.repo}'", out["hookSpecificOutput"]["additionalContext"])

    def test_policy_off_returns_empty(self):
        self.on("autoresearch")
        policy.disable(self.runtime)
        for backend in (codex, claude):
            self.assertEqual(self.hook(backend, "PreCompact", trigger="auto"), {})
            self.assertEqual(self.hook(backend, "UserPromptSubmit"), {})
        self.assertFalse((self.runtime / "sessions").exists())

    def test_rhizome_reminders(self):
        for name, (backend, lines) in CASES.items():
            with self.subTest(agent=name):
                self.start(backend, name)

                def at(used):
                    self.write(lines(used))
                    return self.hook(backend, "PostToolUse", session_id=name)

                self.assertEqual(at(10000), {})
                self.assertEqual(at(29999), {})
                checkpoint = at(30000)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("checkpoint: context has grown by about 20000 tokens", checkpoint)
                self.assertEqual(self.hook(backend, "PostToolUse", session_id=name), {})  # same record again
                final = at(FINAL)["hookSpecificOutput"]["additionalContext"]
                self.assertIn(f"{FINAL} of {WINDOW} tokens, past the final reminder threshold", final)
                self.assertNotIn("closeout", final)
                self.assertEqual(at(FINAL + 1), {})
                self.assertIn("checkpoint", at(FINAL + STEP)["hookSpecificOutput"]["additionalContext"])
                state = policy.session(self.runtime, name)
                self.assertEqual(state["last_usage"], {
                    "used": FINAL + STEP, "window": WINDOW if name == "codex" else None,
                    "observed_at": "2026-09-30T00:00:01Z", "ceiling": WINDOW, "final": FINAL, "step": STEP})
                self.assertEqual((state["baseline"], state["final_sent"]), (FINAL + STEP, True))

    def test_autoresearch_final_reminder_is_a_closeout_that_wraps_the_notes_update(self):
        self.on("autoresearch")
        for name, (backend, lines) in CASES.items():
            with self.subTest(agent=name):
                self.start(backend, name)
                self.write(lines(FINAL))
                text = self.text(backend, "PostToolUse", session_id=name)
                order = [text.index(part) for part in ("Begin closeout", "collect completed or partial worker",
                                                       "past the final reminder threshold", "end the turn")]
                self.assertEqual(order, sorted(order))
                self.assertEqual(self.hook(backend, "PostToolUse", session_id=name), {})
                self.write(lines(FINAL + STEP))  # still working a step later: the closeout again
                self.assertIn("Begin closeout", self.text(backend, "PostToolUse", session_id=name))

    def test_subagent_events_get_no_reminder_and_leave_no_state(self):
        self.write(claude_lines(FINAL))
        for event in ("PostToolUse", "UserPromptSubmit", "SessionStart"):
            self.assertEqual(self.hook(claude, event, agent_id="worker-1", agent_type="Explore"), {})
        self.assertFalse((self.runtime / "sessions").exists())
        self.start(claude, "s1")
        self.assertIn("past the final reminder threshold", self.text(claude, "PostToolUse"))

    def test_compaction_or_clear_rearms_and_compaction_gets_recovery_text(self):
        self.write(claude_lines(FINAL))
        self.start(claude, "s1")
        self.assertIn("final reminder", self.text(claude, "PostToolUse"))
        recovery = self.start(claude, "s1", "compact")
        self.assertIn("continued after a compaction", recovery)
        self.assertNotIn("should have been blocked", recovery)
        self.assertNotIn("last_usage", policy.session(self.runtime, "s1"))
        # Stale pre-compaction transcript tail is suppressed by fresh_after; new post-compaction usage fires.
        self.assertEqual(self.hook(claude, "PostToolUse"), {})
        self.write(claude_lines(FINAL, timestamp="2099-01-01T00:00:01Z"))
        self.assertIn("final reminder", self.text(claude, "PostToolUse"))
        self.assertIn("RESEARCH.md", self.start(claude, "s1", "clear"))
        self.assertEqual(self.hook(claude, "PostToolUse"), {})
        self.write(claude_lines(FINAL, timestamp="2099-01-01T00:00:02Z"))
        self.assertIn("final reminder", self.text(claude, "PostToolUse"))
        self.on("autoresearch")
        self.assertIn("should have been blocked", self.start(codex, "s2", "compact"))

    def test_no_reminder_without_usage_or_window(self):
        self.start(claude, "s1")
        self.assertEqual(self.hook(claude, "PostToolUse", transcript_path=None), {})
        self.assertEqual(self.hook(claude, "PostToolUse", transcript_path=str(self.repo / "absent.jsonl")), {})
        (self.runtime / "policy.json").unlink(missing_ok=True)
        policy.enable(self.runtime)  # a bare `on`: rhizome mode, no window
        self.write(claude_lines(FINAL))
        told = self.start(claude, "s2")
        self.assertIn("cannot monitor context usage", told)
        self.assertEqual(self.hook(claude, "PostToolUse", session_id="s2"), {})
        self.assertEqual(policy.session(self.runtime, "s2")["last_usage"]["used"], FINAL)
        # Codex reports its window in the rollout, so the same policy monitors it.
        self.write(codex_lines(FINAL, 80000))
        self.assertNotIn("cannot monitor", self.start(codex, "s3"))
        self.assertEqual(self.hook(codex, "PostToolUse", session_id="s3"), {})  # no room above the 100K reserve
        self.write(codex_lines(750000, 1000000))
        self.assertIn("750000 of 1000000", self.text(codex, "PostToolUse", session_id="s3"))

    def test_tail_read_finds_last_usage_in_large_transcript(self):
        padding = {"type": "event_msg", "payload": {"type": "agent_message", "message": "x" * 1000}}
        for name, (backend, lines) in CASES.items():
            with self.subTest(agent=name):
                self.write([padding] * 400 + lines(FINAL) + [padding] * 3)
                self.assertGreater(self.transcript.stat().st_size, 256 * 1024)
                self.assertEqual(backend.read_usage(self.transcript)["used"], FINAL)
                self.assertIn("hookSpecificOutput", self.hook(backend, "PostToolUse", session_id=name))

    def test_feedback_guidance_only_on_first_prompt(self):
        self.start(claude, "s1")
        first = self.text(claude, "UserPromptSubmit", prompt="go")
        self.assertTrue(first.startswith("research-relay human feedback"))
        self.assertIn("provenance", first)
        self.assertEqual(self.hook(claude, "UserPromptSubmit", prompt="more"), {})

    def test_open_session_is_told_when_the_policy_changes(self):
        # A session that was open before relay was switched on gets the session text at its next event.
        late = self.text(codex, "UserPromptSubmit", session_id="late")
        self.assertTrue(late.startswith("research-relay: this repository is now in rhizome mode."))
        self.assertNotIn("no longer apply", late)
        self.assertIn("RESEARCH.md", late)
        self.assertIn("provenance", late)
        self.write(claude_lines(1000))
        self.start(claude, "s1")
        self.assertEqual(self.hook(claude, "PostToolUse"), {})
        self.on("autoresearch")
        text = self.text(claude, "PostToolUse")
        self.assertIn("now in auto-research mode", text)
        self.assertIn("Compaction is blocked by hook", text)
        self.assertEqual(self.hook(claude, "PostToolUse"), {})
        self.on("rhizome")
        text = self.text(claude, "PostToolUse")
        self.assertIn("now in rhizome mode. The auto-research restrictions no longer apply", text)
        self.assertNotIn("Compaction is blocked by hook", text)

    def test_session_start_context_per_mode(self):
        text = self.start(claude, "s1")
        self.assertIn("RESEARCH.md", text)
        self.assertNotIn("auto-research", text)
        self.assertNotIn("cannot monitor", text)
        self.on("autoresearch")
        text = self.start(claude, "s2", "resume")
        self.assertLess(text.index("RESEARCH.md"), text.index("This repository is in auto-research mode"))

    def test_policy_from_before_modes_is_autoresearch(self):
        (self.runtime / "policy.json").write_text(json.dumps(
            {"active": True, "agent": "claude", "context_window": 1000000, "warn_fraction": 0.6,
             "compact_limit": None, "since": "2026-09-30T07:58:00Z"}))
        self.assertEqual(self.hook(claude, "PreCompact")["decision"], "block")
        self.write(claude_lines(600000))
        self.start(claude, "s1")
        self.assertIn("Begin closeout", self.text(claude, "PostToolUse"))

    def test_garbage_never_raises_and_precompact_fails_closed(self):
        self.assertIn("systemMessage", hooks.handle(["nonsense"], claude))
        self.assertEqual(self.hook(codex, "SubagentStop"), {})
        self.assertIn("systemMessage", self.hook(claude, "PostToolUse", transcript_path=42))
        for broken in ("{broken", json.dumps({"active": True, "mode": "bogus"})):
            (self.runtime / "policy.json").write_text(broken)
            self.assertFalse(self.hook(codex, "PreCompact")["continue"])
            self.assertEqual(self.hook(claude, "PreCompact")["decision"], "block")
            self.assertIn("systemMessage", self.hook(claude, "PostToolUse"))

    def test_parallel_tool_calls_get_one_reminder(self):
        self.write(claude_lines(FINAL))
        self.start(claude, "s1")
        payload = json.dumps({"hook_event_name": "PostToolUse", "session_id": "s1", "cwd": str(self.repo),
                              "transcript_path": str(self.transcript)})
        procs = [subprocess.Popen([sys.executable, "-m", "research_relay", "hook", "--agent", "claude"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=ROOT, env=ENV)
                 for _ in range(6)]
        outputs = [json.loads(proc.communicate(payload, timeout=30)[0]) for proc in procs]
        self.assertEqual(sum(1 for out in outputs if out), 1)

    def run_hook(self, stdin, *args, agent="codex", env=None):
        result = subprocess.run([sys.executable, "-m", "research_relay", "hook", "--agent", agent, *args],
                                input=stdin, capture_output=True, text=True, cwd=ROOT, timeout=30,
                                env={**ENV, **(env or {})})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_cli_hook_prints_one_json_object_and_exits_zero(self):
        self.assertIn("systemMessage", self.run_hook("not json"))
        self.on("autoresearch")
        payload = {"hook_event_name": "PreCompact", "session_id": "s1", "cwd": str(self.repo), "trigger": "auto"}
        self.assertFalse(self.run_hook(json.dumps(payload))["continue"])

    def test_cli_hook_takes_its_repository_from_the_command_or_claude_project_dir(self):
        self.on("autoresearch")
        payload = json.dumps({"hook_event_name": "PreCompact", "session_id": "s1", "trigger": "auto",
                              "cwd": str(self.repo.parent)})  # the session cd'd out of the project
        self.assertEqual(self.run_hook(payload), {})
        self.assertFalse(self.run_hook(payload, "--repo", self.repo)["continue"])
        self.assertEqual(self.run_hook(payload, agent="claude"), {})
        self.assertEqual(self.run_hook(payload, agent="claude", env={"CLAUDE_PROJECT_DIR": str(self.repo)})
                         ["decision"], "block")
        # Codex has no such variable: one inherited from a Claude Code shell must not count.
        self.assertEqual(self.run_hook(payload, env={"CLAUDE_PROJECT_DIR": str(self.repo)}), {})

    def agy_hook(self, event, repo=None, **kw):
        payload = {"hookEventName": event, "conversationId": "c1", "cwd": str(self.repo),
                   "workspacePaths": [str(self.repo)], "transcriptPath": str(self.transcript), **kw}
        return hooks.handle(payload, antigravity, repo)

    def agy_text(self, event, repo=None, **kw):
        out = self.agy_hook(event, repo=repo, **kw)
        steps = out["injectSteps"]
        self.assertEqual(len(steps), 1)
        return steps[0]["systemMessage"]["systemMessage"]

    def test_antigravity_session_feedback_and_reminders(self):
        start = self.agy_text("SessionStart")
        self.assertIn("RESEARCH.md", start)
        self.assertNotIn("cannot monitor", start)
        # First PreInvocation delivers human-feedback provenance once; no usage yet.
        first = self.agy_text("PreInvocation", invocationNum=0)
        self.assertTrue(first.startswith("research-relay human feedback"))
        self.assertEqual(self.agy_hook("PreInvocation", invocationNum=1), {})
        # Context growth checkpoints and final reminder.
        self.write(antigravity_lines(10000))
        self.assertEqual(self.agy_hook("PreInvocation", invocationNum=2), {})
        self.write(antigravity_lines(30000))
        self.assertIn("checkpoint: context has grown by about 20000 tokens", self.agy_text("PreInvocation"))
        self.assertEqual(self.agy_hook("PreInvocation"), {})
        self.write(antigravity_lines(FINAL))
        final = self.agy_text("PreInvocation")
        self.assertIn(f"{FINAL} of {WINDOW} tokens, past the final reminder threshold", final)
        self.assertNotIn("closeout", final)
        state = policy.session(self.runtime, "c1")
        self.assertEqual(state["last_usage"], {
            "used": FINAL, "window": None, "observed_at": "2026-09-30T00:00:01Z",
            "ceiling": WINDOW, "final": FINAL, "step": STEP})
        # Autoresearch closeout on PreInvocation.
        self.on("autoresearch")
        self.write(antigravity_lines(FINAL + STEP))
        text = self.agy_text("PreInvocation")
        self.assertIn("now in auto-research mode", text)
        self.assertIn("NOT blocked by hook", text)
        self.assertIn("Begin closeout", text)

    def test_antigravity_autoresearch_early_closeout_and_suspected_compaction(self):
        policy.enable(self.runtime, "autoresearch", "antigravity", 1_000_000)
        start = self.agy_text("SessionStart", conversationId="c-auto")
        self.assertIn("Compaction is NOT blocked by hook", start)
        self.assertNotIn("Compaction is blocked by hook", start)
        self.agy_text("PreInvocation", conversationId="c-auto")  # consumes first-prompt feedback
        self.write(antigravity_lines(499_999))
        self.assertEqual(self.agy_hook("PreInvocation", conversationId="c-auto"), {})
        self.write(antigravity_lines(500_000))
        closeout = self.agy_text("PreInvocation", conversationId="c-auto")
        self.assertIn("Begin closeout", closeout)
        self.assertIn("500000 of 1000000 tokens", closeout)
        # Sharp drop (e.g. compaction without PreCompact) triggers recovery + closeout and re-arms state.
        self.write(antigravity_lines(120_000))
        suspected = self.agy_text("PreInvocation", conversationId="c-auto")
        self.assertIn("dropped sharply from 500000 to 120000", suspected)
        self.assertIn("Re-enter through RESEARCH.md", suspected)
        self.assertFalse(policy.session(self.runtime, "c-auto")["final_sent"])

    def test_antigravity_falls_back_to_compact_transcript_when_full_tail_misses(self):
        full = self.repo.parent / "transcript_full.jsonl"
        compact = self.repo.parent / "transcript.jsonl"
        huge_tool = {"step_index": 2, "source": "MODEL", "type": "GENERIC", "content": "x" * (300 * 1024)}
        full.write_text("".join(json.dumps(line) + "\n" for line in antigravity_lines(FINAL) + [huge_tool] * 16))
        compact.write_text("".join(json.dumps(line) + "\n" for line in antigravity_lines(FINAL)))
        self.assertGreater(full.stat().st_size, 4 * 1024 * 1024)
        self.assertEqual(antigravity.read_usage(full)["used"], FINAL)
        self.agy_text("SessionStart", transcriptPath=str(full))
        text = self.agy_text("PreInvocation", transcriptPath=str(full))
        self.assertIn("past the final reminder threshold", text)

    def test_antigravity_errors_and_cli_repo_override(self):
        err = self.run_hook("not json", agent="antigravity")
        self.assertIn("research-relay hook failed", err["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(self.agy_hook("PostToolUse"), {})
        payload = json.dumps({"hookEventName": "SessionStart", "conversationId": "c2",
                              "cwd": str(self.repo.parent), "workspacePaths": [str(self.repo.parent)]})
        self.assertEqual(self.run_hook(payload, agent="antigravity"), {})
        out = self.run_hook(payload, "--repo", self.repo, agent="antigravity")
        self.assertIn("RESEARCH.md", out["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_antigravity_subagent_detection_by_payload_and_env(self):
        self.write(antigravity_lines(FINAL))
        cases = [
            {"parentConversationId": "parent-1"},
            {"agentId": "worker-9"},
            {"isSubagent": True},
            {"role": "subagent"},
        ]
        for idx, extra in enumerate(cases):
            with self.subTest(extra=extra):
                cid = f"sub-payload-{idx}"
                for event in ("SessionStart", "PreInvocation"):
                    self.assertEqual(self.agy_hook(event, conversationId=cid, **extra), {})
                self.assertFalse((self.runtime / "sessions" / f"{cid}.json").exists())

        old_role = os.environ.get("RELAY_ROLE")
        os.environ["RELAY_ROLE"] = "subagent"
        try:
            for event in ("SessionStart", "PreInvocation"):
                self.assertEqual(self.agy_hook(event, conversationId="sub-env"), {})
        finally:
            if old_role is None:
                os.environ.pop("RELAY_ROLE", None)
            else:
                os.environ["RELAY_ROLE"] = old_role
        self.assertFalse((self.runtime / "sessions" / "sub-env.json").exists())

    def test_antigravity_subagent_detection_by_transcript_and_caching(self):
        from unittest.mock import patch

        cases = [
            # Native Antigravity subagent: SYSTEM_SDK hooks + non-SDK SYSTEM_MESSAGE, no USER_INPUT.
            [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": antigravity.SESSION_GUARD},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "Parent task prompt."},
                {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
                 "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
            ],
            # External orchestrator (e.g. T3 delegate_task): outer <USER_REQUEST> + long (>5 KiB)
            # <t3_code_instructions> + inner <user_request> with orchestrator preamble + standalone [relay:subagent].
            [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                 "content": "<USER_REQUEST>\n<t3_code_instructions>\n" + ("rules " * 1000)
                            + "\n</t3_code_instructions>\n\n<user_request>\n"
                            + "[The parent thread \"parent-1\" sent this message, not the user.]\n\n"
                            + "Act as the review sub-agent for this task.\n\n[relay:subagent]\nRun verification.\n</user_request>"
                            + "<runtime_info>info</runtime_info>\n</USER_REQUEST>"},
                {"step_index": 1, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": antigravity.SESSION_GUARD},
                {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
                 "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
            ],
            # Explicit <subagent_reminder> protocol tag in USER_INPUT.
            [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                 "content": "<subagent_reminder>do work</subagent_reminder>"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
                 "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
            ],
        ]
        for idx, steps in enumerate(cases):
            with self.subTest(case=idx):
                cid = f"sub-tx-{idx}"
                tx = self.repo.parent / f"{cid}.jsonl"
                # SessionStart before transcript exists gets the 1-line guard and does not cache False.
                start = self.agy_text("SessionStart", conversationId=cid, transcriptPath=str(tx))
                self.assertTrue(start.startswith(antigravity.SESSION_GUARD))
                self.assertNotIn("is_subagent", policy.session(self.runtime, cid))
                # Transcript is written before PreInvocation #0 (even past FINAL tokens).
                tx.write_text("".join(json.dumps(line) + "\n" for line in steps))
                # PreInvocation #0 detects subagent, caches is_subagent=True, injects 0 tokens.
                self.assertEqual(self.agy_hook("PreInvocation", conversationId=cid, transcriptPath=str(tx)), {})
                self.assertTrue(policy.session(self.runtime, cid)["is_subagent"])
                # Subsequent PreInvocations do not re-read the transcript head.
                with patch.object(antigravity, "detect_subagent", side_effect=AssertionError("should be cached")):
                    self.assertEqual(self.agy_hook("PreInvocation", conversationId=cid, transcriptPath=str(tx)), {})

    def test_antigravity_main_thread_not_silenced_by_session_guard_or_prose(self):
        from unittest.mock import patch

        # Main thread whose SessionStart injected SESSION_GUARD AND whose prompt mentions prose terms
        # ("Delegated task", "delegated subagent", "Subagent notice:") must NOT be misclassified.
        cid = "main-guard-safe"
        tx_main = self.repo.parent / f"{cid}.jsonl"
        start = self.agy_text("SessionStart", conversationId=cid, transcriptPath=str(tx_main))
        self.assertTrue(start.startswith(antigravity.SESSION_GUARD))
        tx_main.write_text("".join(json.dumps(line) + "\n" for line in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
             "content": "<USER_REQUEST><t3_code_instructions>As a subagent...</t3_code_instructions>"
                        "<user_request>Explain [relay:subagent] and check the Delegated task and Subagent notice: for our delegated subagent.</user_request></USER_REQUEST>"},
            {"step_index": 1, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": start},
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
             "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
        ]))
        first = self.agy_text("PreInvocation", conversationId=cid, transcriptPath=str(tx_main))
        self.assertFalse(policy.session(self.runtime, cid)["is_subagent"])
        self.assertTrue(first.startswith("research-relay human feedback"))
        self.assertIn("past the final reminder threshold", first)
        with patch.object(antigravity, "detect_subagent", side_effect=AssertionError("should be cached")):
            self.assertEqual(self.agy_hook("PreInvocation", conversationId=cid, transcriptPath=str(tx_main)), {})

        # Compact transcript.jsonl falls back to sibling transcript_full.jsonl for protocol marker detection.
        sub_dir = self.repo.parent / "sub-sibling"
        sub_dir.mkdir()
        (sub_dir / "transcript.jsonl").write_text(json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "truncated"}) + "\n")
        (sub_dir / "transcript_full.jsonl").write_text(
            json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "[relay:subagent]\nworker"}) + "\n"
        )
        parsed = antigravity.parse_payload({
            "hookEventName": "PreInvocation",
            "conversationId": "sub-sib",
            "transcriptPath": str(sub_dir / "transcript.jsonl"),
        })
        self.assertEqual(parsed["agent_id"], "sub-sib")

    def test_antigravity_oversized_turn0_user_input_never_silences_main_thread(self):
        # 1. Standalone oversized (>300 KiB, multi-chunk) Turn-0 USER_INPUT followed by PLANNER_RESPONSE:
        # must drain line 0 cleanly and fail safe to False (never misclassify as subagent).
        cid = "main-oversized-solo"
        tx_solo = self.repo.parent / "solo_oversized.jsonl"
        tx_solo.write_text("".join(json.dumps(line) + "\n" for line in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
             "content": "Main thread prompt with huge paste: " + ("x" * (300 * 1024))},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
             "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
        ]))
        self.assertIs(antigravity.detect_subagent({"transcriptPath": str(tx_solo)}), False)
        self.agy_text("SessionStart", conversationId=cid, transcriptPath=str(tx_solo))
        text = self.agy_text("PreInvocation", conversationId=cid, transcriptPath=str(tx_solo))
        self.assertFalse(policy.session(self.runtime, cid)["is_subagent"])
        self.assertIn("past the final reminder threshold", text)

        # 2. transcript_full.jsonl with oversized >150 KiB line 0 falls back symmetrically to compact transcript.jsonl.
        fb_main = self.repo.parent / "fb-main"
        fb_main.mkdir()
        (fb_main / "transcript_full.jsonl").write_text("".join(json.dumps(line) + "\n" for line in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "main " + ("y" * (160 * 1024))},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
             "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
        ]))
        (fb_main / "transcript.jsonl").write_text("".join(json.dumps(line) + "\n" for line in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "main truncated"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
             "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
        ]))
        self.assertIs(antigravity.detect_subagent({"transcript_path": str(fb_main / "transcript_full.jsonl")}), False)

        fb_sub = self.repo.parent / "fb-sub"
        fb_sub.mkdir()
        (fb_sub / "transcript_full.jsonl").write_text("".join(json.dumps(line) + "\n" for line in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
             "content": "[relay:subagent]\n" + ("z" * (160 * 1024))},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
             "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
        ]))
        (fb_sub / "transcript.jsonl").write_text("".join(json.dumps(line) + "\n" for line in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "[relay:subagent]\ntruncated"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": FINAL,
             "cache_read_tokens": 0, "output_tokens": 10, "created_at": "2026-09-30T00:00:01Z"},
        ]))
        self.assertIs(antigravity.detect_subagent({"transcript_path": str(fb_sub / "transcript_full.jsonl")}), True)

    def test_antigravity_subagent_reminder_anchored_and_unicode_envelope_unwrap(self):
        # Prose or diffs mentioning `<subagent_reminder>` later in USER_INPUT must NOT trigger subagent detection.
        tx_prose = self.repo.parent / "main-subagent-reminder-prose.jsonl"
        tx_prose.write_text(json.dumps({
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "content": "<USER_REQUEST><t3_code_instructions>Rules</t3_code_instructions>\n"
                       "<user_request>Audit fix: anchor `<subagent_reminder>` so diffs like\n"
                       "+    <subagent_reminder>do not false-positive</subagent_reminder>\n"
                       "never silence the main thread.</user_request></USER_REQUEST>",
        }) + "\n")
        self.assertIs(antigravity.detect_subagent({"transcript_path": str(tx_prose)}), False)

        # Unicode casefold expansion (20x "ß"), literal </user_request> inside <t3_code_instructions>,
        # and a second leading wrapper tag before <user_request>\n[relay:subagent] must unwrap cleanly.
        tx_unicode = self.repo.parent / "sub-unicode-wrappers.jsonl"
        tx_unicode.write_text(json.dumps({
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "content": "<USER_REQUEST>\n"
                       "<t3_code_instructions>\n" + ("ß" * 20) + " ﬁnd literal </user_request> example\n"
                       "</t3_code_instructions>\n"
                       "<harness_meta>ßß metadata</harness_meta>\n"
                       "<user_request>\n[relay:subagent]\nExecute audit fixes.\n</user_request>\n"
                       "<runtime_info>info</runtime_info>\n"
                       "</USER_REQUEST>",
        }) + "\n")
        self.assertIs(antigravity.detect_subagent({"transcriptPath": str(tx_unicode)}), True)

        # Leading <subagent_reminder> inside nested harness envelopes still detects True.
        tx_tag = self.repo.parent / "sub-leading-tag.jsonl"
        tx_tag.write_text(json.dumps({
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "content": "<USER_REQUEST><t3_code_instructions>ß rules</t3_code_instructions>"
                       "<user_request>\n<subagent_reminder>worker task</subagent_reminder>\n</user_request></USER_REQUEST>",
        }) + "\n")
        self.assertIs(antigravity.detect_subagent({"transcript_path": str(tx_tag)}), True)

    def test_turn0_hook_byte_budget_under_1200_bytes(self):
        from research_relay import autoresearch, rhizome

        project = "/Users/example/workspace/project"
        where = {"home": "/Users/example/workspace/notes-home", "branch": "user/relay-notes", "reachable": True}
        session_start = "\n\n".join([
            antigravity.SESSION_GUARD,
            rhizome.session(project),
            rhizome.located(where, project),
            autoresearch.session(False),
        ])
        combined = session_start + "\n\n" + rhizome.FEEDBACK
        self.assertLessEqual(len(combined.encode("utf-8")), 1200,
                             f"Combined Turn-0 hooks exceeded 1200 B: {len(combined.encode('utf-8'))} B")
        for required in (
            "relay notes status --repo",
            "user/relay-notes",
            "undecided",
            "Rule-of-3",
            "fresh-context",
            "no /compact",
            "provenance",
            "artifacts/private/human-inputs/",
        ):
            self.assertIn(required, combined)

    def test_missing_session_id_enforces_precompact_without_touching_session_files(self):
        self.on("autoresearch")
        self.write(claude_lines(FINAL))
        self.assertEqual(hooks.handle({"hook_event_name": "PreCompact", "cwd": str(self.repo)}, claude)["decision"], "block")
        self.assertFalse(hooks.handle({"hook_event_name": "PreCompact", "session_id": "", "cwd": str(self.repo)}, codex)["continue"])
        for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostCompact"):
            self.assertEqual(hooks.handle({"hook_event_name": event, "cwd": str(self.repo),
                                           "transcript_path": str(self.transcript)}, claude), {})
            self.assertEqual(hooks.handle({"hook_event_name": event, "session_id": "   ", "cwd": str(self.repo),
                                           "transcript_path": str(self.transcript)}, codex), {})
        for event in ("SessionStart", "PreInvocation"):
            self.assertEqual(hooks.handle({"hookEventName": event, "cwd": str(self.repo),
                                           "transcriptPath": str(self.transcript)}, antigravity), {})
        self.assertFalse((self.runtime / "sessions").exists())

    def test_parse_payload_exception_contained_and_corrupt_repo_fails_closed_on_precompact(self):
        from unittest.mock import patch

        with patch.object(codex, "parse_payload", side_effect=RuntimeError("bad payload field")):
            err = hooks.handle({"hook_event_name": "PostToolUse", "cwd": str(self.repo)}, codex)
            self.assertIn("bad payload field", err["systemMessage"])
            blocked = hooks.handle({"hook_event_name": "PreCompact", "cwd": str(self.repo)}, codex)
            self.assertFalse(blocked["continue"])

        # Unreadable policy.json (chmod 000) fails closed on PreCompact when not running as root.
        policy_file = self.runtime / "policy.json"
        policy_file.chmod(0)
        try:
            if os.geteuid() != 0:
                self.assertFalse(self.hook(codex, "PreCompact")["continue"])
                self.assertEqual(self.hook(claude, "PreCompact")["decision"], "block")
        finally:
            policy_file.chmod(0o600)

        # Corrupt .git metadata (not a plain non-git directory) fails closed on PreCompact.
        broken_repo = self.repo.parent / "broken-git"
        broken_repo.mkdir()
        (broken_repo / ".git").write_text("gitdir: /nonexistent/gitdir\n")
        self.assertFalse(hooks.handle(
            {"hook_event_name": "PreCompact", "session_id": "s1", "cwd": str(broken_repo)}, codex
        )["continue"])

    def test_postcompact_resets_state_with_fresh_after_and_no_duplicate_recovery(self):
        for backend in (codex, claude):
            with self.subTest(agent=backend.FACETS.name):
                sid = f"pc-{backend.FACETS.name}"
                lines_fn = codex_lines if backend is codex else claude_lines
                self.start(backend, sid)
                self.write(lines_fn(FINAL))
                self.assertIn("final reminder", self.text(backend, "PostToolUse", session_id=sid))
                # PostCompact returns {} silently and stamps fresh_after.
                self.assertEqual(self.hook(backend, "PostCompact", session_id=sid), {})
                state = policy.session(self.runtime, sid, backend.FACETS.name)
                self.assertIn("fresh_after", state)
                self.assertNotIn("final_sent", state)
                # Pre-compaction tail does not re-trigger closeout/final.
                self.assertEqual(self.hook(backend, "PostToolUse", session_id=sid), {})
                # Subsequent SessionStart(source="compact") emits one recovery message cleanly.
                recovery = self.start(backend, sid, "compact")
                self.assertEqual(recovery.count("continued after a compaction"), 1)

    def test_t3code_thread_id_and_codex_rollout_subagent_detection_and_token_usage_record(self):
        from dataclasses import FrozenInstanceError

        # HarnessFacets are frozen and expose 2026-12 pinned versions.
        self.assertEqual((antigravity.FACETS.pinned_version, codex.FACETS.pinned_version, claude.FACETS.pinned_version),
                         ("1.6.3", "0.179.0", "2.1.299"))
        with self.assertRaises(FrozenInstanceError):
            codex.FACETS.pinned_version = "0.0.0"

        # T3CODE_THREAD_ID=thread:delegated-task:* silences Antigravity & Codex subagents without touching sessions,
        # while non-delegated T3CODE_THREAD_ID values do not silence main threads.
        self.write(antigravity_lines(FINAL))
        os.environ["T3CODE_THREAD_ID"] = "thread:delegated-task:child-42"
        try:
            self.assertEqual(self.agy_hook("SessionStart", conversationId="t3-sub-agy"), {})
            self.assertEqual(self.agy_hook("PreInvocation", conversationId="t3-sub-agy"), {})
            self.assertEqual(self.hook(codex, "SessionStart", session_id="t3-sub-cx"), {})
            # PreCompact enforcement still applies to subagents in autoresearch mode.
            self.on("autoresearch")
            self.assertFalse(self.hook(codex, "PreCompact", session_id="t3-sub-cx")["continue"])
        finally:
            os.environ["T3CODE_THREAD_ID"] = "thread:main-root-1"
        self.assertFalse(policy.session_path(self.runtime, "t3-sub-agy", "antigravity").exists())
        self.assertFalse(policy.session_path(self.runtime, "t3-sub-cx", "codex").exists())
        self.assertIn("RESEARCH.md", self.agy_text("SessionStart", conversationId="t3-main-agy"))
        os.environ.pop("T3CODE_THREAD_ID", None)

        # Codex rollout head session_meta.payload.thread_source == "subagent" & top-level thread_source == "subagent".
        self.on("rhizome")
        for idx, meta in enumerate((
            {"type": "session_meta", "payload": {"id": "w1", "thread_source": "subagent"}},
            {"type": "session_meta", "thread_source": "subagent", "payload": {"id": "w2"}},
        )):
            sid = f"cx-meta-sub-{idx}"
            tx = self.repo.parent / f"{sid}.jsonl"
            tx.write_text(json.dumps(meta) + "\n" + "".join(json.dumps(x) + "\n" for x in codex_lines(FINAL)[1:]))
            self.assertEqual(self.hook(codex, "SessionStart", session_id=sid, transcript_path=str(tx)), {})
            self.assertTrue(policy.session(self.runtime, sid, "codex")["is_subagent"])
            self.assertEqual(self.hook(codex, "PostToolUse", session_id=sid, transcript_path=str(tx)), {})

        # Codex token_usage_record tolerance.
        tx_rec = self.repo.parent / "cx-usage-record.jsonl"
        tx_rec.write_text("\n".join(json.dumps(x) for x in [
            {"type": "session_meta", "payload": {"id": "m1", "thread_source": "cli"}},
            {"type": "event_msg", "timestamp": "2026-12-29T10:00:01Z",
             "payload": {"type": "token_usage_record",
                         "info": {"last_token_usage": {"total_tokens": FINAL}, "model_context_window": WINDOW}}},
        ]) + "\n")
        self.assertEqual(codex.read_usage(tx_rec),
                         {"used": FINAL, "window": WINDOW, "observed_at": "2026-12-29T10:00:01Z"})

        # Nested info.token_usage_record preserves enclosing model_context_window.
        tx_nested = self.repo.parent / "cx-nested-usage.jsonl"
        tx_nested.write_text(json.dumps({
            "type": "event_msg", "timestamp": "2026-12-29T10:00:02Z",
            "payload": {"type": "token_count", "info": {
                "token_usage_record": {"model_context_window": WINDOW, "last_token_usage": {"total_tokens": FINAL}}
            }},
        }) + "\n")
        self.assertEqual(codex.read_usage(tx_nested),
                         {"used": FINAL, "window": WINDOW, "observed_at": "2026-12-29T10:00:02Z"})

        # Oversized (>128 KiB) session_meta with thread_source="subagent" still classifies as subagent.
        tx_big = self.repo.parent / "cx-big-meta.jsonl"
        big_meta = {"type": "session_meta", "payload": {
            "id": "w-big", "thread_source": "subagent", "base_instructions": "x" * (160 * 1024),
        }}
        tx_big.write_text(json.dumps(big_meta) + "\n")
        self.assertIs(codex.detect_subagent({"transcript_path": str(tx_big)}), True)


if __name__ == "__main__":
    unittest.main()
