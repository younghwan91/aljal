"""KakaoWork: a notifications-and-approvals channel over the Web API and the shared webhook server.

KakaoWork bots cannot receive what people type or send: the only inbound events are button clicks and
modal submits (bot/kakaowork/render.py). So on KakaoWork the bot sends DMs, cards and briefs, and takes
the buttons on them; everything that needs a message or a file (receipts, transcripts, questions) is done
in another messenger or Claude Code, and a button that would wait for one answers with UNSUPPORTED_NOTICE.

- Sending: `bot/kakaowork/api.py` (messages.send / messages.update, a DM per person via conversations.open).
  Cards and plain messages become Block Kit blocks (render.card_payload, render.text_payloads).
- Receiving: two routes on the shared webhook server (webhooks.py), both checked with the optional
  RS256 JWT (bot/kakaowork/verify.py; required with KAKAOWORK_VERIFY_JWT=1):
  `/hooks/kakaowork/callback` (Callback URL: submit_action clicks and submit_modal) answers 200 at once and
  hands the event to a bounded pool; `/hooks/kakaowork/request` (Request URL: request_modal) answers with the
  modal to open, so it runs within the server's reply timeout.
- Buttons that ask first (approve) and buttons that open a form (reject, blocked) are call_modal buttons
  whose value is only the action and record id. On request_modal the adapter asks the core for the
  question (`Inbox.confirm_for`) and answers with a confirm modal, or runs the click handler, which checks
  the clicker and opens its form (`open_form` fills the answer); a refusal comes back as a note modal.
- Private notes (refusals, stale cards) outside a modal go by DM: KakaoWork has no message only one person sees.
- What KakaoWork lacks: threads, reactions, pins, a home tab, inbound text and files, and history
  (so `놓친 거` cannot read a KakaoWork conversation). Capabilities says so; hub.Routed skips or stands in.

Unverified against the live service (docs/kakaowork.md): the response body KakaoWork expects from the
Callback URL, and the length limit of a button's or modal's `value`; values are kept to ids.

    python -m bot.kakaowork_adapter find-id minji@example.com   # the KakaoWork ID for INV-PEOPLE
"""
from __future__ import annotations

import logging
import sys
import threading
from typing import Callable

from . import cards
from .hub import Endpoint
from .kakaowork import render
from .kakaowork.api import KakaoWork, KakaoWorkError
from .kakaowork.verify import AuthError, Verifier
from .messenger import Capabilities, Card, Click, FileRef, Form, Messenger, Said, Sent, Submission, after_confirm
from .webhooks import Workers

log = logging.getLogger(__name__)

CALLBACK_PATH = "/hooks/kakaowork/callback"
REQUEST_PATH = "/hooks/kakaowork/request"
READY_WAIT = 5.0         # seconds a modal request waits for the core at start-up (the reply timeout is 10)
# buttons whose next step is a message or a file the person sends: KakaoWork cannot receive one
NEEDS_INPUT = (cards.EXPENSE_PHOTO,)


class _Modal:
    """The handle of a click that came in as request_modal: what the handler said or opened goes into the answer."""

    def __init__(self):
        self.form: Form | None = None
        self.notes: list[str] = []


