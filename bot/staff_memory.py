"""A staff member's short-term memory: its own conversation history per (staff, conversation) and the
context window that fits it into a request.

The window keeps up to `recent_turns` messages raw. Past that it drops the oldest turns down to the newest
`recent_turns // 2` messages (from the turn boundary at or before that point), so a summary comes once every
`recent_turns // 2` messages and the window's start holds still in between (the prompt cache keeps the prefix).
When still too big it clears old tool results, and only then drops more turns. The dropped turns come back
(`Window.older`) for the caller to summarize and store with `set_summary`, which deletes the rows the summary
covers: only the summary and the rows after it are kept.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from bot.statedb import StateDB

CLEARED = "[이전 도구 결과 생략]"
HEARD_LINES = 10          # newest lines of a thread a member gets that others said since its last turn
HEARD_CHARS = 1500        # of each
KEEP_LINES = 100          # lines kept per thread: a member only ever gets the newest HEARD_LINES of others'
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
        # what was said in a conversation, for the other staff called into it (`said` / `unheard`)
        "CREATE TABLE IF NOT EXISTS thread_lines (id INTEGER PRIMARY KEY, conversation TEXT NOT NULL, "
        "speaker TEXT NOT NULL, heard TEXT NOT NULL, line TEXT NOT NULL, web INTEGER NOT NULL)",
        "CREATE INDEX IF NOT EXISTS thread_lines_by_conv ON thread_lines (conversation, id)",
        "CREATE TABLE IF NOT EXISTS thread_heard (staff TEXT NOT NULL, conversation TEXT NOT NULL, "
        "upto INTEGER NOT NULL, PRIMARY KEY (staff, conversation))",
    )

    def said(self, conversation: str, speaker: str, line: str, *, heard: str = "", web: bool = False) -> None:
        """One tagged line said in `conversation`. `heard` is the member that already has it (the one a person's
        message was for); `web` marks words of a staff member who had read outside text (the web or a file), and a person's with a
        paste."""
        if len(line) > HEARD_CHARS:
            line = line[:HEARD_CHARS] + " …"
        with self._db() as db:
            db.execute("INSERT INTO thread_lines (conversation, speaker, heard, line, web) VALUES (?,?,?,?,?)",
                       (conversation, speaker, heard, line, int(web)))
            # the newest row always stays, so ids only grow and the `thread_heard` marks stay right
            db.execute("DELETE FROM thread_lines WHERE conversation=? AND id <= (SELECT id FROM thread_lines WHERE "
                       "conversation=? ORDER BY id DESC LIMIT 1 OFFSET ?)", (conversation, conversation, KEEP_LINES))

    def unheard(self, staff: str, conversation: str) -> tuple[list[tuple[str, str, bool]], int]:
        """((speaker, line, web) others said that `staff` has not been given yet, oldest first, and the mark to hand
        to `heard_up_to` once they are stored in its history)."""
        with self._db() as db:
            row = db.execute("SELECT upto FROM thread_heard WHERE staff=? AND conversation=?",
                             (staff, conversation)).fetchone()
            since = row[0] if row else 0
            upto = db.execute("SELECT COALESCE(MAX(id), 0) FROM thread_lines WHERE conversation=?",
                              (conversation,)).fetchone()[0]
            got = db.execute("SELECT speaker, line, web FROM thread_lines WHERE conversation=? AND id>? AND id<=? "
                             "AND speaker<>? AND heard<>? ORDER BY id DESC LIMIT ?",
                             (conversation, since, upto, staff, staff, HEARD_LINES)).fetchall()
        return [(speaker, line, bool(web)) for speaker, line, web in reversed(got)], upto

    def last_lines(self, conversations: list[str], limit: int) -> list[tuple[str, str]]:
        """The newest `limit` (speaker, line) said in these conversations, oldest first, without what was written after
        outside text: that stays in its own conversation."""
        marks = ", ".join("?" * len(conversations))
        with self._db() as db:
            got = db.execute(f"SELECT speaker, line FROM thread_lines WHERE conversation IN ({marks}) AND web = 0 "
                             "ORDER BY id DESC LIMIT ?", (*conversations, limit)).fetchall()
        return got[::-1]

    def heard_up_to(self, staff: str, conversation: str, upto: int) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO thread_heard (staff, conversation, upto) VALUES (?,?,?)",
                       (staff, conversation, upto))

    def append(self, staff: str, conversation: str, turn: str, messages: list[dict]) -> None:
        """All of a turn's new messages in one transaction: all rows or none. Each id is above both the table's
        and the conversation's summary: `set_summary` drops rows, and SQLite would hand out a dropped id again,
        one the window then skips as summarized."""
        at = self._now()
        with self._db() as db:
            for m in messages:
                db.execute(
                    "INSERT INTO staff_turns (id, staff, conversation, turn, role, content, at) VALUES ("
                    "MAX(COALESCE((SELECT MAX(id) FROM staff_turns), 0), COALESCE((SELECT upto FROM staff_summaries "
                    "WHERE staff=? AND conversation=?), 0)) + 1, ?,?,?,?,?,?)",
                    (staff, conversation, staff, conversation, turn, m["role"],
                     json.dumps(m["content"], ensure_ascii=False), at))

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
        """Stores the summary of the rows up to id `upto` and drops those rows, in one transaction: the window never
        reads them again, and kept forever (raw tool results among them) they would grow the state db without
        bound."""
        with self._db() as db:
            db.execute("DELETE FROM staff_turns WHERE staff=? AND conversation=? AND id<=?",
                       (staff, conversation, upto))
            db.execute("INSERT OR REPLACE INTO staff_summaries (staff, conversation, upto, text) VALUES (?,?,?,?)",
                       (staff, conversation, upto, text))


def tag(handle: str, title: str, text: str) -> str:
    """Speaker tag of a message in history: `[@mkt1 · 마케터] text`. Every later line is quoted, so none of them can
    read as what another speaker said."""
    return f"[@{handle} · {title}] " + "\n> ".join(text.splitlines())


def estimate_tokens(messages: list[dict]) -> int:
    """A cheap guess of the input tokens. Korean runs well over a token a character, English words about 3.5
    characters a token, digits and punctuation about two; one rate for all was half the real count for Korean."""
    text = json.dumps([m["content"] for m in messages], ensure_ascii=False)
    wide = sum(1 for c in text if ord(c) > 127)
    words = sum(1 for c in text if ord(c) <= 127 and (c.isalpha() or c == " "))
    return int(wide * 1.35 + words / 3.5 + (len(text) - wide - words) / 1.8) + 1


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

    start = 0
    if len(items) > recent_turns:
        # Cut in steps, down to about half: the summary and the first message (where the cached prefix starts)
        # then stay put for the next `recent_turns // 2` messages instead of changing on every turn.
        start = len(items) - max(1, recent_turns // 2)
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
SUMMARY_BLOCK_CHARS = 4000     # of one tool call's input or result in the summary request
SUMMARY_INPUT_CHARS = 100_000  # of the conversation in the summary request; a longer one loses its middle
SUMMARY_HEAD_CHARS = 20_000    # of those, how much comes from the start
SUMMARY_TIMEOUT = 120.0     # seconds, retries included: the turn goes on without a summary, so it does not wait long
SUMMARY_SYSTEM = (
    "너는 대화 기록을 요약하는 도구다. 아래 대화(와 이전 요약)를 읽고, 정확히 다음 제목들만 이 순서로 "
    "마크다운 `## 제목` 아래에 적는다: {headings}. 입력에 있는 사실만 쓰고 추측하지 않는다. "
    "ID(예: TASK-0012)와 파일 경로는 글자 그대로 옮긴다. 해당 내용이 없는 제목은 `없음`이라고 쓴다. "
    "요약 외의 말은 하지 않는다.")


def _cut(text: str) -> str:
    return text if len(text) <= SUMMARY_BLOCK_CHARS else text[:SUMMARY_BLOCK_CHARS] + " …(생략)"


def _render(m: dict) -> str:
    parts = []
    for b in m["content"]:
        if b.get("type") == "text":
            parts.append(b["text"])
        elif b.get("type") == "tool_use":
            parts.append(f"(도구 호출 {b['name']} {_cut(json.dumps(b.get('input'), ensure_ascii=False))})")
        elif b.get("type") == "tool_result":
            parts.append(f"(도구 결과 {_cut(str(b.get('content')))})")
    return f"{m['role']}: " + "\n".join(parts)


def summarize(llm, *, model: str, schema: tuple[str, ...], older: list[dict], previous: str, tags: dict):
    """One cheap call: the older messages (merged with the previous summary) as a summary under `schema`. The request
    is bounded here: one that outgrew the model's window would fail on every later turn, and the rows with it would
    pile up for good. Returns (text, usage); "" for an answer that did not finish (cut off, declined): the rows a
    stored summary covers are never sent again, so half a summary would lose the rest."""
    body = "\n\n".join(_render(m) for m in older)
    if len(body) > SUMMARY_INPUT_CHARS:
        tail = SUMMARY_INPUT_CHARS - SUMMARY_HEAD_CHARS
        body = f"{body[:SUMMARY_HEAD_CHARS]}\n\n(… 중간 생략 …)\n\n{body[-tail:]}"
    if previous:
        prompt = (f"이전 요약:\n{previous}\n\n이전 요약 이후의 대화:\n{body}\n\n"
                  "이전 요약과 위 대화를 하나의 요약으로 합쳐 같은 제목 아래에 다시 적어라.")
    else:
        prompt = f"대화:\n{body}\n\n위 대화를 요약해라."
    system = [{"type": "text", "text": SUMMARY_SYSTEM.format(headings=", ".join(schema))}]
    message, usage = llm.call(model=model, system=system, messages=[{"role": "user", "content": prompt}],
                              tools=[], max_tokens=SUMMARY_MAX_TOKENS, timeout=SUMMARY_TIMEOUT,
                              tags={**tags, "span": tags.get("span", "chat")})
    text = "".join(b.text for b in message.content if getattr(b, "type", "") == "text").strip()
    return (text if getattr(message, "stop_reason", "end_turn") == "end_turn" else ""), usage
