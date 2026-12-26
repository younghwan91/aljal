"""Read-only calendars (calendars.py): the secret address, parsing (recurring events, KST), the receipt helper,
the morning brief's meeting prep, and the redaction guarantees: the address appears in no log record, no agent
prompt, no reply, no card and no file in git. Slack and Discord go through the same actions.py handlers."""
import concurrent.futures
import contextlib
import datetime as dt
import io
import logging
import shutil
import subprocess
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from bot import calendars, cards, repo_tools
from bot.actions import Actions
from bot.agent import PendingQuestions
from bot.calendars import CalendarError, address_in, https_address, parse
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.scheduler import Scheduler
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI
from bot.tests.test_actions import JUN, MINJI, press
from bot.tests.test_main import FakeAgent
from bot.tests.test_router import BOT, classify, dm as router_dm, mention

KST = dt.timezone(dt.timedelta(hours=9))
SECRET = "private-0f1e2d3c4b5a69788796a5b4c3d2e1f0"   # fictional
URL = f"https://calendar.google.com/calendar/ical/jun%40acme.example/{SECRET}/basic.ics"

LUNCH = """BEGIN:VEVENT
DTSTART:20261208T030000Z
DTEND:20261208T040000Z
UID:lunch@acme.example
ORGANIZER;CN=박준:mailto:jun@acme.example
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=ACCEPTED;CN=박준:mailto:jun@acme.example
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=ACCEPTED;CN=김민지:mailto:minji@acme.example
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=NEEDS-ACTION;CN=박상훈:mailto:sh.park@hanbit.example
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=ACCEPTED;CN=lee@hanbit.example:mailto:lee@hanbit.example
ATTENDEE;CUTYPE=ROOM;PARTSTAT=ACCEPTED;CN=3층 회의실:mailto:room3@resource.example
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=DECLINED;CN=이서연:mailto:seoyeon@acme.example
SUMMARY:한빛정밀 점심 미팅
STATUS:CONFIRMED
END:VEVENT"""
WEEKLY = """BEGIN:VEVENT
DTSTART;TZID=Asia/Seoul:20261103T100000
DTEND;TZID=Asia/Seoul:20261103T110000
RRULE:FREQ=WEEKLY;BYDAY=TU
EXDATE;TZID=Asia/Seoul:20261229T100000
UID:weekly@acme.example
ATTENDEE;PARTSTAT=ACCEPTED;CN=박준:mailto:jun@acme.example
ATTENDEE;PARTSTAT=ACCEPTED;CN=김민지:mailto:minji@acme.example
SUMMARY:주간 회의
END:VEVENT
BEGIN:VEVENT
DTSTART;TZID=Asia/Seoul:20261222T140000
DTEND;TZID=Asia/Seoul:20261222T150000
RECURRENCE-ID;TZID=Asia/Seoul:20261222T100000
UID:weekly@acme.example
SUMMARY:주간 회의 (오후로)
END:VEVENT"""
OTHERS = """BEGIN:VEVENT
DTSTART;VALUE=DATE:20261208
DTEND;VALUE=DATE:20261209
UID:allday@acme.example
SUMMARY:창립 기념일
END:VEVENT
BEGIN:VEVENT
DTSTART:20261208T050000Z
DTEND:20261208T060000Z
UID:cancelled@acme.example
SUMMARY:취소된 미팅
STATUS:CANCELLED
END:VEVENT
BEGIN:VEVENT
DTSTART;TZID=America/Los_Angeles:20261207T170000
DTEND;TZID=America/Los_Angeles:20261207T180000
UID:la@acme.example
SUMMARY:미국 투자사 콜
ATTENDEE;CN=Dana Kim:mailto:dana@vc.example
END:VEVENT"""
TODAY_EXT = """BEGIN:VEVENT
DTSTART;TZID=Asia/Seoul:20261208T140000
DTEND;TZID=Asia/Seoul:20261208T150000
UID:hanbit-poc@acme.example
ATTENDEE;PARTSTAT=ACCEPTED;CN=박준:mailto:jun@acme.example
ATTENDEE;PARTSTAT=NEEDS-ACTION;CN=박상훈 (생산기술팀 팀장):mailto:sh.park@hanbit.example
SUMMARY:한빛정밀 PoC 범위 협의
END:VEVENT"""


def ics(*events: str, calname: str = "jun@acme.example", wr_tz: bool = True) -> bytes:
    head = ["BEGIN:VCALENDAR", "PRODID:-//Google Inc//Google Calendar 70.9054//EN", "VERSION:2.0",
            "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{calname}"]
    head += ["X-WR-TIMEZONE:Asia/Seoul"] if wr_tz else []
    return "\r\n".join(head + "\n".join(events).split("\n") + ["END:VCALENDAR", ""]).encode()


CALENDAR = ics(LUNCH, WEEKLY, OTHERS)


class FakeFetch:
    def __init__(self, data: bytes = CALENDAR, error: Exception | None = None):
        self.data, self.error, self.urls = data, error, []

    def __call__(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.data


def window(day="2026-12-01", days=40):
    start = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(), KST)
    return start, start + dt.timedelta(days=days)


