"""Allow-listed read, glob and grep for the model (replaces the SDK's Read/Glob/Grep).

Security boundary: the model may read only the paths ALLOWED_TOP names, resolved with symlinks followed and
still inside the repo root. Secrets (.env*, .aljal/ state databases, .git/) are refused at every depth.
Every function returns the Toolbox result shape and never raises.
"""
from __future__ import annotations

import itertools
import os
import stat
import unicodedata
from pathlib import Path, PurePosixPath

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


def _denied(rel: PurePosixPath | Path, deny: tuple[str, ...]) -> bool:
    """True when a repo-relative path is a denied prefix or inside one (compared by path components, ignoring case
    and Unicode composition: a filesystem that does (macOS) opens the same file by either spelling)."""
    parts = tuple(map(fold, rel.parts))
    return any(parts[:len(d)] == d for d in (tuple(map(fold, PurePosixPath(x).parts)) for x in deny))


def resolve(root: Path, path: str, deny: tuple[str, ...] = ()) -> Path | None:
    """The resolved path if the model may read it, else None (also None when it does not exist).
    `deny` lists repo-relative prefixes (another team's notes) that behave as missing."""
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
    if deny and (_denied(rel, deny) or _denied(Path(os.path.relpath(target, base)), deny)):
        return None
    return real


def _walk_files(root: Path, start: Path, deny: tuple[str, ...] = ()):
    """Yield allowed files under start (a resolved allowed file or directory), sorted."""
    base = root.resolve()
    if start.is_file():
        yield start
        return
    for dirpath, dirnames, filenames in os.walk(start):   # follows no linked folder: every folder is inside start
        here = Path(dirpath)
        rel = here.relative_to(base)
        if deny and _denied(rel, deny):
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
                real = resolve(base, str(path), deny)
                if real is not None and real.is_file():
                    yield real
            elif stat.S_ISREG(mode) and not (deny and _denied(rel / name, deny)):
                yield path


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root.resolve()).as_posix()


def read_file(root: Path, args: dict, deny: tuple[str, ...] = ()) -> dict:
    try:
        real = resolve(root, args.get("path"), deny)
        if real is None:
            return _err("그 경로는 읽을 수 없어요 (허용 목록 밖이거나 없는 파일).")
        if real.is_dir():
            return _err("디렉터리예요. glob으로 파일 목록을 보세요.")
        if real.suffix.lower() in BINARY_SUFFIXES:
            return _err("use the attached file")
        offset = max(int(args.get("offset") or 0), 0)
        limit = max(int(args.get("limit") or 0), 0)
        picked: list[str] = []
        size = 0
        truncated = False
        with real.open("rb") as f:
            for n, raw in enumerate(f):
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


def glob(root: Path, args: dict, deny: tuple[str, ...] = ()) -> dict:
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
            for f in _walk_files(base, start, deny):
                rel = _rel(base, f)
                # a symlinked file is listed (and matched) under its target's path, which resolve() allowed
                if matches(rel):
                    found.append(rel)
        found = sorted(set(found))
        more = len(found) > MAX_GLOB_PATHS
        out = "\n".join(found[:MAX_GLOB_PATHS]) or "(일치하는 파일 없음)"
        if more:
            out += f"\n[... {MAX_GLOB_PATHS}개까지만 보여요. 패턴을 좁히세요.]"
        return _ok(out)
    except Exception as e:
        return _err(f"찾지 못했어요: {type(e).__name__}")


def grep(root: Path, args: dict, deny: tuple[str, ...] = ()) -> dict:
    try:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return _err("pattern이 필요해요.")
        if len(pattern) > MAX_PATTERN_CHARS:
            return _err(f"pattern이 너무 길어요 ({MAX_PATTERN_CHARS}자까지).")
        needle = pattern.lower()  # literal, case-insensitive: a regex from the model could hang `re`
        base = root.resolve()
        if args.get("path"):
            start = resolve(base, args["path"], deny)
            if start is None:
                return _err("그 경로는 읽을 수 없어요 (허용 목록 밖이거나 없는 경로).")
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
            for f in _walk_files(base, start, deny):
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
        return _ok(text)
    except Exception as e:
        return _err(f"검색하지 못했어요: {type(e).__name__}")


def reads_outside(root: Path, name: str, args: dict, result: dict) -> bool:
    """Whether a read_file or grep call that worked returned text of a file under OUTSIDE_TOP."""
    if result.get("is_error"):
        return False
    if name == "read_file":
        real = resolve(root, args.get("path"))
        return real is not None and real.relative_to(root.resolve()).parts[0] in OUTSIDE_TOP
    hits = result["content"][0]["text"].splitlines() if name == "grep" else []
    return any(hit.startswith(tuple(f"{top}/" for top in OUTSIDE_TOP)) for hit in hits)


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
