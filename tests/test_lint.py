from pathlib import Path
import unittest

from base import RepoCase
from research_relay import lint, notes


class LintTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.notes = Path(notes.init(self.repo)["notes"])

    def write(self, name, body):
        path = self.notes / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_clean_worktree_passes_strict_and_default(self):
        self.write("RESEARCH.md", "# Research\n\nSee [active note](artifacts/topic.md) and [private](artifacts/private/human-inputs/s1.md).\n")
        self.write("artifacts/topic.md", "# Topic\n\nGrounded finding.\n")
        self.write("artifacts/undecided.md", "# Undecided\n")
        self.write("artifacts/archive/old.md", "# Old\n\n[broken](missing.md)\n")
        self.write("artifacts/private/human-inputs/s1.md", "Raw prompt\n")

        code, out = self.cli("notes", "lint", "--repo", self.repo)
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["warnings"], [])
        self.assertEqual(out["metrics"]["broken_links_count"], 0)
        self.assertEqual(out["metrics"]["orphan_artifacts_count"], 0)

        strict_code, strict_out = self.cli("notes", "lint", "--repo", self.repo, "--strict")
        self.assertEqual((strict_code, strict_out["ok"]), (0, True))

    def test_entry_bloat_and_operational_noise_warnings(self):
        long_line = "x" * 360
        many_lines = "\n".join(f"- item {i}" for i in range(105))
        body = "\n".join([
            "# Research",
            long_line,
            "Server running at PID 93902 with log in `/tmp/run.log`.",
            "*Next:* run sweep A; then tune lr -> check holdout.",
            many_lines,
            "y" * 10_300,
        ])
        self.write("RESEARCH.md", body)
        result = lint.lint_worktree(self.notes)
        self.assertFalse(result["ok"])
        codes = {w["code"] for w in result["warnings"]}
        self.assertIn("entry-too-large", codes)
        self.assertIn("entry-too-many-lines", codes)
        self.assertIn("entry-long-line", codes)
        self.assertIn("operational-noise", codes)
        self.assertGreaterEqual(result["metrics"]["operational_noise_count"], 2)

        # Default CLI exits 0, --strict exits 1.
        self.assertEqual(self.cli("notes", "lint", "--repo", self.repo)[0], 0)
        self.assertEqual(self.cli("notes", "lint", "--repo", self.repo, "--strict")[0], 1)
        # --strict rejected on non-lint commands.
        self.assertEqual(self.cli("notes", "status", "--repo", self.repo, "--strict")[0], 2)

    def test_broken_links_and_orphan_artifacts(self):
        self.write("RESEARCH.md", "# Research\n\n- [linked](artifacts/linked.md)\n- [missing](artifacts/gone.md)\n- [ext](https://example.invalid/x)\n")
        self.write("artifacts/linked.md", "# Linked\n\n- [chained](sub/chained.md)\n- [bad](nope.md)\n")
        self.write("artifacts/sub/chained.md", "# Chained\n")
        self.write("artifacts/orphan.md", "# Orphan\n\n[self](orphan.md)\n")
        self.write("artifacts/archive/archived.md", "# Archived\n\n[dead](dead.md)\n")
        self.write("artifacts/undecided.md", "# Undecided\n")

        result = lint.lint_worktree(self.notes)
        self.assertFalse(result["ok"])
        broken = [(w["path"], w["target"]) for w in result["warnings"] if w["code"] == "broken-link"]
        orphans = [w["path"] for w in result["warnings"] if w["code"] == "orphan-artifact"]
        self.assertEqual(broken, [("RESEARCH.md", "artifacts/gone.md"), ("artifacts/linked.md", "artifacts/nope.md")])
        self.assertEqual(orphans, ["artifacts/orphan.md"])
        self.assertEqual(result["metrics"]["broken_links_count"], 2)
        self.assertEqual(result["metrics"]["orphan_artifacts_count"], 1)

    def test_commit_attaches_non_blocking_lint_warnings_when_research_md_staged(self):
        self.write("RESEARCH.md", "# Research\n\nProcess PID 1234 writes `/tmp/out.log`.\n")
        res = notes.commit(self.repo, ["RESEARCH.md"], "Update entry point")
        self.assertEqual(res["status"], "committed")
        self.assertIn("lint_warnings", res)
        self.assertTrue(any(w["code"] == "operational-noise" for w in res["lint_warnings"]))

        # Committing another file without RESEARCH.md still works cleanly.
        self.write("artifacts/note.md", "# Note\n")
        res2 = notes.commit(self.repo, ["artifacts/note.md"], "Add note")
        self.assertEqual(res2["status"], "committed")
        self.assertNotIn("lint_warnings", res2)

    def test_pid_controller_and_italicized_next_prose_do_not_trigger_operational_noise(self):
        self.write(
            "RESEARCH.md",
            "\n".join([
                "# Research",
                "We tuned a PID controller for phase stability.",
                "The *next* ablation compares A; B -> C, D, and E.",
                "In the **next** stage, we evaluate X, Y, and Z.",
            ]) + "\n",
        )
        result = lint.lint_worktree(self.notes)
        self.assertTrue(result["ok"], result["warnings"])
        self.assertEqual(result["metrics"]["operational_noise_count"], 0)

    def test_inline_triple_backtick_does_not_mask_following_links(self):
        self.write(
            "RESEARCH.md",
            "# Research\n\n```code``` see [first](artifacts/first.md)\n\nAnd [second](artifacts/second.md).\n",
        )
        self.write("artifacts/first.md", "# First\n")
        self.write("artifacts/second.md", "# Second\n")
        result = lint.lint_worktree(self.notes)
        self.assertTrue(result["ok"], result["warnings"])
        self.assertEqual(result["metrics"]["orphan_artifacts_count"], 0)

    def test_commit_survives_unexpected_post_commit_lint_exception(self):
        from unittest.mock import patch

        self.write("RESEARCH.md", "# Research\n\nClean entry.\n")
        with patch.object(lint, "lint_worktree", side_effect=RuntimeError("boom")):
            res = notes.commit(self.repo, ["RESEARCH.md"], "Commit despite lint error")
        self.assertEqual(res["status"], "committed")
        self.assertEqual(res["lint_warnings"], [{"code": "lint-error", "message": "boom"}])


if __name__ == "__main__":
    unittest.main()
