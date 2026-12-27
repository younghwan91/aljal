"""Card/Form -> Adaptive Card payloads, and Teams activities -> plain dicts. Pure functions, no I/O.

Shapes come from the official docs:
  activity schema, attachments       https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-api-reference
  Adaptive Card in a bot message     https://learn.microsoft.com/en-us/microsoftteams/platform/task-modules-and-cards/cards/cards-format
  mentions (<at> + entities)         https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/channel-and-group-conversations
  dialogs from a bot (task/fetch,    https://learn.microsoft.com/en-us/microsoftteams/platform/task-modules-and-cards/task-modules/task-modules-bots
  task/submit, continue/message)
  file attachments (downloadUrl)     https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/bots-filesv4

Choices:
* Buttons are `Action.Submit` (works everywhere a card does, no refresh/verb semantics to answer).
  A click on a plain button arrives as a `message` activity whose `value` holds the button's data.
* A button whose action opens a form (`dialog_actions`, i.e. `cards.FORM_ACTIONS`) and a button with a
  `Confirm` carry `msteams: {type: task/fetch}`: Teams then sends an `invoke` `task/fetch`, and the answer is
  a dialog. Teams has no confirm step and no message only the clicker sees, so a `Confirm` becomes a small
  dialog whose [yes] button is the real click (`aljal.confirmed`). Its text travels inside the button data, so
  cards keep working after a restart.
* Every id the core needs lives in the button data under `aljal`: `{"aljal": {"action": ..., "value": ...}}`.

User ids are Teams user ids (`29:...`, from.id), the same ids mentions carry, so `<@29:...>` round-trips. The
core's MENTION pattern must accept them (see docs/teams.md). `ref.aad_object_id` is the Entra id for mapping.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import mimetypes
import re
from typing import Iterable

from ..messenger import Button, Card, Form

ADAPTIVE = "application/vnd.microsoft.card.adaptive"
FILE_DOWNLOAD = "application/vnd.microsoft.teams.file.download.info"
CARD_VERSION = "1.4"
MAX_BUTTONS = 6          # Teams shows at most 6 card actions in one set; more go into ActionSets in the body
MAX_ACTIONS = 24
MAX_LINES = 40
MAX_LINE = 1500
MAX_PAYLOAD = 24_000     # bytes of card JSON; a Teams message is capped at about 28 KB
MENTION = re.compile(r"<@([^\s<>@]+)>")
AT_TAG = re.compile(r"<at>(.*?)</at>", re.S)
STYLES = {"primary": "positive", "danger": "destructive"}
# image markup (markdown, HTML): the client fetches an image by itself, with whatever model-written text put in its
# address
IMAGE_MARKUP = re.compile(r"!(?=\[)|<(?=\s*(?:img|image)\b)", re.I)


# --------------------------------------------------------------------------- text

def _no_images(text: str) -> str:
    """`![x](url)` stays a link behind a "!", `<img ...>` stays text."""
    return IMAGE_MARKUP.sub(lambda m: "! " if m[0] == "!" else "&lt;", text)


def _mention_entities(text: str, names: dict | None) -> tuple[str, list[dict]]:
    """`<@id>` -> `<at>name</at>` plus the mention entities Teams needs to notify that person."""
    entities: list[dict] = []

    def sub(m):
        uid = m.group(1)
        name = (names or {}).get(uid) or "사용자"
        tag = f"<at>{name}</at>"
        if not any(e["mentioned"]["id"] == uid for e in entities):
            entities.append({"type": "mention", "text": tag, "mentioned": {"id": uid, "name": name}})
        return tag
    return MENTION.sub(sub, _no_images(text)), entities


def message_text(text: str, names: dict | None = None) -> tuple[str, list[dict]]:
    """Neutral markup for a plain message: Teams message markdown already knows **bold**, `code`, > quote."""
    return _mention_entities(text, names)


def block_text(text: str, names: dict | None = None) -> tuple[str, list[dict]]:
    """Neutral markup for a card TextBlock, whose markdown has bold and lists but no code or quotes."""
    text = re.sub(r"`([^`\n]*)`", r"\1", text)
    text = re.sub(r"^> ?", "▎ ", text, flags=re.M)
    text = text.replace("\n", "\n\n")
    return _mention_entities(text, names)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


# --------------------------------------------------------------------------- outbound

def _button_action(b: Button, dialog_actions: Iterable[str]) -> dict:
    data: dict = {"aljal": {"action": b.action_id, "value": b.value}}
    if b.confirm:
        data["aljal"]["confirm"] = {"title": b.confirm.title, "text": b.confirm.text, "yes": b.confirm.yes}
    if b.confirm or b.action_id in set(dialog_actions):
        data["msteams"] = {"type": "task/fetch"}
    action = {"type": "Action.Submit", "title": _cut(b.label, 40), "data": data}
    if b.style in STYLES:
        action["style"] = STYLES[b.style]
    return action


def card_content(card: Card, dialog_actions: Iterable[str] = (), names: dict | None = None) -> dict:
    """The Adaptive Card (the attachment's `content`)."""
    if len(card.buttons) > MAX_ACTIONS:
        raise ValueError(f"a Teams card holds at most {MAX_ACTIONS} buttons here, got {len(card.buttons)}")
    entities: list[dict] = []

    def block(text: str, **extra) -> dict:
        t, ents = block_text(_cut(text, MAX_LINE), names)
        entities.extend(e for e in ents if not any(x["mentioned"]["id"] == e["mentioned"]["id"] for x in entities))
        return {"type": "TextBlock", "text": t, "wrap": True, **extra}

    body = [block(card.title, weight="Bolder", size="Medium")]
    body += [block(line, spacing="Small") for line in card.lines[:MAX_LINES] if line.strip()]
    if len(card.lines) > MAX_LINES:
        body.append(block(f"… 외 {len(card.lines) - MAX_LINES}줄", isSubtle=True, spacing="Small"))
    if card.footer:
        body.append({"type": "TextBlock", "text": _no_images(_cut(card.footer, MAX_LINE)), "wrap": True, "isSubtle": True,
                     "size": "Small", "spacing": "Medium"})
    content: dict = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard", "version": CARD_VERSION, "body": body,
        "msteams": {"width": "Full"},
    }
    if entities:
        content["msteams"]["entities"] = entities
    if card.buttons:
        actions = [_button_action(b, dialog_actions) for b in card.buttons]
        content["actions"] = actions[:MAX_BUTTONS]
        for n in range(MAX_BUTTONS, len(actions), MAX_BUTTONS):   # more than Teams shows in one row set
            body.append({"type": "ActionSet", "actions": actions[n:n + MAX_BUTTONS]})
    if len(json.dumps(content, ensure_ascii=False).encode()) > MAX_PAYLOAD:
        raise ValueError("card is too large for a Teams message")
    return content


