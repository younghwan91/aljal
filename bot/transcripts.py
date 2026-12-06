"""Help for meeting audio and transcripts: a name list for faster-whisper, and speaker-label detection.

faster-whisper mishears company, product and people names. Before each transcription the bot
builds a word list from the records (INV-PEOPLE names, external meeting companies and
counterparts, INV-SAAS service names) and passes it as `initial_prompt`, and as `hotwords`
too when the installed faster-whisper's `transcribe` accepts that argument (checked, not assumed).

A transcript without speaker names (audio the bot transcribed, or "화자 1:" labels) gets a note
in the agent's prompt: ask the uploader once who spoke instead of guessing.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Callable

from .people import PEOPLE_PATH, parse_people
from .store import parse

SAAS_PATH = Path("records") / "inventory" / "INV-SAAS.md"
MAX_WORDS = 60
MAX_PROMPT = 220     # characters; whisper keeps about 220 prompt tokens, Korean runs near one token a syllable
HONORIFIC = re.compile(r"\s*(?:님|씨)$")
TITLES = {"대표", "이사", "실장", "본부장", "부장", "팀장", "과장", "차장", "대리", "매니저", "CEO", "CTO", "COO"}


def _column(text: str, column: str, heading: str = "## 목록") -> list[str]:
    """The cells of one column of the first Markdown table under `heading`."""
    lines = text.split("\n")
    start = next((i for i, x in enumerate(lines) if x.strip() == heading), None)
    if start is None:
        return []
    header, out = None, []
    for line in lines[start + 1:]:
        s = line.strip()
        if s.startswith("## "):
            break
        if not s.startswith("|"):
            if header is not None and s:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            header = cells
        elif not all(set(c) <= set("-: ") for c in cells):
            out.append(dict(zip(header, cells)).get(column, ""))
    return out


def _plain(name: str) -> str:
    """'박상훈 (생산기술팀 팀장)' -> '박상훈'; 'AI 업무 도구 (팀 플랜)' -> 'AI 업무 도구'."""
    return " ".join(re.sub(r"\([^)]*\)|<[^>]*>", "", str(name or "")).split()).strip(" ,.")


def vocabulary(records_dir: Path) -> list[str]:
    """Names worth spelling right, most useful first: people, then external companies and their staff
    (latest meetings first), then services. No duplicates, nothing longer than 30 characters."""
    root = Path(records_dir)
    words: list[str] = []
    people_file = root / PEOPLE_PATH
    if people_file.exists():
        people = sorted(parse_people(people_file.read_text(encoding="utf-8")), key=lambda p: not p.active)
        for p in people:
            words.append(p.name)
            called = (HONORIFIC.sub("", c) for c in p.called)
            words += [c for c in called if len(c) >= 2 and c not in TITLES]
    meetings = []
    for f in sorted((root / "records").rglob("EXT-*.md")):
        try:
            meta, _ = parse(f.read_text(encoding="utf-8"))
        except (OSError, ValueError, StopIteration, UnicodeDecodeError):
            continue
        if meta.get("type") == "external-meeting":
            meetings.append(meta)
    for meta in sorted(meetings, key=lambda m: str(m.get("date", "")), reverse=True):
        words.append(meta.get("company", ""))
        words += list(meta.get("counterparts") or [])
    saas_file = root / SAAS_PATH
    if saas_file.exists():
        words += _column(saas_file.read_text(encoding="utf-8"), "서비스")
    out: list[str] = []
    for w in map(_plain, words):
        if w and len(w) <= 30 and "{{" not in w and w not in out:
            out.append(w)
    return out[:MAX_WORDS]


def whisper_prompt(words: list[str], limit: int = MAX_PROMPT) -> str:
    """The words as one comma-separated line, cut at a word boundary to fit the prompt window."""
    out = ""
    for w in words:
        nxt = f"{out}, {w}" if out else w
        if len(nxt) + 1 > limit:
            break
        out = nxt
    return out + "." if out else ""


def accepts(fn: Callable, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def whisper_options(transcribe: Callable, words: list[str]) -> dict:
    """Keyword arguments for WhisperModel.transcribe: initial_prompt, and hotwords where supported."""
    prompt = whisper_prompt(words)
    if not prompt:
        return {}
    options = {"initial_prompt": prompt}
    if accepts(transcribe, "hotwords"):
        options["hotwords"] = prompt
    return options


# --------------------------------------------------------------------------- speaker labels

TIMESTAMP = re.compile(r"^(?:\[[^\]]*\d{1,2}:\d{2}[^\]]*\]\s*|\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?\s+)+")
LABEL = re.compile(r"^(?:<v(?:\.[^\s>]+)?\s+([^>]+)>|([^\s:：\[\]<>()]{1,12}(?:\s?\d{1,2})?)\s*[:：])")
GENERIC = re.compile(r"^(?:화자|참석자|발언자|speaker|spk)\s?\d{1,2}$|^[A-Z]$", re.I)


def speaker_labels(text: str) -> tuple[str, list[str]]:
    """("named" | "generic" | "none", the generic labels seen). "none" when fewer than 40% of the
    spoken lines start with a speaker; "generic" when most labels are like '화자 1' or 'A'."""
    spoken = named = numbered = 0
    generic: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line == "WEBVTT" or "-->" in line or line.isdigit() or line.startswith(("NOTE", "STYLE")):
            continue
        line = TIMESTAMP.sub("", line).strip()
        if not line:
            continue
        spoken += 1
        m = LABEL.match(line)
        label = (m.group(1) or m.group(2)).strip() if m else ""
        if not label or label.isdigit():
            continue
        if GENERIC.match(label):
            numbered += 1
            if label not in generic:
                generic.append(label)
        else:
            named += 1
    if not spoken or named + numbered < 0.4 * spoken:
        return "none", []
    if numbered >= named:
        return "generic", generic
    return "named", []


def speaker_note(text: str, who: str) -> str:
    """A line for the transcript prompt when the speakers have no names, else ''."""
    kind, labels = speaker_labels(text)
    if kind == "none":
        return (f"\nThis transcript has no speaker labels. Do not guess who said what: before you write speakers or "
                f"owners, ask {who} once with ask_user which team members attended and who spoke. If there is no "
                "answer, write the points without speakers and mark owners (확인 필요).")
    if kind == "generic":
        return (f"\nSpeakers are labelled only as {', '.join(labels)}. Ask {who} once with ask_user who each of them "
                "is (one question for all labels) before mapping them to INV-PEOPLE; do not guess.")
    return ""
