"""Cards: expense check, approval decision, task status. Buttons carry the record id.

Cards and forms are neutral (`messenger.Card`, `messenger.Form`); each platform adapter draws them.

A button that decides something carries "<record id>~<fingerprint of what the card showed>" (`stamped`), so
a press on a card drawn before the record changed is caught (`changed`).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace

from .messenger import Button, Card, Confirm, Form

# action ids (actions.py dispatches on these)
EXPENSE_CONFIRM = "expense_confirm"
EXPENSE_FIX = "expense_fix"
APPROVAL_APPROVE = "approval_approve"
APPROVAL_REJECT = "approval_reject"
TASK_ACCEPT = "task_accept"
TASK_DONE = "task_done"
TASK_BLOCKED = "task_blocked"
TASK_RESUME = "task_resume"
# task follow-through (task_followups.py): the owner's card, then the requester's late/stuck card
TASK_POSTPONE = "task_postpone"
TASK_DUE = "task_due"
TASK_HANDOFF = "task_handoff"
TASK_EXTEND = "task_extend"
TASK_REASSIGN = "task_reassign"
TASK_DROP = "task_drop"
TASK_FOLLOWUP_IDS = (TASK_POSTPONE, TASK_DUE, TASK_HANDOFF, TASK_EXTEND, TASK_REASSIGN, TASK_DROP)
EXPENSE_LATE_APPROVAL = "expense_late_approval"
# meeting triage (triage.py): value "MTG-…|<item>" plus "|@owner" or "|YYYY-MM-DD" for a pick
TRIAGE_OWNER = "triage_owner"
TRIAGE_DUE = "triage_due"
TRIAGE_DUE_ASK = "triage_due_ask"
TRIAGE_DROP = "triage_drop"
TRIAGE_IDS = (TRIAGE_OWNER, TRIAGE_DUE, TRIAGE_DUE_ASK, TRIAGE_DROP)
ACTION_IDS = (EXPENSE_CONFIRM, EXPENSE_FIX, APPROVAL_APPROVE, APPROVAL_REJECT,
              TASK_ACCEPT, TASK_DONE, TASK_BLOCKED, TASK_RESUME, EXPENSE_LATE_APPROVAL) + TASK_FOLLOWUP_IDS + TRIAGE_IDS
FORM_ACTIONS = (EXPENSE_FIX, TASK_BLOCKED, APPROVAL_REJECT,   # these answer the click with a form, not a write
                TASK_DUE, TASK_HANDOFF, TASK_REASSIGN, TRIAGE_DUE_ASK)

# these buttons' values are stamped; the handler gets the record id and compares the stamp
# the AI team's report and cap cards (reports.py). [승인] [수정 요청]: value "PRJ-…~<fingerprint>";
# [계속] [멈춤]: value "PRJ-…|<number of the cap>"
PROJECT_APPROVE = "project_approve"
PROJECT_CHANGES = "project_changes"
JOB_CONTINUE = "job_continue"
JOB_STOP = "job_stop"
PROJECT_IDS = (PROJECT_APPROVE, PROJECT_CHANGES, JOB_CONTINUE, JOB_STOP)
ACTION_IDS += PROJECT_IDS
STAMPED = (EXPENSE_CONFIRM, APPROVAL_APPROVE, APPROVAL_REJECT, TASK_POSTPONE, TASK_EXTEND, PROJECT_APPROVE,
           PROJECT_CHANGES, EXPENSE_LATE_APPROVAL)
STAMP = "~"
DEV_ASK, DEV_GO, DEV_CANCEL = "dev_ask", "dev_go", "dev_cancel"   # dev_start.py
ACTION_IDS += (DEV_ASK, DEV_GO, DEV_CANCEL)
STAMPED += (DEV_GO,)

# form kinds (Slack modal callback ids)
VIEW_TASK_BLOCKED = "task_blocked_reason"
VIEW_EXPENSE_FIX = "expense_fix_text"
VIEW_APPROVAL_REJECT = "approval_reject_reason"
VIEW_TASK_DUE = "task_due_date"
VIEW_TASK_HANDOFF = "task_handoff_to"
VIEW_TASK_REASSIGN = "task_reassign_to"
TASK_FOLLOWUP_FORMS = (VIEW_TASK_DUE, VIEW_TASK_HANDOFF, VIEW_TASK_REASSIGN)
VIEW_TRIAGE_DUE = "triage_due_text"

PAYMENT = {"corp_card": "법인카드", "personal_card": "개인카드", "transfer": "계좌이체", "cash": "현금"}
EVIDENCE = {"card_slip": "카드전표", "tax_invoice": "세금계산서", "cash_receipt": "현금영수증",
            "invoice": "인보이스", "simple": "간이영수증", "none": "증빙 없음"}
TASK_STATUS = {"proposed": "수락 대기", "open": "진행 전", "doing": "진행 중", "blocked": "막힘",
               "done": "완료", "dropped": "취소"}


# the body line of a record made after material from outside the company (the web, attachments/, drafts/) was read
# (agent.py): its card shows it, so the person who decides knows
OUTSIDE_LINE = "바깥 자료를 읽고 만든 초안"


def outside(body: str) -> bool:
    return any(line.strip() == OUTSIDE_LINE for line in (body or "").splitlines())


def without_outside(text: str, start: bool = False) -> str:
    """`text` without the lines `outside` looks for (`start`: also those that go on after its words): in a model's
    text they are no mark, as only code knows what was read."""
    def said(line: str) -> bool:
        return line.strip().startswith(OUTSIDE_LINE) if start else outside(line)
    return "".join(x for x in text.splitlines(keepends=True) if not said(x))


def _outside_lines(body: str) -> list[str]:
    return [OUTSIDE_LINE] if outside(body) else []


def record_of(value: str) -> str:
    """What a button or form value is about: "EXP-…|<event>" and "APR-0001~<stamp>" both name one record,
    and every button of it queues on that lock."""
    return re.split(r"[|~]", value or "", maxsplit=1)[0]


def _fingerprint(*shown) -> str:
    plain = ["" if v in (None, "", []) else v for v in shown]
    return hashlib.sha256(json.dumps(plain, ensure_ascii=False, default=str).encode()).hexdigest()[:8]


def stamped(record_id: str, fingerprint: str) -> str:
    return f"{record_id}{STAMP}{fingerprint}"


def changed(value: str, fingerprint: str) -> bool:
    """True when `value` was stamped on a card that showed something else. A card from before stamps
    existed carries the bare id and passes."""
    _, stamp, seen = (value or "").partition(STAMP)
    return bool(stamp) and seen != fingerprint


def approval_fingerprint(doc: dict, body: str) -> str:
    """What an approver decides on: who asks, how much, for what (not who approves: checked on its own)."""
    return _fingerprint(*(doc.get(k) for k in ("owner", "title", "amount", "approved_amount", "payment_method",
                                               "vendor", "needed_by")),
                        section(body, "목적", 100000), section(body, "품목", 100000))


def expense_fingerprint(doc: dict, body: str) -> str:
    """What the spender confirms."""
    return _fingerprint(*(doc.get(k) for k in ("owner", "amount", "vat", "merchant", "date", "payment_method",
                                               "card_last4", "evidence", "category", "approval", "attendees",
                                               "counterparty", "service", "invoice_no")),
                        section(body, "용도", 100000))


def task_fingerprint(doc: dict) -> str:
    """The due date [하루 미루기] and [3일 연장] count from: a second press of the same button finds it moved."""
    return _fingerprint(doc.get("due"))


def project_fingerprint(doc: dict, body: str) -> str:
    """What a person approves: the project as it was when the report was posted."""
    return _fingerprint(*(doc.get(k) for k in ("status", "title", "owner", "team", "lead", "appetite_usd",
                                               "appetite_due")), body.strip())


def won(v) -> str:
    try:
        return f"{int(v):,}원"
    except (TypeError, ValueError):
        return "-"


MASKED_LINK = re.compile(r"\](?=[`*]*\()")


def no_link(text: str) -> str:
    """Text people outside may have written (a merchant, a mail, a transcript): Discord and Teams would draw
    `[홈택스](https://evil)` as a link that hides where it goes. A space keeps it text; an address as it is stays."""
    return MASKED_LINK.sub("] ", text)


def no_links(card: Card) -> Card:
    """`no_link` for everything a card made from a record says."""
    return replace(card, text=no_link(card.text), title=no_link(card.title), lines=tuple(map(no_link, card.lines)))


def section(body: str, heading: str, limit: int = 300) -> str:
    """First lines of `## heading` in a record body, without comments."""
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", body or "", re.M | re.S)
    if not m:
        return ""
    text = re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def table_lines(text: str) -> list[str]:
    """`| 품명 | 수량 | 단가 | 금액 |` rows as bullets (chat apps do not draw Markdown tables)."""
    out = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("품명", "") or set("".join(cells)) <= set("-: "):
            continue
        amount = cells[3].replace(",", "")
        out.append(f"• {cells[0]} × {cells[1]} = {won(int(amount)) if amount.isdigit() else cells[3]}")
    return out


# --------------------------------------------------------------------------- expense

def rule_line(warnings) -> str:
    return f"회사 규칙 확인: {', '.join(warnings)}. 사유를 함께 적어 주세요. 확인은 그대로 할 수 있어요."


def _late_line(doc: dict, unspent: list[dict] | tuple = ()) -> str:
    """`unspent`: approvals the spender has already that may be this purchase's (approvals.unspent_for)."""
    i = doc.get("id", "")
    if unspent:
        found = ", ".join(f"`{a['id']}` {' '.join(str(a.get('title') or '').split())[:40]} {won(a.get('approved_amount') or a.get('amount'))} "
                          f"({'승인 대기' if a.get('status') == 'requested' else '승인됨'})" for a in unspent)
        how = (f"`records/expenses/{i}.md`의 `approval`에 그 품의 ID를 적어 주세요 (확정한 지출이라 봇은 고치지 않아요)"
               if doc.get("status") == "recorded" else f"저에게 `{i}는 {unspent[0]['id']}로 산 거야`라고 보내 주세요")
        return (f"품의 기준 이상인데 연결된 품의가 없어요. 이미 있는 품의로 샀으면 사후 품의를 올리지 말고 {how}: {found}. "
                "다른 구매면 사후 품의를 올릴 수 있어요.")
    if doc.get("approval"):   # offered with one linked only when that one was turned down (approvals.late_approver)
        return "품의 기준 이상인데 연결된 품의가 반려되거나 취소됐어요. 사후 품의를 다시 올릴 수 있어요."
    return "품의 기준 이상인데 연결된 품의가 없어요. 사후 품의를 올릴 수 있어요."


