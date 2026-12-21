"""A staff member's short-term memory: its own conversation history per (staff, conversation) and the
context window that fits it into a request.

The window keeps the last `recent_turns` messages raw, clears old tool results when still too big, and only
then hands the oldest turns back (`Window.older`) for the caller to summarize and store with `set_summary`.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from bot.llm import cited_sources, sources_text
from bot.statedb import StateDB

CLEARED = "[이전 도구 결과 생략]"
SUMMARY_HEAD = "[이전 대화 요약]\n"
KEEP_RAW_USER_MESSAGES = 2   # tool results in the last two user messages are never cleared


class StaffTurns(StateDB):
    TABLES = (
        "CREATE TABLE IF NOT EXISTS staff_turns (id INTEGER PRIMARY KEY, staff TEXT NOT NULL, "
        "conversation TEXT NOT NULL, turn TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, "
        "at TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS staff_turns_by_conv ON staff_turns (staff, conversation, id)",
        "CREATE TABLE IF NOT EXISTS staff_pins (staff TEXT NOT NULL, conversation TEXT NOT NULL, "
        "text TEXT NOT NULL, PRIMARY KEY (staff, conversation))",
        "CREATE TABLE IF NOT EXISTS staff_summaries (staff TEXT NOT NULL, conversation TEXT NOT NULL, "
        "upto INTEGER NOT NULL, text TEXT NOT NULL, PRIMARY KEY (staff, conversation))",
    )

    def append(self, staff: str, conversation: str, turn: str, messages: list[dict]) -> None:
        """All of a turn's new messages in one transaction: all rows or none."""
        at = self._now()
        with self._db() as db:
            for m in messages:
                db.execute(
                    "INSERT INTO staff_turns (staff, conversation, turn, role, content, at) VALUES (?,?,?,?,?,?)",
                    (staff, conversation, turn, m["role"], json.dumps(m["content"], ensure_ascii=False), at))

    def messages(self, staff: str, conversation: str) -> list[tuple[int, dict]]:
        with self._db() as db:
            got = db.execute("SELECT id, role, content FROM staff_turns WHERE staff=? AND conversation=? "
                             "ORDER BY id", (staff, conversation)).fetchall()
        return [(i, {"role": role, "content": json.loads(content)}) for i, role, content in got]

    def pin(self, staff: str, conversation: str, text: str) -> None:
        """Keeps the conversation's first request; later calls change nothing."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO staff_pins (staff, conversation, text) VALUES (?,?,?)",
                       (staff, conversation, text))

    def pinned(self, staff: str, conversation: str) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT text FROM staff_pins WHERE staff=? AND conversation=?",
                             (staff, conversation)).fetchone()
        return row[0] if row else None

    def summary(self, staff: str, conversation: str) -> tuple[int, str] | None:
        with self._db() as db:
            row = db.execute("SELECT upto, text FROM staff_summaries WHERE staff=? AND conversation=?",
                             (staff, conversation)).fetchone()
        return (row[0], row[1]) if row else None

    def set_summary(self, staff: str, conversation: str, upto: int, text: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO staff_summaries (staff, conversation, upto, text) VALUES (?,?,?,?)",
                       (staff, conversation, upto, text))


def tag(handle: str, title: str, text: str) -> str:
    """Speaker tag of a message in history: `[@mkt1 · 마케터] text`."""
    return f"[@{handle} · {title}] {text}"


def _get(block, key, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def serialize(content) -> list[dict]:
    """Message content (a string, SDK blocks, test namespaces or dicts) as plain dicts. Thinking and the web tools'
    blocks (server_tool_use and their results: large, and only valid in the turn that ran them) are dropped. Text
    blocks next to each other (a sentence the API splits around its citations) become one, and the pages the text
    cites go under it as the person was shown them, so a later turn still has their addresses."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out = []
    joined = False   # the previous block was text: the next text block continues it
    for b in content:
        kind = _get(b, "type")
        if kind == "text":
            if joined:
                out[-1]["text"] += _get(b, "text")
            else:
                out.append({"type": "text", "text": _get(b, "text")})
            joined = True
            continue
        joined = False
        if kind == "tool_use":
            out.append({"type": "tool_use", "id": _get(b, "id"), "name": _get(b, "name"),
                        "input": _get(b, "input")})
        elif kind == "tool_result":
            block = {"type": "tool_result", "tool_use_id": _get(b, "tool_use_id"), "content": _get(b, "content")}
            if _get(b, "is_error"):
                block["is_error"] = True
            out.append(block)
    if sources := cited_sources(content):
        last = next(b for b in reversed(out) if b["type"] == "text")   # a citation sits on a text block
        last["text"] = last["text"].rstrip() + "\n\n" + sources_text(sources)
    return out


def estimate_tokens(messages: list[dict]) -> int:
    return len(json.dumps([m["content"] for m in messages], ensure_ascii=False)) // 2 + 1


