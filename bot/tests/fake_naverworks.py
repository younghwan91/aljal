"""A stand-in for the NAVER WORKS Bot API client: records every call, answers like the API, no network.

Callback bodies are built with `text(...)`, `file(...)` and `press(...)` in the shape NAVER WORKS posts
them (bot-callback-message): a button press is a message event whose `content.postback` is ours.
"""
from __future__ import annotations

import itertools
import threading
from pathlib import Path

from bot.naverworks.api import NaverWorksError

BOT_ID = "2000001"
ISSUED = "2026-12-07T05:00:00.000Z"
_ids = itertools.count(1000)
_seconds = itertools.count(0)


class FakeWorksAPI:
    def __init__(self, files: dict[str, tuple[bytes, str, str]] | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.files = files or {}           # fileId -> (bytes, content type, file name)
        self.fail: dict[str, Exception] = {}
        self._lock = threading.Lock()

    def _record(self, method, **params):
        with self._lock:
            self.calls.append((method, params))
        if method in self.fail:
            raise self.fail.pop(method)

    def token(self, force=False):
        self._record("token")
        return "tok"

    def send_to_user(self, user_id, content):
        self._record("send_to_user", user=user_id, content=content)
        return str(next(_ids))

    def send_to_channel(self, channel_id, content):
        self._record("send_to_channel", channel=channel_id, content=content)
        return str(next(_ids))

    def update_user_message(self, user_id, message_id, content):
        self._record("update_user_message", user=user_id, message=message_id, content=content)

    def update_channel_message(self, channel_id, message_id, content):
        self._record("update_channel_message", channel=channel_id, message=message_id, content=content)

    def download(self, file_id, limit):
        self._record("download", file=file_id)
        data, ctype, name = self.files[file_id]
        if len(data) > limit:
            raise NaverWorksError("too large")
        return data, ctype, name

    def download_to(self, file_id, dest, limit):
        self._record("download_to", file=file_id)
        data, ctype, name = self.files[file_id]
        if len(data) > limit:
            raise ValueError("too large")
        Path(dest).write_bytes(data)
        return ctype, name

    # ---------------------------------------------------------------- reading what was sent

    def named(self, method):
        return [p for m, p in self.calls if m == method]

    def sent_to(self, target):
        """Contents sent to a user id or a channel id, in order."""
        return [p["content"] for m, p in self.calls
                if m in ("send_to_user", "send_to_channel") and target in (p.get("user"), p.get("channel"))]

    def texts(self, target):
        return [c.get("text") or c.get("contentText") for c in self.sent_to(target)]

    @staticmethod
    def postbacks(content):
        return [a["postback"] for a in content.get("actions", []) if a.get("type") == "message"]


def _source(user, channel):
    src = {"userId": user, "domainId": 40029600}
    if channel:
        src["channelId"] = channel
    return src


def _issued():
    return f"2026-12-07T05:00:{next(_seconds) % 60:02d}.000Z"


def text(user, body, channel=None):
    return {"type": "message", "source": _source(user, channel), "issuedTime": _issued(),
            "content": {"type": "text", "text": body}}


def file(user, file_id, kind="image", channel=None):
    return {"type": "message", "source": _source(user, channel), "issuedTime": _issued(),
            "content": {"type": kind, "fileId": file_id}}


def press(user, postback, channel=None, label="버튼"):
    """A message-action button press: the label as the person's message, our payload in `postback`."""
    return {"type": "message", "source": _source(user, channel), "issuedTime": _issued(),
            "content": {"type": "text", "text": label, "postback": postback}}