def late_value(doc: dict, unspent: list[dict] | tuple = ()) -> str:
    """[사후 품의 올리기]'s value: stamped with the approvals its card names, so that a card from before one of them does
    not make a second one unseen."""
    i = doc.get("id", "")
    return stamped(i, _fingerprint([a["id"] for a in unspent])) if unspent else i


def _late_button(doc: dict, approver: str, unspent: list[dict] | tuple = ()) -> Button:
    text = f"`{doc.get('id', '')}` {won(doc.get('amount'))}을 품의로 올려 {approver}에게 승인 카드를 보냅니다."
    if unspent:
        text += f" 이미 있는 {', '.join('`' + a['id'] + '`' for a in unspent)}로 산 것이면 올리지 마세요."
    return Button("사후 품의 올리기", EXPENSE_LATE_APPROVAL, late_value(doc, unspent), None,
                  Confirm("사후 품의를 올릴까요?", text, "올리기"))


def confirmed_card(card: Card, doc: dict, late_approval: str = "", unspent: list[dict] | tuple = ()) -> Card:
    """The card of a confirmed expense: no buttons, except [사후 품의 올리기] while it still needs one."""
    done = card.closed(f"확인됨 — {doc.get('reviewed_by') or doc.get('owner')}")
    if not late_approval:
        return done
    return no_links(replace(done, lines=(*card.lines, _late_line(doc, unspent)),
                            buttons=(_late_button(doc, late_approval, unspent),)))


