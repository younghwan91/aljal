import json
import unittest

from bot.kakaowork.api import KakaoWork, KakaoWorkError


class Fake:
    """Scripted transport: a list of (status, headers, body) answers, and the requests it saw."""
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, json.loads(body) if body else None, timeout))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        status, headers_, out = a
        return status, headers_, json.dumps(out).encode()


def ok(**kw):
    return 200, {}, {"success": True, **kw}


def client(*answers):
    t = Fake(*answers)
    sleeps = []
    return KakaoWork("KEY123", transport=t, sleep=sleeps.append), t, sleeps


class ApiTest(unittest.TestCase):
    def test_find_user_by_email_and_cache(self):
        c, t, _ = client(ok(user={"id": "42", "name": "민지"}))
        self.assertEqual(c.find_user_by_email("Minji@x.kr"), "42")
        self.assertEqual(c.find_user_by_email("minji@x.kr"), "42")
        self.assertEqual(len(t.calls), 1)
        method, url, headers, body, timeout = t.calls[0]
        self.assertEqual((method, url), ("GET", "https://api.kakaowork.com/v1/users.find_by_email?email=Minji%40x.kr"))
        self.assertEqual(headers["Authorization"], "Bearer KEY123")
        self.assertIsNone(body)
        self.assertGreater(timeout, 0)

    def test_open_dm_then_send_with_integer_ids(self):
        c, t, _ = client(ok(conversation={"id": "7", "type": "dm"}),
                         ok(message={"id": "900", "conversation_id": "7"}))
        self.assertEqual(c.send_dm("42", "안녕", [{"type": "divider"}]), ("7", "900"))
        self.assertEqual(t.calls[0][3], {"user_id": 42})
        self.assertEqual(t.calls[1][1], "https://api.kakaowork.com/v1/messages.send")
        self.assertEqual(t.calls[1][3], {"conversation_id": 7, "text": "안녕", "blocks": [{"type": "divider"}]})
        self.assertEqual(t.calls[1][2]["Content-Type"], "application/json")

    def test_update(self):
        c, t, _ = client(ok(message={"id": "900"}))
        c.update("7", "900", "끝", [{"type": "divider"}])
        self.assertEqual(t.calls[0][3], {"conversation_id": 7, "message_id": 900, "text": "끝", "blocks": [{"type": "divider"}]})

    def test_text_cut_to_limit(self):
        c, t, _ = client(ok(message={"id": "1", "conversation_id": "7"}))
        c.send("7", "가" * 20000)
        self.assertEqual(len(t.calls[0][3]["text"]), 10000)

    def test_jwks(self):
        c, _, _ = client(ok(keys=[{"kid": "k1"}]))
        self.assertEqual(c.jwks(), [{"kid": "k1"}])

    def test_error_code_raises_without_retry(self):
        c, t, _ = client((200, {}, {"success": False, "error": {"code": "user_not_found", "message": "no"}}))
        with self.assertRaises(KakaoWorkError) as cm:
            c.find_user_by_email("a@b.c")
        self.assertEqual(cm.exception.code, "user_not_found")
        self.assertEqual(len(t.calls), 1)

    def test_429_waits_retry_after_then_succeeds(self):
        c, t, sleeps = client((429, {"retry-after": "3"}, {}), ok(message={"id": "1", "conversation_id": "7"}))
        c.send("7", "x")
        self.assertEqual(sleeps, [3.0])
        self.assertEqual(len(t.calls), 2)

    def test_retries_5xx_network_and_internal_error_then_gives_up(self):
        c, t, sleeps = client((502, {}, {}), TimeoutError(),
                              (200, {}, {"success": False, "error": {"code": "internal_server_error"}}),
                              (503, {}, {}))
        with self.assertRaises(KakaoWorkError) as cm:
            c.send("7", "x")
        self.assertEqual(len(t.calls), 4)      # first try + 3 retries
        self.assertEqual(len(sleeps), 3)
        self.assertEqual(cm.exception.code, "server_error")

    def test_key_never_in_repr_or_errors(self):
        c, _, _ = client((200, {}, {"success": False, "error": {"code": "invalid_authentication", "message": "bad"}}))
        self.assertNotIn("KEY123", repr(c))
        with self.assertRaises(KakaoWorkError) as cm:
            c.jwks()
        self.assertNotIn("KEY123", str(cm.exception))

    def test_empty_key_refused(self):
        with self.assertRaises(ValueError):
            KakaoWork("")


if __name__ == "__main__":
    unittest.main()
