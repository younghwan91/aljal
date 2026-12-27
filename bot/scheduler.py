"""Timed jobs, in-process (APScheduler), in the company timezone (aljal.toml, default KST).

- Weekday brief at [brief].time: `scripts/report.py --format <platform>` to [brief].channel when one
  is set, ending with yesterday's model use ("어제 AI 사용: 23건, $0.41, 평균 2.1초", meter.py; left out
  on a day without calls). Each person's own part (`--owner @x`) goes by DM at their own brief time (person_settings.py,
  default [brief].time), only when they have something. Without a [brief].channel the first approver's part also lists
  the card payments nobody explains (report.py). Checked every minute; a brief a restart
  missed still goes out within BRIEF_LATE, also past midnight; one that quiet hours hold overnight goes out the next
  morning (Friday's on Saturday). On Mondays the weekly summary (`scripts/mywork.py --weekly`:
  overdue and open tasks, this week's promises, last week's decisions) goes first, when it lists anything.
  An expense whose card line is a guess gets its question with buttons once, a few a day (match_ask.py).
  A person who connected a calendar (calendars.py) then gets the pre-meeting brief (scripts/prep.py) of each
  external meeting still ahead today that the records know about, one card each, at most two.
- Every 30 minutes, Discord: each person's pinned 내 할 일 DM is edited in place (bot/mywork.py).
  Slack shows the same view in the App Home tab when it is opened.
- Every 30 minutes: tasks due today or tomorrow that are not done get one DM to the
  owner. What was sent is kept in .aljal/state.db, so restarts never repeat it.
- Every 30 minutes: open tasks past due get one DM a day to whoever asked for them
  (task_followups.remind_overdue), with [3일 연장] [담당 변경] [취소]. Same state db.
- Every 30 minutes on weekdays: approvals still `requested` 24 hours after their card went out get
  the card again, once a day, to the approver; when the approver left, the requester hears once (bot/approvals.py).
- Every 30 minutes on weekdays: mail drafts marked sent ([보냄]) [mail_followup] days business days ago
  get one "답장 왔나요?" DM to their person (bot/mail_followup.py). Same state db.
- Once at start and daily: conversation text finished 30 days ago leaves the state dbs (retention.py).
- Every minute: routines (routines.py) whose run slot is due run through the agent with read tools only,
  in a background thread; `routine:<id>:<date>` is marked in the state db before the run, so a restart never
  runs a slot twice. They keep the person's quiet hours, not the company night (the person chose the time).
- Reminder DMs wait out the night (QUIET_FROM to QUIET_BEFORE). A person's own quiet hours
  (person_settings.py) hold every scheduler DM to them, brief included, until they end.

Only routines call the LLM, and only for routines someone registered: the other jobs read records, drafts and
scripts output only, so a quiet day costs nothing.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from typing import Callable

from . import approvals, calendars, cards, mail_followup, match_ask, meter, person_settings, retention, routines, task_followups
from .mywork import MyWork
from .config import AppConfig, config_script
from .messenger import Card, Messenger
from .people import People
from .store import RecordStore, ScriptError, State

log = logging.getLogger(__name__)

OPEN_TASK = ("proposed", "open", "doing", "blocked")
QUIET_BEFORE, QUIET_FROM = 8, 21   # no reminder DMs at night; they go out at 08:00
BRIEF_LATE = dt.timedelta(hours=2)  # a brief missed (bot down, quiet hours) still goes out this long after


def has_items(data) -> bool:
    """True when a report.py --format json result lists anything."""
    if isinstance(data, list):
        return len(data) > 0
    if isinstance(data, dict):
        return any(has_items(v) for v in data.values() if isinstance(v, (list, dict)))
    return False


class Scheduler:
    def __init__(self, store: RecordStore, people: People, messenger: Messenger, state: State,
                 config: Callable[[], AppConfig], clock: Callable[[], dt.datetime] | None = None):
        self.store = store
        self.people = people
        self.messenger = messenger
        self.state = state
        self.config = config
        self.clock = clock or (lambda: self.config().now())
        self.prefs = person_settings.SettingsDB(state.path)
        self.mywork = MyWork(store, people, messenger, state.path, lambda: self.clock())
        self.calendars = calendars.Calendars(state.path, people, lambda: self.clock())   # read only
        self.routines = routines.RoutineDB(state.path)
        self.run_routine: Callable[[routines.Routine], None] | None = None   # main.Secretary.run_routine
        self.dev = None   # dev_start.DevDesk: set by build with team mode
        self.recover: Callable[[], None] | None = None   # what a restart cut off, once the messenger is connected
        self.git_admin: str | None = None   # GIT_ADMIN; None: aljal.toml's approver hears about a failed push
        self.on_config_error: Callable[[str], None] | None = None   # what report.py said of aljal.toml, "" when it ran
        self.team_brief = True   # several messengers: only the first posts [brief] channel (hub.py)
        self._scheduler = None

    # ------------------------------------------------------------------ jobs

    def _report(self, *args: str) -> str:
        proc = self.store.run_script("report.py", *args, timeout=120)
        said = (proc.stderr or proc.stdout).strip()
        wrong = proc.returncode != 0 and re.search(r"config error:|\bConfigError:", said)
        if self.on_config_error and (wrong or proc.returncode == 0):
            self.on_config_error(said.splitlines()[-1] if wrong else "")
        if proc.returncode != 0:
            raise ScriptError(f"report.py failed: {(proc.stderr or proc.stdout).strip()[-500:]}")
        return proc.stdout.strip()

    def _dm(self, user: str, content: str | Card) -> None:
        self.messenger.send_dm(user, content)

    def quiet(self, handle: str | None, now: dt.datetime) -> bool:
        """True while `handle`'s own quiet hours hold scheduler DMs to them (person_settings.py)."""
        return self.prefs.get(handle).quiet_at(now.time())

    @staticmethod
    def _due(at: dt.datetime, now: dt.datetime) -> bool:
        return at <= now < at + BRIEF_LATE

    def _settings_readable(self) -> bool:
        """False while aljal.toml has an error: the bot keeps its last settings, but report.py reads the file
        itself, so a due brief waits (until BRIEF_LATE) instead of being used up."""
        path = self.store.root / "aljal.toml"
        try:
            if path.is_file():
                config_script.load(path)
        except (ValueError, TypeError, AttributeError, OSError) as e:
            log.warning("the brief waits, aljal.toml has an error: %s", e)
            return False
        return True

    def morning_brief(self) -> int:
        """Weekdays: the team brief at [brief].time, and each person's DM at their own brief time once their
        quiet hours are over. Each goes out once a day. Returns the number of messages sent."""
        now = self.clock()
        # yesterday first: a brief late in the evening, or one quiet hours hold overnight, is still due after midnight
        return sum(self._briefs_of(now.date() - dt.timedelta(days=back), now) for back in (1, 0))

    def _briefs_of(self, day: dt.date, now: dt.datetime) -> int:
        """The briefs of `day` that are due at `now`."""
        # `brief:<day>` alone is what an older version wrote after sending everything that day
        if day.weekday() >= 5 or self.state.was_sent(f"brief:{day.isoformat()}"):
            return 0
        sent = 0
        cfg = self.config()
        team_key = f"brief:{day.isoformat()}:team"
        team_at = dt.datetime.combine(day, dt.time(*cfg.brief.hour_minute), now.tzinfo)
        if self.team_brief and cfg.brief.channel and not self.state.was_sent(team_key) and self._due(team_at, now) \
                and self._settings_readable():
            self.state.mark_sent(team_key)   # one try a day, also when the channel is wrong
            team = "\n".join(x for x in (self._report("--format", self.messenger.name), self._sync_line()) if x)
            if team:
                team = "\n\n".join(x for x in (team, self.usage_line(now.date(), cfg.tz)) if x)
                try:
                    self.messenger.post(cfg.brief.channel, team)
                    sent += 1
                except Exception:  # a wrong channel must not keep people from their own brief
                    log.exception("team brief to %s failed", cfg.brief.channel)
        for person in self.people.reachable():
            key = f"brief:{day.isoformat()}:{person.handle}"
            if self.state.was_sent(key):
                continue
            prefs = self.prefs.get(person.handle)
            if not self._due(person_settings.brief_due(day, prefs, cfg.brief.time, now.tzinfo), now) \
                    or prefs.quiet_at(now.time()) or not self._settings_readable():
                continue
            self.state.mark_sent(key)   # one try a day, like the team post
            for job in ([self._weekly_dm] if day.weekday() == 0 else []) + [self._brief_dm, self._match_dm, self._meeting_prep_dm]:
                try:
                    sent += job(person)
                except (json.JSONDecodeError, ScriptError) as e:
                    log.warning("%s for %s skipped: %s", job.__name__, person.handle, e)
                except Exception:  # one failed DM must not keep the others from theirs
                    log.exception("%s for %s failed", job.__name__, person.handle)
        return sent

    def usage_line(self, today: dt.date, tz) -> str:
        """Yesterday's model calls, cost and mean latency (meter.py), for the end of the team brief."""
        try:
            return meter.brief_line(meter.log_path(self.store.root), today - dt.timedelta(days=1), tz)
        except Exception:  # the brief goes out without it
            log.exception("usage line failed")
            return ""

    def _sync_line(self, handle: str | None = None) -> str:
        """"원격 동기화 실패 ..." while the background push fails (bot/store.py GitSync): in the team brief, and in
        the admin's own brief when `handle` is given."""
        if handle is not None and handle != (self.git_admin or self.config().approval.approver):
            return ""
        return self.store.sync_problem() or ""

    def _brief_dm(self, person) -> int:
        data = json.loads(self._report("--format", "json", "--owner", person.handle) or "{}")
        mine = self._report("--format", self.messenger.name, "--owner", person.handle) if has_items(data) else ""
        mine = "\n\n".join(x for x in (mine, self._sync_line(person.handle)) if x)
        if not mine:
            return 0
        self._dm(self.people.address(person), mine)
        return 1

    def _match_dm(self, person) -> int:
        """The card lines the brief asks "이 맞는지" about, as cards with buttons, once each, a few a day (match_ask.py)."""
        return match_ask.ask_waiting(self.store, self.people, self.messenger, self.state, person.handle,
                                     self.clock().date())

    def _meeting_prep_dm(self, person) -> int:
        """Today's external meetings on the person's calendar: the pre-meeting brief of each (calendars.py)."""
        found = calendars.meeting_preps(self.calendars, self.store, person.handle, self.clock())
        for card in found:
            self._dm(self.people.address(person), card)
        return len(found)

    def _weekly_dm(self, person) -> int:
        text = self.mywork.weekly(person.handle)
        if not text:
            return 0
        self._dm(self.people.address(person), text)
        return 1

    def refresh_homes(self) -> list[str]:
        """Discord: edit each person's pinned 내 할 일 DM (bot/mywork.py). Sending the first one is a DM, so that
        waits for daytime and the person's quiet hours. Slack keeps the view in its App Home tab instead. A
        platform whose edits expire (NAVER WORKS: 24 h) gets no standing view: past the window every refresh
        would be a new DM, so there `내 할 일` answers on request only."""
        caps = self.messenger.capabilities
        if self.messenger.home_tab or not caps.edit or caps.edit_within or not self.mywork.installed:
            return []
        now = self.clock()
        daytime = QUIET_BEFORE <= now.hour < QUIET_FROM
        done = []
        for person in self.people.reachable():
            try:
                result = self.mywork.refresh(person.handle, self.people.address(person),
                                             create=daytime and not self.quiet(person.handle, now))
            except Exception:  # one person's view must not keep the others from theirs
                log.exception("home view of %s failed", person.handle)
                continue
            if result != "skipped":
                done.append(f"{result}:{person.handle}")
        return done

    def remind_due(self) -> list[str]:
        """DM owners of open tasks due today or tomorrow, once per task, due date and kind."""
        now = self.clock()
        if not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        today = now.date()
        when = {today.isoformat(): "today", (today + dt.timedelta(days=1)).isoformat(): "tomorrow"}
        sent = []
        for task in self.store.all_of("task"):
            if task.get("status") not in OPEN_TASK or str(task.get("due") or "") not in when:
                continue
            try:
                key = self._remind_due_one(task["id"], when, now)
            except Exception:  # one failed DM must not keep the others from theirs; a later run tries again
                log.exception("due reminder for %s failed", task.get("id"))
                continue
            if key:
                sent.append(key)
        return sent

    def _remind_due_one(self, task_id: str, when: dict[str, str], now: dt.datetime) -> str:
        """The key of the reminder sent about `task_id`, "" when none was."""
        # read again: the task may have been finished or moved while the others were going out
        loaded = self.store.read(task_id)
        if not loaded:
            return ""
        task, body = loaded
        due = str(task.get("due") or "")
        if task.get("status") not in OPEN_TASK or due not in when:
            return ""
        key = f"due:{task_id}:{due}:{when[due]}"
        if self.state.was_sent(key):
            return ""
        user = self.people.user_for(task.get("owner"))
        if not user or self.quiet(task.get("owner"), now):
            return ""
        header = "오늘 마감" if when[due] == "today" else "내일 마감"
        self._dm(user, cards.task_card(task, body, header=header))
        self.state.mark_sent(key)
        return key

    def remind_approvals(self) -> list[str]:
        """Send approvers the card of an approval still waiting after 24 hours, once a day, on weekdays."""
        now = self.clock()
        if now.weekday() >= 5 or not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        return approvals.remind_waiting(self.store, self.people, self.messenger, self.state, now,
                                        self.config().approval, held=lambda handle: self.quiet(handle, now))

    def remind_overdue(self) -> list[str]:
        """DM requesters of open tasks past due, at most once per task a day."""
        now = self.clock()
        if not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        return task_followups.remind_overdue(self.store, self.people, self.state, self._dm, now.date(),
                                             held=lambda handle: self.quiet(handle, now))

    def remind_mail_replies(self) -> list[str]:
        """Ask "답장 왔나요?" about mail drafts marked sent N business days ago, once each, on weekdays."""
        now = self.clock()
        if now.weekday() >= 5 or not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        return mail_followup.remind(self.store, self.people, self.state, self._dm, now.date(),
                                    self.config().mail_followup_days, held=lambda handle: self.quiet(handle, now))

    def project_status(self, prj: str) -> str:
        loaded = self.store.read(prj)
        return str(loaded[0].get("status") or "") if loaded else ""

    def forget_old_text(self) -> int:
        """Remove conversation text finished 30 days ago from every state db beside this one (retention.py)."""
        return retention.sweep(self.state.path.parent, self.clock(), self.project_status)

    @staticmethod
    def background(job: Callable[[], None]) -> None:
        """An agent run off the scheduler's thread, so one slow routine holds up no other job (tests run it inline)."""
        def run():
            try:
                job()
            except Exception:  # the next slot tries again; the details go to the log
                log.exception("routine run failed")
        threading.Thread(target=run, daemon=True, name="aljal-routine").start()

    def run_routines(self) -> list[str]:
        """Start each routine whose slot is due now, once per slot (routines.py). Returns the slot keys started."""
        if self.run_routine is None:
            return []
        now = self.clock()
        started = []
        for r in self.routines.active():
            person = self.people.by_handle(r.handle)
            if person is None or self.people.home(person) is None:   # left, or no chat id in INV-PEOPLE
                continue   # (the routine's own core DMs the result, through the person's home messenger)
            day = routines.due_day(r, self.prefs.get(r.handle), now)
            key = f"routine:{r.id}:{day.isoformat()}" if day else ""
            if not key or self.state.was_sent(key):
                continue
            self.state.mark_sent(key)   # before the run: one try per slot, also across restarts
            self.background(lambda r=r: self.run_routine(r))
            started.append(key)
        return started

    def _safe(self, job: Callable) -> Callable:
        def run():
            try:
                job()
            except Exception:  # a failed run must not stop the next one
                log.exception("scheduled job %s failed", job.__name__)
        run.__name__ = job.__name__
        return run

    # ------------------------------------------------------------------ lifecycle

    def start(self):
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.interval import IntervalTrigger

        cfg = self.config()
        tz = cfg.tz
        self.store.start_sync()   # GIT_PUSH: pull and push once now, then after commits (bot/store.py GitSync)
        sched = BackgroundScheduler(timezone=tz, job_defaults={"coalesce": True, "max_instances": 1,
                                                               "misfire_grace_time": 600})
        # every minute: each person has their own brief time (person_settings.py). Weekdays are checked in the job, by
        # the company clock: a held brief runs into Saturday, and aljal.toml's timezone may change under a running bot
        sched.add_job(self._safe(self.morning_brief), CronTrigger(minute="*", timezone=tz),
                      id="brief", misfire_grace_time=60)
        sched.add_job(self._safe(self.run_routines), CronTrigger(minute="*", timezone=tz), id="routines",
                      misfire_grace_time=60)
        # idempotent (state db), so one missed while the host slept runs on waking, however late
        checks = [(self.remind_due, "due", 1), (self.remind_overdue, "overdue", 2),
                  (self.remind_approvals, "approvals", 2), (self.remind_mail_replies, "mail_replies", 3)]
        if not self.messenger.home_tab:
            checks.append((self.refresh_homes, "home", 3))
        for job, job_id, first in checks:
            sched.add_job(self._safe(job), IntervalTrigger(minutes=30, timezone=tz), id=job_id, misfire_grace_time=None,
                          next_run_time=dt.datetime.now(tz) + dt.timedelta(minutes=first))
        sched.add_job(self._safe(self.forget_old_text), IntervalTrigger(days=1, timezone=tz), id="retention",
                      misfire_grace_time=None, next_run_time=dt.datetime.now(tz))
        if self.dev:   # the news of work started from a task card (dev_start.py)
            logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)   # else a line per poll
            sched.add_job(self._safe(self.dev.poll), IntervalTrigger(seconds=10, timezone=tz), id="dev")
        if self.recover:
            sched.add_job(self._safe(self.recover), id="recover", misfire_grace_time=None)   # now, once
        sched.start()
        self._scheduler = sched
        log.info("scheduler started: brief %s on weekdays to %s (DMs at each person's own time), due, overdue, "
                 "approval and mail-reply checks every 30 minutes, routines every minute, old conversation text daily",
                 cfg.brief.time,
                 cfg.brief.channel or "each person's DM only")
        return sched

    def stop(self) -> None:
        if self._scheduler:
            self._scheduler.shutdown(wait=False)