def expense_card(doc: dict, body: str = "", buttons: bool = True, warnings: tuple | list = (),
                 missing: tuple | list = (), late_approval: str = "", twin: str = "",
                 unspent: list[dict] | tuple = ()) -> Card:
    """[맞아요] only when nothing the schema needs at confirm is missing; [고칠게요] always. `twin`: the line about
    a card statement's payment this one may be (expense_checks.twin_line).
    `late_approval`: the approver of an after-the-fact 품의 this expense needs ("" = none needed); `unspent`: see
    `_late_line`."""
    i = doc.get("id", "")
    pay = PAYMENT.get(doc.get("payment_method"), doc.get("payment_method") or "-")
    if doc.get("card_last4"):
        pay += f" ({doc['card_last4']})"
    vat = f" (부가세 {won(doc['vat'])})" if doc.get("vat") not in (None, "") else ""
    title = f"**영수증을 이렇게 적었어요** `{i}`"
    lines = [
        *_outside_lines(body),
        f"가맹점: **{doc.get('merchant', '-')}**   금액: **{won(doc.get('amount'))}**{vat}",
        f"결제일: {doc.get('date', '-')}   결제: {pay}   증빙: {EVIDENCE.get(doc.get('evidence'), doc.get('evidence') or '-')}",
        f"계정: {doc.get('category', '-')}" + (f"   품의: `{doc['approval']}`" if doc.get("approval") else ""),
    ]
    if doc.get("attendees"):
        lines.append("함께한 사람: " + ", ".join(str(a) for a in doc["attendees"]))
    if doc.get("counterparty"):
        lines.append(f"거래처: {doc['counterparty']}")
    invoice = ([f"서비스: {doc['service']}"] if doc.get("service") else []) + (
        [f"문서 번호: {doc['invoice_no']}"] if doc.get("invoice_no") else [])   # from an invoice (invoices.py)
    if invoice:
        lines.append("   ".join(invoice))
    purpose = section(body, "용도", 200)
    if purpose:
        lines.append(f"용도: {purpose}")
    if missing:
        lines.append(f"확정하려면 필요: {', '.join(missing)}. [고칠게요]로 알려 주세요.")
    if twin:
        lines.append(twin)
    if warnings:
        lines.append(rule_line(warnings))
    late = buttons and bool(late_approval)
    confirm = stamped(i, expense_fingerprint(doc, body))
    if late:
        lines.append(_late_line(doc, unspent))
    row = (((() if missing else (Button("맞아요", EXPENSE_CONFIRM, confirm, "primary"),)) + (Button("고칠게요", EXPENSE_FIX, i),))
           if buttons else ())
    if late:
        row += (_late_button(doc, late_approval, unspent),)
    return no_links(Card(f"영수증 확인: {i} {doc.get('merchant', '')} {won(doc.get('amount'))}", title, tuple(lines),
                         row))


