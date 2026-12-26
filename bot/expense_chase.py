"""Card payments without a receipt: from a card statement sent by DM to one card per payment for whoever spent.

A person sends the corporate card statement (CSV, UTF-8 or CP949, columns per aljal.toml [card_csv]) to
the bot by DM. Plain code, no LLM:

1. The file is kept in `cards/` of the records repo. `scripts/match.py --dry-run --json` matches it with
   the expenses; the match results (match_state, match_ref only) are committed together with the file.
2. Every card line no expense explains becomes an expense draft (needs_info, evidence none, matched to
   that line) for its cardholder: the one person whose confirmed expenses used that card's last 4 digits
   (`scripts/suggest.py --card`). For a card nobody or several people used, the uploader is asked once.
   A line whose approval number and card are already recorded is skipped (the duplicate rule).
   Category, attendees and purpose come from the owner's confirmed expenses at the same merchant
   (`scripts/suggest.py`), else 기타 and a purpose marked (확인 필요).
3. The owner gets one card per line: [이대로 확정] (only when nothing is missing), [사진 보낼게요] (their
   next photo in the DM becomes that draft's receipt), [영수증 없음 + 사유] (a form). Those buttons go
   through actions.py like every other, the owner only.

Nothing here confirms anything or moves money: the owner's button is the only way to `recorded`.
"""
from __future__ import annotations

import collections
import concurrent.futures
import datetime as dt
import hashlib
import json
import logging
import re
import subprocess
import threading
from typing import TYPE_CHECKING

from . import cards, match_ask
from .messenger import FileRef
from .router import Route
from .store import Change, ScriptError

if TYPE_CHECKING:
    from .main import Secretary

log = logging.getLogger(__name__)

MAX_DRAFTS = 100                          # drafts from one statement or list; the same file again does the rest
NO_RECEIPT = "영수증 없음:"                       # the 용도 line holding the owner's reason
REFUNDED = "부분취소된"                          # the 용도 line saying why the amount is not the receipt's
PURPOSE_UNKNOWN = "누구와, 무슨 일로 썼는지 아직 몰라요 (확인 필요)."
SPREADSHEET = {"xlsx", "xls"}
HANDLE = re.compile(r"@[A-Za-z0-9_.-]*[A-Za-z0-9_-]")
ME = re.compile(r"((다|모두|전부)\s*)?(저(요|예요|에요|입니다)?|접니다|나(요|야|예요)?|본인(이요|이에요|입니다)?|"
                r"[제내]가(요|\s*(다\s*)?(썼|결제했|긁었)(어|어요|습니다|음)?)?)[\s.!~ㅎㅋ]*")   # the whole answer


# --------------------------------------------------------------------------- record helpers

def is_card_draft(doc: dict) -> bool:
    """An expense drafted from a card statement line that still has no receipt and no confirm.
    The same rule as scripts/report.py `waits_for_receipt` (소명 대기)."""
    return (doc.get("type") == "expense" and doc.get("status") == "needs_info" and not doc.get("attachment")
            and doc.get("match_state") == "matched" and bool(doc.get("match_ref")))


def purpose_lines(body: str) -> list[str]:
    return [line.strip() for line in cards.section(body, "용도", 100000).splitlines() if line.strip()]


def missing(doc: dict, body: str) -> list[str]:
    """What the owner still has to say before [이대로 확정] shows, in the card's words."""
    out = []
    if not doc.get("category"):
        out.append("계정")
    lines = [line for line in purpose_lines(body) if not line.startswith(NO_RECEIPT)]
    if not lines or any("(확인 필요)" in line for line in lines):
        out.append("용도")
    return out


def with_reason(body: str, reason: str) -> str:
    """The body with `영수증 없음: <reason>` as the last line of '## 용도' (replacing an earlier one)."""
    line = f"{NO_RECEIPT} {reason}"
    head = re.search(r"^## 용도[ \t]*$", body, re.M)
    if not head:
        return body.rstrip("\n") + f"\n\n## 용도\n\n{line}\n"
    start = head.end()
    nxt = re.search(r"^## ", body[start:], re.M)
    end = start + nxt.start() if nxt else len(body)
    kept = "\n".join(x for x in body[start:end].split("\n") if not x.strip().startswith(NO_RECEIPT)).strip("\n")
    return body[:start] + "\n\n" + (kept + "\n" if kept else "") + line + "\n" + ("\n" if nxt else "") + body[end:]


def _row(ref: str) -> str:
    """'cards/card.csv#4' -> '4행'."""
    return f"{ref.rsplit('#', 1)[-1]}행"


