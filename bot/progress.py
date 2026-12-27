"""What the person sees while the model works: an acknowledgement at once, then one status message.

    ack()        right after a request is classified, before any download or model call: a 👀 reaction, or on a
                 platform without reactions a short "접수했어요" message (which then becomes the status message)
    waiting()    the agent waits for a slot (limits.GatedAgent): "순서 기다리는 중"
    step(text)   the agent's current step ("`records/…` 읽는 중"); partial(text) the answer as it is written
    interrupted()  the bot said something else in the chat (a question): the next step starts a new status message
    done(text)   the final answer replaces the status message (or is posted when there is none)

Platforms that can edit a plain message (`Capabilities.edit` and `text_edit`) get one status message, edited at most every `interval`
seconds; updates in between are dropped (the next one shows the newest). Platforms without edits get at most
`max_posts` short posts, `post_interval` apart, and no partial answer text. Chat errors are logged, never raised:
the work goes on without its progress display.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from .limits import WAIT_NOTICE

log = logging.getLogger(__name__)

ACK_TEXT = "접수했어요. 처리하고 있어요."
INTERVAL = 2.0          # seconds between edits of the status message (spec: L2 progress every 2 s)
POST_INTERVAL = 10.0    # seconds between progress posts on a platform without edits
MAX_POSTS = 3           # progress posts per request on a platform without edits
EDIT_MAX = 1900         # longest final answer edited into the status message (Discord caps a message at 2000)
PREVIEW = 600           # last characters of a partial answer shown while it is written

TOOL_STEPS = {
    "read_file": "파일 읽는 중",
    "glob": "파일 목록 보는 중",
    "grep": "기록에서 찾는 중",
    "search": "기록 검색하는 중",
    "suggest": "같은 가맹점 지출 참고하는 중",
    "create_record": "기록 만드는 중",
    "update_record": "기록 고치는 중",
    "list_open_items": "회의 할 일 정리하는 중",
    "write_draft": "초안 쓰는 중",
    "prep_meeting": "미팅 자료 모으는 중",
    "propose_tasks": "할 일 목록 만드는 중",
    "propose_setting": "설정 정리하는 중",
    "ask_user": "물어볼 것 정리하는 중",
    "web_search": "웹에서 찾는 중",
    "web_fetch": "웹 페이지 읽는 중",
}


def tool_step(name: str, args: dict | None = None) -> str:
    """The status line of a tool call; the path or record id fills it in when known (not given in a shared channel)."""
    args = args or {}
    if name == "read_file" and args.get("path"):
        return f"`{str(args['path'])[:120]}` 읽는 중"
    if name == "update_record" and args.get("id"):
        return f"`{str(args['id'])[:40]}` 고치는 중"
    return TOOL_STEPS.get(name, "작업하는 중")


class NullProgress:
    """No chat to show progress in (scheduled runs, tests): every call does nothing."""

    def ack(self) -> None:
        pass

    def waiting(self) -> bool:
        return False

    def step(self, text: str) -> None:
        pass

    def partial(self, text: str) -> None:
        pass

    def interrupted(self) -> None:
        pass

    def done(self, text: str) -> bool:
        return False


class Progress(NullProgress):
    def __init__(self, messenger, channel: str, reply_to: str | None = None, message: str | None = None,
                 clock: Callable[[], float] = time.monotonic, interval: float = INTERVAL,
                 post_interval: float = POST_INTERVAL, max_posts: int = MAX_POSTS):
        self.messenger = messenger
        self.channel, self.reply_to, self.message = channel, reply_to, message
        self.clock = clock
        self.interval, self.post_interval, self.max_posts = interval, post_interval, max_posts
        caps = messenger.capabilities
        self.can_edit, self.can_react = caps.edit and caps.text_edit, caps.reactions
        self.status: str | None = None     # the status message being edited
        self.shown = ""                    # what it says now
        self.last: float | None = None     # when it was last posted or edited
        self.failed: float | None = None   # when a progress post or edit last failed
        self.posts = 0                     # progress posts (platforms without edits)

    # ------------------------------------------------------------ chat calls, never raising

    def _post(self, text: str) -> str | None:
        try:
            return self.messenger.post(self.channel, text, self.reply_to).message
        except Exception:
            log.warning("progress message failed", exc_info=True)
            return None

    def _edit(self, text: str) -> bool:
        try:
            self.messenger.edit_text(self.channel, self.status, text)
            return True
        except Exception:
            log.warning("progress edit failed", exc_info=True)
            return False

    # ------------------------------------------------------------ what the core calls

    def ack(self) -> None:
        if self.can_react and self.message:
            try:
                self.messenger.react(self.channel, self.message, "eyes")
                return
            except Exception:   # a missing reaction is cosmetic; say it in words instead
                log.debug("reaction failed", exc_info=True)
        sent = self._post(ACK_TEXT)
        self.last = self.clock()
        if self.can_edit and sent:
            self.status, self.shown = sent, ACK_TEXT

    def waiting(self) -> bool:
        self._show(WAIT_NOTICE, force=True)
        return True

    def step(self, text: str) -> None:
        self._show(f"진행 중: {text}")

    def partial(self, text: str) -> None:
        if not self.can_edit or not text.strip():
            return
        tail = text.strip()
        if len(tail) > PREVIEW:
            tail = "…" + tail[-PREVIEW:]
        self._show(f"답 쓰는 중…\n{tail}")

    def interrupted(self) -> None:
        self.status, self.shown = None, ""

    def done(self, text: str) -> bool:
        """Put the final answer in the status message. False when there is none to edit: the caller posts it."""
        status = self.status
        self.status, self.shown = None, ""
        if not (self.can_edit and status) or len(text) > EDIT_MAX:
            if self.can_edit and status:   # too long for one message: close the status, the caller posts the answer
                self.status = status
                self._edit("끝났어요. 아래에 답을 적었어요.")
                self.status = None
            return False
        self.status = status
        ok = self._edit(text)
        self.status = None
        return ok

    def _show(self, text: str, force: bool = False) -> None:
        if text == self.shown:
            return
        now = self.clock()
        wait = self.interval if self.can_edit else self.post_interval
        if not force and self.failed is not None and now - self.failed < wait:
            return   # a chat that is down must not be called (and block) for every piece of a streamed answer
        if self.can_edit:
            if self.status is None:
                sent = self._post(text)
                if sent:
                    self.status, self.shown, self.last = sent, text, now
                else:
                    self.failed = now
                return
            if not force and self.last is not None and now - self.last < self.interval:
                return
            if self._edit(text):
                self.shown, self.last = text, now
            else:
                self.failed = now
            return
        if not force and (self.posts >= self.max_posts
                          or (self.last is not None and now - self.last < self.post_interval)):
            return
        if self._post(text):
            self.posts += 1
            self.shown, self.last = text, now
        else:
            self.failed = now