# --------------------------------------------------------------------------- card payment without a receipt

# a card statement line no receipt explains: the bot drafted it and asks the cardholder (expense_chase.py)
EXPENSE_PHOTO = "expense_photo"
EXPENSE_NO_RECEIPT = "expense_no_receipt"
VIEW_NO_RECEIPT = "no_receipt_reason"
ACTION_IDS += (EXPENSE_PHOTO, EXPENSE_NO_RECEIPT)
FORM_ACTIONS += (EXPENSE_NO_RECEIPT,)


def chase_card(doc: dict, body: str = "", missing: list[str] | tuple = (), buttons: bool = True,
               warnings: list[str] | tuple = (), late_approval: str = "", unspent: list[dict] | tuple = (),
               twin: str = "") -> Card:
    """[이대로 확정] only when nothing is missing; [사진 보낼게요]; [영수증 없음 + 사유]; [사후 품의 올리기] and `twin` as on
    `expense_card`."""
    i = doc.get("id", "")
    card = f"법인카드 ({doc['card_last4']})" if doc.get("card_last4") else PAYMENT.get(doc.get("payment_method"), "-")
    title = f"**영수증이 없는 카드 결제예요** `{i}`"
    lines = [
        *_outside_lines(body),
        f"가맹점: **{doc.get('merchant', '-')}**   금액: **{won(doc.get('amount'))}**",
        f"결제일: {doc.get('date', '-')}   결제: {card}",
        f"계정: {doc.get('category', '-')}",
    ]
    if doc.get("attendees"):
        lines.append("함께한 사람: " + ", ".join(str(a) for a in doc["attendees"]))
    if doc.get("counterparty"):
        lines.append(f"거래처: {doc['counterparty']}")
    purpose = section(body, "용도", 200)
    if purpose:
        lines.append(f"용도: {purpose}")
    if twin:
        lines.append(twin)
    if warnings:
        lines.append(rule_line(warnings))
    if missing:
        lines.append(f"채울 것: {', '.join(missing)}. 영수증이 있으면 [사진 보낼게요], 없으면 [영수증 없음 + 사유]에 "
                     "함께 적어 주세요.")
    else:
        lines.append("맞으면 [이대로 확정], 영수증이 있으면 [사진 보낼게요]를 눌러 주세요.")
    row: tuple = ()
    if buttons and late_approval:
        lines.append(_late_line(doc, unspent))
    if buttons:
        confirm = stamped(i, expense_fingerprint(doc, body))
        row = ((() if missing else (Button("이대로 확정", EXPENSE_CONFIRM, confirm, "primary"),))
               + (Button("사진 보낼게요", EXPENSE_PHOTO, i), Button("영수증 없음 + 사유", EXPENSE_NO_RECEIPT, i))
               + ((_late_button(doc, late_approval, unspent),) if late_approval else ()))
    return no_links(Card(f"영수증 없는 카드 결제: {i} {doc.get('merchant', '')} {won(doc.get('amount'))}", title,
                         tuple(lines), row))


