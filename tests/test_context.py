import unittest

from research_relay import context


def limits(ceiling=1_000_000, **policy):
    return context.thresholds({"context_window": ceiling, **policy})


class ThresholdTests(unittest.TestCase):
    def test_defaults_by_ceiling(self):
        # 75% from 400K up; below that the 100K reserve decides.
        table = {1_000_000: (750_000, 200_000), 760_000: (570_000, 152_000), 400_000: (300_000, 80_000),
                 200_000: (100_000, 40_000), 128_000: (28_000, 25_600)}
        for ceiling, (final, step) in table.items():
            with self.subTest(ceiling=ceiling):
                self.assertEqual(limits(ceiling), {"ceiling": ceiling, "final": final, "step": step})

    def test_window_sources_and_compact_limit(self):
        # An explicit policy window beats the transcript's; a null one falls through to it.
        self.assertEqual(context.thresholds({"context_window": 400_000}, 1_000_000)["ceiling"], 400_000)
        self.assertEqual(context.thresholds({"context_window": None}, 760_000)["final"], 570_000)
        self.assertEqual(context.thresholds({"compact_limit": 600_000}, 760_000),
                         {"ceiling": 600_000, "final": 450_000, "step": 120_000})
        self.assertEqual(context.thresholds({"compact_limit": 900_000}, 760_000)["ceiling"], 760_000)

    def test_no_window_or_no_room_means_no_thresholds(self):
        self.assertIsNone(context.thresholds({}))
        self.assertIsNone(context.thresholds({"compact_limit": 600_000}))
        self.assertIsNone(limits(100_000))
        self.assertEqual(limits(100_000, reserve=20_000)["final"], 75_000)

    def test_stored_settings_are_used(self):
        # A file from before modes existed keeps its fraction; the reserve and step defaults apply.
        self.assertEqual(limits(1_000_000, warn_fraction=0.6)["final"], 600_000)
        self.assertEqual(limits(1_000_000, checkpoint_fraction=0)["step"], 0)


