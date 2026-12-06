"""Buttons and modals. Every state change a person confirms happens here, in code.

Each handler first checks, against INV-PEOPLE's `Slack ID` column, that the person
who pressed is the one allowed to: the spender for an expense, the approver for an
approval, the owner for a task. Anyone else gets an ephemeral refusal and nothing
is written. The person who pressed becomes `reviewed_by`.

Handlers return a short outcome string ("ok", "denied", "stale", "invalid",
"missing", "modal") so tests and logs can tell what happened.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Callable

from . import cards
from .config import AppConfig
from .people import People
from .store import Change, RecordStore, State

log = logging.getLogger(__name__)

FixHandler = Callable[[str, str, str, str, str], None]  # (doc_id, owner handle, slack user, text, channel)


class Actions:
    def __init__(self, store: RecordStore, people: People, slack, state: State,
                 config: Callable[[], AppConfig], on_fix: FixHandler | None = None,
                 clock: Callable[[], dt.datetime] | None = None):
        self.store = store
        self.people = people
        self.slack = slack
        self.state = state
        self.config = config
        self.on_fix = on_fix
        self.clock = clock or (lambda: self.config().now())

    # ------------------------------------------------------------------ sending

    def dm_channel(self, slack_id: str) -> str:
        return self.slack.conversations_open(users=slack_id)["channel"]["id"]

    def notify(self, handle: str | None, text: str) -> bool:
        slack_id = self.people.slack_for(handle)
        if not slack_id:
            log.info("cannot notify %s: no Slack ID in INV-PEOPLE", handle)
            return False
        self.slack.chat_postMessage(channel=self.dm_channel(slack_id), text=text)
        return True

    def card_for(self, doc: dict, body: str) -> tuple[str | None, str, list[dict]] | None:
        """(recipient handle, text, blocks) for a record that waits on a person, else None."""
        t, status = doc.get("type"), doc.get("status")
        if t == "expense" and status == "needs_info":
            return (doc.get("owner"), *cards.expense_card(doc, body))
        if t == "approval" and status == "requested":
            return (doc.get("approver"), *cards.approval_card(doc, body))
        if t == "task" and status in ("proposed", "open", "doing", "blocked"):
            return (doc.get("owner"), *cards.task_card(doc, body))
        return None

    def send_card(self, doc_id: str, new: bool = False) -> str:
        """Post (or refresh) the card for a record. Returns "sent", "updated", "none" or "no_slack:@x"."""
        loaded = self.store.read(doc_id)
        if not loaded:
            return "none"
        doc, body = loaded
        card = self.card_for(doc, body)
        if card is None:
            return "none"
        recipient, text, blocks = card
        known = None if new else self.state.card(doc_id)
        if known:
            self.slack.chat_update(channel=known[0], ts=known[1], text=text, blocks=blocks)
            return "updated"
        slack_id = self.people.slack_for(recipient)
        if not slack_id:
            return f"no_slack:{recipient}"
        channel = self.dm_channel(slack_id)
        resp = self.slack.chat_postMessage(channel=channel, text=text, blocks=blocks)
        ts = resp["ts"]
        self.state.set_card(doc_id, channel, ts)
        if doc.get("type") in ("task", "approval"):
            res = self.store.update(doc_id, {"slack_ts": ts}, message=f"records: note Slack card of {doc_id}")
            if not res.ok:
                log.warning("could not store slack_ts on %s: %s", doc_id, res.errors)
        return "sent"

    # ------------------------------------------------------------------ helpers

    def _deny(self, channel: str, user: str, who: str | None, what: str) -> str:
        self.slack.chat_postEphemeral(channel=channel, user=user,
                                      text=f"이 버튼은 {who or '담당자'}만 누를 수 있어요 ({what}).")
        return "denied"

    def _stale(self, channel: str, user: str, doc: dict) -> str:
        self.slack.chat_postEphemeral(channel=channel, user=user,
                                      text=f"`{doc.get('id')}`는 이미 처리됐어요 (지금 상태: {doc.get('status')}).")
        return "stale"

    def _invalid(self, channel: str, user: str, errors: list[str]) -> str:
        self.slack.chat_postEphemeral(channel=channel, user=user,
                                      text="기록을 저장하지 못했어요:\n" + "\n".join(f"• {e}" for e in errors[:5]))
        return "invalid"

    def _load(self, doc_id: str, doc_type: str, channel: str, user: str):
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != doc_type:
            self.slack.chat_postEphemeral(channel=channel, user=user, text=f"`{doc_id}` 기록을 찾을 수 없어요.")
            return None
        return loaded

    def _close_card(self, channel: str, ts: str, text: str, blocks: list[dict], note: str) -> None:
        if channel and ts:
            self.slack.chat_update(channel=channel, ts=ts, text=text, blocks=cards.with_footer(blocks, note))

    def _stamp(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M")

    def _today(self) -> str:
        return self.clock().date().isoformat()

    # ------------------------------------------------------------------ dispatch

    def on_button(self, body: dict) -> str:
        action = body["actions"][0]
        aid, doc_id = action["action_id"], action.get("value", "")
        user = body["user"]["id"]
        channel = (body.get("channel") or {}).get("id") or (body.get("container") or {}).get("channel_id", "")
        ts = (body.get("message") or {}).get("ts") or (body.get("container") or {}).get("message_ts", "")
        handler = {
            cards.EXPENSE_CONFIRM: self.expense_confirm,
            cards.EXPENSE_FIX: self.expense_fix,
            cards.APPROVAL_APPROVE: self.approval_approve,
            cards.APPROVAL_REJECT: self.approval_reject,
            cards.TASK_ACCEPT: self.task_accept,
            cards.TASK_DONE: self.task_done,
            cards.TASK_BLOCKED: self.task_blocked,
            cards.TASK_RESUME: self.task_resume,
        }.get(aid)
        if handler is None:
            return "invalid"
        with self.store.lock:  # read, check and write as one step, so a double click acts once
            outcome = handler(doc_id, user, channel, ts, body.get("trigger_id", ""))
        log.info("button %s on %s by %s: %s", aid, doc_id, user, outcome)
        return outcome

    def on_view(self, body: dict, ack: Callable) -> str:
        view = body["view"]
        user = body["user"]["id"]
        meta = json.loads(view.get("private_metadata") or "{}")
        text = cards.modal_text(view)
        if not text:
            ack(response_action="errors", errors={"text": "내용을 적어 주세요."})
            return "invalid"
        if view.get("callback_id") == cards.VIEW_TASK_BLOCKED:
            with self.store.lock:
                return self.task_blocked_submit(meta, user, text, ack)
        if view.get("callback_id") == cards.VIEW_EXPENSE_FIX:
            return self.expense_fix_submit(meta, user, text, ack)
        ack()
        return "invalid"

    # ------------------------------------------------------------------ expense

    def expense_confirm(self, doc_id, user, channel, ts, trigger) -> str:
        loaded = self._load(doc_id, "expense", channel, user)
        if not loaded:
            return "missing"
        doc, body = loaded
        owner = doc.get("owner")
        if not self.people.is_person(user, owner):
            return self._deny(channel, user, owner, "쓴 사람")
        if doc.get("status") != "needs_info":
            return self._stale(channel, user, doc)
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
            return self._invalid(channel, user, res.errors)
        text, blocks = cards.expense_card({**doc, "status": "recorded"}, body, buttons=False)
        self._close_card(channel, ts, text, blocks, f"확인됨 — {owner}, {self._stamp()}")
        return "ok"

    def expense_fix(self, doc_id, user, channel, ts, trigger) -> str:
        loaded = self._load(doc_id, "expense", channel, user)
        if not loaded:
            return "missing"
        doc, _ = loaded
        if not self.people.is_person(user, doc.get("owner")):
            return self._deny(channel, user, doc.get("owner"), "쓴 사람")
        if doc.get("status") != "needs_info":
            return self._stale(channel, user, doc)
        self.slack.views_open(trigger_id=trigger, view=cards.fix_modal(doc_id, channel, ts))
        return "modal"

    def expense_fix_submit(self, meta: dict, user: str, text: str, ack: Callable) -> str:
        doc_id = meta.get("id", "")
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != "expense":
            ack(response_action="errors", errors={"text": "기록을 찾을 수 없어요."})
            return "missing"
        doc, body = loaded
        if not self.people.is_person(user, doc.get("owner")):
            ack(response_action="errors", errors={"text": f"{doc.get('owner')}만 고칠 수 있어요."})
            return "denied"
        if doc.get("status") != "needs_info":
            ack(response_action="errors", errors={"text": "이미 확정된 기록이에요."})
            return "stale"
        ack()
        card_text, blocks = cards.expense_card(doc, body, buttons=False)
        self._close_card(meta.get("channel", ""), meta.get("ts", ""), card_text, blocks, f"고치는 중: {text[:200]}")
        if self.on_fix:
            self.on_fix(doc_id, doc.get("owner"), user, text, meta.get("channel", ""))
        return "ok"

    # ------------------------------------------------------------------ approval

    def approval_approve(self, doc_id, user, channel, ts, trigger) -> str:
        loaded = self._load(doc_id, "approval", channel, user)
        if not loaded:
            return "missing"
        doc, body = loaded
        approver = doc.get("approver")
        if not self.people.is_person(user, approver):
            return self._deny(channel, user, approver, "승인자")
        if doc.get("status") != "requested":
            return self._stale(channel, user, doc)
        amount = int(doc.get("amount") or 0)
        chain = self.config().approval.chain(doc.get("owner"), amount)
        stamp = self._stamp()
        if len(chain) > 1 and approver == chain[0]:
            nxt = chain[1]
            new_body = body.rstrip("\n") + f"\n\n> 1차 승인: {approver} ({stamp})\n"
            res = self.store.update(doc_id, {"approver": nxt}, body=new_body,
                                    message=f"records: {doc_id} first approval by {approver}")
            if not res.ok:
                return self._invalid(channel, user, res.errors)
            text, blocks = cards.approval_card(doc, body, buttons=False)
            self._close_card(channel, ts, text, blocks, f"1차 승인함 — {approver}, {stamp}. {nxt} 승인 대기")
            sent = self.send_card(doc_id, new=True)
            self.notify(doc.get("owner"), f"`{doc_id}` 품의가 1차 승인됐어요 ({approver}). {nxt}의 승인을 기다려요."
                        + ("" if sent == "sent" else f" ({nxt}의 Slack ID가 없어 카드를 보내지 못했어요.)"))
            return "ok"
        fields = {"status": "approved", "decided_by": approver, "decided_at": stamp,
                  "approved_amount": int(doc.get("approved_amount") or amount), "reviewed_by": approver}
        res = self.store.update(doc_id, fields, message=f"records: {doc_id} approved by {approver}")
        if not res.ok:
            return self._invalid(channel, user, res.errors)
        text, blocks = cards.approval_card(doc, body, buttons=False)
        self._close_card(channel, ts, text, blocks,
                         f"승인됨 — {approver}, {stamp} (승인 금액 {cards.won(fields['approved_amount'])})")
        self.notify(doc.get("owner"), f"`{doc_id}` 품의가 승인됐어요 ({approver}, {cards.won(fields['approved_amount'])}). "
                                      "구매하고 영수증 사진을 올려 주세요.")
        return "ok"

    def approval_reject(self, doc_id, user, channel, ts, trigger) -> str:
        loaded = self._load(doc_id, "approval", channel, user)
        if not loaded:
            return "missing"
        doc, body = loaded
        approver = doc.get("approver")
        if not self.people.is_person(user, approver):
            return self._deny(channel, user, approver, "승인자")
        if doc.get("status") != "requested":
            return self._stale(channel, user, doc)
        stamp = self._stamp()
        fields = {"status": "rejected", "decided_by": approver, "decided_at": stamp, "reviewed_by": approver}
        res = self.store.update(doc_id, fields, message=f"records: {doc_id} rejected by {approver}")
        if not res.ok:
            return self._invalid(channel, user, res.errors)
        text, blocks = cards.approval_card(doc, body, buttons=False)
        self._close_card(channel, ts, text, blocks, f"반려됨 — {approver}, {stamp}")
        self.notify(doc.get("owner"), f"`{doc_id}` 품의가 반려됐어요 ({approver}). 궁금한 점은 {approver}에게 물어봐 주세요.")
        return "ok"

    # ------------------------------------------------------------------ task

    def _task(self, doc_id, user, channel, allowed: tuple[str, ...]):
        loaded = self._load(doc_id, "task", channel, user)
        if not loaded:
            return "missing", None
        doc, body = loaded
        if not self.people.is_person(user, doc.get("owner")):
            return self._deny(channel, user, doc.get("owner"), "담당자"), None
        if doc.get("status") not in allowed:
            return self._stale(channel, user, doc), None
        return None, (doc, body)

    def _task_write(self, doc: dict, body: str, fields: dict, verb: str, channel: str, user: str, ts: str,
                    note: str) -> str:
        res = self.store.update(doc["id"], fields, message=f"records: {doc['id']} {verb} by {doc['owner']}")
        if not res.ok:
            return self._invalid(channel, user, res.errors)
        new = {**doc, **{k: v for k, v in fields.items() if v is not None}}
        text, blocks = cards.task_card(new, body)
        if channel and ts:
            self.slack.chat_update(channel=channel, ts=ts, text=text, blocks=blocks + [cards.context(note)])
        return "ok"

    def task_accept(self, doc_id, user, channel, ts, trigger) -> str:
        outcome, loaded = self._task(doc_id, user, channel, ("proposed",))
        if outcome:
            return outcome
        doc, body = loaded
        r = self._task_write(doc, body, {"status": "open", "reviewed_by": doc["owner"]}, "accepted",
                             channel, user, ts, f"수락함 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.notify(doc.get("requested_by"), f"{doc['owner']}님이 `{doc_id}` {doc.get('title', '')}을(를) 수락했어요.")
        return r

    def task_done(self, doc_id, user, channel, ts, trigger) -> str:
        outcome, loaded = self._task(doc_id, user, channel, ("proposed", "open", "doing", "blocked"))
        if outcome:
            return outcome
        doc, body = loaded
        fields = {"status": "done", "done_at": self._today(), "reviewed_by": doc["owner"]}
        r = self._task_write(doc, body, fields, "done", channel, user, ts, f"완료 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.notify(doc.get("requested_by"), f"{doc['owner']}님이 `{doc_id}` {doc.get('title', '')}을(를) 끝냈어요.")
        return r

    def task_blocked(self, doc_id, user, channel, ts, trigger) -> str:
        outcome, _ = self._task(doc_id, user, channel, ("proposed", "open", "doing"))
        if outcome:
            return outcome
        self.slack.views_open(trigger_id=trigger, view=cards.blocked_modal(doc_id, channel, ts))
        return "modal"

    def task_blocked_submit(self, meta: dict, user: str, text: str, ack: Callable) -> str:
        doc_id = meta.get("id", "")
        loaded = self.store.read(doc_id)
        if not loaded or loaded[0].get("type") != "task":
            ack(response_action="errors", errors={"text": "기록을 찾을 수 없어요."})
            return "missing"
        doc, body = loaded
        if not self.people.is_person(user, doc.get("owner")):
            ack(response_action="errors", errors={"text": f"{doc.get('owner')}만 바꿀 수 있어요."})
            return "denied"
        if doc.get("status") not in ("proposed", "open", "doing"):
            ack(response_action="errors", errors={"text": f"지금 상태({doc.get('status')})에서는 바꿀 수 없어요."})
            return "stale"
        ack()
        reason = " ".join(text.split())[:300]
        fields = {"status": "blocked", "blocked_reason": reason, "reviewed_by": doc["owner"]}
        r = self._task_write(doc, body, fields, "blocked", meta.get("channel", ""), user, meta.get("ts", ""),
                             f"막힘 — {self._stamp()}")
        if r == "ok" and doc.get("requested_by") != doc["owner"]:
            self.notify(doc.get("requested_by"),
                        f"{doc['owner']}님의 `{doc_id}` {doc.get('title', '')}이(가) 막혔어요: {reason}")
        return r

    def task_resume(self, doc_id, user, channel, ts, trigger) -> str:
        outcome, loaded = self._task(doc_id, user, channel, ("blocked",))
        if outcome:
            return outcome
        doc, body = loaded
        fields = {"status": "doing", "blocked_reason": None, "reviewed_by": doc["owner"]}
        return self._task_write(doc, body, fields, "resumed", channel, user, ts, f"다시 시작 — {self._stamp()}")
