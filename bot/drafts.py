"""Mail and SMS drafts under drafts/: the only files the agent writes besides records.

The agent hands over the file text (frontmatter and body, as skills/mail-draft and skills/sms-draft
describe); the code picks the path, `drafts/<source id>-mail.md` (`-sms.md`), or
`drafts/<platform>-YYYYMMDD-<name>-mail.md` for a request with no record behind it, adding -2, -3
when the name is taken. `source` and `status: draft` are set here. Nothing in the bot sends
a draft (policy: external-send): a person reads it, fixes it and sends it from their own mailbox.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from .store import RecordStore, ScriptError, parse, set_fields

log = logging.getLogger(__name__)

KINDS = ("mail", "sms")
REQUIRED = {"mail": ("to", "subject"), "sms": ("to", "channel")}
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# policy `secrets`: never a full card number or a resident registration number in a draft
SECRETS = (re.compile(r"(?<!\d)(?:\d{4}[- ]?){3}\d{4}(?!\d)"), re.compile(r"(?<!\d)\d{6}-[1-8]\d{6}(?!\d)"))


def prepare(text: str, source: str, kind: str) -> tuple[str, list[str]]:
    """The draft file with `source` and `status: draft` set, or the errors to give back to the agent."""
    text = (text or "").strip() + "\n"
    try:
        meta, body = parse(text)
    except (ValueError, StopIteration):
        return "", ["start the text with the frontmatter block the skill shows (--- … ---), then the body"]
    errors = [f"{k} is required in the frontmatter" for k in REQUIRED[kind] if not meta.get(k)]
    if not body.strip():
        errors.append("the draft has no body")
    if any(p.search(text) for p in SECRETS):
        errors.append("the draft holds what looks like a full card number or resident registration number; "
                      "leave it out (card numbers: last 4 digits only)")
    return set_fields(text, {"source": source, "status": "draft"}), errors


def free_path(root: Path, stem: str, kind: str) -> Path:
    path = root / "drafts" / f"{stem}-{kind}.md"
    n = 2
    while path.exists():
        path = root / "drafts" / f"{stem}-{kind}-{n}.md"
        n += 1
    return path


def write(store: RecordStore, stem: str, kind: str, text: str, message: str) -> tuple[str, bool]:
    """Write the draft and commit it alone. Returns (repo-relative path, committed)."""
    with store.lock:
        path = free_path(store.root, stem, kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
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
