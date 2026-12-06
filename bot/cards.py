"""Block Kit cards: expense check, approval decision, task status. Buttons carry the record id."""
from __future__ import annotations

import json
import re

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

# modal callback ids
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
    """`| 품명 | 수량 | 단가 | 금액 |` rows as bullets (Slack does not draw Markdown tables)."""
    out = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("품명", "") or set("".join(cells)) <= set("-: "):
            continue
        amount = cells[3].replace(",", "")
        out.append(f"• {cells[0]} × {cells[1]} = {won(int(amount)) if amount.isdigit() else cells[3]}")
    return out


def _md(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}


def _button(text: str, action_id: str, value: str, style: str | None = None, confirm: dict | None = None) -> dict:
    b = {"type": "button", "text": {"type": "plain_text", "text": text}, "action_id": action_id, "value": value}
    if style:
        b["style"] = style
    if confirm:
        b["confirm"] = confirm
    return b


def _confirm(title: str, text: str, yes: str) -> dict:
    return {"title": {"type": "plain_text", "text": title}, "text": {"type": "mrkdwn", "text": text},
            "confirm": {"type": "plain_text", "text": yes}, "deny": {"type": "plain_text", "text": "취소"}}


def context(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text[:2900]}]}


def with_footer(blocks: list[dict], note: str) -> list[dict]:
    """The same card without buttons and with a status line, for chat.update after a click."""
    return [b for b in blocks if b.get("type") != "actions"] + [context(note)]


# --------------------------------------------------------------------------- expense

def expense_card(doc: dict, body: str = "", buttons: bool = True) -> tuple[str, list[dict]]:
    i = doc.get("id", "")
    pay = PAYMENT.get(doc.get("payment_method"), doc.get("payment_method") or "-")
    if doc.get("card_last4"):
        pay += f" ({doc['card_last4']})"
    vat = f" (부가세 {won(doc['vat'])})" if doc.get("vat") not in (None, "") else ""
    lines = [
        f"*영수증을 이렇게 적었어요* `{i}`",
        f"가맹점: *{doc.get('merchant', '-')}*   금액: *{won(doc.get('amount'))}*{vat}",
        f"결제일: {doc.get('date', '-')}   결제: {pay}   증빙: {EVIDENCE.get(doc.get('evidence'), doc.get('evidence') or '-')}",
        f"계정: {doc.get('category', '-')}" + (f"   품의: `{doc['approval']}`" if doc.get("approval") else ""),
    ]
    if doc.get("attendees"):
        lines.append("함께한 사람: " + ", ".join(str(a) for a in doc["attendees"]))
    purpose = section(body, "용도", 200)
    if purpose:
        lines.append(f"용도: {purpose}")
    blocks = [_md("\n".join(lines))]
    if buttons:
        blocks.append({"type": "actions", "elements": [
            _button("맞아요", EXPENSE_CONFIRM, i, "primary"),
            _button("고칠게요", EXPENSE_FIX, i),
        ]})
    return f"영수증 확인: {i} {doc.get('merchant', '')} {won(doc.get('amount'))}", blocks


# --------------------------------------------------------------------------- approval

def approval_card(doc: dict, body: str = "", buttons: bool = True, first_approval: str = "") -> tuple[str, list[dict]]:
    i = doc.get("id", "")
    lines = [
        f"*품의 승인 요청* `{i}` {doc.get('title', '')}",
        f"요청: {doc.get('owner', '-')}   금액: *{won(doc.get('amount'))}*   결제: "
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
    blocks = [_md("\n".join(lines))]
    if buttons:
        blocks.append({"type": "actions", "elements": [
            _button("승인", APPROVAL_APPROVE, i, "primary",
                    _confirm("승인할까요?", f"`{i}` {won(doc.get('amount'))}을 승인합니다.", "승인")),
            _button("반려", APPROVAL_REJECT, i, "danger",
                    _confirm("반려할까요?", f"`{i}`를 반려합니다.", "반려")),
        ]})
    return f"품의 승인 요청: {i} {won(doc.get('amount'))}", blocks


# --------------------------------------------------------------------------- task

def task_buttons(status: str, i: str) -> list[dict]:
    if status == "proposed":
        return [_button("수락", TASK_ACCEPT, i, "primary"), _button("완료", TASK_DONE, i),
                _button("막힘", TASK_BLOCKED, i, "danger")]
    if status in ("open", "doing"):
        return [_button("완료", TASK_DONE, i, "primary"), _button("막힘", TASK_BLOCKED, i, "danger")]
    if status == "blocked":
        return [_button("다시 시작", TASK_RESUME, i, "primary"), _button("완료", TASK_DONE, i)]
    return []


def task_card(doc: dict, body: str = "", header: str = "업무 요청") -> tuple[str, list[dict]]:
    i = doc.get("id", "")
    status = doc.get("status", "")
    due = doc.get("due", "-")
    if doc.get("due_text"):
        due = f"{due} ({doc['due_text']})"
    lines = [
        f"*{header}* `{i}` {doc.get('title', '')}",
        f"담당: {doc.get('owner', '-')}   요청: {doc.get('requested_by', '-')}   기한: *{due}*   "
        f"상태: {TASK_STATUS.get(status, status)}",
    ]
    todo = section(body, "할 일", 300)
    if todo:
        lines.append(todo)
    if doc.get("quote"):
        lines.append(f"> {doc['quote']}")
    if status == "blocked" and doc.get("blocked_reason"):
        lines.append(f"막힌 이유: {doc['blocked_reason']}")
    blocks = [_md("\n".join(lines))]
    buttons = task_buttons(status, i)
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    return f"{header}: {i} {doc.get('title', '')} (기한 {doc.get('due', '-')})", blocks


# --------------------------------------------------------------------------- modals

def _modal(callback_id: str, title: str, label: str, meta: dict, placeholder: str) -> dict:
    return {
        "type": "modal",
        "callback_id": callback_id,
        "private_metadata": json.dumps(meta),
        "title": {"type": "plain_text", "text": title},
        "submit": {"type": "plain_text", "text": "보내기"},
        "close": {"type": "plain_text", "text": "취소"},
        "blocks": [{
            "type": "input",
            "block_id": "text",
            "label": {"type": "plain_text", "text": label},
            "element": {"type": "plain_text_input", "action_id": "value", "multiline": True,
                        "placeholder": {"type": "plain_text", "text": placeholder}},
        }],
    }


def blocked_modal(doc_id: str, channel: str, ts: str) -> dict:
    return _modal(VIEW_TASK_BLOCKED, "무엇이 막혔나요?", f"{doc_id} 막힌 이유",
                  {"id": doc_id, "channel": channel, "ts": ts}, "예: 고객사 답변을 기다리는 중")


def fix_modal(doc_id: str, channel: str, ts: str) -> dict:
    return _modal(VIEW_EXPENSE_FIX, "무엇을 고칠까요?", f"{doc_id} 고칠 내용",
                  {"id": doc_id, "channel": channel, "ts": ts}, "예: 금액은 12,000원, 계정은 회의비")


def modal_text(view: dict) -> str:
    return (view.get("state", {}).get("values", {}).get("text", {}).get("value", {}).get("value") or "").strip()
