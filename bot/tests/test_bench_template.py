"""The benchmark and live smoke world must look like a real company repo, or their numbers measure something else."""
import json
import tempfile
import unittest
from pathlib import Path

from bot.bench import perf


class BenchTemplateTests(unittest.TestCase):
    def test_template_has_what_the_agent_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = perf.make_template(Path(tmp))
            for name in ("AGENTS.md", "policy.yaml", "aljal.toml", "skills/task/SKILL.md", "skills/meeting-notes/SKILL.md"):
                self.assertTrue((root / name).is_file(), name)

    def test_fake_card_field_is_in_the_schemas(self):
        field = perf._fake_messenger_class().card_field
        for name in ("task", "approval"):
            schema = json.loads((perf.REPO / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))
            self.assertIn(field, schema["properties"], name)


if __name__ == "__main__":
    unittest.main()
