"""Allow-listed read, glob and grep for the model (replaces the SDK's Read/Glob/Grep).

Security boundary: the model may read only the paths ALLOWED_TOP names, resolved with symlinks followed and
still inside the repo root. Secrets (.env*, .aljal/ state databases, .git/) are refused at every depth.
Every function returns the Toolbox result shape and never raises.
"""
from __future__ import annotations

import io
import itertools
import json
import os
import re
import stat
import unicodedata
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Iterable, Iterator

from . import cards

if TYPE_CHECKING:
    from .reach import Reach

ALLOWED_TOP = ("records", "skills", "templates", "schemas", "examples", "drafts", "cards", "attachments",
               "aljal.toml", "policy.yaml", "AGENTS.md")
OUTSIDE_TOP = ("attachments", "drafts")   # where material from outside the company lands: uploads, mail drafts
MAX_READ_BYTES = 200 * 1024
MAX_GREP_LINES = 200
MAX_GLOB_PATHS = 500
MAX_PATTERN_CHARS = 200
MAX_GREP_LINE_CHARS = 2000
MAX_GREP_FILE_BYTES = 2 * 1024 * 1024
BLOCKED_DIRS = (".aljal", ".git")
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".pdf"}


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


def _blocked_part(part: str) -> bool:
    part = part.lower()  # a case-insensitive filesystem would let `.ENV` or `.Git` through
    return part in BLOCKED_DIRS or part.startswith(".env")


def _segment_tokens(seg: str) -> list:
    """One glob path segment as tokens: "*", "?", ("set", negate, chars, ranges) or a literal character."""
    tokens: list = []
    i = 0
    while i < len(seg):
        c = seg[i]
        if c == "*":
            if not tokens or tokens[-1] != "*":  # `**` inside a segment is `*`; runs collapse to one star
                tokens.append("*")
        elif c == "?":
            tokens.append("?")
        elif c == "[" and "]" in seg[i + 2:]:
            j = seg.index("]", i + 2)
            body = seg[i + 1:j]
            negate = body[:1] in ("!", "^")
            body = body[1:] if negate else body
            chars, ranges, k = set(), [], 0
            while k < len(body):
                if k + 2 < len(body) and body[k + 1] == "-":
                    ranges.append((body[k], body[k + 2]))
                    k += 3
                else:
                    chars.add(body[k])
                    k += 1
            tokens.append(("set", negate, frozenset(chars), tuple(ranges)))
            i = j
        else:
            tokens.append(c)
        i += 1
    return tokens


def _token_matches(tok, ch: str) -> bool:
    if tok == "?":
        return True
    if isinstance(tok, tuple):
        _, negate, chars, ranges = tok
        hit = ch in chars or any(lo <= ch <= hi for lo, hi in ranges)
        return hit != negate
    return tok == ch


def _segment_match(tokens: list, name: str) -> bool:
    """Wildcard match of one segment in O(len(tokens) * len(name)): greedy, backtracking only to the last star."""
    t = n = 0
    star_t, star_n = -1, 0
    while n < len(name):
        if t < len(tokens) and tokens[t] != "*" and _token_matches(tokens[t], name[n]):
            t += 1
            n += 1
        elif t < len(tokens) and tokens[t] == "*":
            star_t, star_n = t, n
            t += 1
        elif star_t >= 0:
            star_n += 1
            t, n = star_t + 1, star_n
        else:
            return False
    while t < len(tokens) and tokens[t] == "*":
        t += 1
    return t == len(tokens)


def _glob_matcher(pattern: str):
    """Match repo-relative POSIX paths: `*`, `?` and `[...]` stay in one segment, a whole `**` segment spans
    zero or more segments. No regex: memoized DP over (pattern segment, path segment) keeps the worst case
    polynomial, so a model-chosen pattern cannot stall the bot."""
    segs: list = []
    for seg in pattern.split("/"):
        if seg == "**":
            if not segs or segs[-1] is not None:  # consecutive `**` segments mean the same as one
                segs.append(None)
        else:
            segs.append(_segment_tokens(seg))

    def match(path: str) -> bool:
        parts = path.split("/")
        memo: dict = {}

        def m(pi: int, si: int) -> bool:
            key = (pi, si)
            if key in memo:
                return memo[key]
            if pi == len(segs):
                ok = si == len(parts)
            elif segs[pi] is None:
                ok = m(pi + 1, si) or (si < len(parts) and m(pi, si + 1))
            else:
                ok = si < len(parts) and _segment_match(segs[pi], parts[si]) and m(pi + 1, si + 1)
            memo[key] = ok
            return ok

        return m(0, 0)

    return match


