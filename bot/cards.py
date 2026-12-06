"""Cards: expense check, approval decision, task status. Buttons carry the record id.

Cards and forms are neutral (`messenger.Card`, `messenger.Form`); each platform adapter draws them.
"""
from __future__ import annotations

import re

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
ACTION_IDS = (EXPENSE_CONFIRM, EXPENSE_FIX, APPROVAL_APPROVE, APPROVAL_REJECT,
              TASK_ACCEPT, TASK_DONE, TASK_BLOCKED, TASK_RESUME)
FORM_ACTIONS = (EXPENSE_FIX, TASK_BLOCKED)   # these answer the click with a form, not a write

# form kinds (Slack modal callback ids)
VIEW_TASK_BLOCKED = "task_blocked_reason"
VIEW_EXPENSE_FIX = "expense_fix_text"

PAYMENT = {"corp_card": "법인카드", "personal_card": "개인카드", "transfer": "계좌이체", "cash": "현금"}
EVIDENCE = {"card_slip": "카드전표", "tax_invoice": "세금계산서", "cash_receipt": "현금영수증",
            "simple": "간이영수증", "none": "증빙 없음"}
TASK_STATUS = {"proposed": "수락 대기", "open": "진행 전", "doing": "진행 중", "blocked": "막힘",
               "done": "완료", "dropped": "취소"}


def won(v) -> str:
    try:
        return f"{int(v):,}원"
    except (TypeError, ValueError):
        return "-"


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


def expense_card(doc: dict, body: str = "", buttons: bool = True, warnings: tuple | list = (),
                 missing: tuple | list = ()) -> Card:
    """[맞아요] only when nothing the schema needs at confirm is missing; [고칠게요] always."""
    i = doc.get("id", "")
    pay = PAYMENT.get(doc.get("payment_method"), doc.get("payment_method") or "-")
    if doc.get("card_last4"):
        pay += f" ({doc['card_last4']})"
    vat = f" (부가세 {won(doc['vat'])})" if doc.get("vat") not in (None, "") else ""
    title = f"**영수증을 이렇게 적었어요** `{i}`"
    lines = [
        f"가맹점: **{doc.get('merchant', '-')}**   금액: **{won(doc.get('amount'))}**{vat}",
        f"결제일: {doc.get('date', '-')}   결제: {pay}   증빙: {EVIDENCE.get(doc.get('evidence'), doc.get('evidence') or '-')}",
        f"계정: {doc.get('category', '-')}" + (f"   품의: `{doc['approval']}`" if doc.get("approval") else ""),
    ]
    if doc.get("attendees"):
        lines.append("함께한 사람: " + ", ".join(str(a) for a in doc["attendees"]))
    if doc.get("counterparty"):
        lines.append(f"거래처: {doc['counterparty']}")
    purpose = section(body, "용도", 200)
    if purpose:
        lines.append(f"용도: {purpose}")
    if missing:
        lines.append(f"확정하려면 필요: {', '.join(missing)}. [고칠게요]로 알려 주세요.")
    if warnings:
        lines.append(rule_line(warnings))
    row = (((() if missing else (Button("맞아요", EXPENSE_CONFIRM, i, "primary"),)) + (Button("고칠게요", EXPENSE_FIX, i),))
           if buttons else ())
    return Card(f"영수증 확인: {i} {doc.get('merchant', '')} {won(doc.get('amount'))}", title, tuple(lines), row)


# --------------------------------------------------------------------------- card payment without a receipt

# a card statement line no receipt explains: the bot drafted it and asks the cardholder (expense_chase.py)
EXPENSE_PHOTO = "expense_photo"
EXPENSE_NO_RECEIPT = "expense_no_receipt"
VIEW_NO_RECEIPT = "no_receipt_reason"
ACTION_IDS += (EXPENSE_PHOTO, EXPENSE_NO_RECEIPT)
FORM_ACTIONS += (EXPENSE_NO_RECEIPT,)


