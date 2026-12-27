"""Mail, SMS and document drafts under drafts/: the only files the agent writes besides records.

The agent hands over the file text (frontmatter and body, as skills/mail-draft and skills/sms-draft
describe; a doc, such as a staff member's research note or spec, needs only `title`); the code picks
the path, `drafts/<source id>-mail.md` (`-sms.md`, `-doc.md`), or
`drafts/<platform>-YYYYMMDD-<name>-mail.md` for a request with no record behind it, adding -2, -3
when the name is taken. `source`, `status: draft` and `owner` (the person it was written for) are
set here. Nothing in the bot sends a draft (policy: external-send): a person reads it, fixes it and
sends it from their own mailbox.

A mail draft's `status` then follows that person's buttons (bot/mail_followup.py), never the agent:

    draft        written by the agent; nothing sent
    sent         they pressed [보냄] after sending it themselves (`sent_at`: "YYYY-MM-DD HH:MM", KST)
    replied      they pressed [왔어요] on "답장 왔나요?" (`replied_at`); nothing more to follow
    followed_up  they pressed [후속 초안]: `followup` names the follow-up draft, which has `follows`
                 pointing back and starts again at draft
"""
from __future__ import annotations

import collections
import datetime as dt
import logging
import re
from pathlib import Path

from . import cards, textguard
from .store import RecordStore, ScriptError, parse, set_fields, write_atomic

log = logging.getLogger(__name__)

KINDS = ("mail", "sms", "doc")
STATUSES = ("draft", "sent", "replied", "followed_up")   # a mail draft's; see the docstring
STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")  # a drafts/ file name without .md (button values)
MAIL = re.compile(r"-mail(?:-\d+)?\.md$")
REQUIRED = {"mail": ("to", "subject"), "sms": ("to", "channel"), "doc": ("title",)}
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def prepare(text: str, source: str, kind: str, owner: str = "", outside: bool = True) -> tuple[str, list[str]]:
    """The draft file with `source`, `status: draft` and `owner` set, or the errors to give back to the agent.
    Without `outside` (nothing from outside the company was read) it loses lines that say it was."""
    # no lone \r (it would become a line on disk) and nothing the person reading the draft cannot see: they send
    # what is in the file
    text = textguard.visible("\n".join((text or "").strip().splitlines())) + "\n"
    if not outside:
        text = cards.without_outside(text, start=True)
    try:
        meta, body = parse(text)
    except (ValueError, StopIteration):
        return "", ["start the text with the frontmatter block the skill shows (--- … ---), then the body"]
    errors = [f"{k} is required in the frontmatter" for k in REQUIRED[kind] if not meta.get(k)]
    head = text.split("\n---", 1)[0]
    keys = collections.Counter(re.findall(r"^([A-Za-z_][A-Za-z0-9_-]*):", head, re.M))
    # a second `status:` or `owner:` line would win over the one set below
    errors += [f"{k} appears twice in the frontmatter" for k, n in keys.items() if n > 1]
    if not body.strip():
        errors.append("the draft has no body")
    if textguard.holds_secret(text):   # policy `secrets`
        errors.append("the draft holds what looks like a full card number, resident registration number or key; "
                      "leave it out (card numbers: last 4 digits only)")
    fields = {"source": source, "status": "draft"}
    if owner:
        fields["owner"] = owner
    # bookkeeping only a person's button sets (bot/mail_followup.py)
    fields.update(dict.fromkeys(("sent_at", "replied_at", "followup", "follows")))
    return set_fields(text, fields), errors


def free_path(root: Path, stem: str, kind: str) -> Path:
    path = root / "drafts" / f"{stem}-{kind}.md"
    n = 2
    while path.exists():
        path = root / "drafts" / f"{stem}-{kind}-{n}.md"
        n += 1
    return path


def write(store: RecordStore, stem: str, kind: str, text: str, message: str) -> tuple[str, bool]:
    """Write the draft and commit it alone. Returns (repo-relative path, committed)."""
    with store.doc_lock("file:drafts"), store.writing():   # one free name each; the rebase waits
        path = free_path(store.root, stem, kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, text)
        rel = store.rel(path)
        try:
            committed = store.commit([rel], message)
        except ScriptError as e:   # the file is there; the next commit or a person picks it up
            log.error("%s", e)
            committed = False
    return rel, committed


def summary(root: Path, rel: str, limit: int = 1500) -> list[str]:
    """Lines telling a person what a draft says: recipient, subject, then the body in a code block
    (Slack and Discord both keep its line breaks, and it copies cleanly into a mail program)."""
    try:
        meta, body = parse((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError, StopIteration):
        return []
    out = [f"{label}: {meta[k]}" for k, label in (("to", "받는 사람"), ("subject", "제목")) if meta.get(k)]
    body = body.strip().replace("```", "'''")
    if len(body) > limit:
        body = body[:limit].rstrip() + "\n…(나머지는 파일에)"
    return out + ["```", body, "```"]


# --------------------------------------------------------------------------- a draft after it is written

def is_mail(rel: str) -> bool:
    return bool(MAIL.search(str(rel)))


def stem_of(rel: str) -> str:
    """The button value of a draft: its file name without `.md`."""
    return Path(rel).name.removesuffix(".md")


def rel_of(stem: str) -> str | None:
    """`drafts/<stem>.md` for a button value, None for anything that is not a plain file name."""
    return f"drafts/{stem}.md" if STEM.match(stem or "") and ".." not in stem else None


def read(root: Path, rel: str) -> tuple[dict, str] | None:
    try:
        return parse((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError, StopIteration, UnicodeDecodeError):
        return None


def update(store: RecordStore, changes: dict[str, dict], message: str) -> bool:
    """Set frontmatter fields of drafts ({rel: fields}) and commit them together. Returns committed."""
    with store.doc_lock(*(f"file:{rel}" for rel in changes)), store.writing():
        for rel, fields in changes.items():
            path = store.root / rel
            write_atomic(path, set_fields(path.read_text(encoding="utf-8"), fields))
        try:
            return store.commit(list(changes), message)
        except ScriptError as e:   # the files are changed; the next commit or a person picks them up
            log.error("%s", e)
            return False


def all_mail(root: Path) -> list[tuple[str, dict]]:
    """(repo-relative path, frontmatter) of every mail draft under drafts/."""
    out = []
    for path in sorted((root / "drafts").glob("*.md")):
        rel = f"drafts/{path.name}"
        loaded = read(root, rel) if is_mail(rel) else None
        if loaded:
            out.append((rel, loaded[0]))
    return out


def business_days_after(day: dt.date, n: int) -> dt.date:
    """The day `n` business days (Monday to Friday; public holidays are not known) after `day`."""
    while n > 0:
        day += dt.timedelta(days=1)
        if day.weekday() < 5:
            n -= 1
    return day


def followup_name(rel: str) -> str:
    """The `name` of a follow-up to a draft with no record behind it: `slack-20261207-year-end-thanks-mail`
    gives `year-end-thanks-followup`."""
    base = re.sub(r"^(?:slack|discord)-\d{8}-", "", stem_of(rel))
    base = re.sub(r"(?:-followup)?-mail(?:-\d+)?$", "", base)
    base = (base if NAME.match(base) else "mail")[:31].rstrip("-")
    return f"{base}-followup"
