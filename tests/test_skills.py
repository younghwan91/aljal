"""Skills follow the Agent Skills spec and only cite guardrail rules that exist."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))
POLICY_IDS = set(re.findall(r"^  - id: ([a-z0-9-]+)$", (ROOT / "policy.yaml").read_text(encoding="utf-8"), re.M))


def frontmatter(text: str) -> str:
    return text.split("---", 2)[1]


class SkillTests(unittest.TestCase):
    def test_skills_exist(self):
        self.assertGreaterEqual(len(SKILLS), 3)

    def test_spec_fields(self):
        for f in SKILLS:
            fm = frontmatter(f.read_text(encoding="utf-8"))
            with self.subTest(skill=f.parent.name):
                name = re.search(r"^name: (.+)$", fm, re.M).group(1).strip()
                self.assertEqual(name, f.parent.name, "name must equal the folder name")
                self.assertRegex(name, r"^[a-z0-9]+(-[a-z0-9]+)*$")
                self.assertLessEqual(len(name), 64)
                desc = re.search(r"^description: (.+)$", fm, re.M).group(1).strip()
                self.assertTrue(0 < len(desc) <= 1024, len(desc))

    def test_cited_policy_rules_exist(self):
        self.assertIn("review-before-final", POLICY_IDS)
        for f in SKILLS:
            text = f.read_text(encoding="utf-8")
            cited = set(re.findall(r"`([a-z]+(?:-[a-z]+)+)`\s*\(?(?:auto|draft|approve|forbid)?", text))
            cited |= set(re.findall(r"([a-z]+(?:-[a-z]+)+) \((?:auto|draft|approve|forbid)\)", text))
            cited = {c for c in cited if c not in {"meeting-notes", "decision-record",
                                                   "external-meeting", "saas-inventory"}}
            with self.subTest(skill=f.parent.name):
                self.assertTrue(cited, "a skill must cite at least one policy rule")
                self.assertEqual(cited - POLICY_IDS, set(), "cites rules missing from policy.yaml")

    def test_policy_rules_are_well_formed(self):
        # an unquoted ": " inside a list item silently turns it into a mapping in real YAML
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        policy = yaml.safe_load((ROOT / "policy.yaml").read_text(encoding="utf-8"))
        self.assertEqual({r["id"] for r in policy["rules"]}, POLICY_IDS)
        for rule in policy["rules"]:
            with self.subTest(rule=rule["id"]):
                self.assertIn(rule["tier"], {"auto", "draft", "approve", "forbid"})
                for key in ("actions", "limits"):
                    self.assertTrue(all(isinstance(x, str) for x in rule.get(key, [])), key)

    def test_scripts_named_in_skills_exist(self):
        for f in SKILLS:
            for script in set(re.findall(r"scripts/([a-z_]+\.py)", f.read_text(encoding="utf-8"))):
                with self.subTest(skill=f.parent.name, script=script):
                    self.assertTrue((ROOT / "scripts" / script).exists())

    def test_plugin_manifests(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], market["plugins"][0]["name"])
        self.assertRegex(plugin["version"], r"^\d+\.\d+\.\d+$")

    def test_agents_dir_points_to_skills(self):
        link = ROOT / ".agents" / "skills"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (ROOT / "skills").resolve())


if __name__ == "__main__":
    unittest.main()