def chase_card(doc: dict, body: str = "", missing: list[str] | tuple = (), buttons: bool = True,
               warnings: list[str] | tuple = ()) -> Card:
    """[이대로 확정] only when nothing is missing; [사진 보낼게요]; [영수증 없음 + 사유]."""
    i = doc.get("id", "")
    card = f"법인카드 ({doc['card_last4']})" if doc.get("card_last4") else PAYMENT.get(doc.get("payment_method"), "-")
    title = f"**영수증이 없는 카드 결제예요** `{i}`"
    lines = [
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
    if warnings:
        lines.append(rule_line(warnings))
    if missing:
        lines.append(f"채울 것: {', '.join(missing)}. 영수증이 있으면 [사진 보낼게요], 없으면 [영수증 없음 + 사유]에 "
                     "함께 적어 주세요.")
    else:
        lines.append("맞으면 [이대로 확정], 영수증이 있으면 [사진 보낼게요]를 눌러 주세요.")
    row: tuple = ()
    if buttons:
        row = ((() if missing else (Button("이대로 확정", EXPENSE_CONFIRM, i, "primary"),))
               + (Button("사진 보낼게요", EXPENSE_PHOTO, i), Button("영수증 없음 + 사유", EXPENSE_NO_RECEIPT, i)))
    return Card(f"영수증 없는 카드 결제: {i} {doc.get('merchant', '')} {won(doc.get('amount'))}", title, tuple(lines),
                row)


def no_receipt_form(doc_id: str, channel: str, ts: str, missing: list[str] | tuple = ()) -> Form:
    label = f"{doc_id} 영수증이 없는 이유" + (f" (그리고 {', '.join(missing)})" if missing else "")
    return Form(VIEW_NO_RECEIPT, "영수증이 없나요?", label, "예: 분실했어요. 한빛정밀 박상훈 팀장과 점심",
                {"id": doc_id, "channel": channel, "ts": ts})


# --------------------------------------------------------------------------- approval

def approval_card(doc: dict, body: str = "", buttons: bool = True, first_approval: str = "") -> Card:
    i = doc.get("id", "")
    title = f"**품의 승인 요청** `{i}` {doc.get('title', '')}"
    lines = [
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
    if first_approval:
        lines.append(first_approval)
    row = (
        Button("승인", APPROVAL_APPROVE, i, "primary",
                Confirm("승인할까요?", f"`{i}` {won(doc.get('amount'))}을 승인합니다.", "승인")),
        Button("반려", APPROVAL_REJECT, i, "danger", Confirm("반려할까요?", f"`{i}`를 반려합니다.", "반려")),
    ) if buttons else ()
    return Card(f"품의 승인 요청: {i} {won(doc.get('amount'))}", title, tuple(lines), row)


# --------------------------------------------------------------------------- task

def task_buttons(status: str, i: str) -> list[Button]:
    if status == "proposed":
        return [Button("수락", TASK_ACCEPT, i, "primary"), Button("완료", TASK_DONE, i),
                Button("막힘", TASK_BLOCKED, i, "danger")]
    if status in ("open", "doing"):
        return [Button("완료", TASK_DONE, i, "primary"), Button("막힘", TASK_BLOCKED, i, "danger")]
    if status == "blocked":
        return [Button("다시 시작", TASK_RESUME, i, "primary"), Button("완료", TASK_DONE, i)]
    return []


def task_card(doc: dict, body: str = "", header: str = "업무 요청") -> Card:
    i = doc.get("id", "")
    status = doc.get("status", "")
    due = doc.get("due", "-")
    if doc.get("due_text"):
        due = f"{due} ({doc['due_text']})"
    title = f"**{header}** `{i}` {doc.get('title', '')}"
    lines = [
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
    return Card(f"{header}: {i} {doc.get('title', '')} (기한 {doc.get('due', '-')})", title, tuple(lines),
                tuple(task_buttons(status, i)))


# --------------------------------------------------------------------------- forms

def blocked_form(doc_id: str, channel: str, ts: str) -> Form:
    return Form(VIEW_TASK_BLOCKED, "무엇이 막혔나요?", f"{doc_id} 막힌 이유", "예: 고객사 답변을 기다리는 중",
                {"id": doc_id, "channel": channel, "ts": ts})


def fix_form(doc_id: str, channel: str, ts: str) -> Form:
    return Form(VIEW_EXPENSE_FIX, "무엇을 고칠까요?", f"{doc_id} 고칠 내용", "예: 금액은 12,000원, 계정은 회의비",
                {"id": doc_id, "channel": channel, "ts": ts})