def fold(part: str) -> str:
    """A path component as a case-insensitive, normalization-insensitive filesystem (macOS) compares it."""
    return unicodedata.normalize("NFC", part).casefold()


def _denied(rel: PurePosixPath | Path, deny: tuple[str, ...], reach: Reach | None = None) -> bool:
    """True when a repo-relative path is a denied prefix or inside one (compared by path components, ignoring case
    and Unicode composition: a filesystem that does (macOS) opens the same file by either spelling), or one the
    run's `reach` (reach.py) leaves out."""
    if reach is not None and reach.hides(rel):
        return True
    parts = tuple(map(fold, rel.parts))
    return any(parts[:len(d)] == d for d in (tuple(map(fold, PurePosixPath(x).parts)) for x in deny))


def resolve(root: Path, path: str, deny: tuple[str, ...] = (), reach: Reach | None = None) -> Path | None:
    """The resolved path if the model may read it, else None (also None when it does not exist).
    `deny` lists repo-relative prefixes (another team's notes) that behave as missing, and so does what `reach`
    leaves out."""
    try:
        if not isinstance(path, str) or not path.strip() or "\x00" in path:
            return None
        base = root.resolve()
        raw = Path(path)
        target = raw if raw.is_absolute() else base / raw
        # refuse by the lexical parts too, so a symlink named like a secret cannot hide it
        if any(_blocked_part(p) for p in target.parts):
            return None
        real = target.resolve(strict=True)
        rel = real.relative_to(base)
    except (OSError, ValueError, RuntimeError):
        return None
    if not rel.parts or rel.parts[0] not in ALLOWED_TOP:
        return None
    if any(_blocked_part(p) for p in rel.parts):
        return None
    if _denied(rel, deny, reach) or _denied(Path(os.path.relpath(target, base)), deny, reach):
        return None
    return real


def _walk_files(root: Path, start: Path, deny: tuple[str, ...] = (), reach: Reach | None = None):
    """Yield allowed files under start (a resolved allowed file or directory), sorted."""
    base = root.resolve()
    if start.is_file():
        yield start
        return
    for dirpath, dirnames, filenames in os.walk(start):   # follows no linked folder: every folder is inside start
        here = Path(dirpath)
        rel = here.relative_to(base)
        if _denied(rel, deny, reach):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if not _blocked_part(d))
        for name in sorted(filenames):
            if _blocked_part(name):
                continue
            path = here / name
            try:
                mode = path.lstat().st_mode
            except OSError:
                continue
            if stat.S_ISLNK(mode):   # only a link can lead out of the folder
                real = resolve(base, str(path), deny, reach)
                if real is not None and real.is_file():
                    yield real
            elif stat.S_ISREG(mode) and not _denied(rel / name, deny, reach):
                yield path


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root.resolve()).as_posix()


def _no_path(root: Path, path, what: str, reach: Reach | None) -> dict:
    """Why `path` is not read: the same words for what `reach` leaves out, there or not."""
    if reach is not None and reach.refuses(root, path):
        return _err(reach.refusal)
    return noted(_err(f"그 경로는 읽을 수 없어요 (허용 목록 밖이거나 없는 {what})."), reach)


def noted(result: dict, reach: Reach | None) -> dict:
    """A listing with what `reach` leaves out of every listing said under it."""
    if reach is not None and reach.note:
        result["content"][0]["text"] += "\n" + reach.note
    return result


def _lines(real: Path, rel: str, reach: Reach | None) -> Iterable[bytes]:
    """A file's lines, INV-PEOPLE's as `reach` shows them."""
    with real.open("rb") as f:
        if reach is not None and reach.is_register(rel):
            f = io.BytesIO(reach.text(rel, f.read().decode("utf-8", errors="replace")).encode())
        yield from f


def read_file(root: Path, args: dict, deny: tuple[str, ...] = (), reach: Reach | None = None) -> dict:
    try:
        real = resolve(root, args.get("path"), deny, reach)
        if real is None:
            return _no_path(root, args.get("path"), "파일", reach)
        if real.is_dir():
            return _err("디렉터리예요. glob으로 파일 목록을 보세요.")
        if real.suffix.lower() in BINARY_SUFFIXES:
            return _err("use the attached file")
        offset = max(int(args.get("offset") or 0), 0)
        limit = max(int(args.get("limit") or 0), 0)
        picked: list[str] = []
        size = 0
        truncated = False
        for n, raw in enumerate(_lines(real, _rel(root, real), reach)):
            if b"\x00" in raw:
                return _err("use the attached file")
            if n < offset:
                continue
            if limit and len(picked) >= limit:
                break
            size += len(raw)
            if size > MAX_READ_BYTES:
                truncated = True
                break
            picked.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        out = "\n".join(picked)
        if truncated:
            out += (f"\n[... 200 KB에서 잘렸어요. 다음은 offset={offset + len(picked)}부터 "
                    "(limit으로 줄 수를 정해) 읽으세요.]")
        return _ok(out)
    except Exception as e:  # never raise into the model loop
        return _err(f"읽지 못했어요: {type(e).__name__}")


