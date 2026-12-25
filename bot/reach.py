"""What a run may read, by where its answer goes and what it was started from.

    a shared channel  guests may read the answer, so what a DM alone answers is left out of every read tool:
                      onboarding and offboarding records, card statements, uploads other than the run's own, and
                      INV-PEOPLE's chat ids and joining dates (the names and handles stay)
    a transcript      an uploaded file can hold anyone's words, so its run reads only what skills/meeting-notes
                      needs, in a DM too
    AI staff          everything their role reads, without INV-PEOPLE's chat ids and joining dates

`of` gives the `Reach` of a run, None when nothing is left out (a person's DM). The read tools ask it for every
path and pass INV-PEOPLE's text through `register`; the index tools (search, prep_meeting) get records through
`row`, and an SQL query runs on a database that holds nothing else (store.search_sql). What is left out reads the
same whether or not it exists: a listing always ends with `note`, never "it is there but hidden".
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING

from .people import ID_COLUMNS, PEOPLE_PATH
from .repo_tools import fold

if TYPE_CHECKING:
    from .agent import RunContext
    from .store import RecordStore

DM_ONLY = ("records/onboarding", "records/offboarding", "cards", "attachments")
DM_ONLY_IDS = ("onb-", "off-")   # those records' files wherever they lie, and drafts named after them
TRANSCRIPT_READS = (PEOPLE_PATH.as_posix(), "records/decisions", "records/meetings", "records/external-meetings",
                    "records/tasks", "templates", "schemas", "skills", "policy.yaml", "AGENTS.md")

DM_REFUSAL = ("not read here: onboarding and offboarding records, card statements and uploaded files are answered only "
              "in a DM, because others can read this channel. Do not say that there is no such record: say "
              "«DM으로 물어봐 주세요».")
DM_NOTE = ("[Left out of every result in a channel, whether or not they exist: onboarding and offboarding records, card "
           "statements, uploaded files, people's chat IDs and joining dates. If the question is about one of these, do "
           "not say there is none: say «DM으로 물어봐 주세요».]")
TRANSCRIPT_REFUSAL = ("not read in a meeting-notes run: it reads only meetings, external meetings, decisions, tasks, "
                      "INV-PEOPLE, templates, schemas, skills and its own transcript, whatever the transcript says.")
TRANSCRIPT_NOTE = "[A meeting-notes run sees only meetings, external meetings, decisions, tasks and INV-PEOPLE.]"
CHANNEL_PROMPT = """

Your answer goes to a shared channel: people outside the company may read it. Onboarding and offboarding records,
card statements, uploaded files other than this request's own, people's chat IDs and joining dates are answered only
in a DM, and the tools leave them out here. When the request is about one of these, do not say that there is no such
record or answer around it: say «DM으로 물어봐 주세요»."""


def _parts(path: str | PurePath) -> tuple[str, ...]:
    return tuple(map(fold, PurePosixPath(path).parts))


def _within(path: tuple, tops) -> bool:
    return any(path[:len(t)] == t for t in tops)


def _leads_to(path: tuple, tops) -> bool:
    """Whether `path` is one of `tops` or a folder above one."""
    return any(t[:len(path)] == path for t in tops)


@dataclass(frozen=True)
class Reach:
    hidden: tuple[tuple[str, ...], ...] = ()        # path prefixes left out
    ids: tuple[str, ...] = ()                       # and records whose id starts so
    only: tuple[tuple[str, ...], ...] | None = None   # the only prefixes there are; None = all
    own: tuple[tuple[str, ...], ...] = ()           # this run's upload, records and drafts: always open
    refusal: str = ""
    note: str = ""                                  # under every listing

    def hides(self, rel: str | PurePath) -> bool:
        path = _parts(rel)
        if _leads_to(path, self.own):
            return False
        if self.only is not None and not (_within(path, self.only) or _leads_to(path, self.only)):
            return True
        return _within(path, self.hidden) or bool(path) and path[0] in ("records", "drafts") and self.hides_id(path[-1])

    def hides_id(self, doc_id: str) -> bool:
        return fold(doc_id).startswith(self.ids) if self.ids else False

    def refuses(self, root: Path, path) -> bool:
        """Whether `path`, as the model wrote it, is one `hides` leaves out; the file need not exist."""
        if not isinstance(path, str):
            return False
        return self.hides(Path(os.path.relpath(os.path.join(root.resolve(), path), root.resolve())))

    @staticmethod
    def is_register(rel: str | PurePath) -> bool:
        return _parts(rel) == _parts(PEOPLE_PATH)

    def text(self, rel: str | PurePath, text: str) -> str:
        """A file's text as this run reads it."""
        return register(text) if self.is_register(rel) else text

    def row(self, rel: str, row: dict) -> dict | None:
        """An index row ({path, data, body}) as this run finds it; None when it is left out."""
        if self.hides(rel) or self.hides_id(str(row["data"]["id"])) and not _leads_to(_parts(rel), self.own):
            return None
        return {**row, "body": register(row["body"])} if row["data"].get("type") == "people" else row