class KakaoWorkMessenger(Messenger):
    name = "kakaowork"
    label = "카카오워크"
    id_column = "KakaoWork ID"
    card_field = None    # the card message is kept in the bot's state db only
    capabilities = Capabilities(threads=False, edit=True, modal=True, home=False, pin=False, reactions=False,
                                files_in=False, dm=True, text_in=False)

    def __init__(self, api: KakaoWork):
        self.api = api
        self.name_of: Callable[[str], str | None] = lambda uid: None   # user id -> handle, for mentions

    def __repr__(self) -> str:
        return "KakaoWorkMessenger()"

    # ---------------------------------------------------------------- sending

    def _send(self, conversation: str, content: str | Card) -> Sent:
        if isinstance(content, Card):
            text, blocks = render.card_payload(content, self.name_of)
            return Sent(*self.api.send(conversation, text, blocks))
        sent = None
        for text, blocks in render.text_payloads(content, self.name_of):
            sent = Sent(*self.api.send(conversation, text, blocks))
        return sent

    def mention(self, user: str) -> str:
        return f"<@{user}>"

    def send_dm(self, user: str, content: str | Card) -> Sent:
        return self._send(self.api.open_dm(user), content)

    def post(self, channel: str, content: str | Card, reply_to: str | None = None) -> Sent:
        """A conversation the bot is in, by id; no threads, so `reply_to` is ignored."""
        if not str(channel).isdigit():
            raise ValueError(f"KakaoWork conversations are given by id (digits), not {channel!r}")
        return self._send(str(channel), content)

    def update(self, channel: str, message: str, card: Card) -> None:
        text, blocks = render.card_payload(card, self.name_of)
        self.api.update(channel, message, text, blocks)

    def edit_text(self, channel: str, message: str, text: str) -> None:
        text, blocks = render.text_payloads(text, self.name_of)[0]
        self.api.update(channel, message, text, blocks)

    def reply_private(self, click: Click, text: str) -> None:
        if isinstance(click.handle, _Modal):
            click.handle.notes.append(text)
        else:
            self.send_dm(click.user, text)

    def open_form(self, click: Click, form: Form) -> None:
        if isinstance(click.handle, _Modal):
            click.handle.form = form
            return
        # every form button is a call_modal button (render.button), so this is a card drawn elsewhere
        log.warning("KakaoWork form %s asked outside a modal request", form.kind)
        self.send_dm(click.user, "이 버튼은 카카오워크에서 열 수 없어요. 카드를 다시 받아 눌러 주세요.")

    def react(self, channel: str, message: str, name: str = "eyes") -> None:
        """No reactions on KakaoWork (hub.Routed skips them)."""

    def pin(self, channel: str, message: str) -> None:
        """No pins on KakaoWork (hub.Routed skips them)."""

    def download(self, file: FileRef) -> bytes:
        raise ValueError(render.UNSUPPORTED_NOTICE)

    def download_to(self, file: FileRef, dest, limit: int) -> None:
        raise ValueError(render.UNSUPPORTED_NOTICE)

    def publish_home(self, user: str, card: Card) -> None:
        raise NotImplementedError("KakaoWork has no home tab; mywork.py sends a DM instead")

    def read_conversation(self, channel: str, conversation: str, limit: int = 200) -> list[Said]:
        return []   # the bot never sees KakaoWork messages

    def read_channel(self, channel: str, since: float, limit: int = 300) -> list[Said]:
        return []   # no history API for bots: 놓친 거 has only the records part here


# --------------------------------------------------------------------------- receiving

class Receiver:
    """Reactive events -> the core. `callback` runs in the webhook's worker pool, `request` within its reply timeout."""

    def __init__(self, messenger: KakaoWorkMessenger, inbox):
        self.m = messenger
        self.inbox = inbox

    def _unsupported(self, user: str) -> str:
        if user:
            self.m.send_dm(user, render.UNSUPPORTED_NOTICE)
        return "unsupported"

    def callback(self, payload) -> str:
        """A submit_action click or a submit_modal (a confirmed click, or a form's answer)."""
        ev = render.parse_event(payload if isinstance(payload, dict) else {})
        if ev["kind"] == "click":
            if ev["action_id"] in NEEDS_INPUT:
                return self._unsupported(ev["user"])
            return self.inbox.click(Click(ev["action_id"], ev["value"], ev["user"], ev["channel"], ev["message"]))
        if ev["kind"] == "submission":
            user = ev["user"]

            def reject(text: str) -> None:   # no "try again" answer to a modal is documented: tell them by DM
                self.m.send_dm(user, f"{text}\n카드의 버튼을 다시 눌러 적어 주세요.")
            return self.inbox.form(Submission(form=ev["form"], user=user, text=ev["text"], meta=dict(ev["meta"]),
                                              reject=reject))
        log.info("KakaoWork event ignored (%s)", (payload or {}).get("type") if isinstance(payload, dict) else "?")
        return "ignored"

    def request(self, payload) -> dict:
        """A call_modal button: the modal to open (confirm, form, or a note when there is nothing to ask)."""
        ev = render.parse_event(payload if isinstance(payload, dict) else {})
        if ev["kind"] != "modal_request":
            return render.note_view(render.UNSUPPORTED_NOTICE)
        action_id, value, user = ev["action_id"], ev["value"], ev["user"]
        if action_id in NEEDS_INPUT:
            return render.note_view(render.UNSUPPORTED_NOTICE)
        if action_id not in cards.FORM_ACTIONS:
            confirm = self.inbox.confirm_for(action_id, value, user)
            if confirm:
                return render.confirm_view(confirm.title, confirm.text, confirm.yes, action_id, value,
                                           ev["channel"], ev["message"])
            # the record moved on and its card has no such button now: the handler says so
        modal = _Modal()
        outcome = self.inbox.click(Click(action_id, value, user, ev["channel"], ev["message"], handle=modal))
        if modal.form is not None:
            return render.form_view(modal.form)
        return render.note_view("\n".join(modal.notes) or after_confirm(outcome))