@dataclass
class Window:
    messages: list[dict]
    older: list[tuple[int, dict]] = field(default_factory=list)   # rows left out; summarize them, oldest first


def _has_result(m: dict) -> bool:
    return any(b.get("type") == "tool_result" for b in m["content"])


def _is_boundary(m: dict) -> bool:
    return m["role"] == "user" and not _has_result(m)


def _merge(rows: list[tuple[int, dict]]) -> list[tuple[list[int], dict]]:
    """Consecutive user rows become one message (the API wants alternating roles)."""
    out: list[tuple[list[int], dict]] = []
    for i, m in rows:
        if out and m["role"] == "user" and out[-1][1]["role"] == "user":
            out[-1][0].append(i)
            out[-1][1]["content"].extend(copy.deepcopy(m["content"]))
        else:
            out.append(([i], {"role": m["role"], "content": copy.deepcopy(m["content"])}))
    return out


def _clear_old_results(items: list[tuple[list[int], dict]]) -> None:
    users = [k for k, (_, m) in enumerate(items) if m["role"] == "user"]
    for k in users[:-KEEP_RAW_USER_MESSAGES]:
        for b in items[k][1]["content"]:
            if b.get("type") == "tool_result":
                b["content"] = CLEARED


def window(rows: list[tuple[int, dict]], *, recent_turns: int, max_input_tokens: int,
           summary: tuple[int, str] | None) -> Window:
    upto = summary[0] if summary else 0
    live = [(i, m) for i, m in rows if i > upto]
    items = _merge(live)
    older_ids: set[int] = set()

    def cut(start: int) -> None:
        nonlocal items
        while start < len(items) and not _is_boundary(items[start][1]):
            start += 1   # nothing earlier is a boundary: begin at the next one, never with an assistant
        for ids, _ in items[:start]:
            older_ids.update(ids)
        items = items[start:]

    start = max(0, len(items) - recent_turns)
    while start > 0 and not _is_boundary(items[start][1]):
        start -= 1
    cut(start)

    def build() -> list[dict]:
        msgs = [m for _, m in items]
        if summary and msgs:
            msgs[0] = {"role": "user", "content": [{"type": "text", "text": SUMMARY_HEAD + summary[1]},
                                                   *msgs[0]["content"]]}
        return msgs

    if estimate_tokens(build()) > max_input_tokens:
        _clear_old_results(items)
    if estimate_tokens(build()) > max_input_tokens:
        target = max_input_tokens // 2
        while True:
            nxt = next((k for k in range(1, len(items)) if _is_boundary(items[k][1])), None)
            if nxt is None or estimate_tokens(build()) <= target:
                break
            cut(nxt)
    older = [(i, m) for i, m in live if i in older_ids]
    return Window(build(), older)


SUMMARY_MAX_TOKENS = 8000   # the summary model thinks by default: room for that and the summary itself
SUMMARY_SYSTEM = (
    "너는 대화 기록을 요약하는 도구다. 아래 대화(와 이전 요약)를 읽고, 정확히 다음 제목들만 이 순서로 "
    "마크다운 `## 제목` 아래에 적는다: {headings}. 입력에 있는 사실만 쓰고 추측하지 않는다. "
    "ID(예: TASK-0012)와 파일 경로는 글자 그대로 옮긴다. 해당 내용이 없는 제목은 `없음`이라고 쓴다. "
    "요약 외의 말은 하지 않는다.")


def _render(m: dict) -> str:
    parts = []
    for b in m["content"]:
        if b.get("type") == "text":
            parts.append(b["text"])
        elif b.get("type") == "tool_use":
            parts.append(f"(도구 호출 {b['name']} {json.dumps(b.get('input'), ensure_ascii=False)})")
        elif b.get("type") == "tool_result":
            parts.append(f"(도구 결과 {b.get('content')})")
    return f"{m['role']}: " + "\n".join(parts)


def summarize(llm, *, model: str, schema: tuple[str, ...], older: list[dict], previous: str, tags: dict):
    """One cheap call: the older messages (merged with the previous summary) as a summary under `schema`."""
    body = "\n\n".join(_render(m) for m in older)
    if previous:
        prompt = (f"이전 요약:\n{previous}\n\n이전 요약 이후의 대화:\n{body}\n\n"
                  "이전 요약과 위 대화를 하나의 요약으로 합쳐 같은 제목 아래에 다시 적어라.")
    else:
        prompt = f"대화:\n{body}\n\n위 대화를 요약해라."
    system = [{"type": "text", "text": SUMMARY_SYSTEM.format(headings=", ".join(schema))}]
    message, usage = llm.call(model=model, system=system, messages=[{"role": "user", "content": prompt}],
                              tools=[], max_tokens=SUMMARY_MAX_TOKENS, tags={**tags, "span": tags.get("span", "chat")})
    text = "".join(b.text for b in message.content if getattr(b, "type", "") == "text").strip()
    return text, usage