@contextlib.contextmanager
def all_logs():
    """Every log record at any level, as text (also when there are none, unlike assertLogs)."""
    root, stream = logging.getLogger(), io.StringIO()
    handler, level = logging.StreamHandler(stream), root.level
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def everything(root) -> str:
    """Every file in the repo but the bot's state, and the whole git history with patches."""
    text = [p.read_text(encoding="utf-8", errors="replace") for p in root.rglob("*")
            if p.is_file() and ".aljal" not in p.parts and ".git" not in p.parts]
    log = subprocess.run(["git", "-C", str(root), "log", "-p", "--all"], capture_output=True, text=True).stdout
    return "\n".join(text) + log


# --------------------------------------------------------------------------- pure parts

class AddressTests(unittest.TestCase):
    def test_finds_the_address_however_the_platform_wraps_it(self):
        for text in (URL, f"<{URL}>", f"<{URL}|basic.ics>", f"내 캘린더 {URL} 연결해줘",
                     URL.replace("https://", "webcal://"), "http://cal.example/x.ics?k=1&amp;t=2"):
            with self.subTest(text=text):
                self.assertIsNotNone(address_in(text))
        self.assertEqual(address_in(f"<{URL}|basic.ics>"), URL)
        self.assertEqual(address_in("http://cal.example/x.ics?k=1&amp;t=2"), "http://cal.example/x.ics?k=1&t=2")
        for text in ("https://example.com/report.pdf", "캘린더 연결해줘", "", None, "https://cal.example/icsx"):
            with self.subTest(text=text):
                self.assertIsNone(address_in(text))

    def test_only_https_is_fetched(self):
        self.assertEqual(https_address(URL), URL)
        self.assertEqual(https_address(URL.replace("https://", "webcal://")), URL)
        self.assertEqual(https_address(URL + "#frag"), URL)
        for bad in ("http://cal.example/x.ics", "ftp://cal.example/x.ics", "https:///x.ics",
                    "https://user:pw@cal.example/x.ics", "file:///etc/x.ics"):
            with self.subTest(url=bad):
                self.assertIsNone(https_address(bad))

    def test_redaction(self):
        self.assertEqual(calendars.redact(f"got <{URL}> and https://example.com/a"),
                         "got <<calendar address>> and https://example.com/a")
        record = logging.LogRecord("slack", logging.DEBUG, __file__, 1, "payload %s", ({"text": URL},), None)
        calendars.RedactLogs().filter(record)
        self.assertNotIn(SECRET, record.getMessage())
        try:
            raise ValueError(f"bad {URL}")
        except ValueError:
            import sys
            record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
        calendars.RedactLogs().filter(record)
        self.assertNotIn(SECRET, logging.Formatter().format(record))
        self.assertIn("calendar address", record.exc_text)

    def test_main_puts_the_filter_on_the_log_handlers(self):
        logger = logging.getLogger("aljal-test-redact")
        handler = logging.StreamHandler(io.StringIO())
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        logger.propagate = False
        calendars.redact_logs(logger)
        calendars.redact_logs(logger)                      # once is enough
        self.assertEqual(sum(isinstance(f, calendars.RedactLogs) for f in handler.filters), 1)
        logger.warning("raw event %s", URL)
        self.assertNotIn(SECRET, handler.stream.getvalue())

    def test_the_agent_cannot_read_the_state_db_or_its_side_files(self):
        root = fakes.make_repo()
        (root / ".aljal").mkdir(exist_ok=True)
        for name in ("state.db", "state.db-journal", "state.db-wal", "state-discord.db", "state-discord.db-wal"):
            (root / ".aljal" / name).write_text(SECRET, encoding="utf-8")
            for path in (f".aljal/{name}", f"records/../.aljal/{name}", str(root / ".aljal" / name)):
                result = repo_tools.read_file(root, {"path": path})
                self.assertTrue(result.get("is_error"), path)
                self.assertNotIn(SECRET, str(result))


