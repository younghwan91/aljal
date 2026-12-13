"""Small client for the KakaoWork Web API (blocking, stdlib only).

Docs: https://docs.kakaoi.ai/kakao_work/webapireference/commonguide/
  - base URL https://api.kakaowork.com/v1/, header `Authorization: Bearer {App Key}`
  - failures come back as HTTP 200 with `success: false` and `error.code`, except HTTP 429 (header `retry-after`, seconds)
  - the limit is per workspace and per minute (the docs' example shows 200/min)
The App Key is never logged and never part of repr or an error message.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

log = logging.getLogger(__name__)

BASE_URL = "https://api.kakaowork.com/v1/"
MAX_TEXT = 10_000          # messages.send / messages.update text limit (messages docs)
RETRY_AFTER_CAP = 30.0     # never sleep longer than this on a 429


class KakaoWorkError(Exception):
    def __init__(self, code: str, message: str = "", status: int = 200):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message
        self.status = status


# (method, url, headers, body bytes or None, timeout) -> (status, response headers, body bytes)
Transport = Callable[[str, str, dict, "bytes | None", float], "tuple[int, dict, bytes]"]


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https base URL)
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read()


class KakaoWork:
    def __init__(self, app_key: str, base_url: str = BASE_URL, timeout: float = 10.0, retries: int = 3,
                 transport: Transport = urllib_transport, sleep: Callable[[float], None] = time.sleep):
        if not app_key:
            raise ValueError("KAKAOWORK_APP_KEY is empty")
        self._app_key = app_key
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self.timeout = timeout
        self.retries = retries           # extra attempts after the first
        self._transport = transport
        self._sleep = sleep
        self._users: dict[str, str] = {}
        self._dms: dict[str, str] = {}

    def __repr__(self) -> str:
        return f"KakaoWork(base_url={self.base_url!r})"

    # ------------------------------------------------------------------ transport with retries

    def call(self, method: str, name: str, body: dict | None = None, params: dict | None = None) -> dict:
        """One API call, e.g. call("POST", "messages.send", {...}); returns the response JSON or raises KakaoWorkError.
        Retries on network errors, HTTP 5xx, HTTP 429 (after `retry-after`) and `internal_server_error`."""
        url = self.base_url + name + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"Authorization": f"Bearer {self._app_key}"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        last: KakaoWorkError | None = None
        for attempt in range(self.retries + 1):
            delay = min(2.0 ** attempt * 0.5, 8.0)
            try:
                status, rheaders, raw = self._transport(method, url, headers, data, self.timeout)
            except (OSError, TimeoutError) as e:
                last = KakaoWorkError("network_error", type(e).__name__, 0)
            else:
                if status == 429:
                    try:
                        delay = min(float(rheaders.get("retry-after", delay)), RETRY_AFTER_CAP)
                    except ValueError:
                        pass
                    last = KakaoWorkError("rate_limited", "", 429)
                elif status >= 500:
                    last = KakaoWorkError("server_error", "", status)
                else:
                    try:
                        out = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        raise KakaoWorkError("bad_response", "not JSON", status) from None
                    if out.get("success") is False:
                        err = out.get("error") or {}
                        last = KakaoWorkError(err.get("code", "unknown"), err.get("message", ""), status)
                        if last.code != "internal_server_error":
                            raise last
                    elif status >= 400:
                        raise KakaoWorkError("http_error", "", status)
                    else:
                        return out
            if attempt < self.retries:
                log.warning("kakaowork %s failed (%s); retry %d", name, last.code, attempt + 1)
                self._sleep(delay)
        raise last  # type: ignore[misc]

    # ------------------------------------------------------------------ calls an adapter needs

    def find_user_by_email(self, email: str) -> str:
        """The KakaoWork user id (string) of a member, by the email they signed up with.
        https://docs.kakaoi.ai/kakao_work/webapireference/users/ (users.find_by_email; error `user_not_found`)"""
        key = email.strip().lower()
        if key not in self._users:
            out = self.call("GET", "users.find_by_email", params={"email": email.strip()})
            self._users[key] = str(out["user"]["id"])
        return self._users[key]

    def open_dm(self, user_id: str) -> str:
        """The 1:1 conversation id with a member (an existing room is returned as is).
        https://docs.kakaoi.ai/kakao_work/webapireference/conversations/ (conversations.open; user_id is an integer)"""
        user_id = str(user_id)
        if user_id not in self._dms:
            out = self.call("POST", "conversations.open", {"user_id": _int(user_id)})
            self._dms[user_id] = str(out["conversation"]["id"])
        return self._dms[user_id]

    def send(self, conversation_id: str, text: str, blocks: list | None = None) -> tuple[str, str]:
        """messages.send -> (conversation id, message id). `text` is the fallback shown when blocks cannot render.
        https://docs.kakaoi.ai/kakao_work/webapireference/messages/"""
        body: dict = {"conversation_id": _int(conversation_id), "text": text[:MAX_TEXT]}
        if blocks:
            body["blocks"] = blocks
        msg = self.call("POST", "messages.send", body)["message"]
        return str(msg["conversation_id"]), str(msg["id"])

    def send_dm(self, user_id: str, text: str, blocks: list | None = None) -> tuple[str, str]:
        return self.send(self.open_dm(user_id), text, blocks)

    def update(self, conversation_id: str, message_id: str, text: str, blocks: list | None = None) -> None:
        """messages.update: only messages this bot sent can be edited (else `forbidden`)."""
        body: dict = {"conversation_id": _int(conversation_id), "message_id": _int(message_id), "text": text[:MAX_TEXT]}
        if blocks:
            body["blocks"] = blocks
        self.call("POST", "messages.update", body)

    def jwks(self) -> list[dict]:
        """The public keys (RFC 7517 JWKs) KakaoWork signs callback JWTs with. https://docs.kakaoi.ai/kakao_work/webapireference/auth/"""
        return list(self.call("GET", "auth.jwks").get("keys", []))


def _int(v) -> int | str:
    """The API documents ids as integers in requests; ids come back as strings."""
    s = str(v)
    return int(s) if s.isdigit() else s
