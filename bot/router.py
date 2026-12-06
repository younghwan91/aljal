"""Classify Slack events into flows with plain code (no LLM).

    receipt     image or PDF in a DM, a mention, or a RECEIPT_CHANNELS channel
    transcript  .txt / .vtt / .srt file
    audio       audio file (transcribed only if faster-whisper is installed)
    answer      reply to a question the agent is waiting on (ask_user)
    approval    purchase request wording ("품의", "사도 될까요", "구매 요청" ...)
    task        mentions another person and a deadline ("@jun 견적서 금요일까지")
    ask         anything else said to the bot
    help        an empty mention
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

IGNORED_SUBTYPES = {"bot_message", "message_changed", "message_deleted", "channel_join", "channel_leave",
                    "channel_topic", "channel_purpose", "channel_name", "pinned_item", "unpinned_item",
                    "group_join", "group_leave", "ekm_access_denied", "tombstone"}
IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "pdf"}
TRANSCRIPT_EXT = {"txt", "vtt", "srt"}
AUDIO_EXT = {"m4a", "mp3", "wav", "aac", "ogg", "oga", "opus", "flac", "webm", "mp4", "amr", "3gp"}
MENTION = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")
APPROVAL_WORDS = re.compile(r"품의|구매\s*(요청|승인|품의)|결제\s*요청|승인\s*(요청|해\s*주|부탁)|사도\s*(될까|돼|되나|괜찮)|"
                            r"구입\s*(요청|해도)")
DEADLINE_WORDS = re.compile(r"까지|마감|기한|데드라인|\d{1,2}\s*[/.]\s*\d{1,2}|\d{1,2}\s*월\s*\d{1,2}\s*일|"
                            r"오늘\s*중|내일|모레|이번\s*주|다음\s*주|[월화수목금토일]요일")


@dataclass
class Route:
    kind: str
    channel: str
    user: str
    ts: str
    thread_ts: str | None         # where the bot replies (None = top level of a DM)
    text: str                     # message text with the bot mention removed
    files: list[dict] = field(default_factory=list)
    is_dm: bool = False
    mentions: list[str] = field(default_factory=list)  # other people mentioned (Slack ids)


def file_kind(f: dict) -> str:
    ext = (f.get("filetype") or f.get("name", "").rsplit(".", 1)[-1]).lower()
    mime = (f.get("mimetype") or "").lower()
    if mime.startswith("image/") or ext in IMAGE_EXT or mime == "application/pdf":
        return "receipt"
    if ext in TRANSCRIPT_EXT or mime in ("text/vtt", "application/x-subrip"):
        return "transcript"
    if mime.startswith("audio/") or ext in AUDIO_EXT or mime.startswith("video/"):
        return "audio"
    if mime.startswith("text/"):
        return "transcript"
    return "unsupported"


def classify(event: dict, *, bot_user_id: str, waiting: Callable[[str, str | None, str], bool] = lambda *a: False,
             receipt_channels: frozenset[str] | set[str] = frozenset()) -> Route | None:
    """Return the flow for a Slack `message` or `app_mention` event, or None to ignore it."""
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
    reply_ts = thread or (None if is_dm else event.get("ts"))
    clean = MENTION.sub(lambda m: "" if m.group(1) == bot_user_id else m.group(0), text).strip()
    others = [u for u in MENTION.findall(text) if u != bot_user_id]
    route = Route(kind="", channel=channel, user=user, ts=event.get("ts", ""), thread_ts=reply_ts, text=clean,
                  files=list(event.get("files") or []), is_dm=is_dm, mentions=list(dict.fromkeys(others)))

    if waiting(channel, thread, user):
        route.kind = "answer"
        return route
    if not is_dm and not is_mention_event:
        if channel in receipt_channels and any(file_kind(f) == "receipt" for f in route.files):
            route.kind = "receipt"
            return route
        return None

    if route.files:
        kinds = [file_kind(f) for f in route.files]
        for kind in ("receipt", "transcript", "audio"):
            if kind in kinds:
                route.kind = kind
                route.files = [f for f, k in zip(route.files, kinds) if k == kind]
                return route
        route.kind = "unsupported"
        return route
    if not clean:
        route.kind = "help"
    elif APPROVAL_WORDS.search(clean):
        route.kind = "approval"
    elif others and DEADLINE_WORDS.search(clean):
        route.kind = "task"
    else:
        route.kind = "ask"
    return route
