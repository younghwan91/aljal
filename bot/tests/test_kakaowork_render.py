import json
import unittest

from bot import cards
from bot.kakaowork import render
from bot.messenger import Button, Card, Confirm, Form


class CardTest(unittest.TestCase):
    def test_approval_card_golden(self):
        card = Card("품의 승인 요청: APR-0003", "**품의 승인 요청** `APR-0003`",
                    ("금액: **640,000원**", "> 노트북 거치대", "요청: <@42>"),
                    (Button("승인", cards.APPROVAL_APPROVE, "APR-0003", "primary",
                            Confirm("승인할까요?", "`APR-0003`을 승인합니다.", "승인")),
                     Button("반려", cards.APPROVAL_REJECT, "APR-0003", "danger")), "")
        text, blocks = render.card_payload(card)
        self.assertEqual(text, "품의 승인 요청: APR-0003")
        self.assertEqual(blocks[0], {"type": "text", "text": "품의 승인 요청 APR-0003", "inlines": [
            {"type": "styled", "text": "품의 승인 요청", "bold": True},
            {"type": "styled", "text": " ", "bold": True},
            {"type": "styled", "text": "APR-0003", "bold": True}]})
        self.assertEqual(blocks[1]["inlines"][1], {"type": "styled", "text": "640,000원", "bold": True})
        self.assertEqual(blocks[2], {"type": "text", "text": "노트북 거치대",
                                     "inlines": [{"type": "styled", "text": "노트북 거치대", "color": "grey"}]})
        self.assertEqual(blocks[3]["inlines"][1], {"type": "mention", "text": "@42", "ref": {"type": "kw", "value": 42}})
        approve, reject = blocks[4]["elements"]
        self.assertEqual(blocks[4]["type"], "action")
        self.assertEqual(approve["style"], "primary")
        self.assertEqual(approve["action"]["type"], "call_modal")           # a Confirm needs a second step
        self.assertEqual(json.loads(approve["action"]["value"]),       # ids only: the question is looked up again
                         {"a": "approval_approve", "v": "APR-0003"})
        self.assertEqual(reject["action"]["type"], "call_modal")           # reject asks for a reason: a form
        self.assertEqual(reject["style"], "danger")

    def test_plain_button_is_submit_action(self):
        _, blocks = render.card_payload(Card("t", "T", (), (Button("맞아요", cards.EXPENSE_CONFIRM, "EXP-1", "primary"),)))
        self.assertEqual(blocks[-1]["elements"][0], {"type": "button", "text": "맞아요", "style": "primary", "action": {
            "type": "submit_action", "name": "expense_confirm", "value": "EXP-1"}})

    def test_closed_card_has_footer_and_no_buttons(self):
        card = Card("t", "T", ("a",), (Button("x", cards.TASK_DONE, "T-1"),)).closed("확인됨 — @jun")
        _, blocks = render.card_payload(card)
        self.assertEqual([b["type"] for b in blocks], ["text", "text", "divider", "text"])
        self.assertEqual(blocks[-1]["inlines"][0]["color"], "grey")

    def test_buttons_split_in_rows_of_three_and_labels_clipped(self):
        bs = tuple(Button("가" * 30, cards.TASK_DONE, f"T-{i}") for i in range(4))
        _, blocks = render.card_payload(Card("t", "T", (), bs))
        self.assertEqual([len(b["elements"]) for b in blocks[1:]], [3, 1])
        self.assertEqual(len(blocks[1]["elements"][0]["text"]), 20)

    def test_text_block_cut_at_500(self):
        b = render.text_block("**" + "가" * 400 + "** " + "나" * 400)
        self.assertEqual(len(b["text"]), 500)
        self.assertEqual("".join(i["text"] for i in b["inlines"]), b["text"])


class ModalTest(unittest.TestCase):
    def test_form_view_golden(self):
        f = Form(cards.VIEW_APPROVAL_REJECT, "반려 사유", "사유를 적어 주세요", "예: 예산 초과",
                 {"id": "APR-0003", "channel": "7", "ts": "900"})
        view = render.form_view(f)["view"]
        self.assertEqual(view["title"], "반려 사유")
        self.assertEqual(view["blocks"][1], {"type": "input", "name": "text", "required": True, "placeholder": "예: 예산 초과"})
        self.assertEqual(json.loads(view["value"]), {"k": "form", "f": "approval_reject_reason",
                                                     "m": {"id": "APR-0003", "channel": "7", "ts": "900"}})

    def test_confirm_view(self):
        view = render.confirm_view("승인할까요?", "`APR-1`을 승인합니다.", "승인", "approval_approve", "APR-1")["view"]
        self.assertEqual(view["accept"], "승인")
        self.assertEqual(view["blocks"], [{"type": "label", "text": "APR-1을 승인합니다.", "markdown": False}])


