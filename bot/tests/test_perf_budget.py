import json
import unittest

from bot.bench import perf


def results(**medians):
    return {"flows": {k: {"median": v, "max": v, "runs": 3} for k, v in medians.items()}, "rss_mb": 40}


BUDGETS = {"flows": {"a": {"max_seconds": 1.0}, "b": {"max_seconds": 0.3}}, "rss_mb": 100}


class BudgetTests(unittest.TestCase):
    def test_within_budget_passes(self):
        rows = perf.compare(results(a=0.5, b=0.3), BUDGETS)
        self.assertTrue(all(r["ok"] for r in rows))

    def test_over_budget_fails_and_is_named_in_the_table(self):
        rows = perf.compare(results(a=0.5, b=0.31), BUDGETS)
        self.assertEqual([r["name"] for r in rows if not r["ok"]], ["b"])
        self.assertIn("OVER BUDGET", perf.format_table(rows))

    def test_memory_over_budget_fails(self):
        res = results(a=0.1, b=0.1)
        res["rss_mb"] = 101
        self.assertEqual([r["name"] for r in perf.compare(res, BUDGETS) if not r["ok"]], ["rss_peak"])

    def test_a_budgeted_flow_that_did_not_run_fails(self):
        rows = perf.compare(results(a=0.1), BUDGETS)
        self.assertFalse(next(r for r in rows if r["name"] == "b")["ok"])

    def test_checked_in_budgets_cover_every_flow_and_hold_the_spec_targets(self):
        budgets = perf.load_budgets()
        self.assertEqual(set(budgets["flows"]), set(perf.FLOWS))
        self.assertLessEqual(budgets["flows"]["ack_receipt"]["max_seconds"], 1.0)   # spec: acknowledged within 1 s
        self.assertLessEqual(budgets["flows"]["l0_mywork"]["max_seconds"], 0.3)     # spec: L0 p50 0.3 s
        self.assertLessEqual(budgets["rss_mb"], 600)                                # spec: resident memory 600 MB
        json.dumps(budgets)


if __name__ == "__main__":
    unittest.main()
