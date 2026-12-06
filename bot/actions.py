"""Buttons and forms. Every state change a person confirms happens here, in code.

Each handler first checks, against INV-PEOPLE's user id column of the running platform
(`Slack ID`), that the person who pressed is the one allowed to: the spender for an
expense, the approver for an approval, the owner for a task. Anyone else gets a
refusal only they can see, and nothing is written. The person who pressed becomes
`reviewed_by`.

Clicks and form submissions arrive as neutral `messenger.Click` / `messenger.Submission`;
every platform goes through these same handlers.

Handlers return a short outcome string ("ok", "denied", "stale", "invalid",
"missing", "modal") so tests and logs can tell what happened.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Callable

from . import cards, expense_chase, expense_checks
from .config import AppConfig
from .messenger import Card, Click, Confirm, Messenger, Submission
from .people import People
from .store import Change, RecordStore, State

log = logging.getLogger(__name__)

FixHandler = Callable[[str, str, str, str, str], None]  # (doc_id, owner handle, user id, text, channel)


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

    # ------------------------------------------------------------------ sending

    def notify(self, handle: str | None, text: str) -> bool:
        user = self.people.user_for(handle)
        if not user:
            log.info("cannot notify %s: no %s in INV-PEOPLE", handle, self.messenger.id_column)
            return False
        self.messenger.send_dm(user, text)
        return True

    def card_for(self, doc: dict, body: str) -> tuple[str | None, Card] | None:
        """(recipient handle, card) for a record that waits on a person, else None."""
        t, status = doc.get("type"), doc.get("status")
        if t == "expense" and status == "needs_info":
            return doc.get("owner"), self.expense_view(doc, body)[0]
        if t == "approval" and status == "requested":
            return doc.get("approver"), cards.approval_card(doc, body)
        if t == "task" and status in ("proposed", "open", "doing", "blocked"):
            return doc.get("owner"), cards.task_card(doc, body)
        return None

    def confirm_for(self, action_id: str, doc_id: str) -> Confirm | None:
        """The question a button asks before it counts, as the record's current card has it."""
        loaded = self.store.read(doc_id)
        found = self.card_for(*loaded) if loaded else None
        if not found:
            return None
        return next((b.confirm for b in found[1].buttons if b.action_id == action_id), None)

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
        known = None if new else self.state.card(doc_id)
        if known:
            self.messenger.update(known[0], known[1], card)
            return "updated"
        user = self.people.user_for(recipient)
        if not user:
            return f"no_id:{recipient}"
        sent = self.messenger.send_dm(user, card)
        self.state.set_card(doc_id, sent.channel, sent.message)
        field = self.messenger.card_field
        if field and doc.get("type") in ("task", "approval"):
            res = self.store.update(doc_id, {field: sent.message},
                                    message=f"records: note {self.messenger.label} card of {doc_id}")
            if not res.ok:
                log.warning("could not store %s on %s: %s", field, doc_id, res.errors)
        return "sent"

    # ------------------------------------------------------------------ helpers

    def _deny(self, click: Click, who: str | None, what: str) -> str:
        self.messenger.reply_private(click, f"이 버튼은 {who or '담당자'}만 누를 수 있어요 ({what}).")
        return "denied"

    def _stale(self, click: Click, doc: dict) -> str:
        self.messenger.reply_private(click, f"`{doc.get('id')}`는 이미 처리됐어요 (지금 상태: {doc.get('status')}).")
        return "stale"

    def _invalid(self, click: Click, errors: list[str]) -> str:
        self.messenger.reply_private(click, "기록을 저장하지 못했어요:\n" + "\n".join(f"• {e}" for e in errors[:5]))
        return "invalid"

    def _load(self, doc_id: str, doc_type: str, click: Click):
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != doc_type:
            self.messenger.reply_private(click, f"`{doc_id}` 기록을 찾을 수 없어요.")
            return None
        return loaded

    def _close_card(self, channel: str, message: str, card: Card, note: str) -> None:
        if channel and message:
            self.messenger.update(channel, message, card.closed(note))

    def _stamp(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M")

    def _today(self) -> str:
        return self.clock().date().isoformat()

    # ------------------------------------------------------------------ dispatch

    def on_click(self, click: Click) -> str:
        aid, doc_id = click.action_id, click.value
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
        }.get(aid)
        if handler is None:
            return "invalid"
        with self.store.lock:  # read, check and write as one step, so a double click acts once
            outcome = handler(doc_id, click)
        log.info("button %s on %s by %s: %s", aid, doc_id, click.user, outcome)
        return outcome

    def on_form(self, sub: Submission) -> str:
        text = (sub.text or "").strip()
        if not text:
            sub.reject("내용을 적어 주세요.")
            return "invalid"
        if sub.form == cards.VIEW_TASK_BLOCKED:
            with self.store.lock:
                return self.task_blocked_submit(sub, text)
        if sub.form == cards.VIEW_EXPENSE_FIX:
            return self.expense_fix_submit(sub, text)
        if sub.form == cards.VIEW_NO_RECEIPT:
            return self.expense_no_receipt_submit(sub, text)
        sub.accept()
        return "invalid"

    # ------------------------------------------------------------------ expense

    def expense_confirm(self, doc_id: str, click: Click) -> str:
        loaded = self._load(doc_id, "expense", click)
        if not loaded:
            return "missing"
        doc, body = loaded
        owner = doc.get("owner")
        if not self.people.is_person(click.user, owner):
            return self._deny(click, owner, "쓴 사람")
        if doc.get("status") != "needs_info":
            return self._stale(click, doc)
        changes = [Change(doc_id=doc_id, fields={"status": "recorded", "reviewed_by": owner})]
        apr_id = doc.get("approval")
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
        build = cards.chase_card if expense_chase.is_card_draft(doc) else cards.expense_card
        card = build({**doc, "status": "recorded"}, body, buttons=False)
        self._close_card(click.channel, click.message, card, f"확인됨 — {owner}, {self._stamp()}")
        return "ok"

    def expense_fix(self, doc_id: str, click: Click) -> str:
        loaded = self._load(doc_id, "expense", click)
        if not loaded:
            return "missing"
        doc, _ = loaded
        if not self.people.is_person(click.user, doc.get("owner")):
            return self._deny(click, doc.get("owner"), "쓴 사람")
        if doc.get("status") != "needs_info":
            return self._stale(click, doc)
        self.messenger.open_form(click, cards.fix_form(doc_id, click.channel, click.message))
        return "modal"

    def expense_fix_submit(self, sub: Submission, text: str) -> str:
        meta = sub.meta
        doc_id = meta.get("id", "")
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != "expense":
            sub.reject("기록을 찾을 수 없어요.")
            return "missing"
        doc, body = loaded
        if not self.people.is_person(sub.user, doc.get("owner")):
            sub.reject(f"{doc.get('owner')}만 고칠 수 있어요.")
            return "denied"
        if doc.get("status") != "needs_info":
            sub.reject("이미 확정된 기록이에요.")
            return "stale"
        sub.accept()
        card = cards.expense_card(doc, body, buttons=False)
        self._close_card(meta.get("channel", ""), meta.get("ts", ""), card, f"고치는 중: {text[:200]}")
        if self.on_fix:
            self.on_fix(doc_id, doc.get("owner"), sub.user, text, meta.get("channel", ""))
        return "ok"

    def expense_view(self, doc: dict, body: str, buttons: bool = True) -> tuple[Card, list[str]]:
        """The card of an expense waiting for its owner, with company-rule warnings, and what it still misses."""
        checks = expense_checks.check(self.store, doc.get("id", ""))
        if expense_chase.is_card_draft(doc):   # a card payment with no receipt yet
            left = expense_chase.missing(doc, body) + list(checks.missing)
            return cards.chase_card(doc, body, left, buttons, checks.warnings), left
        return cards.expense_card(doc, body, buttons, checks.warnings, checks.missing), list(checks.missing)

    # ------------------------------------------------------------------ expense: card payment without a receipt

    def _own_draft(self, doc_id: str, click: Click):
        loaded = self._load(doc_id, "expense", click)
        if not loaded:
            return "missing", None
        doc, body = loaded
        if not self.people.is_person(click.user, doc.get("owner")):
            return self._deny(click, doc.get("owner"), "쓴 사람"), None
        if doc.get("status") != "needs_info":
            return self._stale(click, doc), None
        return None, (doc, body)

    def expense_photo(self, doc_id: str, click: Click) -> str:
        """[사진 보낼게요]: the owner's next photo in the DM becomes this draft's receipt (main.flow_receipt)."""
        outcome, loaded = self._own_draft(doc_id, click)
        if outcome:
            return outcome
        doc, body = loaded
        self.state.wait_photo(click.user, doc_id)
        found = self.card_for(doc, body)
        if found and click.channel and click.message:
            self.messenger.update(click.channel, click.message,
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
        with self.store.lock:
            loaded = self.store.read(doc_id)
            if not loaded or loaded[0].get("type") != "expense":
                sub.reject("기록을 찾을 수 없어요.")
                return "missing"
            doc, body = loaded
            owner = doc.get("owner")
            if not self.people.is_person(sub.user, owner):
                sub.reject(f"{owner}만 적을 수 있어요.")
                return "denied"
            if doc.get("status") != "needs_info":
                sub.reject("이미 확정된 기록이에요.")
                return "stale"
            sub.accept()
            reason = " ".join(text.split())[:300]
            body = expense_chase.with_reason(body, reason)
            res = self.store.update(doc_id, {"evidence": "none"}, body=body,
                                    message=f"records: {doc_id} has no receipt, reason from {owner}")
            if not res.ok:
                return self._invalid(Click("", doc_id, sub.user, channel, ts, sub.handle), res.errors)
        doc = {**doc, "evidence": "none"}
        card, left = self.expense_view(doc, body)
        if left and self.on_fix:
            self._close_card(channel, ts, card, f"사유를 적었어요. {', '.join(left)}을(를) 채우는 중 — {self._stamp()}")
            self.on_fix(doc_id, owner, sub.user, f"영수증이 없어요 (사유: {reason}). 이 말에서 "
                        f"{', '.join(left)}을(를) 채워 주세요.", channel)
        elif channel and ts:
            self.messenger.update(channel, ts, card.noted(f"사유를 적었어요 — {self._stamp()}"))
        return "ok"

    # ------------------------------------------------------------------ approval

    def approval_approve(self, doc_id: str, click: Click) -> str:
        loaded = self._load(doc_id, "approval", click)
        if not loaded:
            return "missing"
        doc, body = loaded
        approver = doc.get("approver")
        if not self.people.is_person(click.user, approver):
            return self._deny(click, approver, "승인자")
        if doc.get("status") != "requested":
            return self._stale(click, doc)
        amount = int(doc.get("amount") or 0)
        chain = self.config().approval.chain(amount)
        stamp = self._stamp()
        if len(chain) > 1 and approver == chain[0]:
            nxt = chain[1]
            new_body = body.rstrip("\n") + f"\n\n> 1차 승인: {approver} ({stamp})\n"
            res = self.store.update(doc_id, {"approver": nxt}, body=new_body,
                                    message=f"records: {doc_id} first approval by {approver}")
            if not res.ok:
                return self._invalid(click, res.errors)
            card = cards.approval_card(doc, body, buttons=False)
            self._close_card(click.channel, click.message, card, f"1차 승인함 — {approver}, {stamp}. {nxt} 승인 대기")
            sent = self.send_card(doc_id, new=True)
            self.notify(doc.get("owner"), f"`{doc_id}` 품의가 1차 승인됐어요 ({approver}). {nxt}의 승인을 기다려요."
                        + ("" if sent == "sent" else
                           f" ({nxt}의 {self.messenger.id_column}가 없어 카드를 보내지 못했어요.)"))
            return "ok"
        fields = {"status": "approved", "decided_by": approver, "decided_at": stamp,
                  "approved_amount": int(doc.get("approved_amount") or amount), "reviewed_by": approver}
        res = self.store.update(doc_id, fields, message=f"records: {doc_id} approved by {approver}")
        if not res.ok:
            return self._invalid(click, res.errors)
        card = cards.approval_card(doc, body, buttons=False)
        self._close_card(click.channel, click.message, card,
                         f"승인됨 — {approver}, {stamp} (승인 금액 {cards.won(fields['approved_amount'])})")
        self.notify(doc.get("owner"), f"`{doc_id}` 품의가 승인됐어요 ({approver}, {cards.won(fields['approved_amount'])}). "
                                      "구매하고 영수증 사진을 올려 주세요.")
        return "ok"

    def approval_reject(self, doc_id: str, click: Click) -> str:
        loaded = self._load(doc_id, "approval", click)
        if not loaded:
            return "missing"
        doc, body = loaded
        approver = doc.get("approver")
        if not self.people.is_person(click.user, approver):
            return self._deny(click, approver, "승인자")
        if doc.get("status") != "requested":
            return self._stale(click, doc)
        stamp = self._stamp()
        fields = {"status": "rejected", "decided_by": approver, "decided_at": stamp, "reviewed_by": approver}
        res = self.store.update(doc_id, fields, message=f"records: {doc_id} rejected by {approver}")
        if not res.ok:
            return self._invalid(click, res.errors)
        card = cards.approval_card(doc, body, buttons=False)
        self._close_card(click.channel, click.message, card, f"반려됨 — {approver}, {stamp}")
        self.notify(doc.get("owner"), f"`{doc_id}` 품의가 반려됐어요 ({approver}). 궁금한 점은 {approver}에게 물어봐 주세요.")
        return "ok"

    # ------------------------------------------------------------------ task

    def _task(self, doc_id: str, click: Click, allowed: tuple[str, ...]):
        loaded = self._load(doc_id, "task", click)
        if not loaded:
            return "missing", None
        doc, body = loaded
        if not self.people.is_person(click.user, doc.get("owner")):
            return self._deny(click, doc.get("owner"), "담당자"), None
        if doc.get("status") not in allowed:
            return self._stale(click, doc), None
        return None, (doc, body)

    def _task_write(self, doc: dict, body: str, fields: dict, verb: str, click: Click, note: str) -> str:
        res = self.store.update(doc["id"], fields, message=f"records: {doc['id']} {verb} by {doc['owner']}")
        if not res.ok:
            return self._invalid(click, res.errors)
        new = {**doc, **{k: v for k, v in fields.items() if v is not None}}
        if click.channel and click.message:
            self.messenger.update(click.channel, click.message, cards.task_card(new, body).noted(note))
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
        meta = sub.meta
        doc_id = meta.get("id", "")
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != "task":
            sub.reject("기록을 찾을 수 없어요.")
            return "missing"
        doc, body = loaded
        if not self.people.is_person(sub.user, doc.get("owner")):
            sub.reject(f"{doc.get('owner')}만 바꿀 수 있어요.")
            return "denied"
        if doc.get("status") not in ("proposed", "open", "doing"):
            sub.reject(f"지금 상태({doc.get('status')})에서는 바꿀 수 없어요.")
            return "stale"
        sub.accept()
        reason = " ".join(text.split())[:300]
        fields = {"status": "blocked", "blocked_reason": reason, "reviewed_by": doc["owner"]}
        card_click = Click("", doc_id, sub.user, meta.get("channel", ""), meta.get("ts", ""), sub.handle)
        r = self._task_write(doc, body, fields, "blocked", card_click, f"막힘 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.notify(doc.get("requested_by"),
                        f"{doc['owner']}님의 `{doc_id}` {doc.get('title', '')}이(가) 막혔어요: {reason}")
        return r

    def task_resume(self, doc_id: str, click: Click) -> str:
        outcome, loaded = self._task(doc_id, click, ("blocked",))
        if outcome:
            return outcome
        doc, body = loaded
        fields = {"status": "doing", "blocked_reason": None, "reviewed_by": doc["owner"]}
        return self._task_write(doc, body, fields, "resumed", click, f"다시 시작 — {self._stamp()}")
