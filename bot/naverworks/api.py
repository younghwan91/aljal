"""NAVER WORKS Bot API 2.0 client: the calls an adapter needs, over plain HTTPS (urllib).

No SDK: there is no maintained light official one, and the calls are five. Every call has a
timeout and bounded retries (network errors, 429, 5xx; a 401 once with a fresh token). The access
token is never logged or put in an error message.

Auth (service account, https://developers.worksmobile.com/kr/docs/auth-jwt): sign a JWT (RS256,
iss=client id, sub=service account, iat, exp<=iat+3600) with the account's private key and POST it to
https://auth.worksmobile.com/oauth2/v2.0/token (grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer,
client_id, client_secret, scope="bot bot.message"). The access token lives 1h or 24h (set in the
Developer Console); it is cached until shortly before it expires and then re-issued with a new JWT
(simpler than the refresh token, same result).

Calls (base https://www.worksapis.com/v1.0), scopes `bot` or `bot.message`:
  POST /bots/{botId}/users/{userId}/messages            body {"content": {...}} -> 201 {"messageId"}
  POST /bots/{botId}/channels/{channelId}/messages      same
  PUT  .../messages/{messageId}                         204; only button/list/flex templates, same
                                                        type as the original, within 24 h of sending
  GET  /bots/{botId}/attachments/{fileId}               302, Location is the file URL (no auto redirect)
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from .. import limits
from ..messenger import MAX_FILE_BYTES

log = logging.getLogger(__name__)

API_BASE = "https://www.worksapis.com/v1.0"
TOKEN_URL = "https://auth.worksmobile.com/oauth2/v2.0/token"
SCOPES = "bot bot.message"
JWT_BEARER = "urn:ietf:params:oauth:grant-type:jwt-bearer"
FILE_HOSTS = ("worksmobile.com", "worksapis.com", "naver.com", "navercorp.com", "line-scdn.net", "line.me")


class NaverWorksError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)   # lower-cased names
    body: bytes = b""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class UrllibTransport:
    """`request(method, url, headers, body, timeout, limit)` -> Response; never follows redirects."""

    def __init__(self):
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float,
                limit: int | None = None) -> Response:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310 (https only, checked)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()},
                                resp.read(limit + 1) if limit else resp.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b"")

    def stream(self, url: str, headers: dict, timeout: float, dest, limit: int) -> Response:
        """GET `url` into the file `dest` in chunks (limits.stream_to_file: ValueError past `limit`, no partial
        file left). Returns the status and headers; the body is in `dest`."""
        req = urllib.request.Request(url, headers=headers)  # noqa: S310 (https only, checked)
        got: dict = {}

        def open_url():
            try:
                resp = self._opener.open(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                raise NaverWorksError(f"file download: HTTP {e.code}", e.code) from None
            got.update(status=resp.status, headers={k.lower(): v for k, v in resp.headers.items()})
            return resp
        limits.stream_to_file(open_url, dest, limit)
        return Response(got.get("status", 200), got.get("headers", {}))


def _https(url: str) -> str:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise NaverWorksError("refusing a non-https URL")
    return url


class NaverWorksAPI:
    def __init__(self, *, bot_id: str | int, client_id: str, client_secret: str, service_account: str,
                 private_key: str, scopes: str = SCOPES, transport=None, timeout: float = 15.0,
                 retries: int = 3, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, api_base: str = API_BASE,
                 token_url: str = TOKEN_URL):
        self.bot_id = str(bot_id)
        self._client_id, self._client_secret = client_id, client_secret
        self._service_account, self._private_key, self._scopes = service_account, private_key, scopes
        self._http = transport or UrllibTransport()
        self._timeout, self._retries, self._clock, self._sleep = timeout, max(1, retries), clock, sleep
        self._base, self._token_url = api_base.rstrip("/"), token_url
        self._token, self._expires_at = "", 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ token

    def _assertion(self, now: float) -> str:
        import jwt  # PyJWT[crypto]; imported lazily so the module loads without it
        claims = {"iss": self._client_id, "sub": self._service_account, "iat": int(now), "exp": int(now) + 3600}
        return jwt.encode(claims, self._private_key, algorithm="RS256")

    def token(self, force: bool = False) -> str:
        with self._lock:
            now = self._clock()
            if self._token and not force and now < self._expires_at:
                return self._token
            form = urllib.parse.urlencode({
                "assertion": self._assertion(now), "grant_type": JWT_BEARER, "client_id": self._client_id,
                "client_secret": self._client_secret, "scope": self._scopes}).encode()
            resp = self._send("POST", self._token_url, {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
                              form)
            if resp.status != 200:
                raise NaverWorksError(f"token request failed: HTTP {resp.status}", resp.status)
            try:
                data = json.loads(resp.body)
                token, ttl = data["access_token"], int(data.get("expires_in") or 3600)
            except (ValueError, KeyError, TypeError) as e:
                raise NaverWorksError("token response was not understood") from e
            self._token, self._expires_at = token, now + max(ttl - 60, 0)   # renew a minute early
            return token

    # ------------------------------------------------------------------ transport with retries

    def _send(self, method, url, headers, body=None, limit=None) -> Response:
        _https(url)
        last: Exception | None = None
        resp = Response(0)
        for attempt in range(self._retries):
            if attempt:
                self._sleep(min(0.5 * 2 ** (attempt - 1), 8.0))
            try:
                resp = self._http.request(method, url, headers, body, self._timeout, limit)
            except (OSError, TimeoutError) as e:
                last = e
                log.warning("naverworks %s failed (%s), attempt %d", method, type(e).__name__, attempt + 1)
                continue
            if resp.status == 429 or resp.status >= 500:
                retry_after = resp.headers.get("retry-after", "")
                if retry_after.isdigit() and attempt + 1 < self._retries:
                    self._sleep(min(int(retry_after), 30))
                last = NaverWorksError(f"HTTP {resp.status}", resp.status)
                continue
            return resp
        if resp.status:
            return resp
        raise NaverWorksError(f"network error: {type(last).__name__}") from last

    def _call(self, method: str, path: str, body: dict | None = None) -> Response:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        for refreshed in (False, True):
            headers = {"Authorization": f"Bearer {self.token(force=refreshed)}", "Content-Type": "application/json"}
            resp = self._send(method, f"{self._base}{path}", headers, data)
            if resp.status != 401:
                break
        if resp.status >= 400:
            raise NaverWorksError(f"{method} {path.split('/messages')[0].split('/attachments')[0]}: HTTP {resp.status}"
                                  f" {resp.body[:200].decode('utf-8', 'replace')}", resp.status)
        return resp

    # ------------------------------------------------------------------ messages

    def send_to_user(self, user_id: str, content: dict) -> str:
        """POST a message to a person; returns messageId."""
        r = self._call("POST", f"/bots/{self.bot_id}/users/{_q(user_id)}/messages", {"content": content})
        return json.loads(r.body).get("messageId", "")

    def send_to_channel(self, channel_id: str, content: dict) -> str:
        r = self._call("POST", f"/bots/{self.bot_id}/channels/{_q(channel_id)}/messages", {"content": content})
        return json.loads(r.body).get("messageId", "")

    def update_user_message(self, user_id: str, message_id: str, content: dict) -> None:
        self._call("PUT", f"/bots/{self.bot_id}/users/{_q(user_id)}/messages/{_q(message_id)}", {"content": content})

    def update_channel_message(self, channel_id: str, message_id: str, content: dict) -> None:
        self._call("PUT", f"/bots/{self.bot_id}/channels/{_q(channel_id)}/messages/{_q(message_id)}",
                   {"content": content})

    # ------------------------------------------------------------------ files

    def _file_url(self, file_id: str) -> tuple[str, dict]:
        """The file's own URL (the API answers 302 with it in Location) and the headers to fetch it with:
        the token only for NAVER hosts."""
        resp = self._call_raw_get(f"/bots/{self.bot_id}/attachments/{_q(file_id)}")
        if resp.status not in (301, 302, 303, 307, 308) or not resp.headers.get("location"):
            raise NaverWorksError(f"attachment: unexpected HTTP {resp.status}", resp.status)
        url = urllib.parse.urljoin(self._base + "/", resp.headers["location"])
        host = (urllib.parse.urlsplit(_https(url)).hostname or "").lower()
        headers = {}
        if any(host == h or host.endswith("." + h) for h in FILE_HOSTS[:3]):
            headers["Authorization"] = f"Bearer {self.token()}"
        return url, headers

    def download_to(self, file_id: str, dest, limit: int = MAX_FILE_BYTES) -> tuple[str, str]:
        """Stream an inbound file to `dest` (never whole in memory); returns (content type, file name)."""
        url, headers = self._file_url(file_id)
        got = self._http.stream(url, headers, self._timeout * 4, dest, limit)
        if got.status != 200:
            raise NaverWorksError(f"file download: HTTP {got.status}", got.status)
        return got.headers.get("content-type", "").split(";")[0], _filename(got.headers)

    def download(self, file_id: str, limit: int = MAX_FILE_BYTES) -> tuple[bytes, str, str]:
        """(bytes, content type, file name) of an inbound image/file, in memory (see download_to)."""
        url, headers = self._file_url(file_id)
        got = self._send("GET", url, headers, None, limit)
        if got.status != 200:
            raise NaverWorksError(f"file download: HTTP {got.status}", got.status)
        if len(got.body) > limit:
            raise NaverWorksError(f"file is larger than {limit // (1024 * 1024)} MB")
        return got.body, got.headers.get("content-type", "").split(";")[0], _filename(got.headers)

    def _call_raw_get(self, path: str) -> Response:
        for refreshed in (False, True):
            resp = self._send("GET", f"{self._base}{path}", {"Authorization": f"Bearer {self.token(force=refreshed)}"})
            if resp.status != 401:
                break
        return resp


def _q(part: str) -> str:
    return urllib.parse.quote(str(part), safe="")


def _filename(headers: dict) -> str:
    """The name in Content-Disposition (`filename*=UTF-8''...` or `filename="..."`), else ''."""
    cd = headers.get("content-disposition", "")
    for piece in cd.split(";"):
        key, _, value = piece.strip().partition("=")
        value = value.strip().strip('"')
        if key.lower() == "filename*" and "''" in value:
            return urllib.parse.unquote(value.split("''", 1)[1])
        if key.lower() == "filename":
            return urllib.parse.unquote(value)
    return ""