class Response(io.BytesIO):
    def __init__(self, data, url="https://cal.example/x.ics"):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, result):
        self.result, self.requests = result, []

    def open(self, req, timeout=None):
        self.requests.append((req.full_url, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FetchTests(unittest.TestCase):
    def test_reads_an_https_calendar_with_a_timeout(self):
        opener = Opener(Response(CALENDAR))
        self.assertEqual(calendars.fetch(URL.replace("https://", "webcal://"), opener=opener), CALENDAR)
        self.assertEqual(opener.requests, [(URL, calendars.TIMEOUT)])

    def test_a_server_that_trickles_is_cut_at_the_deadline(self):
        class Trickle(Response):
            def read1(self, n=-1):
                time.sleep(0.02)
                return b"x"

            def read(self, n=-1):
                raise AssertionError("read() waits for a whole block, past the deadline")
        with self.assertRaises(CalendarError) as caught:
            calendars.fetch(URL, opener=Opener(Trickle(b"")), timeout=0.1)
        self.assertEqual(caught.exception.reason, "timeout")

    def test_a_rule_for_every_second_is_left_out(self):
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x"]
        for uid, rule in (("a", "FREQ=SECONDLY"), ("b", "FREQ=DAILY;COUNT=2")):
            lines += ["BEGIN:VEVENT", f"UID:{uid}", f"SUMMARY:{uid}", "DTSTART:20261207T000000Z",
                      "DTEND:20261207T000100Z", f"RRULE:{rule}", "END:VEVENT"]
        start = dt.datetime(2026, 12, 7, tzinfo=dt.timezone.utc)
        feed = calendars.parse("\r\n".join([*lines, "END:VCALENDAR", ""]).encode(), start,
                               start + dt.timedelta(days=3), dt.timezone.utc)
        self.assertEqual([e.title for e in feed.events], ["b", "b"])

    def test_refuses_without_saying_the_address(self):
        cases = {
            "http://cal.example/x.ics": (None, "scheme"),
            URL: (urllib.error.HTTPError(URL, 404, f"Not Found {URL}", {}, None), "status 404"),
            URL + "?t": (urllib.error.URLError(TimeoutError(f"timed out {URL}")), "timeout"),
            URL + "?o": (OSError(f"connection reset to {URL}"), "network"),
            URL + "?r": (Response(b"BEGIN:VCALENDAR", url="http://cal.example/x.ics"), "redirect"),
        }
        for url, (result, reason) in cases.items():
            with self.subTest(reason=reason):
                with self.assertRaises(CalendarError) as caught:
                    calendars.fetch(url, opener=Opener(result))
                self.assertEqual(str(caught.exception), reason)
                self.assertIsNone(caught.exception.__cause__)
                self.assertTrue(caught.exception.__suppress_context__ or caught.exception.__context__ is None)
                self.assertNotIn(SECRET, str(caught.exception) + caught.exception.korean)

    def test_size_cap(self):
        with self.assertRaises(CalendarError) as caught:
            calendars.fetch(URL, opener=Opener(Response(b"x" * 300_000)), limit=100_000)
        self.assertEqual(caught.exception.reason, "size")

    def test_redirects_only_to_https(self):
        handler = calendars._HttpsOnly()
        req = urllib.request.Request(URL)
        with self.assertRaises(CalendarError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://cal.example/basic.ics")
        self.assertIsNotNone(handler.redirect_request(req, None, 302, "Found", {}, "https://cal2.example/basic.ics"))


class ParseTests(unittest.TestCase):
    def test_times_are_in_kst_whatever_the_file_uses(self):
        feed = parse(CALENDAR, *window(), KST)
        by_title = {e.title: e for e in feed.events}
        lunch = by_title["한빛정밀 점심 미팅"]                       # written in UTC
        self.assertEqual((lunch.start, lunch.end), (dt.datetime(2026, 12, 8, 12, 0, tzinfo=KST),
                                                    dt.datetime(2026, 12, 8, 13, 0, tzinfo=KST)))
        self.assertEqual(lunch.start.utcoffset(), dt.timedelta(hours=9))
        la = by_title["미국 투자사 콜"]                               # Los Angeles, 17:00 the day before
        self.assertEqual(la.start, dt.datetime(2026, 12, 8, 10, 0, tzinfo=KST))
        self.assertTrue(by_title["창립 기념일"].all_day)
        self.assertNotIn("취소된 미팅", by_title)
        self.assertEqual(feed.email, "jun@acme.example")
        self.assertEqual(feed.domain, "acme.example")

    def test_floating_times_are_company_time(self):
        floating = "BEGIN:VEVENT\nDTSTART:20261208T190000\nDTEND:20261208T200000\nUID:f@x\nSUMMARY:저녁\nEND:VEVENT"
        for wr_tz in (True, False):
            with self.subTest(x_wr_timezone=wr_tz):
                (event,) = parse(ics(floating, wr_tz=wr_tz), *window(), KST).events
                self.assertEqual(event.start, dt.datetime(2026, 12, 8, 19, 0, tzinfo=KST))

    def test_recurring_events_expand_with_their_exceptions(self):
        feed = parse(ics(WEEKLY), *window("2026-12-01", 35), KST)
        self.assertEqual([(e.start.strftime("%m-%d %H:%M"), e.title) for e in feed.events], [
            ("12-01 10:00", "주간 회의"), ("12-08 10:00", "주간 회의"), ("12-15 10:00", "주간 회의"),
            ("12-22 14:00", "주간 회의 (오후로)")])                   # moved once, 12-29 removed
        self.assertEqual(len({e.key for e in feed.events}), 4)       # each occurrence has its own key
        self.assertEqual(feed.events[0].attendees[1].name, "김민지")

    def test_not_a_calendar(self):
        for data in (b"<html>login</html>", b"BEGIN:VCALENDAR\r\nnot really"):
            with self.subTest(data=data):
                cal = calendars.Calendars(fakes.make_repo(False) / ".aljal/state.db", None,
                                          fakes.fixed_clock(), fetch=FakeFetch(data))
                with self.assertRaises(CalendarError) as caught:
                    cal.connect("@jun", URL)
                self.assertEqual(caught.exception.reason, "format")
                self.assertFalse(cal.connected("@jun"))

    def test_every_kind_of_company_is_known_by_its_name(self):
        for name in ("(주)한빛", "주식회사 한빛", "유한회사 한빛", "한빛(유)"):
            self.assertEqual(calendars._company(name), "한빛", name)

    def test_public_mail_says_nothing_about_the_company(self):
        feed = parse(ics(LUNCH, calname="jun.park@gmail.com"), *window(), KST)
        self.assertEqual(feed.domain, "")


class RouteTests(unittest.TestCase):
    def test_a_calendar_address_goes_to_code_before_anything_else(self):
        self.assertEqual(classify(router_dm(URL), bot_user_id=BOT).kind, "calendar")
        waiting = lambda *a: True                                       # the agent asked this person something
        self.assertEqual(classify(router_dm(f"<{URL}>"), bot_user_id=BOT, waiting=waiting).kind, "calendar")
        with_photo = router_dm(URL, files=[{"id": "F1", "name": "r.jpg", "mimetype": "image/jpeg"}])
        route = classify(with_photo, bot_user_id=BOT)
        self.assertEqual((route.kind, route.files), ("calendar", []))
        self.assertEqual(classify(mention(f"<{URL}>"), bot_user_id=BOT).kind, "calendar")
        channel = {"type": "message", "channel": "C1", "user": "U0JUN", "text": URL, "ts": "3.3"}
        self.assertIsNone(classify(channel, bot_user_id=BOT))                     # not for the bot: ignored
        self.assertEqual(classify(channel, bot_user_id=BOT, receipt_channels={"C1"}).kind, "calendar")

    def test_calendar_words(self):
        for text in ("캘린더", "내 캘린더", "캘린더 연결", "캘린더 끊기", "캘린더 어떻게 연결해?"):
            with self.subTest(text=text):
                self.assertEqual(classify(router_dm(text), bot_user_id=BOT).kind, "calendar")
        for text in ("캘린더에 내일 회의 넣어줘", "캘린더 보고 미팅 준비해줘"):
            with self.subTest(text=text):
                self.assertEqual(classify(router_dm(text), bot_user_id=BOT).kind, "ask")


# --------------------------------------------------------------------------- Slack

def dm(text, user=JUN, ts="1796605200.000100"):
    return {"type": "message", "channel": "D1", "channel_type": "im", "user": user, "text": text, "ts": ts}


EXPENSE = {"type": "expense", "id": "EXP-20261208-01", "title": "정담 한식 · 점심", "date": "2026-12-08",
           "owner": "@jun", "status": "needs_info", "created_by": "agent", "reviewed_by": "", "amount": 84000,
           "merchant": "정담 한식", "payment_method": "corp_card", "time": "13:20", "evidence": "card_slip",
           "category": "회의비", "match_state": "unmatched"}
BODY = "# 정담 한식 · 점심\n\n## 용도\n\n점심 (확인 필요)\n"


class SlackTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)
        self.agent = FakeAgent(self.store, self.people, config, self.questions)
        self.messenger = SlackMessenger(self.slack, "UBOT")
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config,
                               clock=fakes.fixed_clock(hour=14))
        self.sec = Secretary(Settings("x", "y", self.root), self.store, self.people, self.messenger, self.agent,
                             self.actions, self.questions, config)
        self.cal = self.actions.calendars
        self.fetch = self.cal.fetch = FakeFetch()

    def on_event(self, event):
        return self.sec.on_message(self.messenger.incoming(event))

    def said(self) -> str:
        return repr(self.slack.calls)

    def assert_secret_nowhere(self):
        self.assertNotIn(SECRET, self.said())                          # replies, cards, updates
        self.assertEqual(self.agent.runs, [])                           # no prompt at all
        self.assertNotIn(SECRET, everything(self.root))                 # files and git history
        self.assertEqual(fakes.git_status(self.root), "")

    # ---------------------------------------------------------------- connecting

    def test_a_dm_address_is_stored_by_code_only(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.assertEqual(self.on_event(dm(f"<{URL}>")), "calendar")
        self.assertEqual(self.cal.db.get("@jun"), URL)
        self.assertEqual(self.fetch.urls, [URL])
        self.assertTrue(self.cal.connected("@jun"))
        reply = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("연결했어요", reply)
        self.assertIn("지워도 돼요", reply)
        self.assert_secret_nowhere()
        self.assertFalse(any(SECRET in line or "calendar.google.com" in line for line in logs.output), logs.output)
        self.assertTrue(any("calendar connected for @jun" in line for line in logs.output))

    def test_an_address_answering_a_waiting_question_still_never_reaches_the_agent(self):
        future = self.questions.ask("D1", None, JUN)
        self.assertEqual(self.on_event(dm(URL)), "calendar")
        self.assertFalse(future.done())
        self.assertTrue(self.cal.connected("@jun"))
        self.assert_secret_nowhere()

    def test_an_address_in_a_channel_is_not_stored(self):
        e = {"type": "app_mention", "channel": "C1", "user": JUN, "ts": "7.7", "text": f"<@UBOT> <{URL}>"}
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.assertEqual(self.on_event(e), "calendar")
        self.assertFalse(self.cal.connected("@jun"))
        self.assertEqual(self.fetch.urls, [])
        self.assertIn("DM으로만", self.slack.posts_to("C1")[-1]["text"])
        self.assert_secret_nowhere()
        self.assertFalse(any(SECRET in line for line in logs.output))

    def test_http_and_broken_addresses_are_not_stored(self):
        self.on_event(dm(URL.replace("https://", "http://")))
        self.assertIn("https://", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(self.fetch.urls, [])
        self.fetch.error = OSError(f"could not reach {URL}")
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.on_event(dm(URL, ts="1796605300.000100"))
        self.assertFalse(self.cal.connected("@jun"))
        reply = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("연결하지 않았어요", reply)
        self.assertIn("관리자", reply)                                  # Workspace may have turned it off
        self.assertFalse(any(SECRET in line for line in logs.output), logs.output)
        self.assertTrue(any("not connected: network" in line for line in logs.output))
        gone = urllib.error.HTTPError(URL, 404, "Not Found", {}, None)   # the real download path, Workspace off
        self.cal.fetch = lambda url: calendars.fetch(url, opener=Opener(gone))
        with all_logs() as logs:
            self.on_event(dm(URL, ts="1796605400.000100"))
        self.assertIn("not connected: status 404", logs.getvalue())
        self.assertNotIn(SECRET, logs.getvalue())
        self.assertIn("HTTP 404", self.slack.posts_to("D1")[-1]["text"])
        self.assert_secret_nowhere()

    def test_unknown_people_are_told_how_to_register_and_nothing_is_stored(self):
        self.on_event(dm(URL, user="U0NOBODY"))
        self.assertIn("INV-PEOPLE", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(self.fetch.urls, [])
        self.assert_secret_nowhere()

    def test_calendar_word_tells_how_to_connect(self):
        self.assertEqual(self.on_event(dm("캘린더")), "calendar")
        text = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("iCal 형식의 비공개 주소", text)
        self.assertIn("관리자", text)
        self.assertIn("[캘린더 끊기]", text)
        self.assertEqual(self.agent.runs, [])

    # ---------------------------------------------------------------- 내 설정 and [캘린더 끊기]

    def connect(self, handle="@jun"):
        self.cal.connect(handle, URL)

    def settings_card(self, user=JUN):
        self.on_event(dm("내 설정", user=user, ts=f"1796606{len(self.slack.calls):03d}.000100"))
        return self.slack.posts_to(f"D{user}")[-1]

    def test_my_settings_say_when_the_calendar_cannot_be_read(self):
        self.connect()
        self.cal._cache.clear()
        self.fetch.error = OSError(f"could not reach {URL}")
        reads = len(self.fetch.urls)
        self.assertIn("캘린더: 연결됨", self.settings_card()["blocks"][0]["text"]["text"])
        self.assertEqual(len(self.fetch.urls), reads)   # the card never waits for the calendar's host
        self.cal.feed("@jun")
        card = self.settings_card()
        self.assertIn("마지막으로 볼 때 읽지 못했어요", card["blocks"][0]["text"]["text"])
        self.assertIn(cards.CALENDAR_DISCONNECT, repr(card))
        self.assertNotIn(SECRET, repr(card))
        self.on_event(dm("캘린더", ts="1796605900.000100"))
        self.assertIn("마지막으로 볼 때 읽지 못했어요", repr(self.slack.posts_to(f"D{JUN}")[-1]))

    def test_my_settings_shows_connected_never_the_address(self):
        card = self.settings_card()
        self.assertIn("캘린더: 연결 안 됨", card["blocks"][0]["text"]["text"])
        self.assertNotIn(cards.CALENDAR_DISCONNECT, repr(card))
        self.connect()
        card = self.settings_card()
        self.assertIn("캘린더: 연결됨", card["blocks"][0]["text"]["text"])
        self.assertNotIn(SECRET, repr(card))
        self.assertNotIn("calendar.google.com", repr(card))
        button = next(e for b in card["blocks"] if b["type"] == "actions" for e in b["elements"]
                      if e["action_id"].startswith(cards.CALENDAR_DISCONNECT))
        self.assertEqual(button["value"], "@jun")
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_DISCONNECT, "@jun", MINJI)), "denied")
        self.assertIn("@jun만", self.slack.named("chat_postEphemeral")[-1]["text"])
        self.assertTrue(self.cal.connected("@jun"))
        with self.assertLogs("bot", logging.INFO) as logs:
            self.assertEqual(self.actions.on_click(press(cards.CALENDAR_DISCONNECT, "@jun", JUN)), "ok")
        self.assertFalse(self.cal.connected("@jun"))
        self.assertIsNone(self.cal.db.get("@jun"))                     # the address itself is gone
        self.assertFalse(any(SECRET in line for line in logs.output))
        updated = self.slack.named("chat_update")[-1]
        self.assertIn("캘린더: 연결 안 됨", updated["blocks"][0]["text"]["text"])
        self.assertNotIn("actions", [b["type"] for b in updated["blocks"]])
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_DISCONNECT, "@jun", JUN)), "stale")
        self.assertIsNone(self.cal.feed("@jun"))                       # no cached events either

    def test_clearing_a_setting_keeps_the_calendar_line(self):
        self.connect()
        self.actions.prefs.set("@jun", "mail_tone", "brief")
        self.actions.on_click(press(cards.SETTING_RESET, "@jun|mail_tone", JUN))
        updated = self.slack.named("chat_update")[-1]
        self.assertIn("캘린더: 연결됨", updated["blocks"][0]["text"]["text"])

    # ---------------------------------------------------------------- receipts

    def expense(self, **fields):
        fakes.write_record(self.root, "expenses", {**EXPENSE, **fields}, BODY)
        self.assertEqual(self.actions.send_card(EXPENSE["id"]), "sent")
        return self.slack.posts_to("DU0JUN")[-1]

    def buttons(self, card):
        return {e["action_id"].split(".")[0]: e["value"] for b in card["blocks"] if b["type"] == "actions"
                for e in b["elements"]}

    def test_no_calendar_no_suggestion(self):
        card = self.expense()
        self.assertNotIn(cards.CALENDAR_FILL, self.buttons(card))
        self.assertEqual(self.fetch.urls, [])

    def test_the_nearest_event_is_offered_and_only_the_owner_fills_it(self):
        self.connect()
        card = self.expense()
        text = card["blocks"][0]["text"]["text"]
        self.assertIn("캘린더 일정: *12:00~13:00 한빛정밀 점심 미팅*", text)
        self.assertIn("함께: @jun, @minji, 박상훈, lee@hanbit.example", text)
        self.assertNotIn("이서연", text)                                # declined
        self.assertNotIn("회의실", text)                                # a room
        value = self.buttons(card)[cards.CALENDAR_FILL]
        self.assertTrue(value.startswith("EXP-20261208-01|"))
        before = self.store.path_of(EXPENSE["id"]).read_text(encoding="utf-8")
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, MINJI)), "denied")
        self.assertIn("@jun만", self.slack.named("chat_postEphemeral")[-1]["text"])
        self.assertEqual(self.store.path_of(EXPENSE["id"]).read_text(encoding="utf-8"), before)
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, JUN)), "ok")
        doc, body = self.store.read(EXPENSE["id"])
        self.assertEqual(doc["status"], "needs_info")                   # the owner still confirms
        self.assertEqual(doc["attendees"], ["@jun", "@minji"])          # INV-PEOPLE names only, never guessed
        self.assertNotIn("counterparty", doc)                           # 회의비: outsiders go to 용도
        self.assertIn("한빛정밀 점심 미팅 (캘린더 12:00~13:00, 함께: 박상훈, lee@hanbit.example)", body)
        self.assertNotIn("확인 필요", body)
        self.assertIn("filled from @jun's calendar", fakes.git_log(self.root)[0])
        updated = self.slack.named("chat_update")[-1]
        self.assertNotIn(cards.CALENDAR_FILL, repr(updated))           # done: no second offer
        self.assertIn(cards.EXPENSE_CONFIRM, repr(updated))
        self.assertIn("일정대로 채웠어요", updated["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, JUN)), "stale")
        self.assert_secret_nowhere()

    def test_fill_is_refused_for_a_record_that_is_gone_or_already_confirmed(self):
        self.connect()
        value = self.buttons(self.expense())[cards.CALENDAR_FILL]
        gone = "EXP-20261208-09|" + value.partition("|")[2]
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, gone, JUN)), "missing")
        self.assertEqual(self.slack.named("chat_postEphemeral")[-1]["text"], "`EXP-20261208-09` 기록을 찾을 수 없어요.")
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, JUN)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, EXPENSE["id"], JUN)), "ok")
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, JUN)), "stale")
        self.assertEqual(self.slack.named("chat_postEphemeral")[-1]["text"],
                         f"`{EXPENSE['id']}`는 이미 처리됐어요 (지금 상태: recorded).")

    def test_entertainment_gets_the_outsiders_as_counterparty(self):
        self.connect()
        value = self.buttons(self.expense(category="기업업무추진비"))[cards.CALENDAR_FILL]
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, JUN)), "ok")
        self.assertEqual(self.store.read(EXPENSE["id"])[0]["counterparty"], "박상훈, lee@hanbit.example")

    def test_no_match_no_suggestion(self):
        self.connect()
        for fields in ({"time": "18:00"}, {"time": "15:30"}, {"time": ""}, {"date": "2026-10-01"}):
            with self.subTest(**fields):
                doc = {**EXPENSE, **fields}
                self.assertIsNone(self.cal.suggestion(doc, BODY))   # 15:30: only the cancelled 14:00 is near
        card = self.expense(time="18:00")
        self.assertNotIn(cards.CALENDAR_FILL, self.buttons(card))

    def test_a_weekly_meeting_matches_its_occurrence(self):
        self.connect()
        s = self.cal.suggestion({**EXPENSE, "date": "2026-12-15", "time": "11:10"}, BODY)
        self.assertEqual((s.event.title, s.when, s.handles, s.others), ("주간 회의", "10:00~11:00", ("@jun", "@minji"), ()))
        other_week = self.cal.suggestion({**EXPENSE, "date": "2026-12-01", "time": "11:10"}, BODY)
        self.assertNotEqual(s.event.key, other_week.event.key)

    def test_a_changed_event_is_not_filled(self):
        self.connect()
        value = self.buttons(self.expense())[cards.CALENDAR_FILL]
        self.fetch.data = ics(LUNCH.replace("030000Z", "023000Z"))        # moved after the card went out
        self.cal._cache.clear()
        self.assertEqual(self.actions.on_click(press(cards.CALENDAR_FILL, value, JUN)), "stale")
        self.assertNotIn("attendees", self.store.read(EXPENSE["id"])[0])

    def test_events_are_cached_between_card_renders(self):
        self.connect()
        self.fetch.urls.clear()
        self.cal.suggestion(EXPENSE, BODY)
        self.cal.suggestion(EXPENSE, BODY)
        self.assertEqual(self.fetch.urls, [])                          # connect() left them in the cache
        now = self.cal.ticks()
        self.cal.ticks = lambda: now + calendars.CACHE_TTL + 1
        self.cal.suggestion(EXPENSE, BODY)
        self.cal.suggestion(EXPENSE, BODY)
        self.assertEqual(self.fetch.urls, [URL])
        self.fetch.error = TimeoutError()
        self.cal.ticks = lambda: now + 2 * calendars.CACHE_TTL + 2
        with self.assertLogs("bot", logging.WARNING) as logs:
            self.assertIsNone(self.cal.suggestion(EXPENSE, BODY))   # a failure: no hint, the card still goes
        self.assertIsNone(self.cal.suggestion(EXPENSE, BODY))       # and no second try right away
        self.assertEqual(len(self.fetch.urls), 2)
        self.assertFalse(any(SECRET in line for line in logs.output))

    def test_a_thread_read_back_never_carries_an_address(self):
        self.slack.threads[("C1", "1.0")] = [
            {"ts": "1.0", "user": JUN, "text": f"제 캘린더 <{URL}>"},
            {"ts": "1.1", "user": MINJI, "text": "견적서 금요일까지 부탁해요"}]
        text = self.sec._read_thread("C1", "1.0").text
        self.assertNotIn(SECRET, text)
        self.assertIn("견적서", text)


