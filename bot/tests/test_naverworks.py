"""NAVER WORKS client layer: no network, generated keys. Payloads follow the official docs."""
import base64
import hashlib
import hmac
import json
import unittest
import tempfile
import urllib.parse
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from bot import cards
from bot.messenger import Button, Card, Confirm, Form
from bot.naverworks import api, render, verify

SECRET = "bot-secret-value"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
PUBLIC = KEY.public_key()


class Callbacks(unittest.TestCase):
    BODY = json.dumps({"type": "message", "source": {"userId": "u1", "domainId": 40029600},
                       "issuedTime": "2022-01-04T05:16:05.716Z",
                       "content": {"type": "text", "text": "hello"}}, ensure_ascii=False).encode()

    def test_signature_roundtrip(self):
        expected = base64.b64encode(hmac.new(SECRET.encode(), self.BODY, hashlib.sha256).digest()).decode()
        self.assertEqual(verify.sign(self.BODY, SECRET), expected)
        self.assertTrue(verify.verify_signature(self.BODY, verify.sign(self.BODY, SECRET), SECRET))

    def test_rejects_wrong_secret_body_and_empty(self):
        sig = verify.sign(self.BODY, SECRET)
        self.assertFalse(verify.verify_signature(self.BODY, sig, "other"))
        self.assertFalse(verify.verify_signature(self.BODY + b" ", sig, SECRET))
        self.assertFalse(verify.verify_signature(self.BODY, "", SECRET))
        self.assertFalse(verify.verify_signature(self.BODY, sig, ""))

    def test_request_headers_case_insensitive_and_bot_id(self):
        h = {"x-works-signature": verify.sign(self.BODY, SECRET), "X-Works-BotId": "2000001"}
        self.assertTrue(verify.verify_request(h, self.BODY, SECRET, bot_id=2000001))
        self.assertFalse(verify.verify_request(h, self.BODY, SECRET, bot_id=9))
        self.assertFalse(verify.verify_request({}, self.BODY, SECRET))


class Parse(unittest.TestCase):
    SRC = {"userId": "c72af563-0f21-4736-11e4-045237113344", "channelId": "12345", "domainId": 40029600}
    DM = {"userId": "c72af563-0f21-4736-11e4-045237113344", "domainId": 40029600}
    T = "2022-01-04T05:16:05.716Z"

    def ev(self, source, content=None, **kw):
        return render.parse_event({"type": "message", "source": source, "issuedTime": self.T, "content": content, **kw})

    def test_text_in_group_and_dm(self):
        g = self.ev(self.SRC, {"type": "text", "text": "hello"})
        self.assertEqual((g["kind"], g["text"], g["channel"], g["is_dm"], g["addressed"]), ("message", "hello", "12345", False, False))
        self.assertEqual(g["id"], f"{self.T}:{self.SRC['userId']}")
        self.assertEqual(g["time"], 1641273365.716)
        d = self.ev(self.DM, {"type": "text", "text": "hi"})
        self.assertEqual((d["channel"], d["is_dm"], d["addressed"]), ("user:" + self.DM["userId"], True, True))
        self.assertEqual(render.split_channel(d["channel"]), ("user", self.DM["userId"]))
        self.assertEqual(render.split_channel("12345"), ("channel", "12345"))

    def test_image_file_audio_video(self):
        fid = "WAAAQPwBexX2HnseNvvM9Zyhvp2kIRF3Ul7L7/aMVti8="
        for t, mime in (("image", "image/*"), ("file", ""), ("audio", "audio/*"), ("video", "video/*")):
            m = self.ev(self.DM, {"type": t, "fileId": fid})
            self.assertEqual(m["files"], [{"id": fid, "name": "", "mimetype": mime, "filetype": ""}])
            self.assertEqual(m["text"], "")

    def test_postback_event(self):
        data = render.payload("aljal", "k1", cards.APPROVAL_APPROVE, "APR-0003")
        c = render.parse_event({"type": "postback", "source": self.SRC, "issuedTime": self.T, "data": data})
        self.assertEqual((c["kind"], c["step"], c["card"], c["action_id"], c["value"], c["channel"]),
                         ("click", "click", "k1", cards.APPROVAL_APPROVE, "APR-0003", "12345"))

    def test_message_action_postback_is_a_click(self):
        data = render.payload("aljal-yes", "k2", "a", "x:y")
        c = self.ev(self.DM, {"type": "text", "text": "승인", "postback": data})
        self.assertEqual((c["kind"], c["step"], c["card"], c["action_id"], c["value"]), ("click", "yes", "k2", "a", "x:y"))
        with self.assertRaises(ValueError):
            render.payload("aljal", "k", "a", "x" * 1000)

    def test_ignored(self):
        self.assertIsNone(self.ev(self.DM, {"type": "text", "text": "start", "postback": "start"}))
        self.assertIsNone(self.ev(self.DM, {"type": "sticker", "packageId": "1", "stickerId": "1"}))
        self.assertIsNone(self.ev(self.DM, {"type": "location", "address": "x", "latitude": 1, "longitude": 2}))
        self.assertIsNone(render.parse_event({"type": "joined", "source": self.SRC}))
        self.assertIsNone(render.parse_event({"type": "postback", "source": self.SRC, "data": "action=buy"}))
        self.assertIsNone(render.parse_event({"type": "message", "source": {}, "content": {"type": "text", "text": "x"}}))