def message_activity(content: str | Card, dialog_actions: Iterable[str] = (), names: dict | None = None) -> dict:
    """The activity to POST (send) or PUT (update): text, or a card as an Adaptive Card attachment."""
    if isinstance(content, Card):
        card = card_content(content, dialog_actions, names)
        return {"type": "message", "summary": _cut(content.text, 200),
                "attachments": [{"contentType": ADAPTIVE, "content": card}]}
    text, entities = message_text(content, names)
    act: dict = {"type": "message", "text": text, "textFormat": "markdown"}
    if entities:
        act["entities"] = entities
    return act


def _dialog_card(body: list, actions: list) -> dict:
    return {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": CARD_VERSION, "body": body, "actions": actions}


def _continue(title: str, card: dict) -> dict:
    """task/fetch (and task/submit) response that shows a dialog."""
    return {"task": {"type": "continue", "value": {
        "title": _cut(title, 60), "height": "medium", "width": "medium",
        "card": {"contentType": ADAPTIVE, "content": card}}}}


def form_dialog(form: Form, error: str = "") -> dict:
    """The dialog for a one-field form. Submit answers `task/submit` with the text in `data.text`."""
    body: list = []
    if error:
        body.append({"type": "TextBlock", "text": _cut(error, 300), "wrap": True, "color": "Attention"})
    body.append({"type": "Input.Text", "id": "text", "label": form.label, "placeholder": form.placeholder,
                 "isMultiline": True, "isRequired": True, "errorMessage": "내용을 입력해 주세요"})
    shown = {"title": form.title, "label": form.label, "placeholder": form.placeholder}   # to ask again on a reject
    submit = {"type": "Action.Submit", "title": "보내기",
              "data": {"aljal_form": {"kind": form.kind, "meta": form.meta, "shown": shown}}}
    return _continue(form.title, _dialog_card(body, [submit]))


def confirm_dialog(confirm: dict, action: str, value: str) -> dict:
    """The "승인할까요?" step for a button with a Confirm; [yes] submits the real click."""
    body = [{"type": "TextBlock", "text": block_text(confirm.get("text", ""))[0], "wrap": True}]
    yes = {"type": "Action.Submit", "title": _cut(confirm.get("yes") or "확인", 40), "style": "positive",
           "data": {"aljal": {"action": action, "value": value, "confirmed": True}}}
    return _continue(confirm.get("title", "확인"), _dialog_card(body, [yes]))


def message_task(text: str) -> dict:
    """task response that shows a message box in the dialog (a refusal, a stale card)."""
    return {"task": {"type": "message", "value": _cut(text, 500)}}


# --------------------------------------------------------------------------- inbound

def _unix(ts: str | None) -> float | None:
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else None
    except ValueError:
        return None


def split_conversation(conv_id: str) -> tuple[str, str | None]:
    """`19:abc@thread.tacv2;messageid=123` -> (`19:abc@thread.tacv2`, `123`)."""
    base, _, rest = (conv_id or "").partition(";messageid=")
    return base, (rest or None)


def reference(act: dict) -> dict:
    """What an adapter must remember to write to this conversation later (proactive sends)."""
    base, _ = split_conversation((act.get("conversation") or {}).get("id", ""))
    frm = act.get("from") or {}
    tenant = ((act.get("channelData") or {}).get("tenant") or {}).get("id") or (act.get("conversation") or {}).get("tenantId")
    return {"service_url": act.get("serviceUrl", ""), "conversation_id": base, "tenant_id": tenant or "",
            "user": frm.get("id", ""), "aad_object_id": frm.get("aadObjectId", ""), "name": frm.get("name", ""),
            "bot_id": (act.get("recipient") or {}).get("id", ""),
            "conversation_type": (act.get("conversation") or {}).get("conversationType", "")}


def _is_bot(frm: dict) -> bool:
    return frm.get("role") == "bot" or str(frm.get("id", "")).startswith("28:")


def _clean(text: str, act: dict, bot_ids: set) -> tuple[str, bool, list[str]]:
    """(text with the bot's mention removed and other mentions as <@id>, bot mentioned, other mentioned ids)"""
    addressed, others = False, []
    for e in act.get("entities") or []:
        if e.get("type") != "mention":
            continue
        who = (e.get("mentioned") or {}).get("id", "")
        tag = e.get("text") or ""
        if who in bot_ids:
            addressed = True
            text = text.replace(tag, "")
        elif who:
            others.append(who)
            text = text.replace(tag, f"<@{who}>")
    text = AT_TAG.sub(lambda m: m.group(1), text)     # mention tags without an entity: keep the name
    return html.unescape(text).replace("\xa0", " ").strip(), addressed, others


def _files(act: dict, ref_tenant: str) -> list[dict]:
    """FileRef-shaped dicts. `source` says which token the download needs: `file` (a SharePoint/OneDrive
    downloadUrl, app-only token for its host) or `connector` (inline image on the bot connector)."""
    out = []
    for a in act.get("attachments") or []:
        ctype, content = a.get("contentType", ""), a.get("content")
        if ctype == FILE_DOWNLOAD and isinstance(content, dict) and content.get("downloadUrl"):
            name = a.get("name", "")
            out.append({"id": content.get("uniqueId", ""), "name": name,
                        "mimetype": mimetypes.guess_type(name)[0] or "", "filetype": content.get("fileType", ""),
                        "url": content["downloadUrl"], "size": None, "source": "file",
                        "tenant_id": content.get("tenantId") or ref_tenant})
        elif ctype.startswith("image/") and a.get("contentUrl"):
            out.append({"id": a.get("name", "") or a["contentUrl"].rsplit("/", 1)[-1], "name": a.get("name", ""),
                        "mimetype": ctype, "filetype": ctype.split("/", 1)[1], "url": a["contentUrl"],
                        "size": None, "source": "connector", "tenant_id": ref_tenant})
    return out


def _click(data: dict, act: dict, ref: dict, message: str) -> dict:
    a = data["aljal"]
    return {"action_id": a.get("action", ""), "value": a.get("value", ""), "user": ref["user"],
            "channel": ref["conversation_id"], "message": message, "confirmed": bool(a.get("confirmed"))}


def parse_activity(act: dict, app_id: str = "") -> dict:
    """One inbound activity as a plain dict. `kind` is one of:

    message         {incoming: Incoming kwargs, ref}   a person's message (bots, edits and empty events are `ignore`)
    click           {click: Click kwargs + confirmed, ref}   a plain button
    dialog_request  {click, ref, confirm: dict|None, response: dict|None}   task/fetch. With `response` set (a
                    Confirm) answer the HTTP request with it at once; otherwise run the click handler and answer
                    with the dialog `Messenger.open_form` produced (`form_dialog`), or `message_task`.
    submission      {submission: {form, user, text, meta, shown}, ref}   a dialog's form; answer {} to close it, or
                    `form_dialog(form, error=...)` to reject
    click (invoke)  a confirmed Confirm arrives as task/submit with `click.confirmed` true
    installed       {ref}   the bot was added to a chat or team: remember `ref`
    ignore          anything else (typing, reactions, edits, deletes, the bot's own messages)
    """
    ref = reference(act)
    kind = act.get("type")
    frm = act.get("from") or {}
    if kind == "conversationUpdate" or kind == "installationUpdate":
        added = [m.get("id") for m in act.get("membersAdded") or []]
        if (kind == "installationUpdate" and act.get("action") == "add") or ref["bot_id"] in added:
            return {"kind": "installed", "ref": ref}
        return {"kind": "ignore"}
    if _is_bot(frm):
        return {"kind": "ignore"}
    if kind == "invoke":
        return _parse_invoke(act, ref)
    if kind != "message":
        return {"kind": "ignore"}
    value = act.get("value")
    if isinstance(value, dict) and isinstance(value.get("aljal"), dict) and not act.get("text"):
        return {"kind": "click", "click": _click(value, act, ref, act.get("replyToId") or ""), "ref": ref}
    bot_ids = {ref["bot_id"]} | ({f"28:{app_id}", app_id} if app_id else set())
    text, addressed, others = _clean(act.get("text") or "", act, bot_ids)
    files = _files(act, ref["tenant_id"])
    if not text and not files:
        return {"kind": "ignore"}
    base, root = split_conversation((act.get("conversation") or {}).get("id", ""))
    ctype = ref["conversation_type"]
    is_dm = ctype == "personal"
    msg_id = act.get("id") or ""
    in_thread = thread = reply_to = conversation = None
    if ctype == "channel":
        top = root or msg_id                       # a channel thread is named after its first message
        thread = reply_to = top
        in_thread = root
        conversation = f"thread:{base}:{top}" if root else None
    elif act.get("replyToId"):
        conversation = f"reply:{act['replyToId']}"
    incoming = {"user": ref["user"], "channel": base, "id": msg_id, "text": text, "is_dm": is_dm,
                "addressed": addressed or is_dm, "in_thread": in_thread, "thread": thread, "reply_to": reply_to,
                "mentions": others, "files": files, "time": _unix(act.get("timestamp")),
                "conversation": conversation}
    return {"kind": "message", "incoming": incoming, "ref": ref}


def _parse_invoke(act: dict, ref: dict) -> dict:
    name = act.get("name")
    value = act.get("value") if isinstance(act.get("value"), dict) else {}
    data = value.get("data") if isinstance(value.get("data"), dict) else {}
    message = act.get("replyToId") or ""      # unverified for invokes: see docs/teams.md
    if name == "task/fetch" and isinstance(data.get("aljal"), dict):
        click = _click(data, act, ref, message)
        confirm = data["aljal"].get("confirm")
        response = confirm_dialog(confirm, click["action_id"], click["value"]) if confirm else None
        return {"kind": "dialog_request", "click": click, "ref": ref, "confirm": confirm, "response": response}
    if name == "task/submit":
        form = data.get("aljal_form")
        if isinstance(form, dict):
            sub = {"form": form.get("kind", ""), "user": ref["user"], "text": str(data.get("text", "")).strip(),
                   "meta": form.get("meta") or {}, "shown": form.get("shown") or {}}
            return {"kind": "submission", "submission": sub, "ref": ref}
        if isinstance(data.get("aljal"), dict):
            return {"kind": "click", "click": _click(data, act, ref, message), "ref": ref}
    return {"kind": "ignore"}