class EventTest(unittest.TestCase):
    MSG = {"id": "900", "text": "x", "user_id": "5", "conversation_id": "7", "blocks": []}

    def test_submit_action(self):
        e = render.parse_event({"type": "submit_action", "action_time": "2026-12-14T09:00:00Z", "message": self.MSG,
                                "react_user_id": 42, "action_name": "expense_confirm", "value": "EXP-1"})
        self.assertEqual(e, {"kind": "click", "action_id": "expense_confirm", "value": "EXP-1",
                             "user": "42", "channel": "7", "message": "900"})

    def test_request_modal_roundtrip_through_render(self):
        _, blocks = render.card_payload(Card("t", "T", (), (
            Button("승인", cards.APPROVAL_APPROVE, "APR-1", None, Confirm("승인할까요?", "본문", "승인")),)))
        value = blocks[-1]["elements"][0]["action"]["value"]
        e = render.parse_event({"type": "request_modal", "value": value, "message": self.MSG, "react_user_id": "42"})
        self.assertEqual(e["kind"], "modal_request")
        self.assertEqual((e["action_id"], e["value"], e["channel"], e["message"]), ("approval_approve", "APR-1", "7", "900"))

    def test_request_modal_for_form_button(self):
        _, blocks = render.card_payload(Card("t", "T", (), (Button("반려", cards.APPROVAL_REJECT, "APR-1"),)))
        e = render.parse_event({"type": "request_modal", "message": self.MSG, "react_user_id": 1,
                                "value": blocks[-1]["elements"][0]["action"]["value"]})
        self.assertIn(e["action_id"], cards.FORM_ACTIONS)

    def test_request_modal_message_as_string_is_tolerated(self):
        e = render.parse_event({"type": "request_modal", "message": "x", "react_user_id": 1, "value": '{"a":"task_due","v":"T-1"}'})
        self.assertEqual((e["channel"], e["action_id"]), ("", "task_due"))

    def test_foreign_modal_is_unsupported(self):
        self.assertEqual(render.parse_event({"type": "request_modal", "value": "number=1", "message": self.MSG}),
                         {"kind": "unsupported"})

    def test_submit_modal_form(self):
        f = Form(cards.VIEW_TASK_BLOCKED, "막힘", "이유", "…", {"id": "TASK-1", "channel": "7", "ts": "900"})
        value = render.form_view(f)["view"]["value"]
        e = render.parse_event({"type": "submission", "actions": {"text": "  거래처 답을 기다려요 "}, "value": value,
                                "message": self.MSG, "react_user_id": 42})
        self.assertEqual(e, {"kind": "submission", "form": "task_blocked_reason", "text": "거래처 답을 기다려요",
                             "meta": {"id": "TASK-1", "channel": "7", "ts": "900"}, "user": "42", "channel": "7", "message": "900"})

    def test_submit_modal_null_input(self):
        value = render.form_view(Form("k", "t", "l", "p", {}))["view"]["value"]
        e = render.parse_event({"type": "submission", "actions": {"text": None}, "value": value, "react_user_id": 1})
        self.assertEqual(e["text"], "")

    def test_confirm_view_carries_the_card_place(self):
        value = render.confirm_view("t", "x", "y", "approval_approve", "APR-1", "77", "901")["view"]["value"]
        e = render.parse_event({"type": "submission", "actions": {}, "value": value, "react_user_id": 42})
        self.assertEqual((e["kind"], e["channel"], e["message"], e["confirmed"]), ("click", "77", "901", True))

    def test_note_view_submission_is_ignored(self):
        view = render.note_view("이 버튼은 @minji만 누를 수 있어요")["view"]
        self.assertEqual(view["blocks"][0]["text"], "이 버튼은 @minji만 누를 수 있어요")
        e = render.parse_event({"type": "submission", "actions": {}, "value": view["value"], "react_user_id": 1})
        self.assertEqual(e, {"kind": "unsupported"})

    def test_text_payloads_split_lines_and_name_mentions(self):
        out = render.text_payloads("**오늘**\n\n- <@42> 견적서\n- 셋", name_of={"42": "@jun"}.get, per_message=2)
        self.assertEqual(len(out), 2)
        text, blocks = out[0]
        self.assertEqual(text, "오늘\n- @42 견적서")
        self.assertEqual(blocks[1]["inlines"][1], {"type": "mention", "text": "@jun", "ref": {"type": "kw", "value": 42}})

    def test_submit_modal_confirm_becomes_confirmed_click(self):
        value = render.confirm_view("t", "x", "y", "approval_approve", "APR-1")["view"]["value"]
        e = render.parse_event({"type": "submission", "actions": {}, "value": value, "message": self.MSG, "react_user_id": 42})
        self.assertEqual(e, {"kind": "click", "action_id": "approval_approve", "value": "APR-1", "confirmed": True,
                             "user": "42", "channel": "7", "message": "900"})

    def test_unknown_event(self):
        self.assertEqual(render.parse_event({"type": "whatever"}), {"kind": "unsupported"})
        self.assertIn("다른 메신저", render.UNSUPPORTED_NOTICE)


if __name__ == "__main__":
    unittest.main()
