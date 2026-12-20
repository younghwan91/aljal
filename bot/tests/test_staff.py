import shutil
import tempfile
import unittest
from pathlib import Path

from bot import agent, staff, team_notes
from bot.messenger import Persona

REPO = Path(__file__).resolve().parents[2]
OPS_NOTE = "경영지원팀 노트: 한빛정밀 견적은 부가세 별도"
MKT_NOTE = "마케팅팀 노트: 뉴스레터는 격주 발송"

TOML = """\
[company]
owners = ["@minji"]
leads_channel = "100"

[[team]]
name = "경영지원팀"
channel = "101"
lead = "@ops-lead"
sponsor = "@minji"
skills = ["receipt"]
tools = ["suggest", "prep_meeting"]

[[team]]
name = "마케팅팀"
channel = "102"
lead = "@mkt-lead"
sponsor = "@minji"

[[staff]]
handle = "@ops-lead"
name = "다온"
role = "lead"
team = "경영지원팀"
avatar = "https://example.com/daon.png"

[[staff]]
handle = "@mkt-lead"
name = "가람"
role = "lead"
team = "마케팅팀"

[[staff]]
handle = "@mkt-review"
name = "온유"
role = "reviewer"
team = "마케팅팀"
"""


def make_root(root: Path) -> Path:
    shutil.copytree(REPO / "examples" / "records" / "inventory", root / "records" / "inventory")
    shutil.copytree(REPO / "skills", root / "skills")
    (root / "AGENTS.md").write_text("# 회사 규칙 문서\n", encoding="utf-8")
    (root / "aljal.toml").write_text(TOML, encoding="utf-8")
    for team, note in (("경영지원팀", OPS_NOTE), ("마케팅팀", MKT_NOTE)):
        f = root / team_notes.path(team)
        f.parent.mkdir(parents=True)
        f.write_text(f"# 팀 노트\n\n- {note} (@ops-lead, 2026-12-20)\n", encoding="utf-8")
    return root


class StaffTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = make_root(Path(d.name))
        self.org, self.errors, self.warnings = staff.load_org(self.root)
        self.assertIsNotNone(self.org, self.errors)
        self.ops = self.org.staff["@ops-lead"]
        self.review = self.org.staff["@mkt-review"]

    def text(self, member) -> str:
        return "\n".join(b["text"] for b in staff.system_blocks_for(member, self.org, self.root))

    def test_label(self):
        self.assertEqual(self.ops.label, "다온 (경영지원팀장)")
        self.assertEqual(self.review.label, "온유 (마케팅팀 · 검토자)")
        self.assertEqual(self.ops.persona, Persona("다온 (경영지원팀장)", "https://example.com/daon.png"))
        self.assertTrue(self.ops.is_lead)
        self.assertFalse(self.review.is_lead)

    def test_leads_in_accepts_particles(self):
        def handles(text):
            return [m.handle for m in self.org.leads_in(text)]
        self.assertEqual(handles("@다온님 이거"), ["@ops-lead"])
        self.assertEqual(handles("@다온에게"), ["@ops-lead"])
        self.assertEqual(handles("@ops-lead 확인"), ["@ops-lead"])
        self.assertEqual(handles("@다온, 그리고 @가람"), ["@ops-lead", "@mkt-lead"])
        self.assertEqual(handles("@가람 @다온 @가람"), ["@mkt-lead", "@ops-lead"])
        self.assertEqual(handles("@다온이네요"), [])
        self.assertEqual(handles("@온유 확인"), [])

    def test_team_of_and_members(self):
        self.assertEqual(self.org.team_of("101").name, "경영지원팀")
        self.assertEqual(self.org.team_of("999", "102").name, "마케팅팀")
        self.assertIsNone(self.org.team_of("100"))
        self.assertEqual([m.handle for m in self.org.members("마케팅팀")], ["@mkt-lead", "@mkt-review"])

    def test_system_blocks_are_per_staff(self):
        blocks = staff.system_blocks_for(self.ops, self.org, self.root)
        text = self.text(self.ops)
        self.assertIn(staff.STAFF_RULES, text)
        self.assertIn("회사 규칙 문서", text)
        self.assertIn("누가 무엇을 정하나", text)
        self.assertIn("경영지원팀", text)
        self.assertIn(OPS_NOTE, text)
        self.assertIn("- receipt: 영수증·카드전표", text)
        self.assertNotIn(MKT_NOTE, text)
        self.assertNotIn("받은 체크리스트의 항목만 판정한다", text)
        self.assertNotIn("## 끝나면 보고", text)
        body = (self.root / "skills" / "receipt" / "SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)[1]
        heading = next(l for l in body.splitlines() if l.startswith("## "))
        self.assertIn(heading, body)
        for b in blocks:
            self.assertNotIn(heading, b["text"])
        self.assertEqual([i for i, b in enumerate(blocks) if "cache_control" in b], [len(blocks) - 1])
        self.assertNotIn("2026-12-21", text)
        order = [text.index(x) for x in (staff.STAFF_RULES, "회사 규칙 문서", "누가 무엇을 정하나", "<team-info>", OPS_NOTE)]
        self.assertEqual(order, sorted(order))

    def test_reviewer_blocks(self):
        text = self.text(self.review)
        self.assertIn("받은 체크리스트의 항목만 판정한다", text)
        self.assertIn(MKT_NOTE, text)   # read_only still reads
        self.assertNotIn("누가 무엇을 정하나", text)
        self.assertNotIn(OPS_NOTE, text)

    def test_notes_none_means_no_notes_block(self):
        role = self.review.role.__class__(**{**self.review.role.__dict__, "team_notes": "none"})
        member = staff.Staff(self.review.handle, self.review.name, role, self.review.team)
        self.assertNotIn(MKT_NOTE, self.text(member))

    def test_tools_are_the_allowlist(self):
        names = [d["name"] for d in staff.tool_defs_for(self.ops)]
        self.assertEqual(names, ["read_file", "glob", "grep", "search", "suggest", "list_open_items", "prep_meeting",
                                 "team_note"])
        self.assertEqual(self.ops.tools[-1], "prep_meeting")
        rev = [d["name"] for d in staff.tool_defs_for(self.review)]
        self.assertEqual(rev, ["read_file", "glob", "grep", "search"])
        for name in ("create_record", "update_record", "write_draft", "team_note"):
            self.assertNotIn(name, rev)

    def test_no_team_means_no_org(self):
        self.assertEqual(staff.load_org(REPO), (None, [], []))

    def test_bad_config_never_raises(self):
        for toml in ('[[team]]\nname = "x"\nbudget_usd_per_day = "x"\n', "[[team]\n", '[[team]]\nname = "../x"\n',
                     'company = "x"\n[[team]]\nname = "x"\n', '[company]\nowners = "abc"\n[[team]]\nname = "x"\n',
                     '[company]\nleads_channel = 5\n[[team]]\nname = "x"\n'):
            (self.root / "aljal.toml").write_text(toml, encoding="utf-8")
            org, errors, _ = staff.load_org(self.root)
            self.assertIsNone(org)
            self.assertTrue(errors, toml)

    def test_missing_skill_is_skipped(self):
        shutil.rmtree(self.root / "skills" / "receipt")
        self.assertNotIn("- receipt:", self.text(self.ops))


if __name__ == "__main__":
    unittest.main()
