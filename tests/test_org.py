"""Role folders, the role schema, and the role loader (scripts/org.py)."""
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import config  # noqa: E402
import org  # noqa: E402
import validate  # noqa: E402

EXAMPLES = ROOT / "examples"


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
        self.assertEqual(lead["title"], "Lead")
        self.assertIn("team_note", lead["tools"])
        reviewer = org.load_role(ROOT, "reviewer")
        self.assertEqual(reviewer["memory"]["team_notes"], "read_only")
        self.assertEqual(lead["context"]["recent_turns"], 20)
        self.assertEqual(reviewer["context"]["recent_turns"], 20)
        self.assertEqual(lead["workspace"], "none")
        self.assertIn("누가 무엇을 정하나", lead["text"])

    def test_every_shipped_role_loads_with_a_job_description(self):
        # the tech-company org in examples/aljal.toml uses every shipped role; each needs a title, a role.md and
        # skills that exist (a missing skill is only logged at run time)
        names = sorted(p.name for p in (ROOT / "roles").iterdir() if p.is_dir())
        titles = {name: org.load_role(ROOT, name) for name in names}
        self.assertEqual({n: r["title"] for n, r in titles.items()}, {
            "account-manager": "Account Manager", "designer": "Designer", "engineer": "Engineer", "lead": "Lead",
            "marketer": "Marketer", "product-manager": "Product Manager", "researcher": "Researcher",
            "reviewer": "Reviewer", "sre": "SRE", "support-agent": "Support Agent"})
        skills = {p.name for p in (ROOT / "skills").iterdir() if p.is_dir()}
        for name, role in titles.items():
            with self.subTest(role=name):
                self.assertTrue(role["text"].startswith("# "), name)
                self.assertFalse(set(role["tools"]) & set(org.LEAD_ONLY) and name != "lead", name)
                self.assertLessEqual(set(role["skills"]), skills, name)
        used = {m["role"] for m in org.load(config.load(EXAMPLES / "aljal.toml"), EXAMPLES)["staff"]}
        self.assertEqual(used, set(names))   # no role folder ships unused
        # the web tools (policy web-research) go only to the roles whose job is looking outside the company
        web = {n for n, r in titles.items() if {"web_search", "web_fetch"} & set(r["tools"])}
        self.assertEqual(web, {"researcher", "marketer", "account-manager"})
        for name in web:
            with self.subTest(role=name):
                self.assertLessEqual({"web_search", "web_fetch"}, set(titles[name]["tools"]))
                self.assertIn("검색어", titles[name]["text"])   # the job description says what a query may hold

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

    def test_only_a_lead_brings_a_member_into_a_discussion(self):
        root = self.role('title = "t"\nmodel = "m"\ntools = ["search", "bring"]\n')
        with self.assertRaises(org.OrgError) as cm:
            org.load_role(root, "writer")
        self.assertIn("bring", str(cm.exception))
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




class OrgTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        shutil.copytree(EXAMPLES / "records", self.root / "records")

    BASE = '[company]\nowners = ["@minji"]\nleads_channel = "1"\n'

    def team(self, name="Secretary", lead="@sec-lead", extra=""):
        return (f'[[team]]\nname = "{name}"\nchannel = "2"\nlead = "{lead}"\nsponsor = "@minji"\n'
                f'tools = ["suggest"]\n{extra}\n')

    def staff(self, handle="@sec-lead", role="lead", team="Secretary", extra=""):
        return f'[[staff]]\nhandle = "{handle}"\nname = "Robin"\nrole = "{role}"\nteam = "{team}"\n{extra}\n'

    def run_check(self, toml):
        (self.root / "aljal.toml").write_text(toml, encoding="utf-8")
        o = org.load(config.load(self.root / "aljal.toml"), self.root)
        return org.check(o, org.people(self.root))

    def assertError(self, toml, key):
        errs, _ = self.run_check(toml)
        self.assertTrue(any(key in e for e in errs), (key, errs))

    def test_example_org_is_valid(self):
        o = org.load(config.load(EXAMPLES / "aljal.toml"), EXAMPLES)
        self.assertEqual(org.check(o, org.people(EXAMPLES)), ([], []))
        self.assertEqual([(t["name"], t["active"]) for t in o["teams"]], [
            ("Secretary", True), ("Product", False), ("Dev", False), ("Infra", False), ("Marketing", False),
            ("Sales", False), ("Support", False)])
        self.assertEqual([(m["name"], m["role"], m["team"]) for m in o["staff"]], [
            ("aljal", "lead", "Secretary"),
            ("Taylor", "lead", "Product"), ("Nora", "product-manager", "Product"), ("Iris", "designer", "Product"),
            ("Vera", "researcher", "Product"),
            ("Jordan", "lead", "Dev"), ("Alex", "engineer", "Dev"), ("Ben", "engineer", "Dev"),
            ("Sam", "reviewer", "Dev"),
            ("Owen", "lead", "Infra"), ("Kai", "sre", "Infra"),
            ("Casey", "lead", "Marketing"), ("Mika", "marketer", "Marketing"), ("Quinn", "reviewer", "Marketing"),
            ("Leo", "lead", "Sales"), ("Ella", "account-manager", "Sales"),
            ("Zoe", "lead", "Support"), ("Finn", "support-agent", "Support")])
        self.assertEqual(len({t["channel"] for t in o["teams"]} | {o["leads_channel"]}), 8)   # no channel shared
        self.assertEqual(o["teams"][0]["lead"], "@sec-lead")
        self.assertEqual(o["teams"][0]["budget_usd_per_day"], 5.0)
        self.assertEqual(o["teams"][0]["budget_usd_per_project"], 10.0)
        self.assertEqual(o["budget_usd_per_day"], 10.0)
        self.assertEqual(o["staff"][0]["avatar"], "")

    def test_shipped_team_block_uncommented_is_the_example(self):
        """aljal.toml says to uncomment its team block: done for the first team, it must check clean and be
        examples/aljal.toml (so [company] keys never land in the table above them)."""
        lines = (ROOT / "aljal.toml").read_text(encoding="utf-8").splitlines(keepends=True)
        start = next(i for i, line in enumerate(lines) if line.startswith("## --- AI 팀"))
        stop = len(lines)   # the whole team section: teams that start off carry `active = false`
        toml_line = re.compile(r"^# (\[|[a-z_]+ = )")
        on = lines[:start] + [line[2:] if toml_line.match(line) else line for line in lines[start:stop]] + lines[stop:]
        (self.root / "aljal.toml").write_text("".join(on), encoding="utf-8")
        cfg = config.load(self.root / "aljal.toml")
        o = org.load(cfg, self.root)
        self.assertEqual(org.check(o, org.people(self.root)), ([], []))
        example = (EXAMPLES / "aljal.toml").read_text(encoding="utf-8")
        self.assertEqual("".join(on).split("\n[company]\n", 1)[1].replace("\n## ", "\n# "), example.split("\n[company]\n", 1)[1])
        ex = config.load(EXAMPLES / "aljal.toml")
        for key in ("company", "team", "staff"):
            self.assertEqual(cfg[key], ex[key], key)
        self.assertEqual(cfg["expense_rules"], config.DEFAULTS["expense_rules"])

    def test_team_channels_must_be_discord_ids(self):
        """A channel name where an id belongs matched no message: the bot said nothing."""
        t, s = self.team(), self.staff()
        self.assertError(self.BASE + t.replace('channel = "2"', 'channel = "#secretary"') + s, "Secretary channel")
        self.assertError(self.BASE + t.replace('channel = "2"\n', "") + s, "Secretary channel")
        self.assertError(self.BASE.replace('leads_channel = "1"', 'leads_channel = "#leads"') + t + s, "leads_channel")
        off = self.team(extra="active = false").replace('channel = "2"\n', "")
        self.assertEqual(self.run_check(self.BASE + off + s), ([], []))   # a team that is off may wait for its channel

    def test_uncommenting_every_line_of_the_team_block_gives_toml(self):
        """"주석을 모두 풀고": removing one `# ` from each line of the block must not turn its prose into TOML."""
        lines = (ROOT / "aljal.toml").read_text(encoding="utf-8").splitlines(keepends=True)
        start = next(i for i, line in enumerate(lines) if "AI 팀 (팀 모드)" in line)
        on = lines[:start] + [line.removeprefix("# ") for line in lines[start:]]
        (self.root / "aljal.toml").write_text("".join(on), encoding="utf-8")
        cfg = config.load(self.root / "aljal.toml")
        self.assertEqual(cfg["staff"], config.load(EXAMPLES / "aljal.toml")["staff"])

    def test_label(self):
        self.assertEqual(org.label("Robin", "Secretary", "lead", "Lead"), "Robin (Secretary · Lead)")
        self.assertEqual(org.label("Mika", "Marketing", "marketer", "Marketer"), "Mika (Marketing · Marketer)")
        self.assertEqual(org.label("다온", "비서팀", "lead", "팀장"), "다온 (비서팀 · 팀장)")   # any language, one format

    def test_people(self):
        p = org.people(EXAMPLES)
        self.assertEqual(p["@minji"], "재직")
        self.assertEqual(p["@dohyun"], "입사 예정")
        self.assertEqual(org.people(self.root / "nowhere"), {})

    def test_good_config_has_no_problems(self):
        self.assertEqual(self.run_check(self.BASE + self.team() + self.staff()), ([], []))

    def test_errors(self):
        b, t, s = self.BASE, self.team(), self.staff()
        self.assertError(b + t, "lead")
        self.assertError(b + t + self.staff(team="Marketing"), "team")
        self.assertError(b + t + s + self.staff("@ops-2", "lead"), "lead")
        self.assertError(b + t + self.staff("@minji"), "handle")
        self.assertError(b + t + s + self.staff(role="reviewer"), "handle")
        self.assertError(b + t + self.staff(role="reviewer"), "has role 'reviewer', not 'lead'")
        self.assertError(b + t + self.staff(role="reviewer"), "no staff member with role 'lead'")
        self.assertError(b + t + self.staff(role="nobody"), "role")
        self.assertError(b + t + s + self.staff("@x", "reviewer", "없는팀"), "team")
        self.assertError(b.replace('"@minji"', '"@dohyun"') + t.replace("@minji", "@dohyun") + s, "owners")
        self.assertError(b + t.replace('sponsor = "@minji"', 'sponsor = "@jun"') + s, "sponsor")
        self.assertError(b + self.team(extra='') .replace('["suggest"]', '["suggest", "shell"]') + s, "tools")
        self.assertError(b + t + s.replace('team = "Secretary"', 'team = "Secretary"\navatar = "a.png"'), "avatar")
        self.assertError(b.replace('leads_channel = "1"', 'leads_channel = ""') + t + s, "leads_channel")
        self.assertError(b + t.replace('tools = ["suggest"]', 'skills = ["nope"]') + s, "skills")
        for name in ('""', '" "'):   # an empty name would make every "@님" address the lead
            self.assertError(b + t + s.replace('name = "Robin"', f"name = {name}"), "[[staff]] @sec-lead name")

    def test_warnings(self):
        b = self.BASE + self.team() + self.staff()
        members = "".join(self.staff(f"@m{i}", "reviewer") for i in range(4))
        errs, warns = self.run_check(b + members)
        self.assertEqual(errs, [])
        self.assertTrue(any("3" in w for w in warns), warns)
        teams = "".join(self.team(f"팀{i}", f"@l{i}") + self.staff(f"@l{i}", "lead", f"팀{i}") for i in range(6))
        errs, warns = self.run_check(self.BASE + teams)
        self.assertEqual(errs, [])
        self.assertTrue(any("5" in w and "@minji" in w for w in warns), warns)

    def test_one_channel_for_the_leads_and_a_team_is_warned_about(self):
        shared = self.BASE.replace('leads_channel = "1"', 'leads_channel = "2"') + self.team() + self.staff()
        errs, (warn,) = self.run_check(shared)
        self.assertEqual(errs, [])
        self.assertIn("company.leads_channel", warn)
        self.assertIn("team Secretary", warn)
        self.assertEqual(self.run_check(shared.replace('channel = "2"\nlead =', 'channel = "2"\nactive = false\nlead =')),
                         ([], []))   # a team that is off reads nothing there

    def test_a_day_budget_no_turn_fits_in_is_warned_about(self):
        def warned(company="", team=""):
            errs, warns = self.run_check(self.BASE + company + self.team(extra=team) + self.staff())
            self.assertEqual(errs, [])
            return warns
        (company,) = warned("budget_usd_per_day = 0.1\n")
        self.assertIn("company.budget_usd_per_day: $0.10", company)
        (team,) = warned(team="budget_usd_per_day = 0")
        self.assertIn("[[team]] Secretary budget_usd_per_day: $0.00", team)
        self.assertEqual(warned("budget_usd_per_day = 0.12\n"), [])
        self.assertEqual(warned("budget_usd_per_day = 0\n", "active = false"), [])

    def test_a_lead_that_cannot_discuss_is_warned_about_only_with_another_team(self):
        def company(teams, tools):
            names = [f"T{i}" for i in range(teams)]
            return {"owners": ["@minji"], "leads_channel": "1", "errors": [],
                    "teams": [{"name": n, "lead": f"@{n}", "sponsor": "@minji", "channel": "2", "tools": [], "skills": [],
                               "budget_usd_per_day": 5.0, "budget_usd_per_project": 10.0} for n in names],
                    "staff": [{"handle": f"@{n}", "name": n, "role": "lead", "team": n, "avatar": ""} for n in names],
                    "roles": {"lead": {"name": "lead", "title": "팀장", "tools": tools}}}

        def warned(teams, tools):
            errs, warns = org.check(company(teams, tools), {"@minji": "재직"})
            self.assertEqual(errs, [])
            return [w for w in warns if "discussion" in w]

        self.assertEqual(len(warned(2, ["ask_team"])), 2)
        self.assertEqual(len(warned(2, ["ask_team", "discuss"])), 2)   # it could open one and never close it
        self.assertEqual(warned(2, ["ask_team", "discuss", "conclude"]), [])
        self.assertEqual(warned(1, []), [])

    def test_too_many_tools_warning(self):
        o = {"owners": ["@minji"], "leads_channel": "1", "errors": [],
             "teams": [{"name": "T", "lead": "@l", "sponsor": "@minji", "channel": "2", "tools": [], "skills": [],
                        "budget_usd_per_day": 5.0, "budget_usd_per_project": 10.0}],
             "staff": [{"handle": "@l", "name": "n", "role": "lead", "team": "T", "avatar": ""}],
             "roles": {"lead": {"name": "lead", "title": "팀장", "tools": [f"t{i}" for i in range(21)]}}}
        errs, warns = org.check(o, {"@minji": "재직"})
        self.assertEqual(errs, [])
        self.assertTrue(any("20" in w for w in warns), warns)

    def test_wrong_types_are_errors_not_crashes(self):
        b, s = self.BASE, self.staff()
        for extra, key in (('budget_usd_per_day = "x"', "budget_usd_per_day"), ("budget_usd_per_project = true", "budget_usd_per_project"),
                           ('skills = "abc"', "skills"), ("tools = 5", "tools"), ("skills = [1]", "skills")):
            toml = b + self.team(extra=extra).replace('tools = ["suggest"]\n', "" if extra.startswith("tools") else 'tools = ["suggest"]\n') + s
            self.assertError(toml, key)

    def test_bad_company_table_is_an_error(self):
        t, s = self.team(), self.staff()
        for company, key in (('company = "x"\n', "company"), ('[company]\nowners = "abc"\nleads_channel = "1"\n', "owners"),
                             ('[company]\nowners = [1]\nleads_channel = "1"\n', "owners"),
                             ('[company]\nowners = ["@minji"]\nleads_channel = 5\n', "leads_channel"),
                             (self.BASE + 'budget_usd_per_day = "x"\n', "company.budget_usd_per_day"),
                             (self.BASE + "budget_usd_per_day = -1\n", "company.budget_usd_per_day")):
            (self.root / "aljal.toml").write_text(company + t + s, encoding="utf-8")
            o = org.load(config.load(self.root / "aljal.toml"), self.root)
            self.assertTrue(any(key in e for e in o["errors"]), (company, o["errors"]))

    def test_active_defaults_on_and_must_be_true_or_false(self):
        errs, _ = self.run_check(self.BASE + self.team() + self.staff())
        self.assertEqual(errs, [])
        o = org.load(config.load(self.root / "aljal.toml"), self.root)
        self.assertTrue(o["teams"][0]["active"])
        self.assertError(self.BASE + self.team(extra='active = "no"') + self.staff(), "active")

    def test_an_inactive_team_is_still_checked(self):
        # a template team that is off must still be one a person can turn on
        self.assertError(self.BASE + self.team() + self.staff()
                         + self.team(name="Dev", lead="@dev-lead", extra="active = false"), "Dev lead")

    def test_team_name_is_one_safe_path_component(self):
        for name in ("../x", "a/b", ".hidden", ".."):
            self.assertError(self.BASE + self.team(name=name, lead="@sec-lead") + self.staff(team=name), "name")

    def test_load_errors_come_first(self):
        o = {"owners": [], "leads_channel": "", "teams": [], "staff": [], "roles": {}, "errors": ["boom"]}
        self.assertEqual(org.check(o, {})[0][0], "boom")

    def test_table(self):
        o = org.load(config.load(EXAMPLES / "aljal.toml"), EXAMPLES)
        row = org.table(o)[0]
        self.assertEqual(row["이름"], "aljal (Secretary · Lead)")
        self.assertEqual(row["팀"], "Secretary")
        self.assertEqual(row["직원"], "@sec-lead")
        self.assertEqual(row["직무"], "Lead")
        self.assertEqual(row["상태"], "켬")
        self.assertGreaterEqual(row["도구 수"], 5)
        rows = {r["직원"]: r for r in org.table(o)}
        self.assertEqual((rows["@dev1"]["이름"], rows["@dev1"]["상태"]), ("Alex (Dev · Engineer)", "꺼짐"))


if __name__ == "__main__":
    unittest.main()
