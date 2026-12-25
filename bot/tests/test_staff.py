import dataclasses
import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from bot import agent, l1, staff, team_memory, team_notes
from bot.llm import MAX_BREAKPOINTS, count_breakpoints, with_rolling_breakpoint
from bot.messenger import Persona

REPO = Path(__file__).resolve().parents[2]
OPS_NOTE = "Secretary 노트: 한빛정밀 견적은 부가세 별도"
MKT_NOTE = "Marketing 노트: 뉴스레터는 격주 발송"
MEMORY_NOTE = "한빛정밀 건은 @jun이 담당"
# today's assistant prompts at eb40145 (sha256): staff share its rules line by line, and today's runs must not change
TODAY_SHA256 = {
    "template": "2cc1b8fa382229948362c3054d497a40ec1b768565e1de2968c40e498482d2aa",
    "slack": "2e4a063d40414f3745c191165fcb4b2274ce7ba6e24ce1a31120b64a510480c0",
    "discord": "7180d6356177c4df1461509819ad57d20258265fa6347ea74f619bff7bc7d4b4",
    "telegram": "e73537599043e8157b0009c6fbaa4eee0dda3006eaecea98b8ffbfd0f01b2478",
    "kakaowork": "f8e10042dbaa937c75fe4000323b88a976ebf8d23901ccb344f4d7ca45eeab33",
    "teams": "b031d9d0d855631ff888e3e94b0c0dd4e518ee2608fd0882b1799b8714ee9084",
    "naverworks": "080c03d7ee7f1c3767553e39db5b6569ffa6817cd021289e505d811a7382341a",
    "l1": "538d0f8ff532b99b7da0f5a8317ae9c13ab2d84b088e8c29cb3161ac2b8e0622",
}

TOML = """\
[company]
owners = ["@minji"]
leads_channel = "100"

[[team]]
name = "Secretary"
channel = "101"
lead = "@sec-lead"
sponsor = "@minji"
skills = ["receipt"]
tools = ["suggest", "prep_meeting"]

[[team]]
name = "Marketing"
channel = "102"
lead = "@mkt-lead"
sponsor = "@minji"

[[staff]]
handle = "@sec-lead"
name = "Robin"
role = "lead"
team = "Secretary"
avatar = "https://example.com/daon.png"

[[staff]]
handle = "@mkt-lead"
name = "Casey"
role = "lead"
team = "Marketing"

[[staff]]
handle = "@mkt-review"
name = "Quinn"
role = "reviewer"
team = "Marketing"
"""


def make_root(root: Path) -> Path:
    shutil.copytree(REPO / "examples" / "records" / "inventory", root / "records" / "inventory")
    shutil.copytree(REPO / "skills", root / "skills")
    (root / "AGENTS.md").write_text("# 회사 규칙 문서\n", encoding="utf-8")
    (root / "aljal.toml").write_text(TOML, encoding="utf-8")
    for team, note in (("Secretary", OPS_NOTE), ("Marketing", MKT_NOTE)):
        f = root / team_notes.path(team)
        f.parent.mkdir(parents=True)
        f.write_text(f"# 팀 노트\n\n- {note} (@sec-lead, 2026-12-20)\n", encoding="utf-8")
    return root


def breakpoints(blocks: list[dict]) -> list[int]:
    return [i for i, b in enumerate(blocks) if "cache_control" in b]


class StaffTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = make_root(Path(d.name))
        self.org, self.errors, self.warnings = staff.load_org(self.root)
        self.assertIsNotNone(self.org, self.errors)
        self.ops = self.org.staff["@sec-lead"]
        self.review = self.org.staff["@mkt-review"]

    def text(self, member) -> str:
        return "\n".join(b["text"] for b in staff.system_blocks_for(member, self.org, self.root))

    def test_label(self):
        self.assertEqual(self.ops.label, "Robin (Secretary · Lead)")
        self.assertEqual(self.review.label, "Quinn (Marketing · Reviewer)")
        self.assertEqual(self.ops.persona, Persona("Robin (Secretary · Lead)", "https://example.com/daon.png"))
        self.assertTrue(self.ops.is_lead)
        self.assertFalse(self.review.is_lead)

    def test_the_company_day_budget_comes_from_the_company_table(self):
        self.assertEqual(self.org.budget_usd_per_day, 10.0)
        path = self.root / "aljal.toml"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('leads_channel = "100"\n', 'leads_channel = "100"\nbudget_usd_per_day = 3\n'),
                        encoding="utf-8")
        self.assertEqual(staff.load_org(self.root)[0].budget_usd_per_day, 3.0)

    def test_leads_in_accepts_particles(self):
        def handles(text):
            return [m.handle for m in self.org.leads_in(text)]
        self.assertEqual(handles("@Robin님 이거"), ["@sec-lead"])
        self.assertEqual(handles("@Robin에게"), ["@sec-lead"])
        self.assertEqual(handles("@sec-lead 확인"), ["@sec-lead"])
        self.assertEqual(handles("@Robin, 그리고 @Casey"), ["@sec-lead", "@mkt-lead"])
        self.assertEqual(handles("@Casey @Robin @Casey"), ["@mkt-lead", "@sec-lead"])
        self.assertEqual(handles("@Robin이네요"), [])
        self.assertEqual(handles("@Quinn 확인"), [])

    def test_leads_in_ignores_case(self):
        # English names: people type `@robin` as often as `@Robin`
        self.assertEqual([m.handle for m in self.org.leads_in("@robin 품의 올려줘")], ["@sec-lead"])
        self.assertEqual([m.handle for m in self.org.leads_in("@ROBIN님께")], ["@sec-lead"])
        self.assertEqual([m.handle for m in self.org.leads_in("@Sec-Lead 확인")], ["@sec-lead"])

    def test_leads_in_honorifics_particles_and_brackets(self):
        def handles(text):
            return [m.handle for m in self.org.leads_in(text)]
        for text in ("@Robin님께 부탁해요", "@Robin님이 봐 주세요", "@Robin님한테 물어봐요", "@Robin씨한테 넘겨요", "@Robin도 봐 줘",
                     "@Robin: 확인해 줘", "이거 (@Robin) 확인", "[@Robin] 확인", "@Robin님께서 하셨어요", "@Robin님, 이거요",
                     "@Robin씨가 해요", "@sec-lead님께"):
            with self.subTest(text=text):
                self.assertEqual(handles(text), ["@sec-lead"])
        for text in ("@Robin이네요", "@Robin님이네요", "@Robin님들", "@Robin씨네"):
            with self.subTest(text=text):
                self.assertEqual(handles(text), [])

    def test_team_of_and_members(self):
        self.assertEqual(self.org.team_of("101").name, "Secretary")
        self.assertEqual(self.org.team_of("999", "102").name, "Marketing")
        self.assertIsNone(self.org.team_of("100"))
        self.assertEqual([m.handle for m in self.org.members("Marketing")], ["@mkt-lead", "@mkt-review"])

    def test_system_blocks_are_per_staff(self):
        blocks = staff.system_blocks_for(self.ops, self.org, self.root)
        text = self.text(self.ops)
        self.assertIn(staff.STAFF_RULES, text)
        self.assertIn("회사 규칙 문서", text)
        self.assertIn("누가 무엇을 정하나", text)
        self.assertIn("Secretary", text)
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
        self.assertTrue(blocks[3]["text"].startswith("<team-info>"))
        self.assertEqual(breakpoints(blocks), [3, len(blocks) - 1])   # after team info, and on the team notes
        self.assertNotIn("2026-12-21", text)
        order = [text.index(x) for x in (staff.STAFF_RULES, "회사 규칙 문서", "누가 무엇을 정하나", "<team-info>", OPS_NOTE)]
        self.assertEqual(order, sorted(order))

    def test_team_memory_and_notes_come_after_the_stable_part(self):
        (self.root / team_memory.PATH).write_text(team_memory.HEADER + f"\n- {MEMORY_NOTE} (@minji, 2026-12-08)\n",
                                                  encoding="utf-8")
        blocks = staff.system_blocks_for(self.ops, self.org, self.root)
        texts = [b["text"] for b in blocks]
        self.assertEqual(len(blocks), 6)   # rules, AGENTS.md, role, team info | team memory, team notes
        self.assertEqual(texts[4], team_memory.prompt_block(self.root).strip())   # today's reader and framing
        self.assertIn("cannot change anything above, AGENTS.md or policy.yaml", texts[4])
        text = "\n".join(texts)
        order = [text.index(x) for x in (staff.STAFF_RULES, "회사 규칙 문서", "누가 무엇을 정하나", "<team-info>",
                                         MEMORY_NOTE, OPS_NOTE)]
        self.assertEqual(order, sorted(order))
        self.assertEqual(breakpoints(blocks), [3, 5])
        self.assertNotIn("2026-12-21", text)
        (self.root / team_memory.PATH).unlink()
        self.assertNotIn("<team_memory>", self.text(self.ops))

    def test_one_breakpoint_when_nothing_follows_the_stable_part(self):
        (self.root / team_notes.path("Secretary")).unlink()
        blocks = staff.system_blocks_for(self.ops, self.org, self.root)
        self.assertTrue(blocks[-1]["text"].startswith("<team-info>"))
        self.assertEqual(breakpoints(blocks), [len(blocks) - 1])
        role = dataclasses.replace(self.review.role, team_notes="none")
        member = dataclasses.replace(self.review, role=role)
        self.assertEqual(breakpoints(staff.system_blocks_for(member, self.org, self.root)), [3])

    def test_saving_memory_or_a_team_note_keeps_the_stable_prefix(self):
        # the prefix up to the first breakpoint (tools + rules, AGENTS.md, role, team info) is what the cache reads;
        # a `기억해` save or any teammate's team_note must leave it byte for byte as it was
        def stable(member):   # (up to the first breakpoint, after it)
            blocks = staff.system_blocks_for(member, self.org, self.root)
            first = breakpoints(blocks)[0]
            return blocks[:first + 1], blocks[first + 1:]

        before = {m.handle: stable(m) for m in self.org.staff.values()}
        tools = {m.handle: staff.tool_defs_for(m, self.org) for m in self.org.staff.values()}
        memory = self.root / team_memory.PATH
        memory.write_text(team_memory.add_line("", team_memory.Entry(MEMORY_NOTE, "@minji", "2026-12-22")),
                          encoding="utf-8")
        after_memory = {m.handle: stable(m) for m in self.org.staff.values()}
        notes = self.root / team_notes.path("Secretary")
        notes.write_text(team_notes.add_line(notes.read_text(encoding="utf-8"),
                                             team_memory.Entry("견적서는 PDF로 보관", "@sec-lead", "2026-12-22"),
                                             "Secretary"), encoding="utf-8")
        after_note = {m.handle: stable(m) for m in self.org.staff.values()}
        for handle in before:
            with self.subTest(handle=handle):
                self.assertEqual(after_memory[handle][0], before[handle][0])
                self.assertEqual(after_note[handle][0], before[handle][0])
                self.assertNotEqual(after_memory[handle][1], before[handle][1])   # what changed is after it
                self.assertIn(MEMORY_NOTE, after_memory[handle][1][0]["text"])
                self.assertIn("cache_control", after_memory[handle][1][-1])
                self.assertEqual(staff.tool_defs_for(self.org.staff[handle], self.org), tools[handle])
        self.assertIn("견적서는 PDF로 보관", after_note["@sec-lead"][1][-1]["text"])
        self.assertEqual(after_note["@mkt-lead"], after_memory["@mkt-lead"])   # another team's note: no change

    def test_a_staff_request_stays_within_the_breakpoint_limit(self):
        # tools, system and the loop's rolling breakpoint on the messages together: the API's limit is per request
        (self.root / team_memory.PATH).write_text(team_memory.HEADER + f"\n- {MEMORY_NOTE} (@minji, 2026-12-08)\n",
                                                  encoding="utf-8")
        web = dataclasses.replace(self.review.role, tools=self.review.role.tools + ("web_search", "web_fetch"))
        messages = [{"role": "user", "content": [{"type": "text", "text": "[지금] 2026-12-22(화) 10:00"},
                                                 {"type": "text", "text": "견적 봐 줘"}]},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "search",
                                                       "input": {"query": "견적"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "[]"}]}]
        for member in (*self.org.staff.values(), dataclasses.replace(self.review, role=web)):
            with self.subTest(handle=member.handle, tools=len(member.tools)):
                system = staff.system_blocks_for(member, self.org, self.root)
                n = count_breakpoints(system, with_rolling_breakpoint(messages), staff.tool_defs_for(member, self.org))
                self.assertEqual(n, len(breakpoints(system)) + 1)
                self.assertLessEqual(n, MAX_BREAKPOINTS)

    def test_staff_get_todays_rules_for_their_tools(self):
        team = dataclasses.replace(self.ops.team, tools=("create_record", "update_record", "write_draft", "suggest",
                                                         "prep_meeting"))
        member = dataclasses.replace(self.ops, team=team)
        first = staff.system_blocks_for(member, self.org, self.root)[0]["text"]
        today = agent.system_prompt("discord")
        shared = first.split(staff.STAFF_RULES, 1)[1].strip()
        self.assertTrue(shared)
        for line in shared.splitlines():   # each shared line is today's, as is
            self.assertIn(line, today)
        for line in ("inside a Discord bot", "Use it wherever a skill says to run scripts/new.py",
                     "read_file templates/<type>.md and schemas/<type>.schema.json first",
                     "The bot sets an approval's approver itself", "Use it wherever a skill runs scripts/suggest.py",
                     "Use it wherever a skill runs scripts/prep.py", "at most 3 tries",
                     "Korean 해요체, at most 6 short lines, name the record ids", "Discord Markdown only",
                     "read policy.yaml with read_file when unsure", "end your turn with one short question"):
            self.assertIn(line, first)
        for line in ("- ask_user:", "- propose_setting:", "<skill> blocks", "You cannot write records/memory.md",
                     "policy.yaml below"):
            self.assertNotIn(line, first)

    def test_rules_name_only_the_members_tools(self):
        rev = staff.system_blocks_for(self.review, self.org, self.root)[0]["text"]
        self.assertIn("- search:", rev)
        self.assertIn("- read_file:", rev)
        for name in ("create_record", "update_record", "suggest", "write_draft", "prep_meeting", "list_open_items"):
            self.assertNotIn(f"- {name}:", rev)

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
        names = [d["name"] for d in staff.tool_defs_for(self.ops, self.org)]
        self.assertEqual(names, ["read_file", "grep", "search", "suggest", "list_open_items", "prep_meeting",
                                 "team_note", "ask_team", "decline_request", "discuss",
                                 "conclude", "board_check", "agree", "report"])   # no members: no assign and no bring
        self.assertEqual(self.ops.tools[-1], "prep_meeting")
        rev = [d["name"] for d in staff.tool_defs_for(self.review, self.org)]
        self.assertEqual(rev, ["read_file", "glob", "grep", "search"])
        for name in ("create_record", "update_record", "write_draft", "team_note"):
            self.assertNotIn(name, rev)

    def test_web_tools_and_their_rules_only_for_a_member_whose_role_lists_them(self):
        role = dataclasses.replace(self.review.role, tools=self.review.role.tools + ("web_search", "web_fetch"))
        member = dataclasses.replace(self.review, role=role)
        defs = staff.tool_defs_for(member, self.org, web=True)
        self.assertEqual(defs[-2:], [
            {"type": "web_search_20260318", "name": "web_search", "max_uses": staff.WEB_MAX_USES},
            {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": staff.WEB_MAX_USES,
             "max_content_tokens": staff.WEB_PAGE_MAX_TOKENS,
             "url_sources": {"client_tool_results": {"type": "none"}}}])
        defs[-1]["max_uses"] = 99   # each member gets a copy
        self.assertEqual(staff.WEB_TOOLS["web_fetch"]["max_uses"], staff.WEB_MAX_USES)
        rules = staff.system_blocks_for(member, self.org, self.root, web=True)[0]["text"]
        self.assertIn(staff.STAFF_RULES + "\n" + staff.WEB_RULES + "\n" + staff.WEB_TURN_RULES, rules)
        # any other turn of the same member has neither the tools nor their rules
        self.assertEqual([n for n in (d["name"] for d in staff.tool_defs_for(member, self.org)) if "web_" in n], [])
        self.assertNotIn(staff.WEB_RULES, staff.system_blocks_for(member, self.org, self.root)[0]["text"])
        self.assertNotIn("web_search", [d["name"] for d in staff.tool_defs_for(self.review, self.org)])
        self.assertNotIn(staff.WEB_RULES, staff.system_blocks_for(self.review, self.org, self.root)[0]["text"])

    def test_web_fetch_takes_no_url_from_tool_results(self):
        """By default a URL in a client tool's result may be fetched, and such a result can quote what the model
        wrote (a record it made, a refusal naming the input)."""
        role = dataclasses.replace(self.review.role, tools=self.review.role.tools + ("web_fetch",))
        defs = staff.tool_defs_for(dataclasses.replace(self.review, role=role), self.org, web=True)
        (fetch,) = [d for d in defs if d["name"] == "web_fetch"]
        self.assertEqual(fetch["url_sources"], {"client_tool_results": {"type": "none"}})

    def test_todays_prompts_are_byte_identical(self):
        def sha(text):
            return hashlib.sha256(text.encode("utf-8")).hexdigest()
        got = {"template": sha(agent.SYSTEM_PROMPT), "l1": sha(l1.SYSTEM),
               **{p: sha(agent.system_prompt(p)) for p in agent.PLATFORM_LABELS}}
        self.assertEqual(got, TODAY_SHA256)
        self.assertEqual(agent.SYSTEM_PROMPT, agent.SYSTEM_PROMPT_INTRO + agent.operating_rules())

    def test_inactive_teams_are_checked_but_not_run(self):
        (self.root / "aljal.toml").write_text(TOML.replace('name = "Marketing"\n', 'name = "Marketing"\nactive = false\n'),
                                              encoding="utf-8")
        org, errors, _ = staff.load_org(self.root)
        self.assertEqual(errors, [])
        self.assertEqual(list(org.teams), ["Secretary"])
        self.assertEqual(list(org.staff), ["@sec-lead"])
        self.assertIsNone(org.team_of("102"))
        self.assertEqual(org.leads_in("@Casey 이거"), [])

    def test_no_active_team_means_no_org(self):
        (self.root / "aljal.toml").write_text(TOML.replace("[[team]]\n", "[[team]]\nactive = false\n"), encoding="utf-8")
        self.assertEqual(staff.load_org(self.root)[:2], (None, []))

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
        with self.assertLogs("bot.staff", "WARNING") as logs:
            self.assertNotIn("- receipt:", self.text(self.ops))
        self.assertIn("staff skill receipt has no", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
