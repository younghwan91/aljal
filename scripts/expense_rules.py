#!/usr/bin/env python3
"""Company rules for expenses (aljal.toml [expense_rules]) and the fields an expense still needs.

    python3 scripts/expense_rules.py records/expenses/EXP-20261212-01.md
    python3 scripts/expense_rules.py records/                  # every expense under a folder

Prints JSON, one entry per expense:
  warnings  company rules it touches: weekend use, late-night use (needs `time`), or more per person than
            [expense_rules] per_person allows for its category (amount / people in `attendees`, at least the
            owner). A warning asks the person for a reason; it never blocks their confirm and says nothing
            about tax treatment.
  missing   fields the schema needs before it can be confirmed (`recorded`): attendees for 회의비,
            counterparty for 기업업무추진비 (x-required-when with when_status in expense.schema.json)

The bot's confirm cards and scripts/report.py's brief use the same functions, so they always agree.
Read-only. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import validate  # noqa: E402

WEEKDAYS = "월화수목금토일"
LABELS = {"attendees": "함께한 사람", "counterparty": "거래처"}


def _hour(value) -> int | None:
    try:
        h, m = str(value).split(":")[:2]
        return int(h) if 0 <= int(h) <= 23 and 0 <= int(m) <= 59 else None
    except ValueError:
        return None


def warnings(data: dict, rules: dict) -> list[dict]:
    """[{"rule", "text"}] for the company rules this expense touches. `rules` is cfg["expense_rules"]."""
    out = []
    try:
        day = dt.date.fromisoformat(str(data.get("date")))
    except ValueError:
        day = None
    if rules.get("weekend") and day and day.weekday() >= 5:
        out.append({"rule": "weekend", "text": f"주말({WEEKDAYS[day.weekday()]}) 사용"})
    night = rules.get("late_night") or []
    hour = _hour(data.get("time")) if data.get("time") else None
    if len(night) == 2 and hour is not None:
        start, end = night
        late = (hour >= start or hour < end) if start > end else (start <= hour < end)
        if late:
            out.append({"rule": "late_night", "text": f"심야({data['time']}) 사용"})
    limit = (rules.get("per_person") or {}).get(data.get("category"))
    amount = data.get("amount")
    if limit and isinstance(amount, int) and not isinstance(amount, bool):
        people = {str(a) for a in data.get("attendees") or [] if a} | ({str(data["owner"])} if data.get("owner") else set())
        heads = max(len(people), 1)
        each = amount // heads
        if each > limit:
            out.append({"rule": "per_person", "text": f"{data.get('category')} 1인당 {each:,}원 ({heads}명 기준, "
                                                      f"회사 기준 {limit:,}원)"})
    return out


def missing(data: dict, schema: validate.Schema) -> list[dict]:
    """[{"field", "label"}] the schema requires before this expense can be `recorded`."""
    fields = []
    for err in validate.check_conditional(schema, {**data, "status": "recorded"}):
        field = err.split(":", 1)[0]
        if field not in fields:
            fields.append(field)
    return [{"field": f, "label": LABELS.get(f, f)} for f in fields]


def check(data: dict, cfg: dict, schema: validate.Schema) -> dict:
    return {"id": data.get("id"), "warnings": warnings(data, cfg["expense_rules"]), "missing": missing(data, schema)}


def check_paths(paths: list[str], config_path: str | None = None) -> list[dict]:
    """What main prints: check() of every expense under `paths`."""
    cfg = config.load(config_path, start=Path(paths[0]).resolve().parent)
    # this repo's schemas (in the bot, `validate` may have been imported from another records repo)
    schema = validate.load_schemas(Path(__file__).resolve().parent.parent / "schemas")["expense"]
    out = []
    for f in validate.collect(paths):
        try:
            data, _, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError):
            continue
        if data.get("type") == "expense":
            out.append(check(data, cfg, schema))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Company-rule warnings and missing fields of expenses.")
    ap.add_argument("paths", nargs="+", help="expense files or folders")
    ap.add_argument("--config", help="aljal.toml (default: search from the first path)")
    args = ap.parse_args(argv)
    try:
        out = check_paths(args.paths, args.config)
    except config.ConfigError as e:
        sys.exit(f"config error: {e}")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