class Render(unittest.TestCase):
    CARD = Card(text="품의", title="**APR-0003** 노트북", lines=("> 금액 `1,200,000원`", "요청 <@u1>"),
                buttons=(Button("승인", cards.APPROVAL_APPROVE, "APR-0003", "primary", Confirm("승인", "승인할까요?", "승인")),
                         Button("반려", cards.APPROVAL_REJECT, "APR-0003", "danger")), footer="")

    def test_card_with_buttons_is_button_template(self):
        c = render.render_card(self.CARD, key="k1")
        self.assertEqual(c["type"], "button_template")
        self.assertEqual(c["contentText"], 'APR-0003 노트북\n| 금액 1,200,000원\n요청 <m userId="u1">')
        self.assertEqual(c["actions"][0], {"type": "message", "label": "승인", "postback": "aljal-ask:k1:" + cards.APPROVAL_APPROVE + ":APR-0003"})
        self.assertEqual(c["actions"][1]["postback"], "aljal:k1:" + cards.APPROVAL_REJECT + ":APR-0003")

    def test_document_text_calls_nobody(self):
        self.assertEqual(render.to_works('<m userId="all"> 상호 <@u1>'), '＜m userId="all"> 상호 <m userId="u1">')

    def test_button_label_and_count_limits(self):
        many = Card("t", "t", buttons=tuple(Button("가" * 30, "x", str(i)) for i in range(12)))
        c = render.render_card(many)
        self.assertEqual(len(c["actions"]), 10)
        self.assertEqual(len(c["actions"][0]["label"]), 20)

    def test_no_buttons_text_unless_editable(self):
        done = self.CARD.closed("승인됨 — @jun")
        self.assertEqual(render.render_card(done)["type"], "text")
        t = render.render_card(done, editable=True, record_id="APR-0003")
        self.assertEqual(t["type"], "button_template")
        self.assertEqual(t["actions"], [{"type": "copy", "label": "ID 복사", "copyText": "APR-0003"}])
        self.assertTrue(t["contentText"].endswith("승인됨 — @jun"))

    def test_long_text_clipped(self):
        c = render.render_card(Card("t", "x" * 5000))
        self.assertEqual(len(c["text"]), 2000)

    def test_confirm_step_roundtrip(self):
        c = render.render_confirm(self.CARD.buttons[0], key="k9")
        self.assertEqual([a["label"] for a in c["actions"]], ["승인", "취소"])
        steps = [render.parse_payload(a["postback"])[0] for a in c["actions"]]
        self.assertEqual(steps, ["yes", "no"])
        self.assertEqual({render.parse_payload(a["postback"])[1] for a in c["actions"]}, {"k9"})

    def test_form_is_a_question(self):
        f = Form(cards.VIEW_APPROVAL_REJECT, "왜 반려하나요?", "APR-0003 반려 사유", "예: 예산 초과", {"id": "APR-0003"})
        c = render.render_form(f)
        self.assertEqual(c["type"], "text")
        self.assertIn("APR-0003 반려 사유", c["text"])
        self.assertIn("예: 예산 초과", c["text"])


