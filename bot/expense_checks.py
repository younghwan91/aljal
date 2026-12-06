"""Company-rule warnings and confirm-blocking gaps of an expense, from the records repo's own rules.

`scripts/expense_rules.py` holds the one implementation (aljal.toml [expense_rules] and the schema's
required-at-confirm fields); the morning brief imports it and the bot runs it, so a card and the brief
never disagree. A records repo without the script simply shows no warnings.
"""
from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass

from .store import RecordStore, ScriptError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Checks:
    warnings: tuple[str, ...] = ()   # "주말(토) 사용": shown with a request for a reason; never blocks
    missing: tuple[str, ...] = ()    # "함께한 사람": needed before the expense can be confirmed


def check(store: RecordStore, doc_id: str) -> Checks:
    path = store.path_of(doc_id)
    if path is None or not (store.scripts / "expense_rules.py").exists():
        return Checks()
    try:
        proc = store.run_script("expense_rules.py", str(path), timeout=60)
        found = json.loads(proc.stdout)[0] if proc.returncode == 0 else None
    except (ScriptError, subprocess.TimeoutExpired, json.JSONDecodeError, IndexError) as e:
        log.warning("expense_rules.py on %s failed: %s", doc_id, e)
        found = None
    if not found:
        return Checks()
    return Checks(tuple(w["text"] for w in found.get("warnings", [])),
                  tuple(m["label"] for m in found.get("missing", [])))
