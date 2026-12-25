"""Slack: Bolt over Socket Mode (an outbound WebSocket, no public URL).

Turns Slack events, button payloads and modal submissions into the neutral types of
`messenger.py`, and the core's cards, forms and messages into Block Kit and Web API calls.
Nothing here decides anything: flows run in `main.Secretary`, permission checks and
record writes in `actions.Actions`.
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import threading
import urllib.parse
import urllib.request

from . import cards, limits
from .messenger import (BOLD, MAX_FILE_BYTES, Button, Capabilities, Card, Click, Confirm, FileRef, Form, Incoming,
                        Messenger, Said, Sent, Submission, wait_out)

log = logging.getLogger(__name__)

IGNORED_SUBTYPES = {"bot_message", "message_changed", "message_deleted", "channel_join", "channel_leave",
                    "channel_topic", "channel_purpose", "channel_name", "pinned_item", "unpinned_item",
                    "group_join", "group_leave", "ekm_access_denied", "tombstone"}
SLACK_MENTION = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")
SLACK_HOSTS = ("slack.com", "slack-gov.com")
REPEAT = re.compile(r"\.\d+$")   # Slack wants unique action_ids in a block: repeats get ".1", ".2"


TOKEN_ERRORS = ("invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired",
                "not_allowed_token_type")


def literal(text: str) -> str:
    """Text whose `<...>` stays text: a merchant or a mail subject could else be a disguised link
    (`<https://evil|홈택스>`) or call everyone (`<!channel>`). What the bot writes itself stays: a mention of one
    person (`<@U…>`), a link to a channel (`<#C…>`), an address shown as it is. Escaping twice changes nothing."""
    text = re.sub(r"&(?!(?:amp|lt|gt);)", "&amp;", text)
    return re.sub(r"<(?!@[UW][A-Z0-9]+>|#C[A-Z0-9]+>|https?://[^\s<>|]+>)", "&lt;", text)


def mrkdwn(text: str) -> str:
    """Neutral markup to Slack mrkdwn: **bold** becomes *bold*; `code`, > quotes and bullets stay."""
    return BOLD.sub(r"*\1*", literal(text))


# --------------------------------------------------------------------------- Block Kit

def _md(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}


def context(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text[:2900]}]}


def _confirm(c: Confirm) -> dict:
    return {"title": {"type": "plain_text", "text": c.title}, "text": {"type": "mrkdwn", "text": mrkdwn(c.text)},
            "confirm": {"type": "plain_text", "text": c.yes}, "deny": {"type": "plain_text", "text": "취소"}}


def _button(b: Button) -> dict:
    out = {"type": "button", "text": {"type": "plain_text", "text": b.label}, "action_id": b.action_id,
           "value": b.value}
    if b.style:
        out["style"] = b.style
    if b.confirm:
        out["confirm"] = _confirm(b.confirm)
    return out


def _elements(buttons) -> list[dict]:
    out, seen = [], {}
    for b in buttons:
        el = _button(b)
        n = seen[b.action_id] = seen.get(b.action_id, -1) + 1
        if n:
            el["action_id"] = f"{b.action_id}.{n}"
        out.append(el)
    return out


def blocks(card: Card) -> list[dict]:
    out = [_md(mrkdwn("\n".join((card.title, *card.lines))))]
    if card.buttons:
        out.append({"type": "actions", "elements": _elements(card.buttons)})
    if card.footer:
        out.append(context(mrkdwn(card.footer)))
    return out


def home_view(card: Card) -> dict:
    """The App Home tab: the title as a header, one section per paragraph (Slack caps a section at 3000)."""
    header = re.sub(r"\s*·?\s*<@[^>]+>|\*+|`", "", card.title).strip()   # a plain-text header shows no mentions
    out = [{"type": "header", "text": {"type": "plain_text", "text": header[:150] or "aljal"}}]
    paragraphs: list[list[str]] = [[]]
    for line in card.lines:
        if line.strip():
            paragraphs[-1].append(line)
        elif paragraphs[-1]:
            paragraphs.append([])
    out += [_md(mrkdwn("\n".join(p))) for p in paragraphs if p]
    if card.footer:
        out.append(context(mrkdwn(card.footer)))
    return {"type": "home", "blocks": out[:100]}


def modal_view(form: Form) -> dict:
    return {
        "type": "modal",
        "callback_id": form.kind,
        "private_metadata": json.dumps(form.meta),
        "title": {"type": "plain_text", "text": form.title},
        "submit": {"type": "plain_text", "text": "보내기"},
        "close": {"type": "plain_text", "text": "취소"},
        "blocks": [{
            "type": "input",
            "block_id": "text",
            "label": {"type": "plain_text", "text": form.label},
            "element": {"type": "plain_text_input", "action_id": "value", "multiline": True,
                        "placeholder": {"type": "plain_text", "text": form.placeholder}},
        }],
    }


def modal_text(view: dict) -> str:
    return (view.get("state", {}).get("values", {}).get("text", {}).get("value", {}).get("value") or "").strip()


# --------------------------------------------------------------------------- Slack -> neutral

def file_ref(f: dict) -> FileRef:
    return FileRef(id=f.get("id", ""), name=f.get("name", ""), mimetype=f.get("mimetype") or "",
                   filetype=f.get("filetype") or "", url=f.get("url_private_download") or f.get("url_private") or "",
                   size=f.get("size"))


def incoming(event: dict, bot_user_id: str) -> Incoming | None:
    """A Slack `message` or `app_mention` event as a neutral message, or None to ignore it."""
    if event.get("bot_id") or event.get("subtype") in IGNORED_SUBTYPES:
        return None
    user = event.get("user")
    if not user or user == bot_user_id:
        return None
    channel = event.get("channel", "")
    text = event.get("text") or ""
    is_mention_event = event.get("type") == "app_mention"
    is_dm = event.get("channel_type") == "im" or channel.startswith("D")
    mentions_bot = f"<@{bot_user_id}>" in text or f"<@{bot_user_id}|" in text
    if not is_dm and not is_mention_event and mentions_bot:
        return None  # the app_mention event for the same message handles it

    thread = event.get("thread_ts")
    reply_ts = thread or (None if is_dm else event.get("ts"))   # channels: answer in the message's thread
    clean = SLACK_MENTION.sub(lambda m: "" if m.group(1) == bot_user_id else f"<@{m.group(1)}>", text).strip()
    others = [u for u in SLACK_MENTION.findall(text) if u != bot_user_id]
    ts = event.get("ts", "")
    try:
        sent_at = float(ts) if ts else None
    except ValueError:
        sent_at = None
    return Incoming(user=user, channel=channel, id=ts, text=clean, is_dm=is_dm, addressed=is_mention_event,
                    in_thread=thread, thread=reply_ts, reply_to=reply_ts, mentions=list(dict.fromkeys(others)),
                    files=[file_ref(f) for f in event.get("files") or []], time=sent_at, conversation=thread)


def said(message: dict, bot_user_id: str) -> Said:
    """One message of conversations.replies as a neutral message read back."""
    ts = message.get("ts", "")
    try:
        sent_at = float(ts) if ts else None
    except ValueError:
        sent_at = None
    text = SLACK_MENTION.sub(lambda m: "" if m.group(1) == bot_user_id else f"<@{m.group(1)}>",
                             message.get("text") or "").strip()
    user = message.get("user") or ""
    bot = bool(message.get("bot_id")) or message.get("subtype") == "bot_message" or user == bot_user_id
    return Said(id=ts, user=user, text=text, time=sent_at, bot=bot)


def click(body: dict) -> Click:
    """A `block_actions` payload as a neutral click."""
    action = body["actions"][0]
    channel = (body.get("channel") or {}).get("id") or (body.get("container") or {}).get("channel_id", "")
    ts = (body.get("message") or {}).get("ts") or (body.get("container") or {}).get("message_ts", "")
    return Click(action_id=REPEAT.sub("", action["action_id"]), value=action.get("value", ""), user=body["user"]["id"],
                 channel=channel, message=ts, handle=body.get("trigger_id", ""))


def submission(body: dict, ack) -> Submission:
    """A `view_submission` payload as a neutral form submission; answering it is Bolt's ack()."""
    view = body["view"]
    return Submission(form=view.get("callback_id", ""), user=body["user"]["id"], text=modal_text(view),
                      meta=json.loads(view.get("private_metadata") or "{}"), accept=lambda: ack(),
                      reject=lambda message: ack(response_action="errors", errors={"text": message}))