# --------------------------------------------------------------------------- Discord

class DiscordTests(unittest.TestCase):
    def setUp(self):
        from bot import discord_adapter
        self.root = fakes.make_repo()
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(pool.shutdown, wait=False)
        self.client = fd.FakeClient()
        self.messenger = discord_adapter.DiscordMessenger(self.client, lib=fd.LIB, pool=pool, timeout=10)
        self.messenger.bind(self.loop.loop, "700000000000000001")
        self.store = RecordStore(self.root)
        self.people = People(self.root, platform="discord")
        config = lambda: load_app_config(self.root)
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state-discord.db"),
                               config, clock=fakes.fixed_clock(hour=14))
        self.messenger.confirm_for = self.actions.confirm_for
        self.questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, config, self.questions)
        self.sec = Secretary(Settings("", "", self.root, messenger="discord"), self.store, self.people,
                             self.messenger, self.agent, self.actions, self.questions, config)
        self.cal = self.actions.calendars
        self.cal.fetch = FakeFetch()

    def interact(self, custom_id, user, msg):
        i = fd.FakeInteraction(custom_id, user, fd.dm_of(user), msg.id)
        self.loop.run(self.messenger.on_interaction(i, self.actions))
        return i

    def sent(self) -> str:
        return repr([(m.content, vars(m.embed) if m.embed else None) for m in self.client.sent])

    def test_connect_by_dm_and_disconnect_only_by_the_person(self):
        self.assertEqual(self.sec.on_message(self.messenger.incoming(fd.message(D_JUN, f"<{URL}>"))), "calendar")
        self.assertTrue(self.cal.connected("@jun"))
        self.assertEqual(self.agent.runs, [])
        self.assertIn("연결했어요", self.sent())
        self.assertNotIn(SECRET, self.sent())
        self.assertTrue(self.root.joinpath(".aljal/state-discord.db").exists())
        self.sec.on_message(self.messenger.incoming(fd.message(D_JUN, "내 설정")))
        card = self.client.posts_to(fd.dm_of(D_JUN))[-1]
        self.assertIn("캘린더: 연결됨", card.embed.description)
        cut = next(b.custom_id for b in card.view.children if cards.CALENDAR_DISCONNECT in b.custom_id)
        self.assertEqual(cut, "aljal:calendar_disconnect:@jun")
        wrong = self.interact(cut, D_MINJI, card)
        self.assertIn("@jun만", wrong.named("followup")[0]["content"])
        self.assertTrue(self.cal.connected("@jun"))
        self.interact(cut, D_JUN, card)
        self.assertFalse(self.cal.connected("@jun"))
        self.assertNotIn(SECRET, self.sent() + everything(self.root))

    def test_fill_through_discord_buttons(self):
        self.cal.connect("@jun", URL)
        fakes.write_record(self.root, "expenses", dict(EXPENSE), BODY)
        self.assertEqual(self.actions.send_card(EXPENSE["id"]), "sent")
        card = self.client.posts_to(fd.dm_of(D_JUN))[-1]
        self.assertIn("한빛정밀 점심 미팅", card.embed.description)
        fill = next(b.custom_id for b in card.view.children if cards.CALENDAR_FILL in b.custom_id)
        self.assertTrue(fill.startswith("aljal:calendar_fill:EXP-20261208-01|"))
        self.assertLessEqual(len(fill), 100)                             # Discord's custom_id limit
        wrong = self.interact(fill, D_MINJI, card)
        self.assertIn("@jun만", wrong.named("followup")[0]["content"])
        self.assertNotIn("attendees", self.store.read(EXPENSE["id"])[0])
        self.interact(fill, D_JUN, card)
        doc = self.store.read(EXPENSE["id"])[0]
        self.assertEqual((doc["attendees"], doc["status"]), (["@jun", "@minji"], "needs_info"))
        self.assertNotIn(cards.CALENDAR_FILL, repr([b.custom_id for b in self.client.edits[-1].view.children]))


