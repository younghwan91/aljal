"""Card/Form -> KakaoWork 블록킷 payloads, and inbound reactive events -> plain dicts.

Block Kit: https://docs.kakaoi.ai/kakao_work/blockkit/ (text, divider, action, button, label, input)
Reactive events: https://docs.kakaoi.ai/kakao_work/webapireference/reactive/
  submit_action  (button action.type submit_action -> Callback URL): action_name, value, react_user_id, message{id, conversation_id}
  request_modal  (button action.type call_modal -> Request URL): value, message, react_user_id; answer with {"view": {...}}
  submit_modal   (Callback URL, `type: "submission"`): actions{name: value}, value (the view's own value), react_user_id

The bot cannot receive messages or files on KakaoWork, so there is no inbound message event here.
"""
from __future__ import annotations

import json
import re
from typing import Callable

from .. import cards
from ..messenger import Card, Form

UNSUPPORTED_NOTICE = "카카오워크에서는 알림과 승인만 받을 수 있어요. 다른 메신저나 Claude Code로 보내 주세요."

TEXT_LIMIT = 500        # text block: text and inlines (blockkit/textblock)
BUTTON_LIMIT = 20       # button label
ROW_LIMIT = 3           # buttons per action block (blockkit/actionblock)
LABEL_LIMIT = 200       # modal label block
PLACEHOLDER_LIMIT = 50  # modal input placeholder (blockkit/inputblock)
BLOCKS_PER_MESSAGE = 40  # not documented: a long brief goes out as several messages
MODAL_TITLE_LIMIT = 60  # not documented: kept short on purpose
FORM_FIELD = "text"     # the input block's `name`; arrives as submit_modal `actions.text`