def glob(root: Path, args: dict, deny: tuple[str, ...] = (), reach: Reach | None = None) -> dict:
    try:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return _err("pattern이 필요해요.")
        pattern = pattern.strip().removeprefix("./")
        if len(pattern) > MAX_PATTERN_CHARS:
            return _err(f"pattern이 너무 길어요 ({MAX_PATTERN_CHARS}자까지).")
        base = root.resolve()
        if Path(pattern).is_absolute():
            try:
                pattern = Path(pattern).relative_to(base).as_posix()
            except ValueError:
                return _err("저장소 안의 패턴만 쓸 수 있어요.")
        if ".." in PurePosixPath(pattern).parts:
            return _err("'..'은 쓸 수 없어요.")
        matches = _glob_matcher(pattern)
        found: list[str] = []
        # the folders before the first wildcard are where every match is
        fixed = list(itertools.takewhile(lambda p: not set(p) & set("*?["), pattern.split("/")[:-1]))
        for top in ["/".join(fixed)] if fixed else ALLOWED_TOP:
            start = resolve(base, top)
            if start is None:
                continue
            for f in _walk_files(base, start, deny, reach):
                rel = _rel(base, f)
                # a symlinked file is listed (and matched) under its target's path, which resolve() allowed
                if matches(rel):
                    found.append(rel)
        found = sorted(set(found))
        more = len(found) > MAX_GLOB_PATHS
        out = "\n".join(found[:MAX_GLOB_PATHS]) or "(일치하는 파일 없음)"
        if more:
            out += f"\n[... {MAX_GLOB_PATHS}개까지만 보여요. 패턴을 좁히세요.]"
        return noted(_ok(out), reach)
    except Exception as e:
        return _err(f"찾지 못했어요: {type(e).__name__}")


def grep(root: Path, args: dict, deny: tuple[str, ...] = (), reach: Reach | None = None) -> dict:
    try:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return _err("pattern이 필요해요.")
        if len(pattern) > MAX_PATTERN_CHARS:
            return _err(f"pattern이 너무 길어요 ({MAX_PATTERN_CHARS}자까지).")
        needle = pattern.lower()  # literal, case-insensitive: a regex from the model could hang `re`
        base = root.resolve()
        if args.get("path"):
            start = resolve(base, args["path"], deny, reach)
            if start is None:
                return _no_path(root, args["path"], "경로", reach)
            starts = [start]
        else:
            starts = [s for s in (resolve(base, t) for t in ALLOWED_TOP) if s is not None]
        name_glob = args.get("glob")
        if name_glob is not None and (not isinstance(name_glob, str) or len(name_glob) > MAX_PATTERN_CHARS):
            return _err(f"glob은 {MAX_PATTERN_CHARS}자까지의 문자열이어야 해요.")
        out: list[str] = []
        size = 0
        capped = False
        for start in starts:
            for f in _walk_files(base, start, deny, reach):
                rel = _rel(base, f)
                if name_glob and not (PurePosixPath(rel).match(name_glob) or PurePosixPath(f.name).match(name_glob)):
                    continue
                if f.suffix.lower() in BINARY_SUFFIXES:
                    continue
                try:
                    if f.stat().st_size > MAX_GREP_FILE_BYTES:
                        continue
                    text = f.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                if reach is not None:
                    text = reach.text(rel, text)
                for n, line in enumerate(text.splitlines(), 1):
                    if len(line) <= MAX_GREP_LINE_CHARS and needle in line.lower():
                        hit = f"{rel}:{n}:{line}"
                        size += len(hit.encode()) + 1
                        if len(out) >= MAX_GREP_LINES or size > MAX_READ_BYTES:   # long lines: bytes end it first
                            capped = True
                            break
                        out.append(hit)
                if capped:
                    break
            if capped:
                break
        text = "\n".join(out) or "(일치하는 줄 없음)"
        if capped:
            text += f"\n[... {len(out)}줄까지만 보여요 ({MAX_GREP_LINES}줄, 200 KB까지). 패턴이나 path를 좁히세요.]"
        return noted(_ok(text), reach)
    except Exception as e:
        return _err(f"검색하지 못했어요: {type(e).__name__}")


