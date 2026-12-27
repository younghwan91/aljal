"""Buttons and forms. Every state change a person confirms happens here, in code.

Each handler first checks, against INV-PEOPLE's user id column of the running platform
(`Slack ID`), that the person who pressed is the one allowed to: the spender for an
expense, the approver for an approval, the owner for a task (its requester for the
late/stuck card, task_followups.py), the uploader or the meeting owner for a meeting's open
items (triage.py), the person themselves for their own settings (person_settings.py), the person who asked for a
thread's task preview (thread_tasks.py), the person a mail draft was written for (mail_followup.py), the spender for
[일정대로 채우기] and for whether a card line is their expense's (match_ask.py), the person themselves for
[캘린더 끊기] (calendars.py) and for [등록] on a routine (routines.py), the person who asked for a team memory note to be saved or removed (team_memory.py), the person who
gave a staff turn the work for a team note that turn wrote after outside text (team_notes.py), the author of
a channel message or a person it mentions for its "기록할까요?" card (proactive.py), an owner in aljal.toml for an AI
team's report and cap cards (reports.py). Anyone else gets a
refusal only they can see, and nothing is written. The person who pressed becomes
`reviewed_by`.

Clicks and form submissions arrive as neutral `messenger.Click` / `messenger.Submission`;
every platform goes through these same handlers.

A button that decides something is stamped with what its card showed (cards.py): pressed after the record
changed, it writes nothing and the card is redrawn. Every button and form of one record waits for the same lock.

Handlers return a short outcome string ("ok", "denied", "stale", "invalid",
"missing", "modal", "busy") so tests and logs can tell what happened.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import logging
import threading
from typing import Callable

from . import (approvals, calendars, cards, expense_chase, expense_checks, match_ask, person_settings, restart,
               routines, team_memory, triage)
from .mail_followup import MailFollowups
from .config import AppConfig
from .messenger import Card, Click, Confirm, Messenger, Submission
from .people import People
from .proactive import Proactive
from .store import NOT_STORED, Change, LockBusy, RecordStore, State
from .task_followups import TaskFollowups, requester_buttons, resolve_due
from .thread_tasks import ThreadTasks

log = logging.getLogger(__name__)

FixHandler = Callable[[str, str, str, str, str], None]  # (doc_id, owner handle, user id, text, channel)
DRAFT = ("needs_info",)     # an expense still waiting for its spender
BUSY = "다른 요청을 처리하는 중이에요. 잠시 뒤에 다시 해 주세요."
FAILED = "처리하다가 문제가 생겼어요. 저장됐을 수도 있으니 기록 상태를 먼저 확인해 주세요."


def fix_key(doc_id: str) -> str:
    return f"fix:{doc_id}"


class Actions:
    def __init__(self, store: RecordStore, people: People, messenger: Messenger, state: State,
                 config: Callable[[], AppConfig], on_fix: FixHandler | None = None,
                 clock: Callable[[], dt.datetime] | None = None):
        self.store = store
        self.people = people
        self.messenger = messenger
        self.state = state
        self.config = config
        self.on_fix = on_fix
        self.clock = clock or (lambda: self.config().now())
        self.work = restart.OpenWork(state.path, messenger.name)   # what a restart would cut off (restart.py)
        self.followups = TaskFollowups(self)   # task due dates, hand-offs and the requester's card
        self.triage = triage.Triage(store, people, messenger, state.path, lambda: self.clock(), self.try_card)
        self.prefs = person_settings.SettingsDB(state.path)   # per-person settings, never in the records
        self.threads = ThreadTasks(self)       # a thread's tasks on one preview card (thread_tasks.py)
        self.mail = MailFollowups(self)        # [보냄] on mail drafts, then "답장 왔나요?" (mail_followup.py)
        # secret iCal addresses (state db only) and the [일정대로 채우기] / [캘린더 끊기] buttons (calendars.py)
        self.calendars = calendars.Calendars(state.path, people, lambda: self.clock())
        self.calendar_buttons = calendars.Buttons(self)
        # scheduled read-only requests (state db only) and their [등록] / [취소] card (routines.py)
        self.routines = routines.RoutineDB(state.path)
        self.routine_buttons = routines.RoutineButtons(self)
        self.match = match_ask.Buttons(self)      # is this card line the expense's payment? (match_ask.py)
        self.memory = team_memory.Buttons(self)   # 기억해 / 잊어 cards: records/memory.md (team_memory.py)
        self.proactive = Proactive(self)       # "기록할까요?" under channel messages (proactive.py)
        self.dev = None                        # [개발 시작] (dev_start.DevDesk): Discord team mode only
        self.reports = None                    # [승인] [수정 요청] [계속] [멈춤] (reports.Buttons): team mode only

    @staticmethod
    def background(job: Callable[[], None]) -> None:
        """Run an agent run a click asked for off the click's thread and the store lock (tests run it inline)."""
        def run():
            try:
                job()
            except Exception:  # the card says what is still open; the details go to the log
                log.exception("background job after a click failed")
        threading.Thread(target=run, daemon=True, name="aljal-after-click").start()

    # ------------------------------------------------------------------ sending

    def notify(self, handle: str | None, text: str) -> bool:
        """Tell a person by DM. False when it did not reach them: their DMs may be closed, and what is told about
        is written already, so it never stops the caller."""
        user = self.people.user_for(handle)
        if not user:
            log.info("cannot notify %s: no %s in INV-PEOPLE", handle, self.messenger.id_column)
            return False
        try:
            self.messenger.send_dm(user, text)
        except Exception:
            log.exception("could not tell %s", handle)
            return False
        return True

    def task_card(self, doc: dict, body: str) -> Card:
        card = cards.task_card(doc, body)
        return self.dev.with_button(card, doc) if self.dev else card

    def card_for(self, doc: dict, body: str) -> tuple[str | None, Card] | None:
        """(recipient handle, card) for a record that waits on a person, else None."""
        t, status = doc.get("type"), doc.get("status")
        if t == "expense" and status == "needs_info":
            return doc.get("owner"), self.expense_view(doc, body)[0]
        if t == "approval" and status == "requested":
            return doc.get("approver"), cards.approval_card(doc, body)
        if t == "task" and status in ("proposed", "open", "doing", "blocked"):
            return doc.get("owner"), self.task_card(doc, body)
        if t == "project" and status == "review":
            return doc.get("owner"), cards.report_card(doc, body)
        return None

    def confirm_for(self, action_id: str, doc_id: str, user: str) -> Confirm | None:
        """The question a button asks before it counts, as the record's current card has it. None for a card
        drawn before the record changed, and for a `user` who may not press the button (the question has titles and
        amounts): its handler then says so instead of asking."""
        loaded = self.store.read(cards.record_of(doc_id))
        if not loaded:
            return None
        doc = loaded[0]
        recipient, card = self.card_for(*loaded) or (None, None)
        if doc.get("type") == "expense" and doc.get("status") == "recorded":   # [사후 품의 올리기] stays on it
            recipient, card = doc.get("owner"), self.confirmed_view(*loaded)
        buttons = [(b, recipient) for b in (card.buttons if card else ())]
        buttons += [(b, doc.get("requested_by")) for b in requester_buttons(doc)]
        return next((b.confirm for b, who in buttons if b.action_id == action_id
                     and (cards.STAMP not in doc_id or b.value == doc_id) and self._may_press(user, who, action_id)), None)

    def _may_press(self, user: str, who: str | None, action_id: str) -> bool:
        """The rule of the button's own handler: the person the card is for, or any owner for an AI team's report."""
        if action_id in cards.PROJECT_IDS:
            return bool(self.reports and self.reports.owner(user))
        return self.people.is_person(user, who)

    def send_card(self, doc_id: str, new: bool = False) -> str:
        """Post (or refresh) the card for a record. Returns "sent", "updated", "none" or "no_id:@x"."""
        loaded = self.store.read(doc_id)
        if not loaded:
            return "none"
        doc, body = loaded
        found = self.card_for(doc, body)
        if found is None:
            return "none"
        recipient, card = found
        user = self.people.user_for(recipient)
        if not user:   # also for the card they have from before: what changed is not for someone who left
            return f"no_id:{recipient}"
        known = None if new else self.state.card(doc_id)
        if known:
            self.messenger.update(known[0], known[1], card)
            return "updated"
        sent = self.messenger.send_dm(user, card)
        self.state.set_card(doc_id, sent.channel, sent.message)
        field = self.messenger.card_field
        if field and doc.get("type") in ("task", "approval"):
            res = self.store.update(doc_id, {field: sent.message},
                                    message=f"records: note {self.messenger.label} card of {doc_id}")
            if not res.ok:
                log.warning("could not store %s on %s: %s", field, doc_id, res.errors)
        return "sent"

    def try_card(self, doc_id: str, new: bool = False) -> str:
        """`send_card` for a record just written: "failed" when the messenger refused it, never an exception."""
        try:
            return self.send_card(doc_id, new)
        except Exception:
            log.exception("card of %s failed", doc_id)
            return "failed"

    def confirmed_again(self, doc_id: str) -> None:
        """Redraw the card of a confirmed expense that changed. Without one, a new card goes out when it still has a
        button ([사후 품의 올리기]): the brief points there."""
        loaded, known = self.store.read(doc_id), self.state.card(doc_id)
        if not loaded or loaded[0].get("status") != "recorded":
            return
        card, user = self.confirmed_view(*loaded), self.people.user_for(loaded[0].get("owner"))
        if known:
            self.redraw(*known, card)
        elif card.buttons and user:
            try:
                sent = self.messenger.send_dm(user, card)
                self.state.set_card(doc_id, sent.channel, sent.message)
            except Exception:
                log.exception("card of %s failed", doc_id)

    def take_card(self, doc_id: str, before: str | None) -> None:
        """The record waits for another person than `before` now: the card `before` has loses its buttons, and the next
        `send_card` posts a new one to whom it waits for. The card of someone who left stays as it is."""
        loaded = self.store.read(doc_id)
        if not loaded:
            return
        doc, body = loaded
        kind = doc.get("type")
        now = doc.get("approver" if kind == "approval" else "owner")
        if now == before:   # changed and changed back
            return
        old = self.state.card(doc_id)
        self.state.forget_card(doc_id)
        if not old or not self.people.user_for(before):
            return
        if kind == "expense":
            card, role = self.expense_view(doc, body, buttons=False)[0], "쓴 사람이"
        elif kind == "approval":
            card, role = cards.approval_card(doc, body, buttons=False), "승인자가"
        else:
            card, role = self.task_card(doc, body), "담당이"
        self._close_card(*old, card, f"{role} {now}(으)로 바뀌었어요 — {self._stamp()}")

    def card_again(self, doc_id: str) -> str:
        """The file of an expense was sent again: one that still waits for its owner sends them its card again (the first
        may never have gone out). Returns what to add to the answer, which never says whose expense it is."""
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("status") != "needs_info":
            return ""
        old = self.state.card(doc_id)
        if self.try_card(doc_id, new=True) != "sent":
            return ""
        if old and self.messenger.edits_old(old[0]):
            self._close_card(*old, self.expense_view(*loaded, buttons=False)[0],
                             f"다시 보냈어요. 아래 새 카드에서 눌러 주세요 — {self._stamp()}")
        return f" `{doc_id}`은(는) 아직 확인 전이라 쓴 사람에게 확인 카드를 다시 보냈어요."

    def not_sent(self, sent: str, who: str | None) -> str:
        """Why a card did not reach `who`, from `try_card`'s result; "" when it did."""
        if sent == "failed":
            return f"{who}에게 카드를 보내지 못했어요. DM이 막혀 있을 수 있어요"
        if sent.startswith("no_id:"):
            if why := self.people.unreachable_by(who):
                return f"{who}에게 카드를 보내지 못했어요. {why}"
            return f"{who}의 {self.messenger.id_column}가 없어 카드를 보내지 못했어요"
        return ""

    def redraw(self, channel: str, message: str, card: Card) -> None:
        """Edit a card in place. What it shows is written already: a failed edit is logged and changes nothing."""
        if channel and message:
            try:
                self.messenger.update(channel, message, card)
            except Exception:
                log.warning("could not redraw the card %s", message, exc_info=True)

    # ------------------------------------------------------------------ helpers

    def _deny(self, click: Click, who: str | None, what: str) -> str:
        self.messenger.reply_private(click, f"이 버튼은 {who or '담당자'}만 누를 수 있어요 ({what}).")
        return "denied"

    def _stale(self, click: Click, doc: dict) -> str:
        self.messenger.reply_private(click, f"`{doc.get('id')}`는 이미 처리됐어요 (지금 상태: {doc.get('status')}).")
        return "stale"

    def _outdated(self, click: Click, card: Card) -> str:
        """A press on a card drawn before the record changed: nothing is written; `card` (current) replaces it."""
        self.redraw(click.channel, click.message, card.noted(f"내용이 바뀌어 새로 보여드려요 — {self._stamp()}"))
        self.messenger.reply_private(click, f"`{cards.record_of(click.value)}`는 이 카드를 보낸 뒤에 내용이 바뀌었어요. "
                                            "바뀐 내용을 확인하고 다시 눌러 주세요.")
        return "stale"

    def _invalid(self, click: Click, errors: list[str]) -> str:
        self.messenger.reply_private(click, NOT_STORED if errors == [NOT_STORED] else
                                     "기록을 저장하지 못했어요:\n" + "\n".join(f"• {expense_checks.for_person(e)}" for e in errors[:5]))
        return "invalid"

    def _load(self, doc_id: str, doc_type: str, click: Click):
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != doc_type:
            self.messenger.reply_private(click, f"`{doc_id}` 기록을 찾을 수 없어요.")
            return None
        return loaded

    def _check(self, doc_id: str, doc_type: str, click: Click, field: str, role: str, allowed: tuple[str, ...]):
        """(outcome, None) when the record is gone, `click.user` is not the person in its `field` (`role` says
        who that is in the refusal) or its status is not one of `allowed`; else (None, (doc, body))."""
        loaded = self._load(doc_id, doc_type, click)
        if not loaded:
            return "missing", None
        doc = loaded[0]
        if not self.people.is_person(click.user, doc.get(field)):
            return self._deny(click, doc.get(field), role), None
        if doc.get("status") not in allowed:
            return self._stale(click, doc), None
        return None, loaded

    def _check_form(self, sub: Submission, doc_type: str, field: str, allowed: tuple[str, ...], *, verb: str,
                    too_late: str):
        """The same check again for a submitted form (a form can be forged or outlive the card), refused in the
        form itself: "`field`만 `verb` 수 있어요.", and `too_late` (may name the `{status}`) once the record moved on."""
        loaded = self.store.read(cards.record_of(sub.meta.get("id", "")))
        if not loaded or loaded[0].get("type") != doc_type:
            sub.reject("기록을 찾을 수 없어요.")
            return "missing", None
        doc = loaded[0]
        if not self.people.is_person(sub.user, doc.get(field)):
            sub.reject(f"{doc.get(field)}만 {verb} 수 있어요.")
            return "denied", None
        if doc.get("status") not in allowed:
            sub.reject(too_late.format(status=doc.get("status")))
            return "stale", None
        return None, loaded

    @staticmethod
    def _card_click(sub: Submission) -> Click:
        """The card a form was opened from, to edit it and to answer the person privately."""
        m = sub.meta
        return Click("", m.get("id", ""), sub.user, m.get("channel", ""), m.get("ts", ""), sub.handle)

    def _close_card(self, channel: str, message: str, card: Card, note: str) -> None:
        self.redraw(channel, message, card.closed(note))

    def _stamp(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M")

    def _today(self) -> str:
        return self.clock().date().isoformat()

    # ------------------------------------------------------------------ dispatch

    def on_click(self, click: Click) -> str:
        """The outcome of a press. An error no handler expected is told to the person: "error"."""
        try:
            return self._click(click)
        except Exception:
            log.exception("button %s on %s failed", click.action_id, click.value)
            self._tell_failed(click)
            return "error"

    def on_form(self, sub: Submission) -> str:
        try:
            if why := self.people.clash(sub.user):
                sub.reject(why)
                return "denied"
            return self._form(sub)
        except Exception:
            log.exception("form %s on %s failed", sub.form, sub.meta.get("id"))
            try:
                sub.accept()   # close it if it is still open; a second time does nothing
            except Exception:
                log.warning("could not close the form", exc_info=True)
            self._tell_failed(self._card_click(sub))
            return "error"

    def _tell_failed(self, click: Click) -> None:
        try:
            self.messenger.reply_private(click, FAILED)
        except Exception:
            log.warning("could not tell %s that it failed", click.user, exc_info=True)

    def _click(self, click: Click) -> str:
        aid, doc_id = click.action_id, click.value
        if why := self.people.clash(click.user):
            self.messenger.reply_private(click, why)
            return "denied"
        handler = {
            cards.EXPENSE_CONFIRM: self.expense_confirm,
            cards.EXPENSE_FIX: self.expense_fix,
            cards.APPROVAL_APPROVE: self.approval_approve,
            cards.APPROVAL_REJECT: self.approval_reject,
            cards.TASK_ACCEPT: self.task_accept,
            cards.TASK_DONE: self.task_done,
            cards.TASK_BLOCKED: self.task_blocked,
            cards.TASK_RESUME: self.task_resume,
            cards.EXPENSE_PHOTO: self.expense_photo,
            cards.EXPENSE_NO_RECEIPT: self.expense_no_receipt,
            cards.EXPENSE_LATE_APPROVAL: self.expense_late_approval,
            **dict.fromkeys(cards.TRIAGE_IDS, self.triage_click),
            **dict.fromkeys(cards.SETTING_IDS, self.setting_click),
        }.get(aid) or self.followups.clicks().get(aid) or self.threads.clicks().get(aid) or self.mail.clicks().get(aid) \
            or self.calendar_buttons.clicks().get(aid) or self.routine_buttons.clicks().get(aid) \
            or self.match.clicks().get(aid) or self.memory.clicks().get(aid) or self.proactive.clicks().get(aid) \
            or (self.reports.clicks().get(aid) if self.reports else None) \
            or (self.dev.clicks().get(aid) if self.dev else None)
        if handler is None:
            if aid in cards.PROJECT_IDS:
                self.messenger.reply_private(click, "지금은 AI 팀이 꺼져 있어요. aljal.toml의 [[team]] 설정을 확인해 주세요.")
            return "invalid"
        record = cards.record_of(doc_id)
        try:
            # read, check and write as one step, so a double click acts once
            with self.store.doc_lock(record), self._noted(record, click.user):
                outcome = handler(record if aid in cards.STAMPED else doc_id, click)
        except LockBusy:
            log.warning("button %s on %s: the record stayed busy", aid, doc_id)
            self.messenger.reply_private(click, BUSY)
            return "busy"
        log.info("button %s on %s by %s: %s", aid, doc_id, click.user, outcome)
        if self.reports:
            self.reports.after(aid, doc_id, outcome)
        return outcome

    def _noted(self, record: str, user: str):
        """Around a button of an approval or a task: a stop between its commit and its messages is made good."""
        loaded = self.store.read(record) if record.startswith(("APR-", "TASK-")) else None
        if not loaded:
            return contextlib.nullcontext()
        return self.work.during("button", f"button:{record}", user=user, docs=(record,), ref=restart.snapshot(loaded[0]))

    def _form(self, sub: Submission) -> str:
        text = (sub.text or "").strip()
        if not text:
            sub.reject("내용을 적어 주세요.")
            return "invalid"
        record = cards.record_of(sub.meta.get("id", ""))
        handler = {
            cards.VIEW_TASK_BLOCKED: self.task_blocked_submit,
            cards.VIEW_APPROVAL_REJECT: self.approval_reject_submit,
            cards.VIEW_TRIAGE_DUE: self.triage_due_submit,
            **self.followups.forms(),
        }.get(sub.form)
        try:
            if handler:
                with self.store.doc_lock(record), self._noted(record, sub.user):
                    return handler(sub, text)
            if sub.form == cards.VIEW_EXPENSE_FIX:
                return self.expense_fix_submit(sub, text)   # no lock: the agent's run is inside
            if sub.form == cards.VIEW_NO_RECEIPT:
                return self.expense_no_receipt_submit(sub, text)   # locks its own write
            if thread_form := self.threads.forms().get(sub.form):
                return thread_form(sub, text)   # the agent's run goes to the background, off the lock
        except LockBusy:
            log.warning("form %s on %s: the record stayed busy", sub.form, record)
            sub.reject(BUSY)
            return "busy"
        sub.accept()
        return "invalid"

    # ------------------------------------------------------------------ expense

    def _own_draft(self, doc_id: str, click: Click):
        """The check of every button on an expense that waits for its spender."""
        return self._check(doc_id, "expense", click, "owner", "쓴 사람", DRAFT)

    def expense_confirm(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._own_draft(doc_id, click)
        if outcome:
            return outcome
        doc, body = loaded
        if cards.changed(click.value, cards.expense_fingerprint(doc, body)):
            return self._outdated(click, self.expense_view(doc, body)[0])
        owner = doc.get("owner")
        changes = [Change(doc_id=doc_id, fields={"status": "recorded", "reviewed_by": owner})]
        apr_id = doc.get("approval")
        with self.store.doc_lock(apr_id or ""):   # another receipt of the same approval waits: no lost link
            apr = self.store.read(apr_id) if apr_id else None
            if apr:
                linked = [x for x in (apr[0].get("expenses") or []) if x]
                fields = {"expenses": linked + ([doc_id] if doc_id not in linked else [])}
                if apr[0].get("status") == "approved":
                    fields["status"] = "purchased"  # the first receipt of an approved purchase
                changes.append(Change(doc_id=apr_id, fields=fields))
            res = self.store.write(changes, f"records: {doc_id} confirmed by {owner}")
        if not res.ok:
            return self._invalid(click, res.errors)
        card = self.confirmed_view({**doc, **changes[0].fields}, body)
        note = f"확인됨 — {owner}, {self._stamp()}"
        if apr:
            note += f" · `{apr_id}` {approvals.spend_line(self.store, apr_id)}"
            if self.people.user_for(apr[0].get("approver")):   # the card is in the approver's DM
                approvals.refresh_card(self.store, self.state, self.messenger, apr_id)
        self.redraw(click.channel, click.message, card.noted(note))
        return "ok"

    def expense_late_approval(self, doc_id: str, click: Click) -> str:
        """[사후 품의 올리기]: the spender turns an expense over the threshold into a requested approval. One they
        confirmed already is only linked to it: it stays confirmed."""
        outcome, loaded = self._check(doc_id, "expense", click, "owner", "쓴 사람", (*DRAFT, "recorded"))
        if outcome:
            return outcome
        doc, body = loaded
        owner = doc.get("owner")
        linked = approvals.linked_approval(self.store, doc)
        if linked:
            self.messenger.reply_private(click, f"`{doc_id}`에는 이미 품의 `{linked}`가 연결돼 있어요.")
            return "stale"
        rules = self.config().approval
        approver = approvals.late_approver(self.store, rules, doc)
        if not approver:
            self.messenger.reply_private(click, f"`{doc_id}` {cards.won(doc.get('amount'))}은 품의 기준"
                                                f"({cards.won(rules.threshold)}) 미만이라 품의가 필요 없어요.")
            return "stale"
        unspent = approvals.unspent_for(self.store, doc)
        if unspent and click.value != cards.late_value(doc, unspent):   # their card did not name these
            return self._outdated(click, self.confirmed_view(doc, body) if doc.get("status") == "recorded"
                                  else self.expense_view(doc, body)[0])
        draft = approvals.late_approval_draft(doc, body, approver)
        res = self.store.create("approval", title=draft.title, owner=owner, date=self._today(), fields=draft.fields,
                                body=draft.body, by="human",
                                message=f"records: add {{ids}} (approval after the fact for {doc_id}) by {owner}")
        if not res.ok:
            return self._invalid(click, res.errors)
        apr_id = res.id
        link = self.store.update(doc_id, {"approval": apr_id}, message=f"records: link {doc_id} to {apr_id}")
        if not link.ok:   # the approval's `expenses` still names it, so the brief counts it either way
            log.warning("could not link %s to %s: %s", doc_id, apr_id, link.errors)
        unsent = self.not_sent(self.try_card(apr_id, new=True), approver)
        note = f"사후 품의 `{apr_id}` 올림 — {approver} 승인 대기, {self._stamp()}" + (f" ({unsent})" if unsent else "")
        now = self.store.read(doc_id)
        card = self.confirmed_view(*now) if now[0].get("status") == "recorded" else self.expense_view(*now)[0]
        self.redraw(click.channel, click.message, card.noted(note))
        return "ok"

    def expense_fix(self, doc_id: str, click: Click) -> str:
        outcome, _ = self._own_draft(doc_id, click)
        if outcome:
            return outcome
        self.messenger.open_form(click, cards.fix_form(doc_id, click.channel, click.message))
        return "modal"

    def expense_fix_submit(self, sub: Submission, text: str) -> str:
        meta = sub.meta
        doc_id = meta.get("id", "")
        outcome, loaded = self._check_form(sub, "expense", "owner", DRAFT, verb="고칠",
                                           too_late="이미 확정된 기록이에요.")
        if outcome:
            return outcome
        doc, body = loaded
        sub.accept()
        card = cards.expense_card(doc, body, buttons=False)
        self._hand_to_fix(doc_id, doc.get("owner"), sub.user, text, meta.get("channel", ""), lambda: self._close_card(
            meta.get("channel", ""), meta.get("ts", ""), card, f"고치는 중: {text[:200]}"))
        return "ok"

    def _hand_to_fix(self, doc_id: str, owner: str, user: str, text: str, channel: str,
                     close: Callable[[], None]) -> None:
        """Close the card and let the agent correct the record from the person's words. The correction outlives this
        call (`Secretary.start_fix` runs it in a thread), so its end is what ends the open work."""
        self.work.begin("fix", fix_key(doc_id), user=user, docs=(doc_id,))
        try:
            close()
            if self.on_fix:
                self.on_fix(doc_id, owner, user, text, channel)
                return
        except Exception:
            self.work.end(fix_key(doc_id))
            raise
        self.work.end(fix_key(doc_id))

    def expense_view(self, doc: dict, body: str, buttons: bool = True) -> tuple[Card, list[str]]:
        """The card of an expense waiting for its owner, with company-rule warnings, and what it still misses."""
        checks = expense_checks.check(self.store, doc.get("id", ""))
        # the owner's calendar event near the payment time, with [일정대로 채우기] (calendars.py)
        hint = (lambda card: self.calendar_buttons.on_card(card, doc, body)) if buttons else (lambda card: card)
        late = approvals.late_approver(self.store, self.config().approval, doc) if buttons else ""
        unspent = approvals.unspent_for(self.store, doc) if late else ()
        twin = "\n".join(filter(None, (expense_checks.twin_line(self.store, doc), match_ask.cancel_line(self.store, doc)))) if buttons else ""
        if expense_chase.is_card_draft(doc):   # a card payment with no receipt yet
            left = expense_chase.missing(doc, body) + list(checks.missing)
            return hint(cards.chase_card(doc, body, left, buttons, checks.warnings, late, unspent, twin)), left
        return (hint(cards.expense_card(doc, body, buttons, checks.warnings, checks.missing, late_approval=late, unspent=unspent,
                                        twin=twin)),
                list(checks.missing))

    def confirmed_view(self, doc: dict, body: str) -> Card:
        """The card of an expense its owner confirmed."""
        build = cards.chase_card if expense_chase.is_card_draft({**doc, "status": "needs_info"}) else cards.expense_card
        late = approvals.late_approver(self.store, self.config().approval, doc)
        return cards.confirmed_card(build(doc, body, buttons=False, twin=match_ask.cancel_line(self.store, doc)), doc, late,
                                    approvals.unspent_for(self.store, doc) if late else ())

    # ------------------------------------------------------------------ expense: card payment without a receipt

    def expense_photo(self, doc_id: str, click: Click) -> str:
        """[사진 보낼게요]: the owner's next photo in the DM becomes this draft's receipt (main.flow_receipt)."""
        outcome, loaded = self._own_draft(doc_id, click)
        if outcome:
            return outcome
        doc, body = loaded
        self.state.wait_photo(click.user, doc_id)
        found = self.card_for(doc, body)
        if found:
            self.redraw(click.channel, click.message,
                        found[1].noted(f"사진을 기다려요 — 이 대화에 영수증 사진을 보내 주세요 ({self._stamp()})"))
        return "ok"

    def expense_no_receipt(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._own_draft(doc_id, click)
        if outcome:
            return outcome
        doc, body = loaded
        self.messenger.open_form(click, cards.no_receipt_form(doc_id, click.channel, click.message,
                                                              self.expense_view(doc, body)[1]))
        return "modal"

    def expense_no_receipt_submit(self, sub: Submission, text: str) -> str:
        """The reason goes into '## 용도' and evidence stays none. Still missing something: the agent fills it in
        from the same words (the [고칠게요] path); otherwise the card offers [이대로 확정]."""
        meta = sub.meta
        doc_id, channel, ts = meta.get("id", ""), meta.get("channel", ""), meta.get("ts", "")
        with self.store.doc_lock(doc_id):
            outcome, loaded = self._check_form(sub, "expense", "owner", DRAFT, verb="적을",
                                               too_late="이미 확정된 기록이에요.")
            if outcome:
                return outcome
            doc, body = loaded
            owner = doc.get("owner")
            sub.accept()
            reason = " ".join(text.split())[:300]
            body = expense_chase.with_reason(body, reason)
            res = self.store.update(doc_id, {"evidence": "none"}, body=body,
                                    message=f"records: {doc_id} has no receipt, reason from {owner}")
            if not res.ok:
                return self._invalid(self._card_click(sub), res.errors)
        doc, body = self.store.read(doc_id)
        card, left = self.expense_view(doc, body)
        if left and self.on_fix:
            self._hand_to_fix(doc_id, owner, sub.user, f"영수증이 없어요 (사유: {reason}). 이 말에서 "
                              f"{', '.join(left)}을(를) 채워 주세요.", channel, lambda: self._close_card(
                                  channel, ts, card,
                                  f"사유를 적었어요. {', '.join(left)}을(를) 채우는 중 — {self._stamp()}"))
        else:
            self.redraw(channel, ts, card.noted(f"사유를 적었어요 — {self._stamp()}"))
        return "ok"

    # ------------------------------------------------------------------ approval

    def _requested(self, doc_id: str, click: Click):
        """The check of both buttons on an approval that waits for its approver."""
        return self._check(doc_id, "approval", click, "approver", "승인자", ("requested",))

    def approval_approve(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._requested(doc_id, click)
        if outcome:
            return outcome
        doc, body = loaded
        if cards.changed(click.value, cards.approval_fingerprint(doc, body)):
            return self._outdated(click, cards.approval_card(doc, body))
        approver = doc.get("approver")
        amount = int(doc.get("amount") or 0)
        chain = self.config().approval.chain(amount)
        stamp = self._stamp()
        # anyone but the last of the chain passes it on, also a first approver aljal.toml no longer names
        if len(chain) > 1 and approver != chain[-1]:
            nxt = chain[-1]
            new_body = body.rstrip("\n") + f"\n\n> 1차 승인: {approver} ({stamp})\n"
            res = self.store.update(doc_id, {"approver": nxt}, body=new_body,
                                    message=f"records: {doc_id} first approval by {approver}")
            if not res.ok:
                return self._invalid(click, res.errors)
            card = cards.approval_card(doc, body, buttons=False)
            self._close_card(click.channel, click.message, card, f"1차 승인함 — {approver}, {stamp}. {nxt} 승인 대기")
            unsent = self.not_sent(self.try_card(doc_id, new=True), nxt)
            self.notify(doc.get("owner"), f"`{doc_id}` 품의가 1차 승인됐어요 ({approver}). {nxt}의 승인을 기다려요."
                        + (f" ({unsent}.)" if unsent else ""))
            if unsent:   # the approver has just handed it on: they can tell the next one
                self.messenger.reply_private(click, f"1차 승인은 기록했는데 {unsent}. 직접 알려 주세요.")
            return "ok"
        before = approvals.money(self.store, doc_id)
        bought = bool(before and before["recorded"])   # after the fact: the receipt is already confirmed
        approved = doc.get("approved_amount")   # edited by hand, 0 too: what the card showed
        fields = {"status": "purchased" if bought else "approved", "decided_by": approver, "decided_at": stamp,
                  "approved_amount": approved if isinstance(approved, int) else amount, "reviewed_by": approver}
        res = self.store.update(doc_id, fields, message=f"records: {doc_id} approved by {approver}")
        if not res.ok:
            return self._invalid(click, res.errors)
        m = approvals.money(self.store, doc_id)
        line = approvals.spend.line(m) if m else ""
        card = cards.approval_card(doc, body, buttons=False, spend=line)
        self._close_card(click.channel, click.message, card,
                         f"승인됨 — {approver}, {stamp} (승인 금액 {cards.won(fields['approved_amount'])})")
        then = (f"연결된 지출까지 {line}." if m and m["spent"] else "구매하고 영수증 사진을 올려 주세요.")
        self.notify(doc.get("owner"), f"`{doc_id}` 품의가 승인됐어요 ({approver}, {cards.won(fields['approved_amount'])}). "
                                      + then)
        return "ok"

    def approval_reject(self, doc_id: str, click: Click) -> str:
        """[반려] asks for the reason first; the form's submission does the write."""
        outcome, loaded = self._requested(doc_id, click)
        if outcome:
            return outcome
        if cards.changed(click.value, cards.approval_fingerprint(*loaded)):
            return self._outdated(click, cards.approval_card(*loaded))
        self.messenger.open_form(click, cards.reject_form(click.value, click.channel, click.message))
        return "modal"

    def approval_reject_submit(self, sub: Submission, text: str) -> str:
        meta = sub.meta
        doc_id = cards.record_of(meta.get("id", ""))
        outcome, loaded = self._check_form(sub, "approval", "approver", ("requested",), verb="반려할",
                                           too_late="이미 처리된 품의예요 (지금 상태: {status}).")
        if outcome:
            return outcome
        doc, body = loaded
        if cards.changed(meta.get("id", ""), cards.approval_fingerprint(doc, body)):
            sub.reject("반려 창을 연 뒤에 품의 내용이 바뀌었어요. 카드를 확인하고 [반려]를 다시 눌러 주세요.")
            self.redraw(meta.get("channel", ""), meta.get("ts", ""), cards.approval_card(doc, body))
            return "stale"
        approver = doc.get("approver")
        sub.accept()
        reason = " ".join(text.split())[:300]
        stamp = self._stamp()
        fields = {"status": "rejected", "decided_by": approver, "decided_at": stamp, "reviewed_by": approver}
        new_body = body.rstrip("\n") + f"\n\n> 반려: {approver} ({stamp}) {reason}\n"
        res = self.store.update(doc_id, fields, body=new_body, message=f"records: {doc_id} rejected by {approver}")
        if not res.ok:
            return self._invalid(self._card_click(sub), res.errors)
        card = cards.approval_card(doc, body, buttons=False)
        self._close_card(meta.get("channel", ""), meta.get("ts", ""), card, f"반려됨 — {approver}, {stamp}: {reason}")
        self.notify(doc.get("owner"), f"`{doc_id}` 품의가 반려됐어요 ({approver}). 사유: {reason}\n"
                                      f"궁금한 점은 {approver}에게 물어봐 주세요.")
        for x in self.store.all_of("expense"):   # the card of its spending offers [사후 품의 올리기] again
            known = self.state.card(x["id"]) if x.get("approval") == doc_id else None
            if known and x.get("status") in DRAFT:
                self.try_card(x["id"])
            elif known and x.get("status") == "recorded":
                self.confirmed_again(x["id"])
        return "ok"

    # ------------------------------------------------------------------ task

    def _task(self, doc_id: str, click: Click, allowed: tuple[str, ...]):
        return self._check(doc_id, "task", click, "owner", "담당자", allowed)

    def _task_form(self, sub: Submission, field: str, allowed: tuple[str, ...]):
        """The check of a task's forms: `field` is `owner`, or `requested_by` for the requester's card."""
        return self._check_form(sub, "task", field, allowed, verb="바꿀",
                                too_late="지금 상태({status})에서는 바꿀 수 없어요.")

    def _task_write(self, doc: dict, body: str, fields: dict, verb: str, click: Click, note: str) -> str:
        res = self.store.update(doc["id"], fields, message=f"records: {doc['id']} {verb} by {doc['owner']}")
        if not res.ok:
            return self._invalid(click, res.errors)
        new = {**doc, **{k: v for k, v in fields.items() if v is not None}}
        self.redraw(click.channel, click.message, self.task_card(new, body).noted(note))
        return "ok"

    def task_accept(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._task(doc_id, click, ("proposed",))
        if outcome:
            return outcome
        doc, body = loaded
        r = self._task_write(doc, body, {"status": "open", "reviewed_by": doc["owner"]}, "accepted",
                             click, f"수락함 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.notify(doc.get("requested_by"), f"{doc['owner']}님이 `{doc_id}` {doc.get('title', '')}을(를) 수락했어요.")
        return r

    def task_done(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._task(doc_id, click, ("proposed", "open", "doing", "blocked"))
        if outcome:
            return outcome
        doc, body = loaded
        fields = {"status": "done", "done_at": self._today(), "reviewed_by": doc["owner"]}
        r = self._task_write(doc, body, fields, "done", click, f"완료 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.notify(doc.get("requested_by"), f"{doc['owner']}님이 `{doc_id}` {doc.get('title', '')}을(를) 끝냈어요.")
        return r

    def task_blocked(self, doc_id: str, click: Click) -> str:
        outcome, _ = self._task(doc_id, click, ("proposed", "open", "doing"))
        if outcome:
            return outcome
        self.messenger.open_form(click, cards.blocked_form(doc_id, click.channel, click.message))
        return "modal"

    def task_blocked_submit(self, sub: Submission, text: str) -> str:
        outcome, loaded = self._task_form(sub, "owner", ("proposed", "open", "doing"))
        if outcome:
            return outcome
        doc, body = loaded
        sub.accept()
        reason = " ".join(text.split())[:300]
        fields = {"status": "blocked", "blocked_reason": reason, "reviewed_by": doc["owner"]}
        r = self._task_write(doc, body, fields, "blocked", self._card_click(sub), f"막힘 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.followups.tell_requester(sub.meta.get("id", ""))   # the reason, with [3일 연장] [담당 변경] [취소]
        return r

    def task_resume(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._task(doc_id, click, ("blocked",))
        if outcome:
            return outcome
        doc, body = loaded
        fields = {"status": "doing", "blocked_reason": None, "reviewed_by": doc["owner"]}
        return self._task_write(doc, body, fields, "resumed", click, f"다시 시작 — {self._stamp()}")

    # ------------------------------------------------------------------ meeting triage

    def _triage_item(self, value: str, user: str, refuse: Callable[[str], None]):
        """(outcome, item): the open item behind a button, if `user` is its uploader or the meeting owner."""
        item = self.triage.find(value)
        if item is None:
            refuse("이 항목을 찾을 수 없어요 (오래된 카드일 수 있어요).")
            return "missing", None
        allowed = self.triage.allowed(item)
        if not any(self.people.is_person(user, h) for h in allowed):
            refuse(f"이 버튼은 {' 또는 '.join(allowed) or '녹취를 올린 사람'}만 누를 수 있어요 (녹취를 올린 사람, 회의 진행자).")
            return "denied", None
        if item.state != "open":
            refuse(f"{item.n}번 항목은 이미 정리됐어요 ({item.task or '버림'}).")
            return "stale", None
        return None, item

    def triage_click(self, value: str, click: Click) -> str:
        outcome, item = self._triage_item(value, click.user, lambda text: self.messenger.reply_private(click, text))
        if outcome:
            return outcome
        if click.action_id == cards.TRIAGE_DUE_ASK:
            self.messenger.open_form(click, triage.due_form(item, click.channel, click.message))
            return "modal"
        choice = triage.parse_value(value)[2]
        outcome, errors = self.triage.apply(item, click.action_id, choice, self.people.handle_for(click.user),
                                            click.channel, click.message)
        return self._invalid(click, errors) if outcome == "invalid" else outcome

    def triage_due_submit(self, sub: Submission, text: str) -> str:
        meta = sub.meta
        outcome, item = self._triage_item(meta.get("id", ""), sub.user, sub.reject)
        if outcome:
            return outcome
        today = self.clock().date()
        due = resolve_due(text, today)
        if due is None:
            sub.reject("날짜로 적어 주세요. 예: 2026-12-24, 12/24, 다음 주 수요일")
            return "invalid"
        if due < today:
            sub.reject(f"{due.isoformat()}는 지난 날짜예요.")
            return "invalid"
        sub.accept()
        card_click = Click("", item.value, sub.user, meta.get("channel", ""), meta.get("ts", ""), sub.handle)
        words = " ".join(text.split())[:100]
        outcome, errors = self.triage.apply(item, cards.TRIAGE_DUE, due.isoformat(), self.people.handle_for(sub.user),
                                            card_click.channel, card_click.message,
                                            due_text="" if words == due.isoformat() else words)
        return self._invalid(card_click, errors) if outcome == "invalid" else outcome

    # ------------------------------------------------------------------ personal settings

    def setting_click(self, value: str, click: Click) -> str:
        """[저장] / [건너뛰기] on a proposed setting, [지우기] on 내 설정: only the person the setting belongs to.
        Settings live in the state db only; the log names the key, never the value."""
        default = self.config().brief.time
        if click.action_id == cards.SETTING_RESET:
            handle, _, key = value.partition(person_settings.SEP)
            if key not in person_settings.KEYS:
                return "invalid"
            if not self.people.is_person(click.user, handle):
                return self._deny(click, handle, "본인 설정")
            cleared = self.prefs.clear(handle, key)
            if click.channel and click.message:
                note = f"{person_settings.KEYS[key]}을(를) 지웠어요" if cleared else "이미 지워져 있어요"
                card = person_settings.settings_card(handle, self.prefs.get(handle), default,
                                                     calendar=self.calendars.state(handle))
                self.redraw(click.channel, click.message, card.noted(f"{note} — {self._stamp()}"))
            log.info("setting %s cleared for %s", key, handle)
            return "ok" if cleared else "stale"
        p = self.prefs.proposal(value)
        if p is None:
            self.messenger.reply_private(click, "이 설정 제안을 찾을 수 없어요.")
            return "missing"
        if not self.people.is_person(click.user, p.handle):
            return self._deny(click, p.handle, "본인 설정")
        if p.state != "open":
            self.messenger.reply_private(click, "이미 처리한 제안이에요.")
            return "stale"
        before = self.prefs.get(p.handle)
        if click.action_id == cards.SETTING_SAVE:
            self.prefs.set(p.handle, p.key, p.value)
        state = "saved" if click.action_id == cards.SETTING_SAVE else "skipped"
        self.prefs.close(p.id, state)
        card = person_settings.proposal_card(p.id, p.key, p.value, before, default, buttons=False)
        note = "저장했어요. `내 설정`으로 보고 지울 수 있어요" if state == "saved" else "건너뛰었어요"
        self._close_card(click.channel, click.message, card, f"{note} — {self._stamp()}")
        log.info("setting %s %s for %s", p.key, state, p.handle)
        return "ok"
