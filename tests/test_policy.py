import fcntl
import json
import os
import time
import unittest

from base import RepoCase
from research_relay import hooks, policy
from research_relay.backends import antigravity, claude, codex
from test_hooks import claude_lines, codex_lines


class PolicyTests(RepoCase):
    def test_on_status_off_cycle(self):
        code, value = self.cli("status", "--repo", self.repo)
        self.assertEqual((code, value["policy"], value["active"], value["mode"]), (2, None, False, None))
        code, value = self.cli("on", "--repo", self.repo, "--agent", "claude", "--window", 150000)
        self.assertEqual(code, 0)
        self.assertEqual((value["active"], value["mode"], value["agent"], value["context_window"]),
                         (True, "rhizome", "claude", 150000))
        self.assertEqual((value["warn_fraction"], value["reserve"], value["checkpoint_fraction"]),
                         (0.75, 100000, 0.2))
        self.assertNotIn("previous_mode", value)
        stored = json.loads((self.runtime / "policy.json").read_text())
        self.assertEqual(stored["version"], 3)
        self.assertTrue((self.runtime / "policy.lock").is_file())
        self.assertNotIn("warnings", stored)
        self.assertEqual(stored["agents"]["claude"]["context_window"], 150000)
        code, value = self.cli("status", "--repo", self.repo)
        self.assertEqual((code, value["active"], value["mode"], value["warnings"]), (0, True, "rhizome", []))
        self.assertEqual(set(value["hooks"]), {"codex", "claude", "antigravity"})
        self.assertEqual(set(value["agents"]), {"codex", "claude", "antigravity"})
        self.assertEqual(value["agents"]["claude"]["context_window"], 150000)
        self.assertIsNone(value["agents"]["codex"]["context_window"])
        self.assertFalse(value["hooks"]["claude"]["installed"])
        self.assertIsNone(value["notes"]["notes"])
        code, value = self.cli("off", "--repo", self.repo)
        self.assertEqual((code, value["active"], value["agents"]["claude"]["context_window"]), (0, False, 150000))
        code, value = self.cli("status", "--repo", self.repo)
        self.assertEqual((code, value["active"], value["mode"]), (2, False, None))
        self.assertFalse(value["policy"]["active"])

    def test_bare_on_is_rhizome_and_a_mode_change_is_printed(self):
        code, value = self.cli("on", "--repo", self.repo)
        self.assertEqual((code, value["mode"], value["agent"], value["context_window"]), (0, "rhizome", None, None))
        code, value = self.cli("on", "--repo", self.repo, "--mode", "autoresearch", "--agent", "codex")
        self.assertEqual((code, value["mode"], value["previous_mode"]), (0, "autoresearch", "rhizome"))
        self.assertIn("compaction ceiling", value["warnings"][0])
        code, value = self.cli("on", "--repo", self.repo, "--mode", "autoresearch", "--agent", "codex",
                               "--compact-limit", 600000)
        self.assertEqual((code, value["warnings"]), (0, []))
        self.assertNotIn("previous_mode", value)
        # Bare `on` in v3 updates defaults while preserving per-agent entries; `--agent codex` switches codex back.
        code, value = self.cli("on", "--repo", self.repo)
        self.assertEqual((code, value["mode"], value["agents"]["codex"]["mode"]), (0, "rhizome", "autoresearch"))
        code, value = self.cli("on", "--repo", self.repo, "--agent", "codex")
        self.assertEqual((value["mode"], value["previous_mode"]), ("rhizome", "autoresearch"))

    def test_invalid_options_rejected(self):
        cases = (("--warn-fraction", 0.99), ("--window", 0), ("--compact-limit", -1), ("--reserve", -1),
                 ("--checkpoint-fraction", 1), ("--window", 100000),  # nothing left above the default reserve
                 ("--mode", "autoresearch"), ("--mode", "autoresearch", "--agent", "claude"),
                 ("--mode", "autoresearch", "--agent", "antigravity"))
        for args in cases:
            with self.subTest(args=args):
                self.assertEqual(self.cli("on", "--repo", self.repo, *args)[0], 2)
        self.assertFalse((self.runtime / "policy.json").exists())
        self.assertEqual(self.cli("on", "--repo", self.repo, "--window", 100000, "--reserve", 20000)[0], 0)

    def test_status_reports_session_usage_thresholds_and_warnings(self):
        policy.enable(self.runtime, "autoresearch", "claude", 1000000)
        transcript = self.repo.parent / "t.jsonl"
        transcript.write_text("".join(json.dumps(line) + "\n" for line in claude_lines(1000)))
        hooks.handle({"hook_event_name": "PostToolUse", "session_id": "s1", "cwd": str(self.repo),
                      "transcript_path": str(transcript)}, claude)
        settings = self.repo / ".claude/settings.local.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"autoCompactEnabled": False}))
        code, value = self.cli("status", "--repo", self.repo)
        self.assertEqual((code, value["mode"]), (0, "autoresearch"))
        session = value["sessions"]["s1"]
        self.assertEqual((session["last_usage"]["used"], session["last_usage"]["final"],
                          session["last_usage"]["step"]), (1000, 750000, 200000))
        self.assertEqual((session["baseline"], session["final_sent"]), (1000, False))
        self.assertEqual((session["agent"], session["session_id"]), ("claude", "s1"))
        self.assertEqual(session["told"]["mode"], "autoresearch")
        self.assertEqual(value["session_summary"], {"total": 1, "workers": 0, "legacy": 0, "shown": 1})
        self.assertEqual(len(value["warnings"]), 1)
        self.assertIn("autoCompactEnabled", value["warnings"][0])

    def test_policy_from_before_modes_reads_as_autoresearch(self):
        (self.runtime).mkdir(parents=True, exist_ok=True)
        raw_text = json.dumps({"active": True, "agent": "claude", "context_window": 1000000, "warn_fraction": 0.6})
        (self.runtime / "policy.json").write_text(raw_text)
        code, value = self.cli("status", "--repo", self.repo)
        self.assertEqual((code, value["mode"]), (0, "autoresearch"))
        # Read-only compatibility: status never rewrites legacy policy files on disk.
        self.assertEqual((self.runtime / "policy.json").read_text(), raw_text)

    def test_antigravity_autoresearch_defaults_and_warnings(self):
        code, value = self.cli("on", "--repo", self.repo, "--mode", "autoresearch",
                               "--agent", "antigravity", "--window", 1000000)
        self.assertEqual(code, 0)
        self.assertEqual(value["warn_fraction"], 0.5)
        self.assertTrue(any("PreCompact" in w for w in value["warnings"]))
        self.assertFalse(any("warn_fraction" in w for w in value["warnings"]))
        code, value = self.cli("status", "--repo", self.repo)
        self.assertTrue(any("PreCompact" in w for w in value["warnings"]))
        code, value = self.cli("on", "--repo", self.repo, "--mode", "autoresearch",
                               "--agent", "antigravity", "--window", 1000000, "--warn-fraction", 0.75)
        self.assertEqual(code, 0)
        self.assertTrue(any("warn_fraction" in w for w in value["warnings"]))
        code, value = self.cli("on", "--repo", self.repo, "--mode", "autoresearch",
                               "--agent", "antigravity", "--window", 1000000, "--warn-fraction", 0.6)
        self.assertEqual((code, value["warn_fraction"]), (0, 0.6))
        code, value = self.cli("on", "--repo", self.repo, "--mode", "rhizome",
                               "--agent", "antigravity", "--window", 1000000)
        self.assertEqual((code, value["warn_fraction"], value["warnings"]), (0, 0.5, []))

    def test_v3_multi_harness_coexistence_migration_and_per_agent_off(self):
        # Start from a legacy v2 file on disk; enabling another agent migrates cleanly to v3 preserving claude.
        self.runtime.mkdir(parents=True, exist_ok=True)
        (self.runtime / "policy.json").write_text(json.dumps({
            "version": 2, "active": True, "mode": "autoresearch", "agent": "claude",
            "context_window": 1000000, "warn_fraction": 0.7, "reserve": 100000, "checkpoint_fraction": 0.2,
        }))
        code, _ = self.cli("on", "--repo", self.repo, "--agent", "antigravity",
                           "--mode", "autoresearch", "--window", 1000000)
        self.assertEqual(code, 0)
        code, _ = self.cli("on", "--repo", self.repo, "--agent", "codex",
                           "--mode", "rhizome", "--compact-limit", 600000)
        self.assertEqual(code, 0)
        stored = json.loads((self.runtime / "policy.json").read_text())
        self.assertEqual(stored["version"], 3)
        self.assertEqual(stored["agents"]["claude"]["mode"], "autoresearch")
        self.assertEqual(stored["agents"]["claude"]["warn_fraction"], 0.7)
        self.assertEqual(stored["agents"]["antigravity"], {
            **stored["agents"]["antigravity"],
            "active": True, "mode": "autoresearch", "context_window": 1000000, "warn_fraction": 0.5,
        })
        self.assertEqual(stored["agents"]["codex"], {
            **stored["agents"]["codex"],
            "active": True, "mode": "rhizome", "compact_limit": 600000, "compact_limit_scope": "total",
        })

        # Mixed active modes report "mixed" globally and exact mode per --agent.
        code, st_all = self.cli("status", "--repo", self.repo)
        self.assertEqual((code, st_all["mode"]), (0, "mixed"))
        code, st_codex = self.cli("status", "--repo", self.repo, "--agent", "codex")
        self.assertEqual((code, st_codex["mode"]), (0, "rhizome"))
        code, st_agy = self.cli("status", "--repo", self.repo, "--agent", "antigravity")
        self.assertEqual((code, st_agy["mode"]), (0, "autoresearch"))

        # Per-agent `off` disables only antigravity; codex and claude stay active.
        code, _ = self.cli("off", "--repo", self.repo, "--agent", "antigravity")
        self.assertEqual(code, 0)
        code, st_agy = self.cli("status", "--repo", self.repo, "--agent", "antigravity")
        self.assertEqual((code, st_agy["active"], st_agy["mode"]), (2, False, None))
        code, st_codex = self.cli("status", "--repo", self.repo, "--agent", "codex")
        self.assertEqual((code, st_codex["active"], st_codex["mode"]), (0, True, "rhizome"))

        # Unconfigured agent inherits defaults (never another harness's autoresearch or window/limit).
        del stored["agents"]["claude"]
        (self.runtime / "policy.json").write_text(json.dumps(stored))
        eff_claude = policy.effective(policy.load(self.runtime), "claude")
        self.assertEqual((eff_claude["active"], eff_claude["mode"], eff_claude["context_window"],
                          eff_claude["compact_limit"], eff_claude["warn_fraction"]),
                         (True, "rhizome", None, None, 0.75))
        # Customizing defaults via bare `on` flows through to newly enabled standard-fraction agents.
        self.cli("on", "--repo", self.repo, "--warn-fraction", 0.65, "--reserve", 80000)
        code, claude_on = self.cli("on", "--repo", self.repo, "--agent", "claude", "--window", 500000)
        self.assertEqual((code, claude_on["warn_fraction"], claude_on["reserve"]), (0, 0.65, 80000))

    def test_legacy_v2_cross_harness_isolation_and_status_warning(self):
        self.runtime.mkdir(parents=True, exist_ok=True)
        v2_raw = json.dumps({
            "version": 2, "active": True, "mode": "autoresearch", "agent": "antigravity",
            "context_window": 1000000, "compact_limit": 550000, "warn_fraction": 0.5,
            "reserve": 100000, "checkpoint_fraction": 0.2,
        })
        (self.runtime / "policy.json").write_text(v2_raw)
        # Codex PreCompact MUST NOT be blocked by Antigravity's legacy v2 autoresearch policy.
        self.assertEqual(hooks.handle(
            {"hook_event_name": "PreCompact", "session_id": "cx-1", "cwd": str(self.repo)}, codex
        ), {})
        eff_codex = policy.effective(policy.load(self.runtime), "codex")
        self.assertEqual((eff_codex["mode"], eff_codex["context_window"], eff_codex["compact_limit"],
                          eff_codex["warn_fraction"]), ("rhizome", None, None, 0.75))
        # Codex rollout window (760K, final=570K) is used rather than Antigravity's 1M/550K/0.5 policy.
        tx = self.repo.parent / "codex.jsonl"
        tx.write_text("".join(json.dumps(line) + "\n" for line in codex_lines(500_000, window=760_000)))
        start_out = hooks.handle(
            {"hook_event_name": "SessionStart", "session_id": "cx-1", "source": "startup",
             "cwd": str(self.repo), "transcript_path": str(tx)}, codex
        )
        self.assertNotIn("auto-research mode", start_out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(hooks.handle(
            {"hook_event_name": "PostToolUse", "session_id": "cx-1", "cwd": str(self.repo),
             "transcript_path": str(tx)}, codex
        ), {})
        # Status warns about legacy v2 cross-harness fallback and leaves v2 file untouched on disk.
        code, st = self.cli("status", "--repo", self.repo, "--agent", "codex")
        self.assertEqual((code, st["mode"]), (0, "rhizome"))
        self.assertTrue(any("Legacy v2 policy targets 'antigravity'" in w for w in st["warnings"]))
        self.assertEqual((self.runtime / "policy.json").read_text(), v2_raw)

    def test_codex_compact_limit_scope_warning(self):
        code, out = self.cli("on", "--repo", self.repo, "--agent", "codex",
                             "--compact-limit", 600000, "--compact-limit-scope", "body_after_prefix")
        self.assertEqual(code, 0)
        self.assertEqual(out["compact_limit_scope"], "body_after_prefix")
        self.assertTrue(any("body_after_prefix" in w for w in out["warnings"]))
        code, st = self.cli("status", "--repo", self.repo, "--agent", "codex")
        self.assertEqual(code, 0)
        self.assertTrue(any("body_after_prefix" in w for w in st["warnings"]))

    def test_namespaced_sessions_bounded_status_and_corrupt_session_resilience(self):
        self.cli("on", "--repo", self.repo, "--agent", "claude", "--window", 200000)
        self.cli("on", "--repo", self.repo, "--agent", "codex", "--compact-limit", 600000)
        # Same session_id across claude and codex never collides on disk.
        policy.save_session(self.runtime, "shared-id", {"baseline": 100}, "claude")
        policy.save_session(self.runtime, "shared-id", {"baseline": 200}, "codex")
        p_claude = policy.session_path(self.runtime, "shared-id", "claude")
        p_codex = policy.session_path(self.runtime, "shared-id", "codex")
        self.assertNotEqual(p_claude, p_codex)
        self.assertEqual(len(p_claude.stem), 24)
        self.assertEqual(policy.session(self.runtime, "shared-id", "claude")["baseline"], 100)
        self.assertEqual(policy.session(self.runtime, "shared-id", "codex")["baseline"], 200)

        # Add 24 main sessions, 5 worker sessions, 1 legacy session, and 1 corrupt session file.
        for idx in range(24):
            policy.save_session(self.runtime, f"main-{idx:02d}", {"baseline": idx}, "claude")
        for idx in range(5):
            policy.save_session(self.runtime, f"worker-{idx}", {"is_subagent": True}, "antigravity")
        legacy_file = self.runtime / "sessions" / "legacy-s1.json"
        legacy_file.write_text(json.dumps({"baseline": 999}))
        corrupt_file = self.runtime / "sessions" / "claude" / ("0" * 24 + ".json")
        corrupt_file.write_text("{not valid json")

        # Default status caps at 20 main sessions, skips workers, skips corrupt file with warning.
        code, st = self.cli("status", "--repo", self.repo)
        self.assertEqual(code, 0)
        self.assertEqual(st["session_summary"], {"total": 32, "workers": 5, "legacy": 1, "shown": 20})
        self.assertEqual(len(st["sessions"]), 20)
        self.assertTrue(all(not s.get("is_subagent") for s in st["sessions"].values()))
        self.assertTrue(any("Skipped corrupt session file" in w for w in st["warnings"]))

        # --agent + --limit bounds to that agent.
        code, st_codex = self.cli("status", "--repo", self.repo, "--agent", "codex", "--limit", 5)
        self.assertEqual((code, list(st_codex["sessions"])), (0, ["shared-id"]))

        # --all-sessions includes all valid sessions (namespaced, workers, legacy).
        code, st_all = self.cli("status", "--repo", self.repo, "--all-sessions")
        self.assertEqual((code, len(st_all["sessions"])), (0, 32))
        self.assertIn("legacy-s1", st_all["sessions"])
        self.assertIn("claude:shared-id", st_all["sessions"])
        self.assertIn("codex:shared-id", st_all["sessions"])
        self.assertTrue(corrupt_file.exists())

    def test_sessions_gc_dry_run_apply_locks_and_corrupt_preservation(self):
        policy.save_session(self.runtime, "old-main", {"baseline": 1}, "claude")
        policy.save_session(self.runtime, "fresh-main", {"baseline": 2}, "claude")
        policy.save_session(self.runtime, "old-worker", {"is_subagent": True}, "antigravity")
        policy.save_session(self.runtime, "fresh-worker", {"is_subagent": True}, "antigravity")
        policy.save_session(self.runtime, "locked-old", {"baseline": 3}, "codex")

        old_main = policy.session_path(self.runtime, "old-main", "claude")
        fresh_main = policy.session_path(self.runtime, "fresh-main", "claude")
        old_worker = policy.session_path(self.runtime, "old-worker", "antigravity")
        fresh_worker = policy.session_path(self.runtime, "fresh-worker", "antigravity")
        locked_old = policy.session_path(self.runtime, "locked-old", "codex")
        legacy_old = self.runtime / "sessions" / "legacy-old.json"
        legacy_old.write_text(json.dumps({"baseline": 4}))
        corrupt_old = self.runtime / "sessions" / "claude" / ("f" * 24 + ".json")
        corrupt_old.write_text("{corrupt")

        now_ts = time.time()
        for path, age_days in (
            (old_main, 35),
            (fresh_main, 5),
            (old_worker, 10),
            (fresh_worker, 2),
            (locked_old, 40),
            (legacy_old, 45),
            (corrupt_old, 50),
        ):
            ts = now_ts - age_days * 86400
            os.utime(path, (ts, ts))

        lock_file = locked_old.with_suffix(".lock")
        lock_fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, lock_fd)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        # Default is --dry-run: nothing deleted.
        code, dry = self.cli("sessions", "gc", "--repo", self.repo)
        self.assertEqual(code, 0)
        self.assertTrue(dry["dry_run"])
        self.assertEqual((dry["eligible"], dry["removed"]), (3, 0))
        self.assertEqual(set(dry["files"]), {str(old_main), str(old_worker), str(legacy_old)})
        self.assertEqual(dry["skipped_locked"], [str(locked_old)])
        self.assertEqual(dry["preserved_corrupt"], [str(corrupt_old)])
        self.assertTrue(old_main.exists() and old_worker.exists() and legacy_old.exists())

        # --apply removes only unlocked aged valid JSON files and NEVER unlinks .lock files.
        code, applied = self.cli("sessions", "gc", "--repo", self.repo, "--apply")
        self.assertEqual(code, 0)
        self.assertFalse(applied["dry_run"])
        self.assertEqual((applied["eligible"], applied["removed"]), (3, 3))
        self.assertFalse(old_main.exists())
        self.assertFalse(old_worker.exists())
        self.assertFalse(legacy_old.exists())
        self.assertTrue(fresh_main.exists())
        self.assertTrue(fresh_worker.exists())
        self.assertTrue(locked_old.exists())
        self.assertTrue(corrupt_old.exists())
        self.assertTrue(lock_file.exists())
        self.assertTrue(old_main.with_suffix(".lock").exists())

    def test_gc_ignores_symlinks_unknown_namespaces_and_non_digest_files(self):
        outside = self.repo.parent / "outside-dir"
        outside.mkdir()
        precious = outside / ("a" * 24 + ".json")
        precious.write_text(json.dumps({"baseline": 1}))
        old_ts = time.time() - 60 * 86400
        os.utime(precious, (old_ts, old_ts))

        sessions_dir = self.runtime / "sessions"
        (sessions_dir / "claude").mkdir(parents=True, exist_ok=True)
        (sessions_dir / "archive").symlink_to(outside, target_is_directory=True)
        (sessions_dir / "claude" / ("b" * 24 + ".json")).symlink_to(precious)
        non_digest = sessions_dir / "claude" / "notes.json"
        non_digest.write_text(json.dumps({"baseline": 2}))
        os.utime(non_digest, (old_ts, old_ts))

        code, applied = self.cli("sessions", "gc", "--repo", self.repo, "--apply")
        self.assertEqual((code, applied["eligible"], applied["removed"]), (0, 0, 0))
        self.assertTrue(precious.exists())
        self.assertTrue(non_digest.exists())

    def test_premode_migration_preserves_autoresearch_and_rejects_future_versions(self):
        self.runtime.mkdir(parents=True, exist_ok=True)
        (self.runtime / "policy.json").write_text(json.dumps({"active": True, "agent": None}))
        code, out = self.cli("off", "--repo", self.repo, "--agent", "claude")
        self.assertEqual(code, 0)
        self.assertEqual(out["defaults"]["mode"], "autoresearch")
        # Codex PreCompact MUST remain blocked after disabling only Claude.
        self.assertFalse(hooks.handle(
            {"hook_event_name": "PreCompact", "session_id": "cx-1", "cwd": str(self.repo)}, codex
        )["continue"])
        # Future unsupported policy version is rejected instead of overwritten.
        (self.runtime / "policy.json").write_text(json.dumps({"version": 99, "active": True}))
        code, _ = self.cli("off", "--repo", self.repo, "--agent", "claude")
        self.assertEqual(code, 2)

    def test_ceiling_validation_protects_other_harnesses_and_compact_limit(self):
        from research_relay import context

        self.assertEqual(self.cli("on", "--repo", self.repo, "--mode", "autoresearch",
                                  "--agent", "claude", "--window", 200000)[0], 0)
        # Raising shared reserve above Claude's 200K window must be rejected before writing.
        code, _ = self.cli("on", "--repo", self.repo, "--reserve", 250000)
        self.assertEqual(code, 2)
        self.assertIsNotNone(context.thresholds(policy.effective(policy.load(self.runtime), "claude")))
        # Codex compact_limit below default 100K reserve must also be rejected.
        code, _ = self.cli("on", "--repo", self.repo, "--agent", "codex", "--compact-limit", 90000)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