class ObserveTests(unittest.TestCase):
    def run_trace(self, trace, state=None, **policy):
        state = {} if state is None else state
        return [context.observe(state, used, limits(**policy)) for used in trace], state

    def test_checkpoints_count_growth_from_the_first_observation(self):
        results, state = self.run_trace([100_000, 250_000, 300_000, 300_000, 520_000])
        self.assertEqual(results, [None, None, ("checkpoint", 200_000), None, ("checkpoint", 220_000)])
        self.assertEqual((state["baseline"], state["final_sent"]), (520_000, False))

    def test_final_once_then_a_reminder_every_step(self):
        results, _ = self.run_trace([560_000, 780_000, 790_000, 979_000, 980_000])
        # 780K is both a step of growth and past the threshold: the final reminder replaces the checkpoint.
        self.assertEqual(results, [None, ("final", 780_000), None, None, ("checkpoint", 200_000)])
        self.assertEqual(self.run_trace([800_000])[0], [("final", 800_000)])  # a fork that starts past it

    def test_drop_without_a_compaction_event(self):
        # The baseline follows usage down; only a drop of a tenth of the ceiling below final re-arms.
        results, _ = self.run_trace([800_000, 700_000, 760_000, 900_000])
        self.assertEqual(results, [("final", 800_000), None, None, ("checkpoint", 200_000)])
        results, _ = self.run_trace([800_000, 640_000, 750_000])
        self.assertEqual(results, [("final", 800_000), None, ("final", 750_000)])

    def test_checkpoints_off_leaves_only_the_final_reminder(self):
        results, _ = self.run_trace([740_000, 760_000, 990_000, 640_000, 760_000], checkpoint_fraction=0)
        self.assertEqual(results, [None, ("final", 760_000), None, None, ("final", 760_000)])

    def test_replaced_context_starts_over(self):
        _, state = self.run_trace([800_000])
        state.update(last_usage={"used": 800_000}, told={"mode": "rhizome"})
        context.replaced(state)
        self.assertEqual(state, {"told": {"mode": "rhizome"}})
        # A compaction that lands just under the threshold still gets its own final reminder.
        self.assertEqual(self.run_trace([700_000, 750_000], state)[0], [None, ("final", 750_000)])

    def test_last_observed_at_ignores_duplicate_and_older_timestamps(self):
        state = {}
        lim = limits()
        self.assertEqual(context.observe(state, 100_000, lim, "2026-12-29T10:00:01Z"), None)
        self.assertEqual(context.observe(state, 310_000, lim, "2026-12-29T10:00:02.500Z"), ("checkpoint", 210_000))
        # Duplicate timestamp and older timestamps (including fractional-second / offset ISO strings) are ignored.
        self.assertIsNone(context.observe(state, 800_000, lim, "2026-12-29T10:00:02.500Z"))
        self.assertIsNone(context.observe(state, 800_000, lim, "2026-12-29T10:00:02Z"))
        self.assertIsNone(context.observe(state, 800_000, lim, "2026-12-29T19:00:02.100+09:00"))
        self.assertFalse(state["final_sent"])
        # Newer timestamp triggers normally.
        self.assertEqual(context.observe(state, 800_000, lim, "2026-12-29T19:00:03+09:00"), ("final", 800_000))
        self.assertTrue(state["final_sent"])

    def test_fresh_after_blocks_pre_compaction_tail(self):
        state = {"told": {"mode": "rhizome"}}
        lim = limits()
        context.observe(state, 800_000, lim, "2026-12-29T10:00:05.100Z")
        context.replaced(state, "2026-12-29T10:00:05.200Z")
        self.assertEqual(state, {"told": {"mode": "rhizome"}, "fresh_after": "2026-12-29T10:00:05.200Z"})
        self.assertIsNone(context.observe(state, 800_000, lim, "2026-12-29T10:00:05.100Z"))
        self.assertIsNone(context.observe(state, 800_000, lim, "2026-12-29T10:00:05.200Z"))
        self.assertNotIn("final_sent", state)
        self.assertEqual(context.observe(state, 760_000, lim, "2026-12-29T10:00:05.900Z"), ("final", 760_000))

    def test_threshold_change_rearms_final_sent_up_and_down(self):
        state = {}
        low = limits(600_000)   # final = 450_000
        high = limits(1_000_000)  # final = 750_000
        self.assertEqual(context.observe(state, 500_000, low), ("final", 500_000))
        self.assertTrue(state["final_sent"])
        # Raising the window above current usage clears final_sent so crossing 750K fires final again.
        self.assertIsNone(context.observe(state, 520_000, high))
        self.assertFalse(state["final_sent"])
        self.assertEqual(context.observe(state, 760_000, high), ("final", 760_000))
        self.assertTrue(state["final_sent"])
        # Lowering the threshold triggers final on the next observation past the tighter ceiling.
        tight = limits(1_000_000, warn_fraction=0.5)  # final = 500_000
        self.assertEqual(context.observe(state, 770_000, tight), ("final", 770_000))

    def test_fractional_precision_malformed_and_undated_after_fresh_after(self):
        state = {}
        lim = limits()
        # 19:00:00.1+09:00 == 10:00:00.100Z, which is OLDER than 10:00:00.200Z.
        context.observe(state, 100_000, lim, "2026-12-29T10:00:00.200Z")
        self.assertIsNone(context.observe(state, 800_000, lim, "2026-12-29T19:00:00.1+09:00"))
        # Malformed timestamp must not be stored or poison subsequent valid observations.
        context.observe(state, 150_000, lim, "unknown")
        self.assertEqual(state["last_observed_at"], "2026-12-29T10:00:00.200Z")
        self.assertEqual(context.observe(state, 800_000, lim, "2026-12-29T10:00:01Z"), ("final", 800_000))
        # Undated observations are suppressed behind a fresh_after compaction boundary.
        context.replaced(state, "2026-12-29T10:00:02Z")
        self.assertIsNone(context.observe(state, 800_000, lim, None))
        self.assertNotIn("final_sent", state)


if __name__ == "__main__":
    unittest.main()
