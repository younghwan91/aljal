"""Role folders, the role schema, and the role loader (scripts/org.py)."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import org  # noqa: E402
import validate  # noqa: E402


class RoleTests(unittest.TestCase):
    def role(self, toml: str, name: str = "writer"):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        (root / "roles" / name).mkdir(parents=True)
        (root / "roles" / name / "role.toml").write_text(toml, encoding="utf-8")
        (root / "roles" / name / "role.md").write_text("# x\n", encoding="utf-8")
        return root

    def test_shipped_roles_load(self):
        lead = org.load_role(ROOT, "lead")
        self.assertEqual(lead["title"], "팀장")
        self.assertIn("team_note", lead["tools"])
        reviewer = org.load_role(ROOT, "reviewer")
        self.assertEqual(reviewer["memory"]["team_notes"], "read_only")
        self.assertEqual(lead["context"]["recent_turns"], 20)
        self.assertEqual(reviewer["context"]["recent_turns"], 20)
        self.assertEqual(lead["workspace"], "none")
        self.assertIn("누가 무엇을 정하나", lead["text"])

    def test_tools_required_and_known(self):
        base = 'title = "t"\nmodel = "m"\n'
        for extra in ("", "tools = []\n", 'tools = ["shell"]\n'):
            root = self.role(base + extra)
            with self.assertRaises(org.OrgError) as cm:
                org.load_role(root, "writer")
            self.assertIn("tools", str(cm.exception), extra)

    def test_lead_only_tools_refused_for_other_roles(self):
        root = self.role('title = "t"\nmodel = "m"\ntools = ["search", "assign"]\n')
        with self.assertRaises(org.OrgError) as cm:
            org.load_role(root, "writer")
        self.assertIn("assign", str(cm.exception))
        self.assertIn("lead", str(cm.exception))

    def test_unknown_key_and_bad_enum(self):
        base = 'title = "t"\nmodel = "m"\ntools = ["search"]\n'
        for extra in ('workspace = "docker"\n', 'colour = "red"\n'):
            errs = org.role_errors(
                __import__("tomllib").loads(base + extra), org.role_schema(ROOT), "writer"
            )
            self.assertEqual(len(errs), 1, errs)

    def test_missing_folder(self):
        with self.assertRaises(org.OrgError):
            org.load_role(ROOT, "nobody")

    def test_role_schema_is_not_a_document_type(self):
        self.assertNotIn("role", validate.load_schemas())


if __name__ == "__main__":
    unittest.main()