# an expense whose card line is a guess (match_ask.py)
EXPENSE_MATCH_YES = "expense_match_yes"
EXPENSE_MATCH_NO = "expense_match_no"
ACTION_IDS += (EXPENSE_MATCH_YES, EXPENSE_MATCH_NO)
STAMPED += (EXPENSE_MATCH_YES, EXPENSE_MATCH_NO)


def approval_number(value) -> str:
    """An approval number as scripts/match.py compares it; "" when nobody can read which it is (4100****, -)."""
    s = re.sub(r"[^0-9A-Za-z]", "", re.sub(r"\.0+$|.*\*.*", "", str(value or "").strip()))
    return s.lstrip("0") if re.search(r"\d", s) else ""


def match_card(doc: dict, line: dict) -> Card:
    """`line`: the statement line as match.py reads it, {} when it cannot be read; `charged` and `now` in it: see
    match_ask.look."""
    i, ref = doc.get("id", ""), str(doc.get("match_ref"))
    file, _, row = ref.rpartition("#")
    paid = f"{line['merchant']} {won(abs(line['amount']))} ({line['date']}), " if line else ""
    mine, its = (approval_number(x.get("approval_no")) for x in (doc, line))
    charged, now = line.get("charged"), line.get("now", "") if line else "unread"
    no = " [아니에요]를 누르면 그 결제는 영수증 없는 결제로 따로 볼게요."
    why = "금액은 같은데 가맹점 이름이나 날짜가 달라서 여쭤봐요."
    if now == "cancelled":
        why, no = ("이 결제는 카드 내역에 취소된 결제로 나와요. 어느 쪽을 눌러도 금액은 그대로 둬요. 이 결제가 맞아서 지출을 없애야 하면 "
                   "관리자에게 기록 파일을 지워 달라고 해 주세요."), ""
    elif now == "unread":
        why, no = "지금은 그 카드 내역 파일을 읽을 수 없어 금액을 견주지 못했어요. [맞아요]를 눌러도 금액은 그대로 둬요.", ""
    elif now == "other":
        why = "카드 내역 파일이 바뀌어 지금 그 행에는 다른 결제가 적혀 있어요. 이 결제가 아니면 [아니에요]를 눌러 주세요."
    elif mine and its and mine != its:
        why = (f"금액은 같은데 승인번호가 달라서 여쭤봐요 (지출 {mine}, 카드 내역 {its}). 번호를 잘못 읽은 같은 결제면 [맞아요], "
               "따로 결제한 것이면 [아니에요]예요.")
    if charged is not None:
        why = (f"승인번호는 같은데 금액이 달라서 여쭤봐요 (포인트나 부분취소 때문일 수 있어요). 회사가 낸 돈은 카드에서 나간 {won(charged)}이라, "
               f"[맞아요]를 누르면 지출 금액을 {won(charged)}으로 고쳐요"
               + (" (적어 둔 부가세는 비워요)." if doc.get("vat") not in (None, "") else "."))
    value = stamped(i, _fingerprint(ref, doc.get("merchant"), doc.get("amount"), doc.get("date"), paid,
                                    *(() if charged is None else (charged, doc.get("vat"))), *((now,) if now else ())))
    return no_links(Card(
        f"카드 내역 확인: {i} {doc.get('merchant', '')} {won(doc.get('amount'))}",
        f"**카드 내역의 이 결제가 맞나요?** `{i}`",
        (f"적은 지출: **{doc.get('merchant', '-')}** {won(doc.get('amount'))} ({doc.get('date', '-')})",
         f"카드 내역: {paid}`{file}` {row}행",
         why + no),
        (Button("맞아요", EXPENSE_MATCH_YES, value, "primary"), Button("아니에요", EXPENSE_MATCH_NO, value))))


