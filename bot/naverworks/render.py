"""Cards and forms to NAVER WORKS message content, and callback events to plain dicts.

Outbound: `content` objects for the Bot API send/update calls
(https://developers.worksmobile.com/kr/docs/bot-send-content).

* A card with buttons is a **button template** (bot-send-button): `contentText` plus up to 10 actions.
  Button templates accept only `message`, `uri` and `copy` actions (bot-actionobject); `postback`
  actions exist only in carousel, image carousel, quick reply and rich menu. So a button is a
  `message` action: tapping it posts its label as the person's own chat message and the callback is a
  *message* event whose `content.postback` carries our payload (bot-callback-message). The same
  payload also arrives as a *postback* event if a postback action is ever used (bot-callback-postback);
  `parse_event` accepts both. Button style (primary/danger) has no equivalent and is dropped.
* A card without buttons is a plain text message. Text messages cannot be edited; only button, list
  and flex templates can (bot-user-message-update-put), and only within 24 h, with the same type.
  So `render_card(card, editable=True)` keeps a template even with no buttons, using one `copy` action
  (needs NAVER WORKS 3.6+) so the closed card still has the mandatory `actions`.
* No modal or form exists in the Bot API (checked the message types, action objects, quick reply and
  callback pages): hub.Routed asks as a plain question and takes that person's next message as the answer.
* Confirm has no native dialog either: `render_confirm` is a second template with yes/no buttons.

Inbound: `parse_event(body)` returns None for events the bot ignores, else a dict (see its docstring).
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from typing import Any

from ..messenger import MENTION, Button, Card, Confirm, plain

MAX_BUTTONS = 10          # bot-send-button
LABEL_MAX = 20            # bot-actionobject: label
TEXT_MAX = 2000          # bot-send-text
TEMPLATE_TEXT_MAX = 2000  # the docs give no limit for contentText; stay at the text limit (unverified)
POSTBACK_MAX = 1000       # message action `postback`

CLICK, ASK, YES, NO = "aljal", "aljal-ask", "aljal-yes", "aljal-no"
DM_PREFIX = "user:"
NATIVE_MENTION = re.compile(r"<\s*m(?=\s)", re.I)
FILE_TYPES = ("image", "file", "audio", "video")


def mention(user: str) -> str:
    """bot-mention: `<m userId="...">` inside the text (all: userId="all")."""
    return f'<m userId="{user}">'


def to_works(text: str) -> str:
    """Neutral markup to what the chat shows: no bold or code marks, `> ` quotes as "| ", mentions native."""
    out = []
    # a merchant named `<m userId="all">` must not call everyone, also with marks inside that `plain` takes out
    text = NATIVE_MENTION.sub("＜m", plain(text))
    for line in text.splitlines():
        out.append("| " + line[2:] if line.startswith("> ") else line)
    return MENTION.sub(lambda m: "@all" if m.group(1).lower() == "all" else mention(m.group(1)), "\n".join(out))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def payload(prefix: str, key: str, action_id: str, value: str) -> str:
    """`<prefix>:<card key>:<action_id>:<value>`. Callbacks carry no message id, so the card key (the adapter's
    token for the sent message, kept in its state db) says which card was pressed."""
    data = f"{prefix}:{key}:{action_id}:{value}"
    if len(data) > POSTBACK_MAX:
        raise ValueError(f"button value too long for a NAVER WORKS postback ({len(data)} > {POSTBACK_MAX})")
    return data


def _body(card: Card, limit: int) -> str:
    parts = [to_works(card.title), *(to_works(line) for line in card.lines)]
    text = "\n".join(p for p in parts if p)
    if card.footer:
        text += "\n\n" + to_works(card.footer)
    return _clip(text, limit)


def _action(button: Button, key: str) -> dict:
    prefix = ASK if button.confirm else CLICK
    return {"type": "message", "label": _clip(plain(button.label), LABEL_MAX),
            "postback": payload(prefix, key, button.action_id, button.value)}


def split_buttons(card: Card) -> list[Card]:
    """The card as messages of at most MAX_BUTTONS buttons each: itself, then its title with the buttons left over."""
    groups = [card.buttons[n:n + MAX_BUTTONS] for n in range(0, len(card.buttons), MAX_BUTTONS)] or [()]
    return [replace(card, buttons=groups[0])] + [
        Card(card.text, card.title, ("위 카드에 이어지는 버튼이에요.",), g) for g in groups[1:]]


def render_card(card: Card, *, editable: bool = False, record_id: str = "", key: str = "") -> dict:
    """The card as message `content`. Pass editable=True when the message will be updated later, and the
    card's `key` so its buttons say which card they belong to."""
    if not card.buttons and not editable:
        return {"type": "text", "text": _body(card, TEXT_MAX)}
    if card.buttons:
        if len(card.buttons) > MAX_BUTTONS:
            raise ValueError(f"a button template holds {MAX_BUTTONS} buttons, got {len(card.buttons)}: split_buttons")
        actions = [_action(b, key) for b in card.buttons]
    else:
        actions = [{"type": "copy", "label": "ID 복사", "copyText": record_id or plain(card.title)[:1000]}]
    return {"type": "button_template", "contentText": _body(card, TEMPLATE_TEXT_MAX), "actions": actions}


