"""Resource bounds for the bot core: bounded caches, concurrency gates, per-kind file caps, streamed downloads.

Nothing here knows the agent or a chat platform. `GatedAgent` wraps whatever has `run(prompt, ctx, model=None)`.
"""
from __future__ import annotations

import collections
import os
import threading
import urllib.request
from pathlib import Path
from typing import Callable

WAIT_NOTICE = "순서 기다리는 중이에요. 앞의 일이 끝나면 바로 이어서 할게요."
MB = 1024 * 1024

# Most bytes of one attachment, by kind. The adapters cap at MAX_FILE_BYTES (25 MB) for everything they
# hold in memory; audio is streamed to disk, so it may be larger.
KIND_LIMITS = {"image": 15 * MB, "text": 5 * MB, "document": 25 * MB, "audio": 200 * MB, "other": 25 * MB}
AUDIO_EXT = {"mp3", "m4a", "wav", "ogg", "oga", "opus", "flac", "aac", "webm", "mp4", "mpeg", "mpga"}
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "heic", "bmp"}
TEXT_EXT = {"txt", "vtt", "srt", "csv", "md", "eml"}
DOC_EXT = {"pdf", "xlsx", "xls", "docx"}


class BoundedCache(collections.OrderedDict):
    """A dict that keeps the `maxsize` most recently used keys."""

    def __init__(self, maxsize: int = 256):
        super().__init__()
        self.maxsize = maxsize

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > self.maxsize:
            self.popitem(last=False)

    def get(self, key, default=None):
        if key in self:
            self.move_to_end(key)
        return super().get(key, default)


class Gate:
    """At most `limit` holders at once. `enter(notice)` calls `notice()` once if it has to wait."""

    def __init__(self, limit: int):
        self._sem = threading.BoundedSemaphore(max(1, limit))

    def enter(self, notice: Callable[[], None] | None = None) -> None:
        if self._sem.acquire(blocking=False):
            return
        if notice:
            try:
                notice()
            except Exception:  # a failed notice must not stop the work
                pass
        self._sem.acquire()

    def leave(self) -> None:
        self._sem.release()


class GatedAgent:
    """An agent runner behind a concurrency gate; a person who has to wait is told once per run context."""

    def __init__(self, agent, limit: int):
        self._agent = agent
        self.gate = Gate(limit)

    def run(self, prompt, ctx, model=None):
        def notice():
            if not getattr(ctx, "_wait_told", False):
                ctx._wait_told = True
                progress = getattr(ctx, "progress", None)   # the status message shows it, else a message
                if progress is None or not progress.waiting():
                    ctx.say(WAIT_NOTICE)
        self.gate.enter(notice)
        try:
            return self._agent.run(prompt, ctx, model=model) if model else self._agent.run(prompt, ctx)
        finally:
            self.gate.leave()

    def __getattr__(self, name):
        return getattr(self._agent, name)


def kind_of(file) -> str:
    mime = (file.mimetype or "").lower()
    ext = (file.filetype or (file.name.rsplit(".", 1)[-1] if "." in (file.name or "") else "")).lower()
    if mime.startswith("image/") or ext in IMAGE_EXT:
        return "image"
    if mime.startswith(("audio/", "video/")) or ext in AUDIO_EXT:
        return "audio"
    if mime.startswith("text/") or ext in TEXT_EXT:
        return "text"
    if ext in DOC_EXT or mime == "application/pdf":
        return "document"
    return "other"


def check_size(file, kind: str) -> int:
    """The byte cap for this kind; ValueError when the platform already says the file is bigger."""
    cap = KIND_LIMITS.get(kind, KIND_LIMITS["other"])
    if file.size and file.size > cap:
        raise ValueError(f"file is larger than {cap // MB} MB")
    return cap


def stream_to_file(open_url: Callable[[], object], dest: Path, limit: int, chunk: int = 1 << 20) -> str:
    """Copy a response (`open_url()` gives a context manager with read() and headers) to `dest` in chunks,
    never holding more than one chunk. Raises ValueError past `limit` and removes the partial file. Returns the content type."""
    dest = Path(dest)
    total = 0
    try:
        with open_url() as resp, open(dest, "wb") as out:
            ctype = resp.headers.get("Content-Type", "")
            while True:
                block = resp.read(chunk)
                if not block:
                    break
                total += len(block)
                if total > limit:
                    raise ValueError(f"file is larger than {limit // MB} MB")
                out.write(block)
    except BaseException:
        try:
            os.unlink(dest)
        except OSError:
            pass
        raise
    return ctype


def stream_url(url: str, dest: Path, limit: int, headers: dict | None = None, timeout: int = 60) -> str:
    """Download an https URL to `dest` in chunks (see stream_to_file). Returns the content type."""
    req = urllib.request.Request(url, headers=headers or {})
    return stream_to_file(lambda: urllib.request.urlopen(req, timeout=timeout), dest, limit)  # noqa: S310
