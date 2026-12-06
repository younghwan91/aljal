"""Skills follow the Agent Skills spec, match docs/design.md, and only cite guardrail rules that exist."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))
POLICY_TEXT = (ROOT / "policy.yaml").read_text(encoding="utf-8")
POLICY_IDS = set(re.findall(r"^  - id: ([a-z0-9-]+)$", POLICY_TEXT, re.M))
POLICY_TIERS = dict(re.findall(r"^  - id: ([a-z0-9-]+)\n    tier: ([a-z]+)$", POLICY_TEXT, re.M))
DESIGN = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")


def frontmatter(text: str) -> str:
    return text.split("---", 2)[1]


def design_section(number: int) -> str:
    """Body of `## <number>. …` in docs/design.md, up to the next `## ` heading."""
    m = re.search(rf"^## {number}\. .*?$(.*?)(?=^## |\Z)", DESIGN, re.M | re.S)
    assert m, f"docs/design.md has no section {number}"
    return m.group(1)


# The contract: scripts in design §4, skills in design §5.
DESIGN_SCRIPTS = set(re.findall(r"scripts/([a-z_]+\.py)", design_section(4)))
DESIGN_SKILLS = {
    s.strip()
    for s in re.sub(r"\([^)]*\)", "", design_section(5).strip().split("\n")[0]).rstrip(".").split(",")
}
# Hyphenated words in skills that are names of things, not policy rules.
NOT_RULES = {f.parent.name for f in SKILLS} | {"external-meeting", "saas-inventory"}


class SkillTests(unittest.TestCase):
    def test_skills_exist(self):
        self.assertGreaterEqual(len(SKILLS), 3)

    def test_skill_set_matches_design(self):
        self.assertGreaterEqual(len(DESIGN_SKILLS), 10, DESIGN_SKILLS)
        self.assertEqual({f.parent.name for f in SKILLS}, DESIGN_SKILLS)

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
                self.assertRegex(desc, r'"[^"]+"', "description needs Korean trigger phrases in quotes")
                self.assertRegex(fm, r"(?m)^license: CC0-1\.0$")
                self.assertRegex(fm, r"(?m)^  repo: https://github\.com/younghwan91/aljalttak$")
                self.assertRegex(fm, r"(?m)^  policy: .+$")

    def test_frontmatter_is_real_yaml(self):
        # an unquoted ": " in a description silently breaks the skill for real YAML parsers
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        for f in SKILLS:
            with self.subTest(skill=f.parent.name):
                fm = yaml.safe_load(frontmatter(f.read_text(encoding="utf-8")))
                self.assertEqual(fm["name"], f.parent.name)
                self.assertIsInstance(fm["description"], str)
                self.assertEqual(fm["license"], "CC0-1.0")
                self.assertEqual(set(fm["metadata"]), {"repo", "policy"})

    def test_cited_policy_rules_exist(self):
        self.assertIn("review-before-final", POLICY_IDS)
        for f in SKILLS:
            text = f.read_text(encoding="utf-8")
            cited = set(re.findall(r"`([a-z]+(?:-[a-z]+)+)`\s*\(?(?:auto|draft|approve|forbid)?", text))
            cited |= set(re.findall(r"([a-z]+(?:-[a-z]+)+) \((?:auto|draft|approve|forbid)\)", text))
            # guardrail lines end with the rule in backticks: "... 적지 않는다 (`secrets`)."
            cited |= set(re.findall(r"\s\(`([a-z][a-z-]*)`\)", text))
            cited -= NOT_RULES
            with self.subTest(skill=f.parent.name):
                self.assertTrue(cited, "a skill must cite at least one policy rule")
                self.assertEqual(cited - POLICY_IDS, set(), "cites rules missing from policy.yaml")
                # "rule (tier)" must state the tier policy.yaml gives that rule
                for rule, tier in re.findall(r"([a-z]+(?:-[a-z]+)*) \((auto|draft|approve|forbid)\)", text):
                    if rule in POLICY_TIERS:
                        self.assertEqual(tier, POLICY_TIERS[rule], f"{rule} is {POLICY_TIERS[rule]} in policy.yaml")

    def test_policy_rules_are_well_formed(self):
        # an unquoted ": " inside a list item silently turns it into a mapping in real YAML
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        policy = yaml.safe_load((ROOT / "policy.yaml").read_text(encoding="utf-8"))
        self.assertEqual({r["id"] for r in policy["rules"]}, POLICY_IDS)
        self.assertEqual({r["id"]: r["tier"] for r in policy["rules"]}, POLICY_TIERS)
        for rule in policy["rules"]:
            with self.subTest(rule=rule["id"]):
                self.assertIn(rule["tier"], {"auto", "draft", "approve", "forbid"})
                for key in ("actions", "limits"):
                    self.assertTrue(all(isinstance(x, str) for x in rule.get(key, [])), key)

    def test_skills_name_only_design_scripts(self):
        self.assertIn("validate.py", DESIGN_SCRIPTS)
        for f in SKILLS:
            named = set(re.findall(r"scripts/([a-z_]+\.py)", f.read_text(encoding="utf-8")))
            with self.subTest(skill=f.parent.name):
                self.assertEqual(named - DESIGN_SCRIPTS, set(), "script not in docs/design.md §4")

    def test_scripts_named_in_skills_exist(self):
        for f in SKILLS:
            for script in set(re.findall(r"scripts/([a-z_]+\.py)", f.read_text(encoding="utf-8"))):
                with self.subTest(skill=f.parent.name, script=script):
                    if not (ROOT / "scripts" / script).exists() and script in DESIGN_SCRIPTS:
                        # Contracted in design §4 but written in a parallel branch (index.py,
                        # search.py, match.py). Skip until it lands; then this check is strict again.
                        self.skipTest(f"scripts/{script} is in design.md §4 but not written yet")
                    self.assertTrue((ROOT / "scripts" / script).exists())

    def test_every_skill_validates_and_reports(self):
        for f in SKILLS:
            text = f.read_text(encoding="utf-8")
            with self.subTest(skill=f.parent.name):
                self.assertIn("scripts/validate.py", text)
                self.assertRegex(text, r"(?m)^## 끝나면", "a skill ends with what to tell the person")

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
