"""A stand-in for the Telegram Bot API: records every call, answers like Telegram, no network.

Updates are built with `message(...)` and `callback(...)` in the shape Telegram sends them.
`FakeBotAPI` enforces that a callback query is answered at most once, as Telegram does.
"""
from __future__ import annotations

import itertools
import threading

from bot.telegram_adapter import TelegramError

BOT_ID = "9000000001"
BOT_NAME = "aljal_bot"
_ids = itertools.count(1000)
_updates = itertools.count(1)
DATE = 1796605200   # 2026-12-07 KST


class FakeBotAPI:
    def __init__(self, files: dict[str, bytes] | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.files = files or {}
        self.answered: set[str] = set()
        self.fail: dict[str, TelegramError] = {}
        self.updates: list[list[dict]] = []
        self.messages: list[dict] = []     # what sendMessage returned, in order
        self._lock = threading.Lock()

    def call(self, method, http_timeout=None, **params):
        params = {k: v for k, v in params.items() if v is not None}
        with self._lock:
            self.calls.append((method, params))
        if method in self.fail:
            raise self.fail.pop(method)
        if method == "sendMessage":
            msg = {"message_id": next(_ids), "chat": {"id": int(params["chat_id"])}, "date": DATE,
                   "text": params["text"], "from": {"id": int(BOT_ID), "is_bot": True}}
            if "reply_parameters" in params:
                msg["reply_to_message"] = {"message_id": params["reply_parameters"]["message_id"]}
            self.messages.append(msg)
            return msg
        if method == "answerCallbackQuery":
            qid = params["callback_query_id"]
            if qid in self.answered:
                raise TelegramError(method, "Bad Request: query is too old and response timeout expired or query ID is invalid")
            self.answered.add(qid)
            return True
        if method == "getFile":
            fid = params["file_id"]
            return {"file_id": fid, "file_path": f"photos/{fid}.jpg", "file_size": len(self.files.get(fid, b""))}
        if method == "getUpdates":
            return self.updates.pop(0) if self.updates else []
        if method == "getMe":
            return {"id": int(BOT_ID), "is_bot": True, "username": BOT_NAME}
        return True

    def download_to(self, file_path, dest, limit):
        data = self.download(file_path, limit)
        if len(data) > limit:
            raise ValueError("too large")
        dest.write_bytes(data)

    def download(self, file_path, limit):
        fid = file_path.split("/")[-1].removesuffix(".jpg")
        self.calls.append(("download", {"file_path": file_path}))
        return self.files[fid]

    # ---------------------------------------------------------------- reading what was sent

    def named(self, method):
        return [p for m, p in self.calls if m == method]

    def sent_to(self, chat):
        return [p for p in self.named("sendMessage") if str(p["chat_id"]) == str(chat)]

    def buttons(self, params):
        rows = (params.get("reply_markup") or {}).get("inline_keyboard") or []
        return [b["callback_data"] for row in rows for b in row]


def user(uid, name="사람"):
    return {"id": int(uid), "is_bot": False, "first_name": name}


def message(uid, text="", chat=None, kind="private", entities=None, photo=False, document=None, reply_to=None,
            mid=None, bot=False):
    chat_id = int(chat if chat is not None else uid)
    m = {"message_id": mid or next(_ids), "date": DATE, "chat": {"id": chat_id, "type": kind},
         "from": {**user(uid), "is_bot": bot}}
    if photo or document:
        if text:
            m["caption"] = text
            if entities:
                m["caption_entities"] = entities
    elif text is not None:
        m["text"] = text
        if entities:
            m["entities"] = entities
    if photo:
        m["photo"] = [{"file_id": "small", "file_size": 10, "width": 90, "height": 90},
                      {"file_id": "receipt", "file_size": 2000, "width": 1280, "height": 960}]
    if document:
        m["document"] = document
    if reply_to:
        m["reply_to_message"] = reply_to
    return {"update_id": next(_updates), "message": m}


def callback(uid, data, chat, message_id):
    return {"update_id": next(_updates), "callback_query": {
        "id": f"q{next(_ids)}", "from": user(uid), "data": data,
        "message": {"message_id": int(message_id), "chat": {"id": int(chat), "type": "private"}, "date": DATE}}}


def mention_entity(text, needle, uid=None):
    """An entity for `needle` in `text` (offsets in UTF-16 units, as Telegram counts)."""
    start = text.index(needle)
    offset = len(text[:start].encode("utf-16-le")) // 2
    length = len(needle.encode("utf-16-le")) // 2
    if uid is None:
        return {"type": "mention", "offset": offset, "length": length}
    return {"type": "text_mention", "offset": offset, "length": length, "user": user(uid)}