def no_receipt_form(doc_id: str, channel: str, ts: str, missing: list[str] | tuple = ()) -> Form:
    label = f"{doc_id} 영수증이 없는 이유" + (f" (그리고 {', '.join(missing)})" if missing else "")
    return Form(VIEW_NO_RECEIPT, "영수증이 없나요?", label, "예: 분실했어요. 한빛정밀 박상훈 팀장과 점심",
                {"id": doc_id, "channel": channel, "ts": ts})


# --------------------------------------------------------------------------- personal settings

# person_settings.py: [저장] [건너뛰기] on a proposal (value: its id), [지우기] on 내 설정
SETTING_SAVE = "setting_save"
SETTING_SKIP = "setting_skip"
SETTING_RESET = "setting_reset"
SETTING_IDS = (SETTING_SAVE, SETTING_SKIP, SETTING_RESET)
ACTION_IDS += SETTING_IDS


# --------------------------------------------------------------------------- decision

def decision_card(doc: dict, body: str = "", thread: str | None = None) -> Card:
    """A decision that waits for a person (bot/projects.py). No buttons: a person decides it by hand."""
    i = doc.get("id", "")
    lines = [*_outside_lines(body), f"정하는 사람: {', '.join(doc.get('deciders') or []) or '-'}"]
    for name, limit in (("배경", 400), ("선택지", 900)):
        if part := section(body, name, limit):
            lines.append(f"{name}: {part}")
    if thread:
        lines.append(f"협의 스레드: <#{thread}>")
    lines.append(f"정하면 `records/decisions/{i}.md`의 `결정`을 채우고, status를 accepted나 rejected로 바꾼 뒤 "
                 "본인 핸들을 `reviewed_by: \"@핸들\"`처럼 따옴표까지 적어 주세요.")
    return no_links(Card(f"결정이 필요해요: {i}", f"**결정이 필요해요** `{i}` {doc.get('title', '')}", tuple(lines)))


# --------------------------------------------------------------------------- AI team: report and cap (reports.py)

def report_card(doc: dict, body: str, lines: tuple | list = ()) -> Card:
    """[승인] [수정 요청] under a 완료 report. A project that is not in `review` has no report to approve. The card
    says what the question [승인] asks first does not: that nothing goes out with it."""
    i, title = doc.get("id", ""), doc.get("title", "")
    value = stamped(i, project_fingerprint(doc, body))
    row = (Button("승인", PROJECT_APPROVE, value, "primary",
                  Confirm("승인할까요?", f"`{i}`을(를) 끝난 일(done)로 확정합니다.", "승인")),
           Button("수정 요청", PROJECT_CHANGES, value)) if doc.get("status") == "review" else ()
    hint = ["맞으면 [승인], 고칠 것이 있으면 [수정 요청]을 눌러 주세요.",
            "[승인]은 이 일을 닫기만 해요. 무엇을 보내거나 게시하거나 결제하지 않아요."] if row else []
    return Card(f"완료 보고: {i} {title}", f"**완료 보고** `{i}` {title}",
                (*_outside_lines(body), *lines, *hint), row)


def cap_card(doc: dict, body: str, lines: tuple | list, number: int) -> Card:
    """[계속] [멈춤] under the 상한 도달 report code writes; `number` names this cap."""
    i, title = doc.get("id", ""), doc.get("title", "")
    value = f"{i}|{number}"
    return Card(f"상한 도달: {i} {title}", f"**상한 도달 보고** `{i}` {title}", (*_outside_lines(body), *lines),
                (Button("계속", JOB_CONTINUE, value, "primary"), Button("멈춤", JOB_STOP, value, "danger")))


