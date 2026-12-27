#!/usr/bin/env python3
"""Load aljal.toml (repo root) with defaults for every key.

    python3 scripts/config.py                    # merged settings as JSON
    python3 scripts/config.py approver 450000    # does this amount need a 품의서, and who approves it

The file is optional: a missing file, table or key falls back to DEFAULTS.
Search order: an explicit path, $ALJALTTAK_CONFIG, then aljal.toml in the
given directory or any parent, then the repo that holds this script.
Standard library only (tomllib, Python 3.11+).
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

ROOT = Path(__file__).resolve().parent.parent
FILENAME = "aljal.toml"
HANDLE = re.compile(r"^@[A-Za-z0-9_.-]+$")

DEFAULTS: dict = {
    "timezone": "Asia/Seoul",
    "approval": {"threshold": 300000, "approver": "@minji", "second_approver": "", "second_over": 3000000},
    "brief": {"time": "08:30", "channel": ""},
    "card_csv": {
        "date": ["승인일자", "이용일자", "거래일자", "승인일시", "이용일시"],
        "amount": ["승인금액", "이용금액", "금액"],
        "merchant": ["가맹점명", "이용가맹점", "가맹점"],
        "approval_no": ["승인번호"],
        "card": ["카드번호", "이용카드"],
        "time": ["승인시간", "이용시간", "승인시각"],
        "currency": ["통화", "통화코드", "이용통화", "거래통화", "결제통화", "통화구분"],
        "cancel": ["취소여부", "취소구분", "승인구분", "승인상태", "거래상태", "매출구분", "거래구분"],
    },
    # Hometax 전자세금계산서 list export (매입). A name used twice ("상호") means its first column (the supplier).
    "tax_invoice_csv": {
        "date": ["작성일자"],
        "invoice_no": ["승인번호"],
        "amount": ["합계금액"],
        "supply": ["공급가액"],
        "vat": ["세액"],
        "supplier": ["공급자상호", "공급자 상호", "상호"],
        "supplier_biz_no": ["공급자사업자등록번호", "공급자 사업자등록번호", "공급자등록번호"],
        "item": ["품목명"],
        "receipt_type": ["영수/청구 구분", "영수/청구"],
    },
    # company rules: matching expenses get a warning on the confirm card and in the brief, never a block
    "expense_rules": {"weekend": False, "late_night": [], "per_person": {}},
    # the bot asks "답장 왔나요?" this many business days (Mon-Fri) after a person marked a mail draft sent
    "mail_followup": {"days": 3},
    # [개발 시작] on a task card (Discord team mode): repo names the host program may start; empty: off
    "dev": {"repos": [], "channel": ""},
}


class ConfigError(ValueError):
    pass


def find(start: Path | None = None) -> Path | None:
    """The aljal.toml that applies to `start` (a records folder or the cwd), or None."""
    env = os.environ.get("ALJALTTAK_CONFIG")
    if env:
        return Path(env)
    here = Path(start or Path.cwd()).resolve()
    for d in [here, *here.parents]:
        if (d / FILENAME).is_file():
            return d / FILENAME
    return ROOT / FILENAME if (ROOT / FILENAME).is_file() else None


def _merge(base: dict, over: dict, where: str = "") -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(out.get(key), dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{where}{key}: must be a table ([{key}])")
            out[key] = _merge(out[key], value, f"{where}{key}.")
        else:
            out[key] = value
    return out


def _check(cfg: dict) -> dict:
    a = cfg["approval"]
    for key in ("threshold", "second_over"):
        if isinstance(a[key], bool) or not isinstance(a[key], int) or a[key] < 0:
            raise ConfigError(f"approval.{key}: must be a whole number of won, got {a[key]!r}")
    if not HANDLE.match(str(a["approver"])):
        raise ConfigError(f"approval.approver: must look like @handle, got {a['approver']!r}")
    if a["second_approver"] and not HANDLE.match(str(a["second_approver"])):
        raise ConfigError(f"approval.second_approver: must be @handle or empty, got {a['second_approver']!r}")
    # not "9:00": older copies of this file in a company's repo refuse it, so report.py there would fail
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", str(cfg["brief"]["time"])):
        raise ConfigError("brief.time: must be HH:MM from 00:00 to 23:59, two digits each, like \"09:00\", got "
                          f"{cfg['brief']['time']!r}")
    timezone(cfg)   # an unknown one stops every brief
    r = cfg["expense_rules"]
    if not isinstance(r["weekend"], bool):
        raise ConfigError(f"expense_rules.weekend: must be true or false, got {r['weekend']!r}")
    night = r["late_night"]
    if night != [] and not (isinstance(night, list) and len(night) == 2
                            and all(isinstance(h, int) and not isinstance(h, bool) and 0 <= h <= 23 for h in night)
                            and night[0] != night[1]):
        raise ConfigError(f"expense_rules.late_night: must be [from hour, to hour] like [22, 6], got {night!r}")
    for category, limit in r["per_person"].items():
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ConfigError(f"expense_rules.per_person.{category}: must be a whole number of won, got {limit!r}")
    days = cfg["mail_followup"]["days"]
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 30:
        raise ConfigError(f"mail_followup.days: must be a whole number of business days from 1 to 30, got {days!r}")
    repos = cfg["dev"]["repos"]
    if not isinstance(repos, list) or not all(isinstance(r, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,39}", r)
                                              for r in repos) or len(repos) > 4:
        raise ConfigError(f"dev.repos: must be a list of at most 4 repo names, got {repos!r}")
    if not re.fullmatch(r"[0-9]*", str(cfg["dev"]["channel"])):
        raise ConfigError(f"dev.channel: must be a Discord channel id (digits) or empty, got {cfg['dev']['channel']!r}")
    for table in ("card_csv", "tax_invoice_csv"):
        for key, names in cfg[table].items():
            if isinstance(names, str):
                cfg[table][key] = names = [names]
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ConfigError(f"{table}.{key}: must be a list of column names")
    return cfg


def load(path: Path | str | None = None, start: Path | None = None) -> dict:
    """Settings merged over DEFAULTS. `start` is where to look for the file (default: cwd)."""
    path = Path(path) if path is not None else find(start)
    if path is None:
        return _check(copy.deepcopy(DEFAULTS))
    if not path.is_file():
        # a path someone named on purpose must exist; silently using defaults would hide a typo
        raise ConfigError(f"{path}: no such file")
    if tomllib is None:
        raise ConfigError(f"{path}: reading it needs Python 3.11 or newer (tomllib)")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))   # -sig: Notepad may put a byte order mark first
    except UnicodeDecodeError:
        raise ConfigError(f"{path}: not UTF-8. Save it again as UTF-8") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    return _check(_merge(DEFAULTS, data))


def needs_approval(amount: int, cfg: dict) -> bool:
    """A purchase at or above approval.threshold needs a 품의서; below it, only an expense record."""
    return amount >= cfg["approval"]["threshold"]


def approvers(amount: int, cfg: dict) -> list[str]:
    """Who approves `amount`, in order. Empty when no 품의서 is needed."""
    a = cfg["approval"]
    if not needs_approval(amount, cfg):
        return []
    out = [a["approver"]]
    if a["second_approver"] and amount >= a["second_over"] and a["second_approver"] not in out:
        out.append(a["second_approver"])
    return out


def timezone(cfg: dict) -> dt.tzinfo:
    """The company's timezone. Falls back to a fixed +09:00 where tz data is missing (e.g. Windows)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(cfg["timezone"])
    except Exception:
        if cfg["timezone"] in ("Asia/Seoul", "KST"):
            return dt.timezone(dt.timedelta(hours=9), "KST")
        raise ConfigError(f"timezone: unknown zone {cfg['timezone']!r}") from None