def render_text(text: str) -> dict:
    return {"type": "text", "text": _clip(to_works(text), TEXT_MAX)}


def render_confirm(button: Button, key: str = "") -> dict:
    """The "승인할까요?" step for a button that asks first: yes runs the action, no drops it. `key` is the
    confirm message's own card key (the adapter keeps which card it asks about)."""
    c: Confirm = button.confirm or Confirm(title=button.label, text="진행할까요?", yes=button.label)
    return {"type": "button_template",
            "contentText": _clip(to_works(f"{c.title}\n{c.text}"), TEMPLATE_TEXT_MAX),
            "actions": [
                {"type": "message", "label": _clip(plain(c.yes), LABEL_MAX),
                 "postback": payload(YES, key, button.action_id, button.value)},
                {"type": "message", "label": "취소", "postback": payload(NO, key, button.action_id, button.value)}]}


# --------------------------------------------------------------------------- split ids

def channel_of(source: dict) -> str:
    """Incoming.channel: the room id of a group room, else `user:<userId>` (1:1 rooms have no channelId)."""
    return source.get("channelId") or f"{DM_PREFIX}{source.get('userId', '')}"


def split_channel(channel: str) -> tuple[str, str]:
    """("user", userId) or ("channel", channelId): which send call a channel value needs."""
    return ("user", channel[len(DM_PREFIX):]) if channel.startswith(DM_PREFIX) else ("channel", channel)


def parse_payload(data: str) -> tuple[str, str, str, str] | None:
    """(step, card key, action_id, value) of one of our payloads; step is "click", "ask", "yes" or "no"."""
    parts = (data or "").split(":", 3)
    if len(parts) != 4:
        return None
    step = {CLICK: "click", ASK: "ask", YES: "yes", NO: "no"}.get(parts[0])
    return (step, parts[1], parts[2], parts[3]) if step and parts[2] else None


def _click(parsed: tuple[str, str, str, str], base: dict) -> dict:
    step, key, action_id, value = parsed
    return {"kind": "click", "step": step, "card": key, "action_id": action_id, "value": value, "message": "", **base}


# --------------------------------------------------------------------------- inbound events

def _epoch(issued: str) -> float | None:
    try:
        return dt.datetime.fromisoformat(issued.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def parse_event(body: dict[str, Any]) -> dict | None:
    """One callback body as a plain dict, or None for events the bot ignores.

    Message: {"kind": "message", "user", "channel", "id", "text", "is_dm", "addressed", "time",
              "files": [{"id", "name", "mimetype", "filetype"}]}
    Click:   {"kind": "click", "step": "click"|"ask"|"yes"|"no", "card" (the card key), "action_id", "value",
              "user", "channel", "message": "" (callbacks carry no message id; the card key finds it), "time"}
    Callbacks have no message id: `id` is `<issuedTime>:<userId>`. File and image events carry only the
    fileId; the name and type of a plain file (and the real type of the rest) are known only after
    `NaverWorksAPI.download`, so the adapter downloads such files before the core classifies them. Mentions in inbound text are not
    documented, so `mentions` stays empty and `addressed` is True for 1:1 rooms only.
    https://developers.worksmobile.com/kr/docs/bot-callback-message
    https://developers.worksmobile.com/kr/docs/bot-callback-postback
    """
    kind = body.get("type")
    source = body.get("source") or {}
    user = source.get("userId") or ""
    if kind not in ("message", "postback") or not user:
        return None
    channel, issued = channel_of(source), body.get("issuedTime", "")
    base = {"user": user, "channel": channel, "time": _epoch(issued)}
    if kind == "postback":
        parsed = parse_payload(body.get("data", ""))
        return _click(parsed, base) if parsed else None
    content = body.get("content") or {}
    ctype = content.get("type")
    is_dm = not source.get("channelId")
    msg = {"kind": "message", "id": f"{issued}:{user}", "text": "", "is_dm": is_dm, "addressed": is_dm, "files": [],
           **base}
    if ctype == "text":
        parsed = parse_payload(content.get("postback", ""))
        if parsed:
            return _click(parsed, base)
        if content.get("postback"):
            return None            # someone else's postback ("start", a greeting): not ours
        msg["text"] = content.get("text", "")
        return msg
    if ctype in FILE_TYPES and content.get("fileId"):
        msg["files"] = [{"id": content["fileId"], "name": "", "mimetype": f"{ctype}/*" if ctype != "file" else "",
                         "filetype": ""}]
        return msg
    return None