# --------------------------------------------------------------------------- approval

def approval_card(doc: dict, body: str = "", buttons: bool = True, spend: str = "") -> Card:
    """`spend`: "승인 64만 / 집행 42만 / 잔액 22만" (bot.approvals.spend_line) once the approval is decided."""
    i = doc.get("id", "")
    title = f"**품의 승인 요청** `{i}` {doc.get('title', '')}"
    lines = [
        *_outside_lines(body),
        f"요청: {doc.get('owner', '-')}   금액: **{won(doc.get('amount'))}**   결제: "
        f"{PAYMENT.get(doc.get('payment_method'), doc.get('payment_method') or '-')}",
    ]
    extra = []
    if doc.get("vendor"):
        extra.append(f"구매처: {doc['vendor']}")
    if doc.get("needed_by"):
        extra.append(f"필요한 날: {doc['needed_by']}")
    if extra:
        lines.append("   ".join(extra))
    purpose = section(body, "목적", 300)
    if purpose:
        lines.append(f"목적: {purpose}")
    items = table_lines(section(body, "품목", 1500))
    if items:
        lines += items[:8]
    amount = doc.get("amount")
    if buttons and doc.get("approved_amount") not in (None, "", amount):   # edited by hand: [승인] records this
        amount = doc["approved_amount"]
        lines.append(f"승인 금액: **{won(amount)}** (요청 금액과 달라요)")
    if spend:
        lines.append(f"집행 현황: {spend}")
    value = stamped(i, approval_fingerprint(doc, body))
    row = (
        Button("승인", APPROVAL_APPROVE, value, "primary",
                Confirm("승인할까요?", f"`{i}` {won(amount)}을 승인합니다.", "승인")),
        Button("반려", APPROVAL_REJECT, value, "danger"),   # opens the reason form, which is its confirmation
    ) if buttons else ()
    return no_links(Card(f"품의 승인 요청: {i} {won(doc.get('amount'))}", title, tuple(lines), row))


# --------------------------------------------------------------------------- task

def task_buttons(status: str, i: str, postpone: str) -> list[Button]:
    """`postpone`: the stamped value of [하루 미루기]."""
    if status == "proposed":
        row = [Button("수락", TASK_ACCEPT, i, "primary"), Button("완료", TASK_DONE, i),
               Button("막힘", TASK_BLOCKED, i, "danger")]
    elif status in ("open", "doing"):
        row = [Button("완료", TASK_DONE, i, "primary"), Button("막힘", TASK_BLOCKED, i, "danger")]
    elif status == "blocked":
        row = [Button("다시 시작", TASK_RESUME, i, "primary"), Button("완료", TASK_DONE, i)]
    else:
        return []
    return row + [Button("하루 미루기", TASK_POSTPONE, postpone), Button("기한 변경", TASK_DUE, i),
                  Button("넘기기", TASK_HANDOFF, i)]


def task_card(doc: dict, body: str = "", header: str = "업무 요청") -> Card:
    i = doc.get("id", "")
    status = doc.get("status", "")
    due = doc.get("due", "-")
    if doc.get("due_text"):
        due = f"{due} ({doc['due_text']})"
    title = f"**{header}** `{i}` {doc.get('title', '')}"
    lines = [
        *_outside_lines(body),
        f"담당: {doc.get('owner', '-')}   요청: {doc.get('requested_by', '-')}   기한: **{due}**   "
        f"상태: {TASK_STATUS.get(status, status)}",
    ]
    todo = section(body, "할 일", 300)
    if todo:
        lines.append(todo)
    if doc.get("quote"):
        lines.append(f"> {doc['quote']}")
    if status == "blocked" and doc.get("blocked_reason"):
        lines.append(f"막힌 이유: {doc['blocked_reason']}")
    return no_links(Card(f"{header}: {i} {doc.get('title', '')} (기한 {doc.get('due', '-')})", title, tuple(lines),
                         tuple(task_buttons(status, i, stamped(i, task_fingerprint(doc))))))


# --------------------------------------------------------------------------- forms