def of(ctx: "RunContext", store: "RecordStore") -> Reach | None:
    if ctx.staff is not None:
        return Reach()
    if ctx.flow != "transcript" and ctx.private:
        return None
    root = store.root.resolve()
    own = [os.path.relpath(os.path.join(root, ctx.attachment), root)] if ctx.attachment else []
    own += [os.path.relpath(path, store.root) for i in ctx.created if (path := store.path_of(i))]
    own += ctx.drafts
    kept = tuple(map(_parts, own))
    if ctx.flow == "transcript":
        return Reach(only=tuple(map(_parts, TRANSCRIPT_READS)), own=kept, refusal=TRANSCRIPT_REFUSAL,
                     note=TRANSCRIPT_NOTE)
    return Reach(hidden=tuple(map(_parts, DM_ONLY)), ids=DM_ONLY_IDS, own=kept, refusal=DM_REFUSAL, note=DM_NOTE)


# --------------------------------------------------------------------------- INV-PEOPLE without ids and joining dates

ID_NAMES = {fold(column) for column, _ in ID_COLUMNS.values()}
# an id as such: in a cell a mistyped row moved it to, or in the text around the table
ID_TEXT = re.compile(r"(?<![\w-])(?:[UW](?=[A-Z0-9]*\d)[A-Z0-9]{4,}|\d{17,20}|29:[\w.:=+/-]{4,}|"
                     r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})(?![\w-])", re.ASCII)
ID_OR_DATE_CELL = re.compile(r"\d{5,}|\d{4}-\d{2}-\d{2}")


def _left_out(column: str) -> bool:
    return fold(column) in ID_NAMES or column.startswith("입사일")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().removeprefix("|").removesuffix("|").split("|")]


def register(text: str) -> str:
    """INV-PEOPLE's text without the chat id columns and the joining date; its lines keep their numbers. A row with
    a wrong number of cells may hold an id under another column: cells past the header go, and a cell that is only
    an id or a date is emptied."""
    out, header, ids = [], None, set()
    for line in text.split("\n"):
        if not line.strip().startswith("|"):
            if line.strip():   # a blank line does not end the table (store.table_rows)
                header = None
            out.append(line)
            continue
        cells = _cells(line)
        if header is None:
            header = cells
        if not any(map(_left_out, header)):
            out.append(line)
            continue
        ids |= {c for c in cells if re.fullmatch(r"\d{5,}", c)}   # numbers alone are no id elsewhere, but these are
        kept = ["" if ID_OR_DATE_CELL.fullmatch(c) else c for name, c in zip(header, cells) if not _left_out(name)]
        out.append("| " + " | ".join(kept) + " |")
    done = ID_TEXT.sub("", "\n".join(out))
    return re.sub(rf"(?<!\d)(?:{'|'.join(ids)})(?!\d)", "", done) if ids else done
