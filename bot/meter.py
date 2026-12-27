"""Cost and latency of model calls: one JSON line per call in a local log, and yesterday's total for the brief.

    .aljal/llm-usage.jsonl     {"ts": 1797200000.1, "flow": "ask", "tier": "L2", "model": "claude-sonnet-5-5",
                                "in": 812, "out": 230, "cache_read": 9100, "cache_write": 0, "ms": 2140,
                                "first_ms": 610, "cost_usd": 0.00488}

The log sits next to the state databases in the records repo's `.aljal/` (gitignored) and holds no prompt or
answer text. It is size-bounded: past `max_bytes` the file moves to `llm-usage.jsonl.1` (replacing the older
one), so at most two files of `max_bytes` each. Every messenger of one process shares one `Meter` per file.
Writing never raises: a full disk loses a line, never an answer.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Iterator

log = logging.getLogger(__name__)

LOG_NAME = "llm-usage.jsonl"
MAX_BYTES = 2 * 1024 * 1024   # about 10,000 calls per file


def log_path(records_dir: Path) -> Path:
    return Path(records_dir) / ".aljal" / LOG_NAME


def _rotated(path: Path) -> Path:
    return path.with_name(path.name + ".1")


TAG_KEYS = ("staff", "team", "prj", "turn", "owner", "span")


class Meter:
    _shared: dict[Path, "Meter"] = {}
    _shared_lock = threading.Lock()

    def __init__(self, path: Path, max_bytes: int = MAX_BYTES, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.clock = clock
        self._lock = threading.Lock()

    @classmethod
    def shared(cls, path: Path) -> "Meter":
        """One meter per log file in this process, so rotation is never raced by two messengers' cores."""
        path = Path(path).resolve()
        with cls._shared_lock:
            if path not in cls._shared:
                cls._shared[path] = cls(path)
            return cls._shared[path]

    def record(self, usage, flow: str = "", tier: str = "", tags: dict | None = None) -> None:
        cost = usage.cost_usd()
        row = {
            "ts": round(self.clock(), 3), "flow": flow, "tier": tier, "model": usage.model,
            "in": usage.input_tokens, "out": usage.output_tokens, "cache_read": usage.cache_read,
            "cache_write": usage.cache_write, "ms": usage.ms, "first_ms": usage.first_ms,
            "cost_usd": None if cost is None else round(cost, 6),
        }
        for key in TAG_KEYS:  # who and what the call was for; scalars only, never prompt or answer text
            value = (tags or {}).get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                row[key] = value
        line = json.dumps(row, ensure_ascii=False) + "\n"
        data = line.encode("utf-8")
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    size = self.path.stat().st_size
                except FileNotFoundError:
                    size = 0
                if size and size + len(data) > self.max_bytes:
                    os.replace(self.path, _rotated(self.path))
                with open(self.path, "ab") as f:
                    f.write(data)
        except OSError:
            log.warning("could not write the usage log %s", self.path, exc_info=True)


def read(path: Path) -> Iterator[dict]:
    """Every line of the log, older file first; broken lines skipped."""
    path = Path(path)
    for p in (_rotated(path), path):
        try:
            f = open(p, encoding="utf-8", errors="replace")   # a crash can cut a line inside a character
        except FileNotFoundError:
            continue
        with f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row


def day_total(path: Path, day: dt.date, tz: dt.tzinfo) -> dict:
    """Calls on `day` (in `tz`): count, summed cost of the priced ones, calls with no price, mean latency in ms."""
    n = unpriced = 0
    cost = 0.0
    ms = 0
    for row in read(path):
        try:
            when = dt.datetime.fromtimestamp(float(row["ts"]), tz).date()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        if when != day:
            continue
        n += 1
        ms += int(row.get("ms") or 0)
        if isinstance(row.get("cost_usd"), (int, float)):
            cost += row["cost_usd"]
        else:
            unpriced += 1
    return {"calls": n, "cost_usd": cost, "unpriced": unpriced, "avg_ms": ms / n if n else 0.0}


def brief_line(path: Path, day: dt.date, tz: dt.tzinfo) -> str:
    """"어제 AI 사용: 23건, $0.41, 평균 2.1초", or "" when there was no call that day."""
    t = day_total(path, day, tz)
    if not t["calls"]:
        return ""
    cost = f"${t['cost_usd']:.2f}"
    if t["unpriced"]:
        cost += f"(가격 모르는 모델 {t['unpriced']}건 빼고)"
    return f"어제 AI 사용: {t['calls']}건, {cost}, 평균 {t['avg_ms'] / 1000:.1f}초"