class FakeTransport:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def request(self, method, url, headers, body, timeout, limit=None):
        self.calls.append((method, url, dict(headers), body, timeout))
        out = self.handler(method, url, headers, body)
        if isinstance(out, Exception):
            raise out
        return out

    def stream(self, url, headers, timeout, dest, limit):
        out = self.request("GET", url, headers, None, timeout)
        if len(out.body) > limit:
            raise ValueError("too large")
        Path(dest).write_bytes(out.body)
        return api.Response(out.status, out.headers)


class Clock:
    def __init__(self):
        self.t = 1_700_000_000.0

    def __call__(self):
        return self.t


def token_resp(ttl="86400", tok="tok-1"):
    return api.Response(200, {}, json.dumps({"access_token": tok, "refresh_token": "r", "scope": "bot bot.message",
                                             "token_type": "Bearer", "expires_in": ttl}).encode())


def make(handler, clock=None):
    t = FakeTransport(handler)
    sleeps = []
    a = api.NaverWorksAPI(bot_id=2000001, client_id="cid", client_secret="csec", service_account="sa@example.com",
                          private_key=PRIVATE_PEM, transport=t, clock=clock or Clock(), sleep=sleeps.append)
    return a, t, sleeps


class Client(unittest.TestCase):
    def test_token_request_is_a_signed_rs256_jwt_and_cached(self):
        clock = Clock()
        a, t, _ = make(lambda m, u, h, b: token_resp("3600") if "auth.worksmobile" in u else api.Response(201, {}, b'{"messageId":"m1"}'), clock)
        self.assertEqual(a.send_to_user("u/1", {"type": "text", "text": "hi"}), "m1")
        a.send_to_channel("ch", {"type": "text", "text": "hi"})
        tokens = [c for c in t.calls if "auth.worksmobile" in c[1]]
        self.assertEqual(len(tokens), 1)
        form = urllib.parse.parse_qs(tokens[0][3].decode())
        self.assertEqual(form["grant_type"], [api.JWT_BEARER])
        self.assertEqual(form["scope"], ["bot bot.message"])
        self.assertEqual((form["client_id"], form["client_secret"]), (["cid"], ["csec"]))
        claims = jwt.decode(form["assertion"][0], PUBLIC, algorithms=["RS256"], options={"verify_exp": False})
        self.assertEqual((claims["iss"], claims["sub"]), ("cid", "sa@example.com"))
        self.assertEqual(claims["exp"] - claims["iat"], 3600)
        self.assertEqual(jwt.get_unverified_header(form["assertion"][0])["alg"], "RS256")
        send = t.calls[1]
        self.assertEqual(send[1], "https://www.worksapis.com/v1.0/bots/2000001/users/u%2F1/messages")
        self.assertEqual(send[2]["Authorization"], "Bearer tok-1")
        self.assertEqual(json.loads(send[3]), {"content": {"type": "text", "text": "hi"}})
        self.assertEqual(send[4], 15.0)
        clock.t += 3600 - 59              # inside the one-minute margin: renewed
        a.send_to_user("u", {"type": "text", "text": "x"})
        self.assertEqual(len([c for c in t.calls if "auth.worksmobile" in c[1]]), 2)

    def test_update_calls(self):
        a, t, _ = make(lambda m, u, h, b: token_resp() if "auth." in u else api.Response(204))
        a.update_user_message("u", "mid", {"type": "button_template"})
        a.update_channel_message("c", "mid", {"type": "button_template"})
        self.assertEqual([(c[0], c[1].split("/bots/")[1]) for c in t.calls[1:]],
                         [("PUT", "2000001/users/u/messages/mid"), ("PUT", "2000001/channels/c/messages/mid")])

    def test_retry_5xx_then_ok_and_bounded(self):
        n = []

        def h(m, u, hd, b):
            if "auth." in u:
                return token_resp()
            n.append(1)
            return api.Response(503) if len(n) < 3 else api.Response(201, {}, b'{"messageId":"m"}')
        a, _, sleeps = make(h)
        self.assertEqual(a.send_to_user("u", {}), "m")
        self.assertEqual((len(n), len(sleeps)), (3, 2))
        always = make(lambda m, u, hd, b: token_resp() if "auth." in u else api.Response(500, {}, b"boom"))[0]
        with self.assertRaises(api.NaverWorksError) as cm:
            always.send_to_user("u", {})
        self.assertEqual(cm.exception.status, 500)

    def test_network_error_bounded(self):
        a, t, _ = make(lambda m, u, h, b: token_resp() if "auth." in u else OSError("down"))
        with self.assertRaises(api.NaverWorksError):
            a.send_to_user("u", {})
        self.assertEqual(len(t.calls), 1 + 3)

    def test_401_refreshes_token_once(self):
        seen = []

        def h(m, u, hd, b):
            if "auth." in u:
                return token_resp(tok=f"t{len(seen)}")
            seen.append(hd["Authorization"])
            return api.Response(401) if len(seen) == 1 else api.Response(201, {}, b'{"messageId":"m"}')
        a, _, _ = make(h)
        self.assertEqual(a.send_to_user("u", {}), "m")
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0], seen[1])

    def test_4xx_error_has_no_token(self):
        a, _, _ = make(lambda m, u, h, b: token_resp(tok="SECRET-TOKEN") if "auth." in u else api.Response(400, {}, b'{"code":"INVALID"}'))
        with self.assertRaises(api.NaverWorksError) as cm:
            a.send_to_user("u", {})
        self.assertNotIn("SECRET-TOKEN", str(cm.exception))

    def test_token_failure(self):
        a, _, _ = make(lambda m, u, h, b: api.Response(400, {}, b'{"error":"invalid_grant"}'))
        with self.assertRaises(api.NaverWorksError):
            a.send_to_user("u", {})

    def test_download_follows_location_manually(self):
        def h(m, u, hd, b):
            if "auth." in u:
                return token_resp()
            if "/attachments/" in u:
                return api.Response(302, {"location": "https://storage.worksmobile.com/f/abc"})
            return api.Response(200, {"content-type": "image/png; x=y",
                                      "content-disposition": "attachment; filename*=UTF-8''%EC%98%81%EC%88%98%EC%A6%9D.png"}, b"PNG")
        a, t, _ = make(h)
        self.assertEqual(a.download("a/b="), (b"PNG", "image/png", "영수증.png"))
        self.assertIn("/attachments/a%2Fb%3D", t.calls[1][1])
        self.assertEqual(t.calls[2][2]["Authorization"], "Bearer tok-1")

    def test_download_foreign_host_gets_no_token_and_refuses_http_and_oversize(self):
        def h(loc, size=3):
            return lambda m, u, hd, b: token_resp() if "auth." in u else (
                api.Response(302, {"location": loc}) if "/attachments/" in u else api.Response(200, {}, b"x" * size))
        a, t, _ = make(h("https://cdn.example.org/f"))
        a.download("f")
        self.assertNotIn("Authorization", t.calls[2][2])
        with self.assertRaises(api.NaverWorksError):
            make(h("http://cdn.example.org/f"))[0].download("f")
        with self.assertRaises(api.NaverWorksError):
            make(h("https://cdn.example.org/f", 10))[0].download("f", limit=5)

    def test_download_without_redirect_fails(self):
        a, _, _ = make(lambda m, u, h, b: token_resp() if "auth." in u else api.Response(200, {}, b"x"))
        with self.assertRaises(api.NaverWorksError):
            a.download("f")

    def test_download_to_streams_to_a_file_with_name_and_type(self):
        def h(m, u, hd, b):
            if "auth." in u:
                return token_resp()
            if "/attachments/" in u:
                return api.Response(302, {"location": "https://storage.worksmobile.com/f/abc"})
            return api.Response(200, {"content-type": "text/plain", "content-disposition": 'attachment; filename="a.txt"'},
                                b"hello")
        a, t, _ = make(h)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "f"
            self.assertEqual(a.download_to("f1", dest, 100), ("text/plain", "a.txt"))
            self.assertEqual(dest.read_bytes(), b"hello")
            self.assertEqual(t.calls[-1][2]["Authorization"], "Bearer tok-1")
            with self.assertRaises(ValueError):
                a.download_to("f1", Path(tmp) / "g", 3)


if __name__ == "__main__":
    unittest.main()