GREP_HIT = re.compile(r"(.+?):\d+:")


def _holds_line(path: Path) -> bool:
    """Whether a record's file has the line of a record made after outside text (cards.outside). A file that cannot
    be read again counts: its text was just handed out."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            return any(cards.outside(line) for line in f)
    except OSError:
        return True


def reads_outside(root: Path, name: str, args: dict, result: dict) -> bool:
    """Whether a read_file or grep call that worked returned text from outside the company: of a file under
    OUTSIDE_TOP, or of a record that has cards.OUTSIDE_LINE. The record's whole file is checked, as the result may
    hold another part of it; grep names at most MAX_GREP_LINES files. glob never counts: it gives only paths, which
    code makes from ids."""
    if result.get("is_error"):
        return False
    base = root.resolve()
    if name == "read_file":
        real = resolve(root, args.get("path"))
        paths = {real.relative_to(base).as_posix()} if real is not None else set()
    elif name == "grep":
        paths = {m[1] for m in map(GREP_HIT.match, result["content"][0]["text"].splitlines()) if m}
    else:
        return False
    if any(p.split("/", 1)[0] in OUTSIDE_TOP for p in paths):
        return True
    return any(_holds_line(base / p) for p in sorted(paths) if p.startswith("records/"))


def _texts(value) -> Iterator[str]:
    """Every string in a tool's result. A string that is a JSON list or object (the index's `frontmatter`, a list
    field) is opened."""
    if isinstance(value, str) and value[:1] in ("[", "{"):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            pass
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v)


def found_outside(found, records: Iterable[tuple[str, dict | None, str]], loose: Iterable = ()) -> bool:
    """`reads_outside` for the tools that answer from the index (search, prep_meeting, suggest). `found` is the
    result as data, `records` every record as (path, frontmatter, file text).

    A result that names a record with cards.OUTSIDE_LINE by id or path counts, even when it shows no more than the
    id or title: a title is text from the record too, and which column an id stands in cannot be told.

    `loose` are the parts of the result that need not name their source (the rows of an SQL query). While some
    record has the line, a text there counts unless a record without it holds the same text: as a frontmatter value
    or path of any such record, or anywhere in one the same row names. So numbers, dates and `GROUP BY status` do
    not count; a piece of a body without its id, joined texts and other made-up values do (the safe side)."""
    records = list(records)
    marked, clean = [], []
    for r in records:   # `in` first: it is far quicker than splitting every record into lines
        (marked if cards.OUTSIDE_LINE in r[2] and cards.outside(r[2]) else clean).append(r)
    if not marked:
        return False
    names = {n for path, data, _ in marked for n in (path, PurePosixPath(path).stem, str((data or {}).get("id")))}
    if any(t in names for t in _texts(found)):
        return True
    held: set[str] = set()
    named: dict[str, str] = {}
    for path, data, text in clean if loose else ():
        held.add(path)
        named[path] = text
        for v in (data or {}).values():
            held.update(map(str, v) if isinstance(v, list) else (str(v),))
        if data and data.get("id"):
            named[str(data["id"])] = text
    for row in loose:
        texts = list(_texts(row))
        sources = [named[t] for t in texts if t in named]
        if any(any(map(str.isalpha, t)) and t not in held and not any(t.strip() in s for s in sources)
               for t in texts):
            return True
    return False


TOOL_DEFS = [
    {"name": "read_file",
     "description": "Read a text file of the company records repository (records/, skills/, templates/, schemas/, "
                    "examples/, drafts/, cards/, aljal.toml, policy.yaml, AGENTS.md). Path is repo-relative. "
                    "Max 200 KB; use offset/limit (lines) for long files. Images and PDFs cannot be read here.",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string"}, "offset": {"type": "integer", "description": "first line, 0-based"},
         "limit": {"type": "integer", "description": "number of lines"}}, "required": ["path"]}},
    {"name": "glob",
     "description": "List repo files matching a glob pattern such as records/tasks/*.md or skills/**/SKILL.md. "
                    "Returns repo-relative paths, at most 500.",
     "input_schema": {"type": "object", "properties": {"pattern": {"type": "string"}}, "required": ["pattern"]}},
    {"name": "grep",
     "description": "Search file contents for a literal, case-insensitive text (not a regex). Returns path:line:text, at most 200 lines. "
                    "Optional path (file or directory) and glob (file name filter such as *.md).",
     "input_schema": {"type": "object", "properties": {
         "pattern": {"type": "string", "description": "literal text, case-insensitive; not a regex"},
         "path": {"type": "string"}, "glob": {"type": "string"}},
         "required": ["pattern"]}},
]