def today(cfg: dict) -> dt.date:
    return dt.datetime.now(timezone(cfg)).date()


def _org(cfg: dict, path: Path | None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import org
    root = path.resolve().parent if path else ROOT
    try:
        o = org.load(cfg, root)
    except org.OrgError as e:
        print(f"error: {e}")
        sys.exit(1)
    errors, warnings = org.check(o, org.people(root))
    cols = ["팀", "상태", "직원", "이름", "직무", "도구 수"]
    print(" | ".join(cols))
    for row in org.table(o):
        print(" | ".join(str(row[c]) for c in cols))
    for e in errors:
        print(f"error: {e}")
    for w in warnings:
        print(f"warning: {w}")
    if errors:
        sys.exit(1)
    print("ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Show aljal settings.")
    ap.add_argument("--config", help="path to aljal.toml (default: search from the current folder)")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("approver", help="who approves a purchase of this amount")
    p.add_argument("amount", type=int, help="won, VAT included")
    sub.add_parser("org", help="teams and staff from [[team]] and [[staff]], with their checks")
    args = ap.parse_args(argv)
    try:
        cfg = load(args.config)
    except ConfigError as e:
        sys.exit(f"config error: {e}")
    if args.cmd == "org":
        return _org(cfg, Path(args.config) if args.config else find())
    if args.cmd == "approver":
        print(json.dumps({"amount": args.amount, "needs_approval": needs_approval(args.amount, cfg),
                          "approvers": approvers(args.amount, cfg),
                          "threshold": cfg["approval"]["threshold"]}, ensure_ascii=False))
    else:
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