def check_jwt(verifier: Verifier) -> Callable[[dict, bytes], bool]:
    def verify(headers, body) -> bool:
        auth = next((v for k, v in headers.items() if k.lower() == "authorization"), None)
        try:
            verifier.check(auth)
        except AuthError as e:
            log.warning("KakaoWork request refused: %s", e)
            return False
        return True
    return verify


def endpoint(settings, web) -> Endpoint:
    """The KakaoWork side of hub.run: the messenger now, the two routes before the server starts."""
    api = KakaoWork(settings.kakaowork_app_key)
    messenger = KakaoWorkMessenger(api)
    verify = check_jwt(Verifier(api.jwks, required=settings.kakaowork_verify_jwt))
    receiver: list[Receiver] = []
    ready = threading.Event()

    def on_callback(payload, headers) -> None:
        if not ready.wait(60):
            log.warning("KakaoWork event dropped: the bot is not ready")
            return
        receiver[0].callback(payload)

    def on_request(payload, headers) -> dict:
        if not ready.wait(READY_WAIT):
            return render.note_view("봇이 막 시작했어요. 잠시 뒤 다시 눌러 주세요.")
        return receiver[0].request(payload)

    web.add(CALLBACK_PATH, verify, on_callback, workers=Workers(4, 128, "aljal-kw-hook"))
    web.add(REQUEST_PATH, verify, on_request, reply=True)

    def serve(inbox) -> None:
        messenger.name_of = lambda uid: inbox.bot.people.handle_for(uid)
        receiver.append(Receiver(messenger, inbox))
        ready.set()
        inbox.bot.scheduler.start()
        if not settings.kakaowork_verify_jwt:
            log.warning("KAKAOWORK_VERIFY_JWT=0: anyone who knows the callback address can press buttons in another "
                        "person's name, [승인] too. Turn the JWT on (docs/kakaowork.md)")
        log.info("aljal KakaoWork bot up: %s, %s (JWT %s)", CALLBACK_PATH, REQUEST_PATH,
                 "required" if settings.kakaowork_verify_jwt else "checked when sent")

    return Endpoint(messenger, serve)


# --------------------------------------------------------------------------- finding a person's id

def main(argv: list[str] | None = None) -> int:
    """`find-id <email>`: the KakaoWork ID of a member (KAKAOWORK_APP_KEY from the environment or deploy/.env)."""
    import os
    from pathlib import Path

    from .config import read_env_file
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "find-id":
        print("usage: python -m bot.kakaowork_adapter find-id <email>", file=sys.stderr)
        return 2
    read_env_file(Path(os.environ.get("ALJALTTAK_ENV_FILE", "deploy/.env")))
    key = os.environ.get("KAKAOWORK_APP_KEY", "")
    if not key:
        print("KAKAOWORK_APP_KEY is not set", file=sys.stderr)
        return 2
    try:
        print(KakaoWork(key).find_user_by_email(args[1]))
    except KakaoWorkError as e:
        print(f"not found: {e.code}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