def parse_owners(answer: str | None, unknown: list, is_person, me: str | None = None) -> dict:
    """{card: @handle} from an answer like '4821 @jun, 1234 @minji' (or just '@jun' for one card). `me`: who answers;
    '저요' alone means they spent on every card asked about."""
    if not answer:
        return {}
    if me and ME.fullmatch(answer.strip()):
        return dict.fromkeys(unknown, me)
    out = {}
    for card, handle in re.findall(r"(\d{4})\D{0,5}?(" + HANDLE.pattern + ")", answer):
        if card in unknown and is_person(handle):
            out[card] = handle
    if not out and len(unknown) == 1 and not re.search(r"\d{4}", answer):   # '@jun' alone, naming no card
        handles = set(HANDLE.findall(answer))
        if len(handles) == 1 and is_person(next(iter(handles))):
            out[unknown[0]] = handles.pop()
    return out


# --------------------------------------------------------------------------- the flow

class ExpenseChase:
    def __init__(self, sec: "Secretary"):
        self.sec = sec
        self.store = sec.store
        self.people = sec.people
        self.messenger = sec.messenger
        self.actions = sec.actions
        self.ask = self._ask          # tests replace it
        self._drafting = threading.Lock()   # a payment someone said no to and the statement read again: one draft

    # ---------------------------------------------------------------- scripts

    def _match(self, *rels: str) -> dict | str:
        """match.py's result for the statements, or the reason it could not read it."""
        try:
            proc = self.store.run_script("match.py", *rels, "--json", "--dry-run", timeout=120)
        except (ScriptError, subprocess.TimeoutExpired) as e:
            return str(e)
        if proc.returncode != 0:
            return (proc.stderr or proc.stdout).strip().removeprefix("error: ")[-500:] or "match.py failed"
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return "match.py did not answer in JSON"

    # ---------------------------------------------------------------- the statement file

    def _save(self, data: bytes, today: dt.date) -> str:
        """Keep the statement under cards/ (the same bytes sent again reuse their file)."""
        sha = hashlib.sha256(data).hexdigest()
        folder = self.store.root / "cards"
        with self.store.doc_lock("file:cards"):
            folder.mkdir(parents=True, exist_ok=True)
            for old in sorted(folder.glob("*.csv")):
                if hashlib.sha256(old.read_bytes()).hexdigest() == sha:
                    return f"cards/{old.name}"
            rel = f"cards/{today:%Y-%m-%d}-{sha[:8]}.csv"
            (self.store.root / rel).write_bytes(data)
        return rel

    def statement(self, route: Route, person, data: bytes | None = None) -> None:
        """`data`: the file when the caller has downloaded it already (invoices.py looked at it first)."""
        sec = self.sec
        f = route.files[0]
        ext = (f.filetype or f.name.rsplit(".", 1)[-1]).lower()
        if ext in SPREADSHEET:
            sec.say(route, "엑셀 파일은 읽지 못해요. 엑셀에서 '다른 이름으로 저장 > CSV'로 저장해서 보내 주세요.")
            return
        if not route.is_dm:
            sec.say(route, "카드 내역은 저한테 DM으로 보내 주세요. 영수증이 없는 결제는 쓴 사람에게 따로 물어볼게요.")
            return
        try:
            data = self.sec.fetch(f) if data is None else data
        except (OSError, ValueError, PermissionError) as e:
            sec.say(route, f"파일을 받지 못했어요: {e}")
            return
        sha = hashlib.sha256(data).hexdigest()
        with sec.claim(sha) as mine:   # sent twice at once, its rows would be drafted twice
            if not mine:
                sec.say(route, "같은 카드 내역을 지금 맞춰 보고 있어요.")
                return
            self._read_statement(route, person, data)

    def _read_statement(self, route: Route, person, data: bytes) -> None:
        from . import expense_checks   # it imports this module
        sec = self.sec
        rel = self._save(data, sec.config().today())
        result = self._match(rel)
        if isinstance(result, str):
            self.store.discard_attachment(rel)
            sec.say(route, f"카드 내역을 읽지 못했어요: {result}")
            return
        result["changes"] = self._not_refused(result["changes"])
        changes = [Change(doc_id=c["id"], fields={"match_state": c["state"], "match_ref": c["ref"]})
                   for c in result["changes"]]
        res = self.store.write(changes, f"records: match card statement {rel} for {person.handle}", extra_paths=[rel])
        if not res.ok:
            self.store.discard_attachment(rel)
            sec.say(route, "카드 내역을 맞추지 못했어요:\n"
                    + "\n".join(f"• {expense_checks.for_person(e)}" for e in res.errors[:5]))
            return

        asked = sum(self._ask_match(c.doc_id) for c in changes)
        for c in result.get("same_number") or []:   # the draft's card says so from now on
            self.actions.try_card(c["other"])
        for i in {i for c in result.get("cancel_unpaired") or [] for i in c.get("may") or []}:   # so does that one's
            doc = (self.store.read(i) or ({},))[0]
            if doc.get("status") == "recorded":
                self.actions.confirmed_again(i)
            elif self.actions.state.card(i):
                self.actions.try_card(i)
        known = collections.defaultdict(list)
        for e in self.store.all_of("expense"):
            known[cards.approval_number(e.get("approval_no"))].append(e)
        rows, already, other = [], 0, []   # other: recorded already, over another amount than the card paid
        for r in result["no_receipt"]:
            if e := next((e for e in known.get(cards.approval_number(r.get("approval_no")), ()) if expense_checks.same_approval(r, e)), None):
                already += 1     # recorded already (another statement, another payment method)
                if e.get("amount") != r["amount"]:
                    other.append((e, r))
            else:
                rows.append(r)
        later = len(rows[MAX_DRAFTS:])
        rows = rows[:MAX_DRAFTS]
        owners = self._owners(route, rows, person.handle) if rows else {}

        found = len(rows) + already + later
        made: dict[str, list[tuple[str, bool]]] = collections.defaultdict(list)
        left, failed = [], []
        work, key = self.actions.work, self.actions.work.message_key(route.channel, route.id)
        for r in rows:
            owner = owners.get(r.get("card_last4"))
            if not owner:
                left.append(r)
                continue
            with self._drafting:
                if any(e.get("match_state") == "matched" and e.get("match_ref") == r["ref"]
                       for e in self.store.all_of("expense")):   # since it was matched (`refused`)
                    already += 1
                    continue
                doc_id, prefilled, errors = self._draft(r, owner, person.handle)
            if doc_id:   # a restart before its card went out sends it (restart.py)
                work.made(key, doc_id)
                made[owner].append((doc_id, prefilled))
            else:
                failed.append((r, errors))

        unsent = []
        for owner, items in made.items():
            self._introduce(owner, items, person.handle)
            for doc_id, _ in items:
                if self.actions.not_sent(self.actions.try_card(doc_id), owner):
                    unsent.append(doc_id)
        summary = self._summary(rel, result, found, made, already, left, failed, unsent, asked, other)
        if later:
            summary += (f"\n한 번에 {MAX_DRAFTS}건까지만 만들어요. 남은 {later}건은 같은 파일을 다시 보내면 "
                        "이어서 물어볼게요.")
        sec.say(route, summary)

    # ---------------------------------------------------------------- a guess the spender decides (match_ask.py)

    def _ask_match(self, doc_id: str) -> bool:
        return match_ask.ask(self.store, self.people, self.messenger, self.actions.state, doc_id,
                             self.actions.clock().date())

    def _not_refused(self, changes: list[dict]) -> list[dict]:
        """Without the lines the spender said no to: match_ref holds only their last no, and a records repo's older
        match.py does not know that one."""
        def no(c: dict) -> bool:
            doc = (self.store.read(c["id"]) or ({},))[0]
            return c["state"] == "candidate" and (
                self.actions.state.was_sent(match_ask.refused_key(c["id"], c["ref"]))
                or (doc.get("match_state") == "unmatched" and doc.get("match_ref") == c["ref"]))
        return [c for c in changes if not no(c)]

    def refused(self, ref: str, handle: str) -> str:
        """`handle` said the payment `ref` is not their expense's. It goes on as if every statement were read
        now (a later one may cancel it): to another expense it fits, or to a draft without a receipt for whoever holds
        the card. What `handle` should know, or ""."""
        work, key = self.actions.work, f"refused:{ref}"   # a restart before the draft's card went out sends it
        with work.during("cards", key, user=self.people.user_for(handle) or ""):
            return self._refused(ref, handle, lambda doc_id: work.made(key, doc_id))

    def _refused(self, ref: str, handle: str, made) -> str:
        from . import expense_checks   # it imports this module
        rel = match_ask.file_of(ref)
        cards_dir = [f"cards/{p.name}" for p in sorted((self.store.root / "cards").glob("*.csv"))]
        with self._drafting:   # two presses on one statement: the second sees what the first made
            result = self._match(rel, *(f for f in match_ask.read_files(self.store, cards_dir) if f != rel))
            if isinstance(result, str):
                log.warning("%s was not matched again: %s", ref, result)
                return ""
            taken = [c for c in result["changes"] if c["ref"] == ref]
            if fits := next(iter(self._not_refused(taken)), None):
                res = self.store.update(fits["id"], {"match_state": fits["state"], "match_ref": ref},
                                        message=f"records: match {fits['id']} with card line {ref}, refused by {handle}")
                if res.ok:
                    self._ask_match(fits["id"])
                return ""
            row = next((r for r in result["no_receipt"] if r["ref"] == ref), None) or (
                match_ask.line_of(self.store, ref) if taken else None)   # `taken`: only by the refusal, see _not_refused
            held = next((e for e in self.store.all_of("expense") if row and expense_checks.same_approval(row, e)), None)
            if held and held.get("match_state") == "unmatched" and held.get("match_ref") == ref:   # the one they said no for
                return (f"그 결제는 승인번호와 카드가 `{held['id']}`과(와) 같아서 따로 적지 않았어요. `{held['id']}`의 승인번호를 잘못 "
                        "읽었으면 번호를 고친 뒤 카드 내역을 다시 보내 주세요.")
            if not row or held:
                return "그 결제는 취소됐거나 다른 지출에 이미 있어서 따로 적지 않았어요."
            owner, _ = self._holder(row.get("card_last4"))
            doc_id = self._draft(row, owner, handle)[0] if owner else None
            if doc_id:
                made(doc_id)
        if not doc_id:   # an older match.py hides it from the brief: promise nothing then
            listed = any(r["ref"] == ref for r in result.get("unasked") or ())
            return (f"{cards.no_link(row['merchant'])} {cards.won(row['amount'])} ({row['date']})은 "
                    + ("기록을 저장하지 못해서 " if owner else "누가 썼는지 몰라서 ")
                    + (f"{self._brief()}의 '영수증 없는 카드 내역'에 남겨 뒀어요." if listed else "따로 적지 못했어요."))
        unsent = self.actions.not_sent(self.actions.try_card(doc_id), owner)
        if owner == handle and not unsent:
            return ""   # the card says it
        return f"그 결제는 영수증 없는 결제 `{doc_id}`로 적었어요. " + (f"{unsent}." if unsent else f"{owner}에게 물어볼게요.")

    # ---------------------------------------------------------------- owners

    def _holder(self, card: str | None) -> tuple[str | None, dict]:
        """(the one current person whose confirmed expenses used the card, what was found)."""
        found = (self.store.suggest(card=card).get("card_owner") if card else None) or {}
        value = found.get("value")
        return (value if value and not self.people.gone(value) else None), found   # a leaver could not confirm it

    def _brief(self) -> str:
        """Whose morning brief lists the payments left over (scripts/report.py `sees_cards`)."""
        cfg = self.sec.config()
        return "팀 아침 브리핑" if cfg.brief.channel else f"{cfg.approval.approver}의 아침 브리핑"

    def _owners(self, route: Route, rows: list[dict], uploader: str) -> dict:
        """{card last 4 (None: no card column): @handle}. Unknown cards are asked about once."""
        counts = collections.Counter(r.get("card_last4") for r in rows)
        owners, unknown = {}, {}
        for card in counts:
            value, found = self._holder(card)
            if value:
                owners[card] = value
            else:
                unknown[card] = list(found.get("owners") or {})
        if unknown:
            parts = []
            for card, seen in unknown.items():
                label = f"끝 {card}" if card else "카드 번호가 없는 결제"
                parts.append(f"{label} {counts[card]}건" + (f" (지난 기록: {', '.join(seen)})" if seen else ""))
            how = "`4821 @jun`처럼 카드마다 (모두 본인이면 '저요')" if len(unknown) > 1 else "`@jun`처럼 (본인이면 '저요')"
            question = (f"카드 내역에서 누가 썼는지 확정된 지출로 찾지 못한 카드가 있어요: {', '.join(parts)}.\n"
                        f"쓴 사람을 {how} 알려 주세요. 모르면 '모름'이라고 해 주세요. "
                        f"그 결제는 {self._brief()}의 '영수증 없는 카드 내역'에 남겨 둘게요.")
            owners.update(parse_owners(self.ask(route, question), list(unknown),
                                       lambda h: not self.people.gone(h), uploader))
        return owners

    def _ask(self, route: Route, question: str) -> str | None:
        """Ask the uploader in the DM and wait for their next message there (the same as ask_user)."""
        q = self.sec.questions
        fut = q.ask(route.channel, route.thread, route.user)   # before the send: an answer can be faster
        try:   # the question names merchants and suppliers from a file
            self.sec.say(route, f"{self.messenger.mention(route.user)} {cards.no_link(question)}")
        except Exception:   # nobody saw it: their next message is not its answer
            q.cancel(route.channel, route.thread, fut)
            raise
        try:
            answer = fut.result(timeout=self.sec.settings.ask_timeout)
        except concurrent.futures.TimeoutError:
            answer = None
        if answer is None:
            q.cancel(route.channel, route.thread, fut)
        return answer

    # ---------------------------------------------------------------- drafts

    def _draft(self, row: dict, owner: str, uploader: str) -> tuple[str | None, bool, list[str]]:
        """(EXP id or None, filled from a confirmed expense, errors) for one card line."""
        card = row.get("card_last4")
        found = self.store.suggest(row["merchant"], owner, card)
        category = (found.get("category") or {}).get("value")
        attendees = (found.get("attendees") or {}).get("value")
        purpose = (found.get("purpose") or {}).get("value")
        fields = {"amount": row["amount"], "merchant": row["merchant"], "payment_method": "corp_card",
                  "evidence": "none", "category": category or "기타", "match_state": "matched",
                  "match_ref": row["ref"]}
        if card:
            fields["card_last4"] = card
        approval_no = re.sub(r"\s", "", str(row.get("approval_no") or ""))
        if cards.approval_number(approval_no) and re.fullmatch(r"[0-9A-Za-z-]+", approval_no):
            fields["approval_no"] = approval_no
        if attendees:
            fields["attendees"] = attendees
        if row.get("time"):
            fields["time"] = row["time"]
        title = f"{row['merchant'] or '가맹점 미상'} · 카드 결제"
        text = purpose or PURPOSE_UNKNOWN
        if row.get("refunded"):
            text += f"\n{REFUNDED} {row['refunded']:,}원을 뺀 금액이에요."
        res = self.store.create("expense", title=title, owner=owner, date=row["date"], fields=fields,
                                body=f"# {title}\n\n## 용도\n\n{text}\n", by="agent",
                                message=f"records: add {{ids}} (expense) from card line {row['ref']} for {owner}, "
                                        f"statement from {uploader}")
        if not res.ok:
            log.warning("draft for %s failed: %s", row["ref"], res.errors)
            return None, False, res.errors
        return res.id, bool(category or purpose), []

    def _introduce(self, owner: str, items: list[tuple[str, bool]], uploader: str) -> None:
        reused = sum(1 for _, p in items if p)
        who = "올리신" if owner == uploader else f"{uploader}님이 올린"
        text = (f"{who} 카드 내역에서 영수증이 없는 결제 {len(items)}건을 찾았어요. 카드마다 맞으면 [이대로 확정], "
                "영수증이 있으면 [사진 보낼게요], 없으면 [영수증 없음 + 사유]를 눌러 주세요.")
        if reused:
            text += f" {reused}건은 지난번 같은 가맹점의 확정 기록으로 계정·용도를 채웠어요. 다르면 사진이나 사유로 알려 주세요."
        self.actions.notify(owner, text)

    def _summary(self, rel, result, found, made, already, left, failed, unsent, asked=0, other=()) -> str:
        from .expense_checks import for_person   # it imports this module
        changes = result["changes"]
        matched = sum(1 for c in changes if c["state"] == "matched")
        candidate = sum(1 for c in changes if c["state"] == "candidate")
        lines = [f"카드 내역을 맞춰 봤어요 (`{rel}`).",
                 f"• 이번에 영수증과 맞춘 결제 {matched}건" + (f", 맞는지 확인할 후보 {candidate}건" if candidate else "")
                 + (f" (쓴 사람에게 {asked}건을 물어봤어요"
                    + (f". 나머지는 하루 {match_ask.ASK_A_DAY}건씩 아침 브리핑 때 물어볼게요" if asked < candidate else "") + ")"
                    if asked else ""),
                 f"• 영수증 없는 결제 {found}건"]
        if made:
            lines.append("  - 쓴 사람에게 소명 카드를 보냈어요: "
                         + ", ".join(f"{o} {len(v)}건" for o, v in sorted(made.items())))
        if already:
            lines.append(f"  - 같은 승인번호로 이미 기록된 결제 {already}건은 건너뛰었어요")
        if maybe := [r for r in result.get("no_receipt") or [] if r.get("maybe")]:
            lines.append(f"  - 그중 {len(maybe)}건은 다른 카드 내역으로 이미 적은 결제일 수 있어요 (가맹점 이름이나 날짜만 달라요. "
                         "같은 결제면 확정하지 말아 주세요): " + ", ".join(
                             f"{_row(r['ref'])} {r['date']} {r['merchant']} {cards.won(r['amount'])} ↔ "
                             + ", ".join(f"`{i}`" for i in r["maybe"]) for r in maybe[:5]))
        if other:
            lines.append(f"  - 그중 {len(other)}건은 금액이 달라요 (사람이 확인해 주세요. 회사가 낸 돈은 카드에서 나간 금액이에요): " + ", ".join(
                f"`{e['id']}` {cards.won(e.get('amount'))} (카드에서 나간 금액 {cards.won(r['amount'])})" for e, r in other[:10]))
        if left:
            cards_left = sorted({r.get("card_last4") or "번호 없음" for r in left})
            lines.append(f"  - 쓴 사람을 몰라 남긴 결제 {len(left)}건 (카드 {', '.join(cards_left)}): "
                         f"{self._brief()}의 '영수증 없는 카드 내역'에 남아요")
        if failed:
            lines.append(f"  - 기록하지 못한 결제 {len(failed)}건: {for_person(failed[0][1][0]) if failed[0][1] else ''}")
        if unsent:
            lines.append(f"  - 카드를 보내지 못했어요 ({self.messenger.id_column}가 INV-PEOPLE에 없거나 DM이 막혀 있어요): "
                         + ", ".join(f"`{i}`" for i in unsent))
        if result.get("cancelled"):
            lines.append(f"• 취소된 승인 {result['cancelled']}행은 뺐어요.")
        maybe = result.get("cancelled_unmatched") or []   # an older match.py does not have it
        if gone := [c["id"] for c in result.get("cancelled_matched") or []] + [i for c in maybe if c["sure"]
                                                                             for i in c["expenses"]]:
            lines.append(f"• 결제가 취소됐는데 지출로 남아 있는 {len(gone)}건 (사람이 확인해 주세요): "
                         + ", ".join(f"`{i}`" for i in gone[:10]))
        if maybe := [c for c in maybe if not c["sure"]]:
            lines.append(f"• 취소된 결제일 수 있는 지출 {len(maybe)}건 (사람이 확인해 주세요): " + ", ".join(
                " 또는 ".join(f"`{i}`" for i in c["expenses"]) + f" ({_row(c['ref'])})" for c in maybe[:10]))
        if part := result.get("refunded_matched"):
            lines.append(f"• 결제가 일부 취소돼 금액을 고쳐야 하는 지출 {len(part)}건 (사람이 확인해 주세요): " + ", ".join(
                f"`{c['id']}` {cards.won(c['amount'])} → {cards.won(c['net'])}" for c in part[:10]))
        if twice := result.get("same_number"):
            lines.append(f"• 같은 결제를 두 번 적었을 수 있는 지출 {len(twice)}건 (승인번호가 같아요, 하나만 확정해 주세요): "
                         + ", ".join(f"`{c['id']}` ↔ `{c['other']}`" for c in twice[:10]))
        if unread := result.get("unread"):
            lines.append(f"• 날짜나 원화 금액을 읽지 못한 {len(unread)}건은 기록하지 않았어요 (외화일 수 있어요, 직접 확인해 주세요): "
                         + ", ".join(f"{_row(r['ref'])} {r['date']} {r['merchant']} {r['amount']}" for r in unread[:5]))
        if odd := result.get("cancel_unpaired"):
            lines.append(f"• 어느 결제의 취소인지 확실하지 않은 {len(odd)}건은 그대로 뒀어요 (직접 확인해 주세요): " + ", ".join(
                f"{_row(c['ref'])} {c['date']} {c['merchant']} {cards.won(c['amount'])}"
                + (" (부분취소, 남은 금액 확인 필요)" if c["partial"] else "") + (" ↔ " if c["payments"] or c["expenses"] else "")
                + ", ".join([*map(_row, c["payments"]), *(f"`{i}`" for i in c["expenses"])]) for c in odd[:5]))
        lines.append("돈은 움직이지 않았고, 확정은 쓴 사람이 버튼으로만 해요.")
        return cards.no_link("\n".join(lines))

    # ---------------------------------------------------------------- the receipt photo, later

    def photo_target(self, user: str) -> str | None:
        return self.actions.state.photo_wait(user)

    def attach_photo(self, route: Route, person, doc_id: str, f: FileRef) -> bool:
        """The owner pressed [사진 보낼게요]: this photo is that draft's receipt. False: not for it after all, and to be
        read as any other receipt.
        The wait is taken first (two photos at once must not both attach) and put back whenever this photo did
        not become the receipt: the next one must not turn into a second expense for the same payment."""
        sec, store = self.sec, self.store
        state, work = self.actions.state, self.actions.work
        work.refer(work.message_key(route.channel, route.id), doc_id)   # cut off by a restart, it is waited for again
        state.clear_photo_wait(route.user)
        loaded = store.read(doc_id)
        if not loaded:
            return False
        doc, body = loaded
        if not self._waits_for_photo(doc, person):
            return False
        try:
            data = self.sec.fetch(f)
        except (OSError, ValueError, PermissionError) as e:
            state.wait_photo_again(route.user, doc_id)
            sec.say(route, f"파일을 받지 못했어요: {e}")
            return True
        sha = hashlib.sha256(data).hexdigest()
        with sec.claim(sha) as mine:
            dup = sec.find_expense_by_sha(sha) if mine else None
            twin = store.read(dup) if dup else None
            with store.reading():
                why = self._kept(twin[0], doc) if twin else ""
            if why or not mine:
                state.wait_photo_again(route.user, doc_id)
                sec.say(route, why + self.actions.card_again(dup) if why else "같은 사진을 지금 읽고 있어요.")
                return True
            return self._read_photo(route, person, doc_id, doc, f, data, sha, twin[0] if twin else None)

    def _kept(self, twin: dict, doc: dict) -> str:
        """Why the photo `twin` was made from cannot become the receipt of `doc` instead (for the person), or ""."""
        from . import expense_checks, expense_merge   # they import this module
        i, other = doc["id"], twin["id"]
        if twin.get("status") != "needs_info" or not expense_checks.may_be_same(twin, doc):
            return f"이미 등록된 영수증이에요 (`{other}`). `{i}`에는 다른 사진을 보내 주세요."
        if why := expense_merge.kept_because(self.store, twin, doc):
            return (f"이미 `{other}`의 영수증이에요. {why} `{other}`을(를) 지우지 않았고, `{i}`에는 붙이지 않았어요. "
                    "같은 결제면 하나만 남도록 직접 정리해 주세요.")
        return ""

    def _waits_for_photo(self, doc: dict, person) -> bool:
        return (doc.get("type") == "expense" and doc.get("status") == "needs_info"
                and doc.get("owner") == person.handle and not doc.get("attachment"))

    def _read_photo(self, route: Route, person, doc_id: str, doc: dict, f: FileRef, data: bytes, sha: str,
                    twin: dict | None = None) -> bool:
        """`twin`: the unconfirmed expense made from this very photo before the button was pressed. The photo moves to
        `doc_id` and the twin goes in the same commit, as does one made from another photo of the same receipt. A receipt that is
        clearly another payment's goes to the owner's draft with its approval number, or (none) is not kept: False."""
        from . import expense_merge   # it imports this module
        sec, store = self.sec, self.store
        again = twin is not None
        try:
            day = dt.date.fromisoformat(str(doc.get("date")))
        except ValueError:
            day = sec.config().today()
        ext = (f.filetype or f.name.rsplit(".", 1)[-1] or "jpg").lower()
        if again and (store.root / str(twin["attachment"])).is_file():
            rel = str(twin["attachment"])
        else:
            rel, _ = store.save_attachment(data, ext, "receipts", day)
        from . import l1
        from .l1 import L1Error
        ctx = sec._ctx(route, person, "receipt_attach", attachment=rel)   # the image is sent with the request
        said = sec._handles(route.text)
        prompt = sec._prompt("receipt_attach", who=person.handle, doc_id=doc_id,
                             record=l1.file_text(store.path_of(doc_id)), text=said or "(없음)",
                             threshold=cards.won(sec.config().approval.threshold),
                             approvals=l1.approvals_prompt(store, person.handle))
        x, failed = None, None
        try:
            x = l1.as_said(sec.l1.run("receipt_attach", prompt, ctx, l1.Expense), said, self.people)
        except L1Error as e:   # the photo is kept all the same; only reading it failed
            failed = e
        if x is None and again:   # what was read from it the first time is in the twin: keep that
            self.actions.state.wait_photo_again(route.user, doc_id)
            sec.say(route, f"{failed} `{doc_id}`와(과) `{twin['id']}`은(는) 그대로예요. 같은 사진을 다시 보내 주세요.")
            return True
        if x is not None and not x.is_expense:
            store.discard_attachment(rel)
            self.actions.state.wait_photo_again(route.user, doc_id)
            sec.say(route, f"{cards.no_link(x.reason or '영수증이 아니에요.')} `{doc_id}`에는 붙이지 않았어요. 영수증 사진을 다시 "
                           "보내 주세요.")
            return True
        now = store.read(doc_id) or (doc, "")
        right = self._draft_of(x, person, now[0]) if x is not None and not again else None
        if right or x is not None and not again and l1.another_payment(store, x, *now):
            if self._waits_for_photo(now[0], person):
                self.actions.state.wait_photo_again(route.user, doc_id)   # it still waits for its own
            what = f"{doc.get('merchant') or '가맹점 미상'} {cards.won(doc.get('amount'))}, {doc.get('date')}"
            sec.say(route, cards.no_link(
                f"이 영수증은 `{doc_id}`({what})와(과) 승인번호가 달라 다른 결제로 보고 "
                + (f"승인번호가 같은 `{right['id']}`에 붙일게요." if right else "따로 읽을게요.")
                + (f" `{doc_id}`은(는) 사진을 계속 기다려요." if self.photo_target(route.user) == doc_id else "")))
            if right is None:
                store.discard_attachment(rel)
                return False
            doc_id, doc = right["id"], right
            self.actions.work.refer(self.actions.work.message_key(route.channel, route.id), doc_id)
        left = []
        if x is not None and not again:
            read = {"approval_no": x.approval_no, "card_last4": x.card_last4, "amount": x.amount, "date": x.date}
            twin, others = expense_merge.twin_of(store, read, doc)
            left = [f"`{o['id']}`은(는) 그대로 뒀어요. 같은 결제면 확정하지 말아 주세요." for o in others]
        naming = [a["id"] for a, _ in expense_merge.approvals_naming(store, twin["id"])] if twin else []
        with store.doc_lock(doc_id, twin["id"] if twin else "", *naming):   # the card was open while the model read: confirmed meanwhile?
            now = store.read(doc_id)
            if not now or not self._waits_for_photo(now[0], person):
                store.discard_attachment(rel)
                sec.say(route, f"`{doc_id}`은(는) 그사이 처리돼서 사진을 붙이지 않았어요.")
                return True
            doc, body = now
            gone = store.read(twin["id"]) if twin else None   # confirmed or changed while the model read?
            if again:
                if why := self._kept(gone[0], doc) if gone else f"`{twin['id']}`이(가) 그사이 없어졌어요.":
                    self.actions.state.wait_photo_again(route.user, doc_id)
                    sec.say(route, why)
                    return True
            elif gone and (why := expense_merge.kept_because(store, gone[0], doc)):
                left.insert(0, f"`{twin['id']}`은(는) 같은 결제로 보이지만 {why} 지우지 않았어요. 직접 확인해 주세요.")
                gone = None
            moved = expense_merge.carry(store, now, gone, x.from_message) if gone else expense_merge.Carried()
            if moved.differ:
                other, differ = gone[0]["id"], "; ".join(moved.differ)
                fix = f"`{other}` 카드의 [고칠게요]로 같게 맞춘 뒤"
                if again:
                    self.actions.state.wait_photo_again(route.user, doc_id)
                    sec.say(route, cards.no_link(f"이미 `{other}`의 영수증이에요. 두 지출에 적은 내용이 달라 둘 다 그대로 "
                                                 f"뒀어요 ({differ}). 같은 결제면 {fix} 이 사진을 다시 보내 주세요."))
                    return True
                left.insert(0, f"`{other}`은(는) 같은 결제로 보이지만 적은 내용이 달라 지우지 않았어요 ({differ}). 하나는 확정하지 "
                               "말아 주세요.")
                gone, moved = None, expense_merge.Carried()
            res = store.write([Change(doc_id=doc_id, fields={**moved.fields, "attachment": rel, "sha256": sha},
                                      body=moved.body)]
                              + (expense_merge.relinked(store, gone[0]["id"], doc_id)
                                 + [Change(doc_id=gone[0]["id"], remove=True)] if gone else []),
                              f"records: receipt for {doc_id} from {person.handle}"
                              + (f", remove {gone[0]['id']} (the same payment)" if gone else ""), extra_paths=[rel])
        if not res.ok:
            store.discard_attachment(rel)
            self.actions.state.wait_photo_again(route.user, doc_id)
            log.warning("receipt for %s not attached: %s", doc_id, res.errors)
            sec.say(route, f"기록을 저장하지 못해 사진을 `{doc_id}`에 붙이지 않았어요. 잠시 뒤에 다시 보내 주세요. 계속 안 되면 "
                           "관리자에게 알려 주세요.")
            return True
        # forgotten first: after a restart the draft gets a new card, and a later record may get the twin's id
        old = [self._take_card(doc_id), self._take_card(gone[0]["id"]) if gone else None]
        ctx.made(doc_id)
        stamp = sec.config().now().strftime("%Y-%m-%d %H:%M")
        if old[0]:
            self.actions.redraw(*old[0], cards.chase_card(doc, body, buttons=False).closed(f"사진 받음 — {stamp}"))
        if old[1]:
            self.actions.redraw(*old[1], cards.expense_card(*gone, buttons=False)
                                .closed(f"`{doc_id}`와(과) 같은 결제라 지웠어요 — {stamp}"))
        for apr in naming if gone else ():   # a card that waits for its approver names the removed one
            self.actions.try_card(apr)
        if x is None:
            lines = [f"사진은 `{doc_id}`에 붙였어요. {failed}"]
        else:
            with store.doc_lock(doc_id):   # it puts the purpose into the body it reads
                lines = l1.receipt_onto(sec.toolbox(ctx), x, doc_id, keep=moved.fields,
                                        approvals=l1.candidate_approvals(store, person.handle),
                                        threshold=sec.config().approval.threshold, joined=bool(gone))
        if gone:
            lines.insert(0, f"`{gone[0]['id']}`은(는) `{doc_id}`와(과) 같은 결제라서 지우고, 사진은 `{doc_id}`에 붙였어요."
                            + (f" 거기 적혀 있던 것도 옮겼어요: {', '.join(moved.told)}." if moved.told else "")
                            + (f" {'·'.join(moved.stays)}은(는) 카드 내역대로 뒀어요." if moved.stays else ""))
        lines += left
        sent = self.actions.send_card(doc_id, new=True)
        note = "" if sent in ("sent", "updated", "none") else f"\n확인 카드를 보내지 못했어요 ({sent})."
        sec.say(route, cards.no_link("\n".join(lines)) + note)
        return True

    def _draft_of(self, x, person, doc: dict) -> dict | None:
        """The one other card payment of `person` that waits for its receipt and has this receipt's approval number,
        when `doc` has not."""
        from . import expense_checks   # it imports this module
        read = {"approval_no": x.approval_no, "card_last4": x.card_last4, "amount": x.amount, "date": x.date}
        if cards.approval_number(x.approval_no) == cards.approval_number(doc.get("approval_no")):
            return None
        found = [e for e in self.store.all_of("expense") if e.get("id") != doc.get("id") and is_card_draft(e)
                 and e.get("owner") == person.handle and expense_checks.same_approval(read, e)]
        return found[0] if len(found) == 1 else None

    def _take_card(self, doc_id: str) -> tuple[str, str] | None:
        known = self.actions.state.card(doc_id)
        self.actions.state.forget_card(doc_id)
        return known
