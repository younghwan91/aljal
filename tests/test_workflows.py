"""What .github/workflows runs where: a company's copy of this template gets the files too, and there only the check
of its records and the digest may run (its own bot's commits are not the kit's, and its Actions minutes cost money)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KIT = "github.repository == 'younghwan91/aljal'"


class WorkflowTests(unittest.TestCase):
    def jobs(self, name: str) -> dict:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))["jobs"]

    def test_a_company_copy_only_checks_its_records(self):
        jobs = {**self.jobs("commit-identity.yml"), **self.jobs("validate.yml")}
        steps = jobs.pop("validate")["steps"]
        for name, job in jobs.items():
            with self.subTest(job=name):
                self.assertIn(KIT, job.get("if", ""))
        self.assertEqual([s["run"] for s in steps if "run" in s and "if" not in s], ["python3 scripts/validate.py"])
        self.assertEqual({s["if"] for s in steps if "if" in s}, {KIT})

    def test_the_required_bot_check_reports_when_what_it_needs_failed(self):
        bot = self.jobs("validate.yml")["bot"]   # skipped, it would count as passed
        self.assertTrue(re.match(r"always\(\) && ", bot["if"]), bot["if"])
        self.assertEqual(bot["needs"], ["bot-tests", "image"])
        self.assertIn('= "success success"', bot["steps"][0]["run"])


if __name__ == "__main__":
    unittest.main()
