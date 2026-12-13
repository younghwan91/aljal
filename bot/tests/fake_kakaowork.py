"""A fake KakaoWork Web API behind the real client (bot/kakaowork/api.py): it answers like the service and keeps
what was sent, so tests see blocks, conversations and edits."""
import json
import urllib.parse

from bot.kakaowork.api import KakaoWork


class FakeKakaoWorkAPI:
    """The transport KakaoWork(transport=...) calls. DM rooms are `9<user id>`; message ids count up."""

    def __init__(self, users: dict[str, str] | None = None):
        self.users = users or {}           # email -> user id
        self.calls: list[tuple[str, dict]] = []
        self.messages: list[dict] = []     # what messages.send got, plus the id it was given
        self.n = 1000

    def __call__(self, method, url, headers, body, timeout):
        assert headers["Authorization"] == "Bearer KW-KEY"
        parsed = urllib.parse.urlparse(url)
        name = parsed.path.rsplit("/", 1)[-1]
        params = json.loads(body) if body else dict(urllib.parse.parse_qsl(parsed.query))
        self.calls.append((name, params))
        if name == "conversations.open":
            return self._ok(conversation={"id": f"9{params['user_id']}", "type": "dm"})
        if name == "messages.send":
            self.n += 1
            self.messages.append({**params, "id": self.n})
            return self._ok(message={"id": self.n, "conversation_id": params["conversation_id"], "text": params["text"]})
        if name == "messages.update":
            return self._ok()
        if name == "users.find_by_email":
            uid = self.users.get(params["email"])
            if uid is None:
                return 200, {}, json.dumps({"success": False, "error": {"code": "user_not_found"}}).encode()
            return self._ok(user={"id": uid})
        if name == "auth.jwks":
            return self._ok(keys=[])
        raise AssertionError(f"unexpected call {name}")

    @staticmethod
    def _ok(**kw):
        return 200, {}, json.dumps({"success": True, **kw}).encode()

    def named(self, name):
        return [p for n, p in self.calls if n == name]

    def sent_to(self, user_id):
        """Messages sent in the DM room of `user_id`."""
        return [m for m in self.messages if str(m["conversation_id"]) == f"9{user_id}"]

    def client(self) -> KakaoWork:
        return KakaoWork("KW-KEY", transport=self, sleep=lambda s: None)


def texts(message: dict) -> str:
    """All the text of a sent message's blocks, one line each."""
    return "\n".join(b.get("text", "") for b in message.get("blocks", []) if b.get("type") == "text")


def buttons(message: dict) -> list[dict]:
    return [e for b in message.get("blocks", []) if b.get("type") == "action" for e in b["elements"]]


def button(message: dict, label: str) -> dict:
    return next(b for b in buttons(message) if b["text"] == label)


def submit_action(user, b: dict, conversation, message_id) -> dict:
    """What KakaoWork posts to the Callback URL for a submit_action button."""
    return {"type": "submit_action", "action_time": "2026-12-14T09:00:00Z", "react_user_id": int(user),
            "action_name": b["action"]["name"], "value": b["action"]["value"],
            "message": {"id": int(message_id), "conversation_id": int(conversation), "text": "", "blocks": []}}


def request_modal(user, b: dict, conversation, message_id) -> dict:
    """What KakaoWork posts to the Request URL for a call_modal button."""
    return {"type": "request_modal", "action_time": "2026-12-14T09:00:00Z", "react_user_id": int(user),
            "value": b["action"]["value"],
            "message": {"id": int(message_id), "conversation_id": int(conversation), "text": "", "blocks": []}}


def submit_modal(user, view: dict, text: str | None = None) -> dict:
    """What KakaoWork posts to the Callback URL when a modal is submitted."""
    return {"type": "submission", "action_time": "2026-12-14T09:00:01Z", "react_user_id": int(user),
            "value": view["value"], "actions": {"text": text} if text is not None else {}}
