"""Sent-mail follow-up, with no mailbox access: the bot only knows what the person tells it.

A mail draft the agent wrote (write_draft) reaches the person it was written for as a DM card with
[보냄]. They send the mail themselves; pressing [보냄] records that it went out and when
(`status: sent`, `sent_at`). After [mail_followup] days business days (aljal.toml, default 3) the
scheduler asks once by DM, "답장 왔나요?", with:
- [왔어요]: `status: replied`, `replied_at`. Nothing more to follow.
- [후속 초안]: the agent writes a short follow-up draft in drafts/, in the person's mail tone when they
  set one (person_settings.py) (the only LLM call here); the first draft becomes `followed_up` with `followup` naming it, the follow-up gets
  `follows`, and it comes back as a new draft card with its own [보냄].

Every button is pressed by the draft's `owner` only, checked here in code; the draft status values
are listed in drafts.py. Nothing here sends mail. The question is sent once per draft
(`mail_reply:<name>` in the state db), on weekdays in the daytime, like the other reminders.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING, Callable

from . import cards, drafts
from .messenger import Button, Card, Click, Sent

if TYPE_CHECKING:
    from .actions import Actions
    from .people import People
    from .store import RecordStore, State

log = logging.getLogger(__name__)

WEEKDAYS = "월화수목금토일"
MAX_VALUE = 70            # a button value Discord's 100-character custom id still holds


def _day(d: dt.date) -> str:
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def sent_day(meta: dict) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(meta.get("sent_at") or "")[:10])
    except ValueError:
        return None


# --------------------------------------------------------------------------- cards

def draft_card(root, rel: str, intro: str, days: int, buttons: bool = True) -> Card:
    """A mail draft for the person it was written for: what it says, and [보냄]."""
    stem = drafts.stem_of(rel)
    lines = ([intro] if intro else []) + drafts.summary(root, rel)
    row: tuple[Button, ...] = ()
    if buttons and len(stem) <= MAX_VALUE:
        lines.append(f"직접 보낸 뒤 [보냄]을 눌러 주세요. {days}영업일 뒤에 답장이 왔는지 물어볼게요.")
        row = (Button("보냄", cards.DRAFT_SENT, stem, "primary"),)
    return Card(f"메일 초안: {rel}", f"**메일 초안** `{rel}`", tuple(lines), row)


def ask_card(meta: dict, rel: str, days: int) -> Card:
    """"답장 왔나요?" with [왔어요] [후속 초안]."""
    stem = drafts.stem_of(rel)
    lines = [f"{label}: {meta[k]}" for k, label in (("to", "받는 사람"), ("subject", "제목")) if meta.get(k)]
    lines += [f"{meta.get('sent_at', '-')}에 보냈다고 하셨어요. {days}영업일이 지났어요.",
              "답장이 왔으면 [왔어요], 아직이면 [후속 초안]을 눌러 주세요. 후속 메일도 초안까지만 쓰고, "
              "보내기는 직접 해요."]
    return Card(f"답장 왔나요? {meta.get('subject') or rel}", f"**답장 왔나요?** `{rel}`", tuple(lines),
                (Button("왔어요", cards.DRAFT_REPLIED, stem, "primary"), Button("후속 초안", cards.DRAFT_FOLLOWUP, stem)))


# --------------------------------------------------------------------------- the buttons

Writer = Callable[[str, dict, str, str], "str | None"]   # (draft, its frontmatter, user id, channel) -> new draft


class MailFollowups:
    """The draft card and its three buttons, on Actions' helpers (refusals, card edits, lock)."""

    def __init__(self, actions: Actions):
        self.a = actions
        self.write: Writer | None = None   # main.Secretary: the agent run behind [후속 초안]
        self._writing: set[str] = set()

    def clicks(self) -> dict[str, Callable[[str, Click], str]]:
        return {cards.DRAFT_SENT: self.sent, cards.DRAFT_REPLIED: self.replied, cards.DRAFT_FOLLOWUP: self.followup}

    def _days(self) -> int:
        return self.a.config().mail_followup_days

    def offer(self, user: str, rel: str, intro: str) -> Sent:
        """DM the draft card to `user` (the draft's person)."""
        return self.a.messenger.send_dm(user, draft_card(self.a.store.root, rel, intro, self._days()))

    def _check(self, stem: str, click: Click, statuses: tuple[str, ...]):
        """(outcome, None) unless `click.user` is the draft's owner and it is in `statuses`, else (None, (rel, meta))."""
        rel = drafts.rel_of(stem)
        loaded = drafts.read(self.a.store.root, rel) if rel and drafts.is_mail(rel) else None
        if not loaded:
            self.a.messenger.reply_private(click, "이 메일 초안을 찾을 수 없어요.")
            return "missing", None
        meta = loaded[0]
        owner = meta.get("owner")
        if not owner or not self.a.people.is_person(click.user, owner):
            return self.a._deny(click, owner or "초안을 부탁한 사람", "초안을 부탁한 사람"), None
        if meta.get("status", "draft") not in statuses:
            done = {"sent": f"{meta.get('sent_at')}에 보냄으로 적었어요", "replied": "답장이 왔다고 적었어요",
                    "followed_up": f"후속 초안 `{meta.get('followup')}`을(를) 썼어요"}
            self.a.messenger.reply_private(click, f"`{rel}`는 이미 {done.get(meta.get('status'), meta.get('status'))}.")
            return "stale", None
        return None, (rel, meta)

    def _note(self, click: Click, card: Card, note: str, close: bool = True) -> None:
        self.a.redraw(click.channel, click.message, card.closed(note) if close else card.noted(note))

    def sent(self, stem: str, click: Click) -> str:
        outcome, found = self._check(stem, click, ("draft",))
        if outcome:
            return outcome
        rel, meta = found
        stamp = self.a._stamp()
        drafts.update(self.a.store, {rel: {"status": "sent", "sent_at": stamp}},
                      f"drafts: {rel} sent by {meta['owner']}")
        ask = drafts.business_days_after(self.a.clock().date(), self._days())
        self._note(click, draft_card(self.a.store.root, rel, "", self._days(), buttons=False),
                   f"보냄 — {stamp}. {_day(ask)}까지 답장이 없으면 물어볼게요.")
        return "ok"

    def replied(self, stem: str, click: Click) -> str:
        outcome, found = self._check(stem, click, ("sent",))
        if outcome:
            return outcome
        rel, meta = found
        stamp = self.a._stamp()
        drafts.update(self.a.store, {rel: {"status": "replied", "replied_at": stamp}},
                      f"drafts: {rel} replied, noted by {meta['owner']}")
        self._note(click, ask_card(meta, rel, self._days()), f"답장 왔어요 — {stamp}")
        return "ok"

    def followup(self, stem: str, click: Click) -> str:
        outcome, found = self._check(stem, click, ("sent",))
        if outcome:
            return outcome
        rel, meta = found
        if rel in self._writing:
            self.a.messenger.reply_private(click, "후속 초안을 쓰고 있어요. 조금만 기다려 주세요.")
            return "stale"
        if self.write is None:
            self.a.messenger.reply_private(click, "지금은 후속 초안을 쓸 수 없어요. 잠시 뒤에 다시 눌러 주세요.")
            return "invalid"
        self._writing.add(rel)
        card = ask_card(meta, rel, self._days())
        self._note(click, card, f"후속 초안을 쓰고 있어요 — {self.a._stamp()}", close=False)
        key = f"followup:{rel}"
        self.a.work.begin("followup", key, user=click.user)

        def run() -> None:
            try:
                self._follow(rel, meta, click, card)
            finally:
                self.a.work.end(key)
        self.a.background(run)
        return "ok"

    def _follow(self, rel: str, meta: dict, click: Click, card: Card) -> None:
        new = None
        try:
            new = self.write(rel, meta, click.user, click.channel)
        except Exception:  # the card keeps its buttons; pressing again tries again
            log.exception("follow-up draft for %s failed", rel)
        finally:
            self._writing.discard(rel)
        if not new:
            self._note(click, card, "후속 초안을 쓰지 못했어요. [후속 초안]을 다시 눌러 주세요.", close=False)
            return
        with self.a.store.doc_lock(drafts.stem_of(rel)):   # the lock of its buttons
            now = drafts.read(self.a.store.root, rel)
            still = bool(now) and now[0].get("status") == "sent"   # else [왔어요] came in: the person's word stays
            changes = {new: {"follows": rel}}
            if still:
                changes[rel] = {"status": "followed_up", "followup": new}
            drafts.update(self.a.store, changes, f"drafts: follow-up {new} for {rel}, asked by {meta['owner']}")
        if still:
            self._note(click, card, f"후속 초안 `{new}`을(를) 썼어요 — {self.a._stamp()}")
        self.offer(click.user, new, f"`{rel}`의 후속 메일 초안을 `{new}`에 써 뒀어요. 보내지는 않았어요. "
                                    "읽고 고친 뒤 직접 보내 주세요.")


# --------------------------------------------------------------------------- the scheduler's job

def remind(store: RecordStore, people: People, state: State, send: Callable[[str, Card], None], today: dt.date,
           days: int, held: Callable[[str | None], bool] = lambda handle: False) -> list[str]:
    """Ask "답장 왔나요?" about each mail marked sent `days` business days ago or more, once per draft.
    `held(handle)`: the person's own quiet hours hold the question; it goes out on a later run."""
    out = []
    for rel, meta in drafts.all_mail(store.root):
        when = sent_day(meta)
        if meta.get("status") != "sent" or when is None or today < drafts.business_days_after(when, days):
            continue
        key = f"mail_reply:{drafts.stem_of(rel)}"
        if state.was_sent(key):
            continue
        user = people.user_for(meta.get("owner"))
        if not user or held(meta.get("owner")):
            continue
        try:
            send(user, ask_card(meta, rel, days))
        except Exception:  # one failed DM must not keep the others from theirs; a later run tries again
            log.exception("reply question about %s failed", rel)
            continue
        state.mark_sent(key)
        out.append(key)
    return out