_MARK = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`|<@([A-Za-z0-9]+)>")
STYLES = {"primary": "primary", "danger": "danger"}


# --------------------------------------------------------------------------- neutral markup -> text block

def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n - 1] + "…"


def plain(text: str) -> str:
    """The neutral markup without its marks (fallback text, titles)."""
    return _MARK.sub(lambda m: m.group(1) or m.group(2) or "@" + m.group(3), text)


def text_block(markup: str, color: str | None = None, bold: bool = False,
               name_of: Callable[[str], str | None] | None = None) -> dict:
    """One text block from a line of neutral markup: **bold** -> bold inline, `code` -> plain, <@id> -> mention inline
    (shown as the person's @handle when `name_of` knows it), `> quote` -> grey. Cut to the 500 characters the block allows."""
    if markup.startswith("> "):
        markup, color = markup[2:], color or "grey"
    parts: list[dict] = []
    pos = 0
    for m in _MARK.finditer(markup):
        if m.start() > pos:
            parts.append({"type": "styled", "text": markup[pos:m.start()]})
        if m.group(1):
            parts.append({"type": "styled", "text": m.group(1), "bold": True})
        elif m.group(2):
            parts.append({"type": "styled", "text": m.group(2)})
        else:
            uid = m.group(3)
            known = name_of(uid) if name_of else None
            shown = known if known and known.startswith("@") else "@" + uid
            parts.append({"type": "mention", "text": shown, "ref": {"type": "kw", "value": int(uid)}}
                         if uid.isdigit() else {"type": "styled", "text": "@" + uid})
        pos = m.end()
    if pos < len(markup):
        parts.append({"type": "styled", "text": markup[pos:]})
    budget, out, full = TEXT_LIMIT, [], ""
    for p in parts:
        if budget <= 0:
            break
        t = p["text"]
        if len(t) > budget:
            t = t[:budget - 1] + "…"
        p = {**p, "text": t}
        if bold and p["type"] == "styled":
            p["bold"] = True
        if color and p["type"] == "styled":
            p["color"] = color
        out.append(p)
        full += t
        budget -= len(t)
    return {"type": "text", "text": full or " ", "inlines": out}


# --------------------------------------------------------------------------- Card -> blocks

def _encode(**kw) -> str:
    return json.dumps(kw, ensure_ascii=False, separators=(",", ":"))


def button(b) -> dict:
    """submit_action buttons carry the card's action id as `name` and the record id as `value`.
    A button that needs a second step (a form, or Card's Confirm) is call_modal with only the action and record id in
    its value: the value's length limit is not documented, so the adapter looks the question up again
    (`Inbox.confirm_for`) or runs the handler that opens the form when the Request URL is called."""
    if b.confirm or b.action_id in cards.FORM_ACTIONS:
        action = {"type": "call_modal", "value": _encode(a=b.action_id, v=b.value)}
    else:
        action = {"type": "submit_action", "name": b.action_id, "value": b.value}
    return {"type": "button", "text": _clip(b.label, BUTTON_LIMIT), "style": STYLES.get(b.style or "", "default"),
            "action": action}


def card_payload(card: Card, name_of: Callable[[str], str | None] | None = None) -> tuple[str, list[dict]]:
    """(fallback text, blocks) for messages.send / messages.update."""
    blocks = [text_block(card.title, bold=True, name_of=name_of)] + [text_block(line, name_of=name_of)
                                                                     for line in card.lines]
    if card.footer:
        blocks += [{"type": "divider"}, text_block(card.footer, color="grey")]
    buttons = [button(b) for b in card.buttons]
    for i in range(0, len(buttons), ROW_LIMIT):
        blocks.append({"type": "action", "elements": buttons[i:i + ROW_LIMIT]})
    return plain(card.text), blocks


def text_payloads(text: str, name_of: Callable[[str], str | None] | None = None,
                  per_message: int = BLOCKS_PER_MESSAGE) -> list[tuple[str, list[dict]]]:
    """A plain message (brief, note) as (fallback text, blocks) messages: one text block per non-empty line, so bold
    and mentions show; `per_message` lines a message (the block count limit is not documented)."""
    lines = [line for line in text.split("\n") if line.strip()] or [" "]
    out = []
    for i in range(0, len(lines), per_message):
        part = lines[i:i + per_message]
        out.append((plain("\n".join(part)), [text_block(line, name_of=name_of) for line in part]))
    return out


# --------------------------------------------------------------------------- modals

def confirm_view(title: str, text: str, yes: str, action_id: str, value: str, channel: str = "",
                 message: str = "") -> dict:
    """Answer to request_modal for a button with a Confirm: a label and no input. KakaoWork has no inline confirm.
    The card's place (conversation and message id) rides in the view's value, so the confirmed click can close it."""
    v = {"k": "confirm", "a": action_id, "v": value}
    if channel and message:
        v.update(ch=channel, m=message)
    return {"view": {"title": _clip(plain(title), MODAL_TITLE_LIMIT), "accept": _clip(yes, BUTTON_LIMIT), "decline": "취소",
                     "value": _encode(**v),
                     "blocks": [{"type": "label", "text": _clip(plain(text), LABEL_LIMIT), "markdown": False}]}}


def note_view(text: str, title: str = "Clara") -> dict:
    """Answer to request_modal when there is nothing to ask: a refusal, or a stale card. Its submission is ignored."""
    return {"view": {"title": _clip(plain(title), MODAL_TITLE_LIMIT), "accept": "확인", "decline": "닫기",
                     "value": _encode(k="note"),
                     "blocks": [{"type": "label", "text": _clip(plain(text), LABEL_LIMIT), "markdown": False}]}}


def form_view(form: Form) -> dict:
    """Answer to request_modal for a form button: one required input. `meta` rides in the view's own `value`."""
    return {"view": {"title": _clip(plain(form.title), MODAL_TITLE_LIMIT), "accept": "보내기", "decline": "취소",
                     "value": _encode(k="form", f=form.kind, m=form.meta),
                     "blocks": [{"type": "label", "text": _clip(plain(form.label), LABEL_LIMIT), "markdown": False},
                                {"type": "input", "name": FORM_FIELD, "required": True,
                                 "placeholder": _clip(form.placeholder, PLACEHOLDER_LIMIT)}]}}


# --------------------------------------------------------------------------- inbound events

def _loads(s) -> dict:
    try:
        out = json.loads(s) if isinstance(s, str) else s
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


def parse_event(payload: dict) -> dict:
    """A reactive event as a plain dict; `kind` is one of
      click          {action_id, value, user, channel, message}  (a submit_action, or a confirmed Confirm modal: confirmed=True)
      modal_request  {action_id, value, user, channel, message}
      submission     {form, user, text, meta, channel, message}
      unsupported    anything else (including a modal this bot did not open)
    Ids are strings."""
    kind = payload.get("type")
    user = str(payload.get("react_user_id", ""))
    msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
    where = {"user": user, "channel": str(msg.get("conversation_id", "")), "message": str(msg.get("id", ""))}
    if kind == "submit_action":
        return {"kind": "click", "action_id": payload.get("action_name", ""), "value": payload.get("value", ""), **where}
    if kind == "request_modal":
        v = _loads(payload.get("value"))
        if "a" not in v:
            return {"kind": "unsupported"}
        return {"kind": "modal_request", "action_id": v["a"], "value": v.get("v", ""), **where}
    if kind in ("submission", "submit_modal"):
        v = _loads(payload.get("value"))
        if v.get("k") == "confirm":
            if v.get("ch") and v.get("m"):   # the card's place, as the request_modal gave it
                where.update(channel=str(v["ch"]), message=str(v["m"]))
            return {"kind": "click", "action_id": v.get("a", ""), "value": v.get("v", ""), "confirmed": True, **where}
        if v.get("k") == "form":
            text = (payload.get("actions") or {}).get(FORM_FIELD) or ""
            return {"kind": "submission", "form": v.get("f", ""), "text": text.strip(), "meta": v.get("m") or {}, **where}
    return {"kind": "unsupported"}
