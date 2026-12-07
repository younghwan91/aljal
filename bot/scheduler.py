"""Timed jobs, in-process (APScheduler), in the company timezone (aljal.toml, default KST).

- Weekday brief at [brief].time: `scripts/report.py --format <platform>` to [brief].channel when one
  is set, then each person's own part (`--owner @x`) by DM, only when they have something.
- Every 30 minutes: tasks due today or tomorrow that are not done get one DM to the
  owner. What was sent is kept in .aljal/state.db, so restarts never repeat it.
- Every 30 minutes: open tasks past due get one DM a day to whoever asked for them
  (task_followups.remind_overdue), with [3일 연장] [담당 변경] [취소]. Same state db.
- Every 30 minutes on weekdays: approvals still `requested` 24 hours after their card went out get
  the card again, once a day, to the approver (bot/approvals.py).
- Every 30 minutes on weekdays: mail drafts marked sent ([보냄]) [mail_followup] days business days ago
  get one "답장 왔나요?" DM to their person (bot/mail_followup.py). Same state db.
- Reminder DMs wait out the night (QUIET_FROM to QUIET_BEFORE).

No job calls the LLM: they read records, drafts and scripts output only, so a quiet day costs nothing.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Callable

from . import approvals, cards, mail_followup, task_followups
from .config import AppConfig
from .messenger import Card, Messenger
from .people import People
from .store import RecordStore, ScriptError, State

log = logging.getLogger(__name__)

OPEN_TASK = ("proposed", "open", "doing", "blocked")
QUIET_BEFORE, QUIET_FROM = 8, 21   # no reminder DMs at night; they go out at 08:00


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
        self._scheduler = None

    # ------------------------------------------------------------------ jobs

    def _report(self, *args: str) -> str:
        proc = self.store.run_script("report.py", *args, timeout=120)
        if proc.returncode != 0:
            raise ScriptError(f"report.py failed: {(proc.stderr or proc.stdout).strip()[-500:]}")
        return proc.stdout.strip()

    def _dm(self, user: str, content: str | Card) -> None:
        self.messenger.send_dm(user, content)

    def morning_brief(self) -> int:
        """Post the team brief and personal DMs. Returns the number of messages sent."""
        today = self.clock().date()
        key = f"brief:{today.isoformat()}"
        if today.weekday() >= 5 or self.state.was_sent(key):
            return 0
        sent = 0
        cfg = self.config()
        fmt = self.messenger.name
        team = self._report("--format", fmt) if cfg.brief.channel else ""
        if team:
            try:
                self.messenger.post(cfg.brief.channel, team)
                sent += 1
            except Exception:  # a wrong channel must not keep people from their own brief
                log.exception("team brief to %s failed", cfg.brief.channel)
        for person in self.people.reachable():
            try:
                data = json.loads(self._report("--format", "json", "--owner", person.handle) or "{}")
            except (json.JSONDecodeError, ScriptError) as e:
                log.warning("brief for %s skipped: %s", person.handle, e)
                continue
            if not has_items(data):
                continue
            mine = self._report("--format", fmt, "--owner", person.handle)
            if mine:
                self._dm(person.user_id(self.people.platform), mine)
                sent += 1
        self.state.mark_sent(key)
        return sent

    def remind_due(self) -> list[str]:
        """DM owners of open tasks due today or tomorrow, once per task, due date and kind."""
        now = self.clock()
        if not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        today = now.date()
        when = {today.isoformat(): "today", (today + dt.timedelta(days=1)).isoformat(): "tomorrow"}
        sent = []
        for task in self.store.all_of("task"):
            due = str(task.get("due") or "")
            if task.get("status") not in OPEN_TASK or due not in when:
                continue
            key = f"due:{task.get('id')}:{due}:{when[due]}"
            if self.state.was_sent(key):
                continue
            user = self.people.user_for(task.get("owner"))
            if not user:
                continue
            loaded = self.store.read(task["id"])
            body = loaded[1] if loaded else ""
            header = "오늘 마감" if when[due] == "today" else "내일 마감"
            self._dm(user, cards.task_card(task, body, header=header))
            self.state.mark_sent(key)
            sent.append(key)
        return sent

    def remind_approvals(self) -> list[str]:
        """Send approvers the card of an approval still waiting after 24 hours, once a day, on weekdays."""
        now = self.clock()
        if now.weekday() >= 5 or not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        return approvals.remind_waiting(self.store, self.people, self.messenger, self.state, now)

    def remind_overdue(self) -> list[str]:
        """DM requesters of open tasks past due, at most once per task a day."""
        now = self.clock()
        if not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        return task_followups.remind_overdue(self.store, self.people, self.state, self._dm, now.date())

    def remind_mail_replies(self) -> list[str]:
        """Ask "답장 왔나요?" about mail drafts marked sent N business days ago, once each, on weekdays."""
        now = self.clock()
        if now.weekday() >= 5 or not (QUIET_BEFORE <= now.hour < QUIET_FROM):
            return []
        return mail_followup.remind(self.store, self.people, self.state, self._dm, now.date(),
                                    self.config().mail_followup_days)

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
        hour, minute = cfg.brief.hour_minute
        sched = BackgroundScheduler(timezone=tz, job_defaults={"coalesce": True, "max_instances": 1,
                                                               "misfire_grace_time": 600})
        sched.add_job(self._safe(self.morning_brief), CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute,
                                                                  timezone=tz),
                      id="brief", misfire_grace_time=3600)
        sched.add_job(self._safe(self.remind_due), IntervalTrigger(minutes=30, timezone=tz), id="due",
                      next_run_time=dt.datetime.now(tz) + dt.timedelta(minutes=1))
        sched.add_job(self._safe(self.remind_overdue), IntervalTrigger(minutes=30, timezone=tz), id="overdue",
                      next_run_time=dt.datetime.now(tz) + dt.timedelta(minutes=2))
        sched.add_job(self._safe(self.remind_approvals), IntervalTrigger(minutes=30, timezone=tz), id="approvals",
                      next_run_time=dt.datetime.now(tz) + dt.timedelta(minutes=2))
        sched.add_job(self._safe(self.remind_mail_replies), IntervalTrigger(minutes=30, timezone=tz),
                      id="mail_replies", next_run_time=dt.datetime.now(tz) + dt.timedelta(minutes=3))
        sched.start()
        self._scheduler = sched
        log.info("scheduler started: brief %s on weekdays to %s, due, overdue, approval and mail-reply checks "
                 "every 30 minutes",
                 cfg.brief.time, cfg.brief.channel or "each person's DM only")
        return sched

    def stop(self) -> None:
        if self._scheduler:
            self._scheduler.shutdown(wait=False)