def slack_host(url: str) -> bool:
    """True for an https address of Slack itself, the only place the bot token may go: a file shared from another
    service carries that service's address."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == h or host.endswith("." + h) for h in SLACK_HOSTS)


class _SlackOnly(urllib.request.HTTPRedirectHandler):
    """urllib repeats the Authorization header at the address a redirect names."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not slack_host(newurl):
            raise PermissionError("Slack sent the download on to another site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_file(url: str, token: str, timeout: int = 60):
    """The response for a Slack url_private, asked for with the bot token (needs the files:read scope)."""
    if not slack_host(url):
        raise PermissionError("the file is not stored in Slack (shared from another service); upload it itself")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    return urllib.request.build_opener(_SlackOnly).open(req, timeout=timeout)


def download(url: str, token: str, limit: int = MAX_FILE_BYTES) -> bytes:
    """Fetch a Slack url_private with the bot token."""
    with open_file(url, token) as resp:
        ctype = resp.headers.get("Content-Type", "")
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
    if "text/html" in ctype:
        raise PermissionError("Slack returned a web page instead of the file (is files:read granted?)")
    return data


def retry_after(error: Exception) -> float | None:
    """The seconds Slack asks to wait, when `error` is its rate limit (429)."""
    resp = getattr(error, "response", None)
    if getattr(resp, "status_code", None) != 429:
        return None
    wait = next((v for k, v in resp.headers.items() if k.lower() == "retry-after"), "")
    return float(wait) if str(wait).isdigit() else 1


# --------------------------------------------------------------------------- neutral -> Slack

class SlackMessenger(Messenger):
    name = "slack"
    label = "Slack"
    id_column = "Slack ID"
    card_field = "slack_ts"
    capabilities = Capabilities(threads=True, edit=True, modal=True, home=True, pin=True, reactions=True,
                                files_in=True, dm=True)

    def __init__(self, client, bot_user_id: str = "", token: str = "", fetch=None):
        self.client = client
        self.bot_user_id = bot_user_id
        self.token = token
        self.fetch = fetch or (lambda url: download(url, token))
        self._custom_fetch = fetch is not None

    def incoming(self, event: dict) -> Incoming | None:
        return incoming(event, self.bot_user_id)

    def _post(self, channel: str, content: str | Card, thread_ts: str | None = None) -> Sent:
        kwargs = {"thread_ts": thread_ts} if thread_ts else {}
        if isinstance(content, Card):
            kwargs["blocks"] = blocks(content)
            content = content.text
        # no link previews: Slack fetches them unasked, so a URL the model wrote would leave by itself
        resp = wait_out(lambda: self.client.chat_postMessage(channel=channel, text=literal(content), unfurl_links=False,
                                                             unfurl_media=False, **kwargs), retry_after)
        return Sent(channel, resp["ts"])

    def send_dm(self, user: str, content: str | Card) -> Sent:
        channel = wait_out(lambda: self.client.conversations_open(users=user), retry_after)["channel"]["id"]
        return self._post(channel, content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        return self._post(channel, content, reply_to)

    def update(self, channel: str, message: str, card: Card) -> None:
        wait_out(lambda: self.client.chat_update(channel=channel, ts=message, text=literal(card.text),
                                                 blocks=blocks(card)), retry_after)

    def edit_text(self, channel: str, message: str, text: str) -> None:
        """The progress message: a rate limit is not waited for (a refused final answer is posted anew, progress.py)."""
        self.client.chat_update(channel=channel, ts=message, text=literal(text))

    def reply_private(self, click: Click, text: str) -> None:
        wait_out(lambda: self.client.chat_postEphemeral(channel=click.channel, user=click.user, text=literal(text)),
                 retry_after)

    def open_form(self, click: Click, form: Form) -> None:
        self.client.views_open(trigger_id=click.handle, view=modal_view(form))

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        self.client.reactions_add(channel=channel, timestamp=message, name=name)

    def publish_home(self, user: str, card: Card) -> None:
        self.client.views_publish(user_id=user, view=home_view(card))

    def _file_url(self, file: FileRef) -> str:
        url = file.url
        if not url and file.id:
            info = self.client.files_info(file=file.id)["file"]
            url = info.get("url_private_download") or info.get("url_private")
        if not url:
            raise ValueError("Slack did not give a download URL for this file")
        return url

    def download(self, file: FileRef) -> bytes:
        return self.fetch(self._file_url(file))

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        """Stream the file to `dest` (a large recording never sits in memory)."""
        url = self._file_url(file)
        if self._custom_fetch:
            data = self.fetch(url)
            if len(data) > limit:
                raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
            dest.write_bytes(data)
            return
        ctype = limits.stream_to_file(lambda: open_file(url, self.token), dest, limit)
        if "text/html" in ctype:
            dest.unlink(missing_ok=True)
            raise PermissionError("Slack returned a web page instead of the file (is files:read granted?)")

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        """A thread's parent and replies (conversations.replies: channels:history, groups:history, im:history)."""
        out: list[Said] = []
        cursor = None
        while len(out) < limit:
            kwargs = {"cursor": cursor} if cursor else {}
            resp = self.client.conversations_replies(channel=channel, ts=conversation,
                                                     limit=min(200, limit - len(out)), **kwargs)
            out += [said(m, self.bot_user_id) for m in resp.get("messages") or []]
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        return out[:limit]

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        """A channel's messages after `since` (conversations.history, newest first, so the newest `limit` are kept;
        channels:history, groups:history)."""
        out: list[Said] = []
        cursor = None
        while len(out) < limit:
            kwargs = {"cursor": cursor} if cursor else {}
            resp = self.client.conversations_history(channel=channel, oldest=f"{since:.6f}",
                                                     limit=min(200, limit - len(out)), **kwargs)
            out += [said(m, self.bot_user_id) for m in resp.get("messages") or []
                    if m.get("subtype") not in IGNORED_SUBTYPES]
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        return sorted(out[:limit], key=lambda m: m.time or 0)


# --------------------------------------------------------------------------- Bolt

def register(app, bot, messenger: SlackMessenger) -> None:
    """Bolt listeners. Bolt has 5 threads for all of them, so what a run waits for (answers) and what Slack wants
    acknowledged within 3 seconds (clicks, forms) is handled there, and every other message in `messages`: an agent run
    keeps its thread while it waits for an answer."""
    messages = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="aljal-slack-msg")
    answers = threading.Lock()   # one at a time: what a person writes right after an answer is not one too

    def handle(msg: Incoming) -> None:
        try:
            bot.secretary.on_message(msg)
        except Exception:
            log.exception("message %s failed", msg.id)

    def take(event) -> None:
        msg = messenger.incoming(event)
        if msg is None:
            return
        with answers:
            if bot.secretary.is_answer(msg):
                handle(msg)
                return
        messages.submit(handle, msg)

    @app.event("app_mention")
    def on_mention(event):
        take(event)

    @app.event("message")
    def on_message(event):
        take(event)

    @app.event("app_home_opened")
    def on_home(event):
        if event.get("tab") == "home" and event.get("user"):
            bot.secretary.mywork.home_opened(event["user"])

    @app.action(re.compile("^(" + "|".join(cards.ACTION_IDS) + r")(\.\d+)?$"))
    def on_button(ack, body):
        ack()
        bot.actions.on_click(click(body))

    @app.view(cards.VIEW_TASK_BLOCKED)
    def on_blocked(ack, body):
        bot.actions.on_form(submission(body, ack))

    @app.view(cards.VIEW_EXPENSE_FIX)
    def on_fix(ack, body):
        bot.actions.on_form(submission(body, ack))

    @app.view(cards.VIEW_APPROVAL_REJECT)
    def on_reject(ack, body):
        bot.actions.on_form(submission(body, ack))

    @app.view(re.compile("^(" + "|".join(cards.TASK_FOLLOWUP_FORMS) + ")$"))
    def on_task_followup(ack, body):
        bot.actions.on_form(submission(body, ack))

    @app.view(cards.VIEW_TRIAGE_DUE)
    def on_triage_due(ack, body):
        bot.actions.on_form(submission(body, ack))

    @app.view(cards.VIEW_NO_RECEIPT)
    def on_no_receipt(ack, body):
        bot.actions.on_form(submission(body, ack))

    @app.view(cards.VIEW_THREAD_FIX)
    def on_thread_fix(ack, body):
        bot.actions.on_form(submission(body, ack))


def endpoint(settings, web=None):
    """The Slack side of hub.run: Socket Mode, so `serve` blocks and the webhook server is not used."""
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler
    from slack_bolt.error import BoltError
    from slack_sdk.errors import SlackApiError

    from .hub import Endpoint, StartError

    def refused(name: str) -> StartError:
        return StartError(f"Slack refused {name}. Copy it again from https://api.slack.com/apps into deploy/.env, then "
                          "`docker compose up -d` again")

    try:
        app = App(token=settings.slack_bot_token)
    except BoltError:   # its auth.test said no
        raise refused("SLACK_BOT_TOKEN") from None
    messenger = SlackMessenger(app.client, app.client.auth_test()["user_id"], settings.slack_bot_token)

    def serve(inbox) -> None:
        register(app, inbox.bot, messenger)
        inbox.bot.scheduler.start()
        log.info("aljal Slack bot up: records %s, model %s, push %s", settings.records_dir, settings.model_in_use,
                 settings.git_push)
        try:
            SocketModeHandler(app, settings.slack_app_token).start()
        except SlackApiError as e:
            if e.response.get("error") in TOKEN_ERRORS:
                raise refused("SLACK_APP_TOKEN") from None
            raise

    return Endpoint(messenger, serve)
