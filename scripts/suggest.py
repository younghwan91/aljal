#!/usr/bin/env python3
"""Suggest an expense's fields from the confirmed (`recorded`) expenses at the same merchant.

Confirmed expenses are the memory: there is no other store. A person who corrects a
value on the confirm card corrects it for next time too, because the newest confirmed
expense wins.

    python3 scripts/suggest.py "카페 오후 역삼점" --owner @jun
    python3 scripts/suggest.py "카페 오후" --biz-no 123-45-67890 --card 4821 --owner @jun

Printed as JSON:
  precedents      confirmed expenses at this merchant (only the owner's, with --owner)
  latest, date    the newest of them; category, attendees and purpose come from it
  category        {"value", "count", "of"}: count = confirmed expenses with the same value, of = precedents
  attendees       the same, or null when the newest one has none
  purpose         the first line of its '## 용도', or null
  payment_method  by card (--card): the newest confirmed expense on that card, any merchant, or null
  card_owner      by card (--card): {"value": the one person whose confirmed expenses used the card, or null
                  when several did, "owners": {handle: count}, "of"}; null when the card has none

The same merchant: the same business number (--biz-no), or the same name once spaces,
punctuation and (주)/주식회사 are dropped, or one name inside the other when the shorter
has at least 4 characters (card statements cut names short).
Expenses waiting for a person (`needs_info`) never count: a guess must not teach the next guess.
A suggestion only fills a draft; the person still confirms it. Read-only. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import match  # noqa: E402
import validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MIN_INSIDE = 4      # a name inside another counts only from this many characters


def same_merchant(a, b) -> bool:
    a, b = match._norm_merchant(a or ""), match._norm_merchant(b or "")
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= MIN_INSIDE and short in long_


def purpose_line(body: str) -> str | None:
    """First line of `## 용도`, comments removed."""
    lines = validate.sections_of(validate._strip_html_comments(body or "")).get("용도", [])
    return next((line.strip() for line in lines if line.strip()), None)


def load_recorded(root: Path) -> list[dict]:
    """Confirmed expenses under `root`, newest first; each with its purpose line under `_purpose`."""
    out = []
    for f in sorted(Path(root).rglob("*.md")):
        if f.name in validate.SKIP_NAMES or f.parent.name == "templates":
            continue
        try:
            data, body, _ = validate.parse_frontmatter(f.read_text(encoding="utf-8"))
        except (validate.FrontmatterError, UnicodeDecodeError):
            continue
        if data.get("type") == "expense" and data.get("status") == "recorded":
            out.append({**data, "_purpose": purpose_line(body)})
    out.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")), reverse=True)
    return out


def _key(value):
    return tuple(sorted(set(value))) if isinstance(value, list) else value


def _field(latest: dict, field: str, pool: list[dict]) -> dict | None:
    value = latest.get(field)
    if value in (None, "", []):
        return None
    return {"value": value, "count": sum(1 for x in pool if _key(x.get(field)) == _key(value)), "of": len(pool)}


def suggest(expenses: list[dict], merchant: str | None = None, biz_no: str | None = None,
            card: str | None = None, owner: str | None = None) -> dict:
    """The suggestion for one expense. `expenses` are load_recorded() output (newest first)."""
    out: dict = {"merchant": merchant, "owner": owner, "precedents": 0, "latest": None, "date": None,
                 "category": None, "attendees": None, "purpose": None, "payment_method": None,
                 "card_owner": None}
    if merchant or biz_no:
        pool = [x for x in expenses
                if (owner is None or x.get("owner") == owner)
                and ((biz_no and x.get("merchant_biz_no") == biz_no)
                     or (merchant and same_merchant(x.get("merchant"), merchant)))]
        if pool:
            latest = {**pool[0], "purpose": pool[0].get("_purpose")}
            pool = [{**x, "purpose": x.get("_purpose")} for x in pool]
            out.update(precedents=len(pool), latest=latest.get("id"), date=str(latest.get("date") or "") or None,
                       category=_field(latest, "category", pool), attendees=_field(latest, "attendees", pool),
                       purpose=_field(latest, "purpose", pool))
    if card:
        on_card = [x for x in expenses if str(x.get("card_last4") or "") == str(card)]
        if on_card:
            out["payment_method"] = {**_field(on_card[0], "payment_method", on_card), "card_last4": str(card),
                                     "latest": on_card[0].get("id")}
            owners = Counter(str(x["owner"]) for x in on_card if x.get("owner"))
            out["card_owner"] = {"value": next(iter(owners)) if len(owners) == 1 else None,
                                 "owners": dict(owners.most_common()), "of": len(on_card)}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Suggest expense fields from confirmed expenses at the same merchant.")
    ap.add_argument("merchant", nargs="?", help="merchant name as on the receipt or card statement")
    ap.add_argument("--biz-no", help="merchant business number NNN-NN-NNNNN")
    ap.add_argument("--card", help="card last 4 digits (payment method by card)")
    ap.add_argument("--owner", help="only this person's confirmed expenses at the merchant (@handle)")
    ap.add_argument("--root", default=str(ROOT / "records"), help="records folder (default: records/)")
    args = ap.parse_args(argv)
    if not (args.merchant or args.biz_no or args.card):
        ap.error("give a merchant, --biz-no or --card")
    if args.card and not re.fullmatch(r"\d{4}", args.card):
        ap.error("--card is the last 4 digits only")
    root = Path(args.root)
    if not root.is_dir():
        sys.exit(f"{root} is not a folder")
    result = suggest(load_recorded(root), args.merchant, args.biz_no, args.card, args.owner)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