# --------------------------------------------------------------------------- morning brief

class BriefTests(unittest.TestCase):
    """The real scripts (report.py, index.py, prep.py) on the example's 한빛정밀 meeting."""

    def setUp(self):
        self.root = fakes.real_repo()
        dest = self.root / "records" / "external-meetings"
        dest.mkdir(parents=True)
        shutil.copy(fakes.REPO / "examples/records/external-meetings/EXT-20261203-01.md", dest)
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "add EXT"], check=True)
        self.slack = fakes.FakeSlack()
        self.state = State(self.root / ".aljal/state.db")

    def scheduler(self, data: bytes, **clock) -> Scheduler:
        sched = Scheduler(RecordStore(self.root), People(self.root), SlackMessenger(self.slack), self.state,
                          lambda: load_app_config(self.root), clock=fakes.fixed_clock(**clock))
        sched.calendars.fetch = FakeFetch(data)
        return sched

    def prep_cards(self, user="DU0JUN"):
        return [p for p in self.slack.posts_to(user) if "준비" in p.get("text", "")]

    def test_an_external_meeting_today_gets_its_brief_after_the_brief_dm(self):
        sched = self.scheduler(ics(TODAY_EXT, WEEKLY), hour=8, minute=30)
        sched.calendars.connect("@jun", URL)
        with all_logs() as logs:
            sched.morning_brief()
        (card,) = self.prep_cards()
        self.assertEqual(card["text"], "오늘 14:00 한빛정밀 PoC 범위 협의 준비")
        text = card["blocks"][0]["text"]["text"]
        self.assertIn("`EXT-20261203-01`", text)
        self.assertIn("데이터 보관·삭제 기준 문서 (@jun, ~2026-12-10)", text)
        self.assertIn("`한빛정밀`", text)
        self.assertEqual(self.prep_cards("DU0MINJI"), [])               # no calendar connected
        self.assertNotIn(SECRET, repr(self.slack.calls) + logs.getvalue())
        self.assertEqual(fakes.git_status(self.root), "")

    def test_two_meetings_one_company_brief_each_and_at_most_two(self):
        sched = self.scheduler(ics(TODAY_EXT, LUNCH), hour=8, minute=30)
        sched.calendars.connect("@jun", URL)
        sched.morning_brief()
        self.assertEqual([c["text"] for c in self.prep_cards()],
                         ["오늘 12:00 한빛정밀 점심 미팅 준비", "오늘 14:00 한빛정밀 PoC 범위 협의 준비"])

    def test_internal_meetings_and_past_ones_add_nothing(self):
        sched = self.scheduler(ics(WEEKLY), hour=8, minute=30)
        sched.calendars.connect("@jun", URL)
        sched.morning_brief()
        self.assertEqual(self.prep_cards(), [])
        late = self.scheduler(ics(LUNCH), hour=13, minute=30)           # the lunch is over
        late.calendars.connect("@jun", URL)
        self.assertEqual(calendars.meeting_preps(late.calendars, late.store, "@jun", late.clock()), [])

    def test_the_brief_reads_the_bots_index_without_running_scripts(self):
        sched = self.scheduler(ics(TODAY_EXT), hour=8, minute=30)
        sched.calendars.connect("@jun", URL)
        with mock.patch.object(sched.store, "run_script", side_effect=AssertionError("no subprocess")):
            cards = calendars.meeting_preps(sched.calendars, sched.store, "@jun", sched.clock())
        self.assertEqual([c.title for c in cards], ["**오늘 14:00 한빛정밀 PoC 범위 협의 준비**"])

    def test_unknown_outsiders_find_nothing_and_send_nothing(self):
        sched = self.scheduler(ics(OTHERS), hour=8, minute=30)          # a call with Dana Kim at 10:00 KST
        sched.calendars.connect("@jun", URL)
        self.assertEqual(calendars.meeting_preps(sched.calendars, sched.store, "@jun", sched.clock()), [])


if __name__ == "__main__":
    unittest.main()