def blocked_form(doc_id: str, channel: str, ts: str) -> Form:
    return Form(VIEW_TASK_BLOCKED, "무엇이 막혔나요?", f"{doc_id} 막힌 이유", "예: 고객사 답변을 기다리는 중",
                {"id": doc_id, "channel": channel, "ts": ts})


def reject_form(value: str, channel: str, ts: str) -> Form:
    """`value`: the pressed button's, so the reason is also checked against what the card showed."""
    return Form(VIEW_APPROVAL_REJECT, "왜 반려하나요?", f"{record_of(value)} 반려 사유 (요청자에게 전해요)",
                "예: 다음 분기 예산으로 미뤄 주세요", {"id": value, "channel": channel, "ts": ts})


def fix_form(doc_id: str, channel: str, ts: str) -> Form:
    return Form(VIEW_EXPENSE_FIX, "무엇을 고칠까요?", f"{doc_id} 고칠 내용", "예: 금액은 12,000원, 계정은 회의비",
                {"id": doc_id, "channel": channel, "ts": ts})


# --------------------------------------------------------------------------- thread -> tasks (thread_tasks.py)

# the preview card of a thread's tasks; value: the preview's number in the state db
THREAD_CREATE = "thread_create"
THREAD_FIX = "thread_fix"
THREAD_DROP = "thread_drop"
VIEW_THREAD_FIX = "thread_fix_text"
THREAD_IDS = (THREAD_CREATE, THREAD_FIX, THREAD_DROP)
ACTION_IDS += THREAD_IDS
FORM_ACTIONS += (THREAD_FIX,)


# --------------------------------------------------------------------------- sent-mail follow-up (mail_followup.py)

# the mail draft card and "답장 왔나요?"; value: the draft's file name without .md
DRAFT_SENT = "draft_sent"
DRAFT_REPLIED = "draft_replied"
DRAFT_FOLLOWUP = "draft_followup"
DRAFT_IDS = (DRAFT_SENT, DRAFT_REPLIED, DRAFT_FOLLOWUP)
ACTION_IDS += DRAFT_IDS


# --------------------------------------------------------------------------- calendar (calendars.py)

# [일정대로 채우기] on an expense card (value "EXP-…|<event key>"), [캘린더 끊기] on 내 설정 (value: the handle)
CALENDAR_FILL = "calendar_fill"
CALENDAR_DISCONNECT = "calendar_disconnect"
CALENDAR_IDS = (CALENDAR_FILL, CALENDAR_DISCONNECT)
ACTION_IDS += CALENDAR_IDS


# --------------------------------------------------------------------------- routines (routines.py)

# [등록] / [취소] on a routine's card; value: the routine's number in the state db
ROUTINE_SAVE = "routine_save"
ROUTINE_SKIP = "routine_skip"
ROUTINE_IDS = (ROUTINE_SAVE, ROUTINE_SKIP)
ACTION_IDS += ROUTINE_IDS


# --------------------------------------------------------------------------- team memory (team_memory.py)

# [저장] [취소] on `기억해:` (value: the proposal id), [n 지우기] [그대로 두기] on `잊어:` (value "id|n", or the id)
MEMORY_SAVE = "memory_save"
MEMORY_SKIP = "memory_skip"
MEMORY_FORGET = "memory_forget"
MEMORY_KEEP = "memory_keep"
MEMORY_IDS = (MEMORY_SAVE, MEMORY_SKIP, MEMORY_FORGET, MEMORY_KEEP)
ACTION_IDS += MEMORY_IDS


# --------------------------------------------------------------------------- proactive offers (proactive.py)

# "기록할까요?" under a channel message; value: the offer's number in the state db
PROACTIVE_TASK = "proactive_task"
PROACTIVE_DECISION = "proactive_decision"
PROACTIVE_APPROVAL = "proactive_approval"
PROACTIVE_IGNORE = "proactive_ignore"
PROACTIVE_IDS_BY_KIND = {"task": PROACTIVE_TASK, "decision": PROACTIVE_DECISION, "approval": PROACTIVE_APPROVAL}
PROACTIVE_IDS = (*PROACTIVE_IDS_BY_KIND.values(), PROACTIVE_IGNORE)
ACTION_IDS += PROACTIVE_IDS
