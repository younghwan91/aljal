"""Outbound: the Bot Framework REST connector calls an adapter needs, and the tokens for them.

Docs this follows:
  connector auth, token request   https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-authentication
  send / update activity          https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-send-and-receive-messages
                                  (POST {serviceUrl}v3/conversations/{id}/activities[/{replyTo}], PUT .../activities/{id})
  proactive 1:1 conversation      https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/conversations/send-proactive-messages
                                  (POST {serviceUrl}v3/conversations with bot, members, tenantId)
  file download + file token      https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/bots-filesv4
                                  ("Authenticate bot file requests")
  certificate client assertion    https://learn.microsoft.com/en-us/entra/identity-platform/certificate-credentials
  managed identity endpoints      https://learn.microsoft.com/en-us/entra/identity/managed-identities-azure-resources/how-to-use-vm-token
                                  https://learn.microsoft.com/en-us/azure/app-service/overview-managed-identity

Credentials (what proves the bot's identity to Entra ID):
  ClientSecret          only for the Bot Framework token. A token obtained with a secret gets HTTP 401 from file
                        URLs from 2027-03-01, so `download` never uses one for a file token.
  ClientCertificate     a signed client assertion (RS256, x5t#S256); works for both tokens.
  FederatedAssertion    a client assertion read from a file (workload identity) or produced by a function.
  ManagedIdentity       App Service / Functions (IDENTITY_ENDPOINT) or IMDS; no secret at all. Tokens only for its own tenant.

Every request has a timeout and bounded retries; tokens and secrets are never logged or put in an error message.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Callable, Mapping
from urllib.parse import quote, urlsplit

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from ..messenger import MAX_FILE_BYTES

log = logging.getLogger(__name__)

LOGIN = "https://login.microsoftonline.com"
BOT_SCOPE = "https://api.botframework.com/.default"
MULTI_TENANT = "botframework.com"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
TIMEOUT = 20
ATTEMPTS = 3
TOKEN_SKEW = 300            # renew a token this many seconds before it expires
# Where a serviceUrl may point: the public Teams connector and the sovereign clouds' hosts.
SERVICE_HOSTS = ("smba.trafficmanager.net", ".teams.microsoft.com", ".teams.microsoft.us", ".botframework.com")
FILE_HOSTS = (".sharepoint.com", ".sharepoint.us")


class TeamsAPIError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class TeamsAuthError(TeamsAPIError):
    """No usable token (bad credential, Entra refused, file token not possible)."""


# --------------------------------------------------------------------------- transport

@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)

    def json(self) -> dict:
        try:
            data = json.loads(self.body or b"{}")
        except ValueError as e:
            raise TeamsAPIError("response is not JSON", self.status) from e
        return data if isinstance(data, dict) else {}


Transport = Callable[[str, str, Mapping[str, str], "bytes | None", float, int], Response]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header to another host."""
    def redirect_request(self, *a, **k):
        return None


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: bytes | None,
                     timeout: float, limit: int = 4 * 1024 * 1024) -> Response:
    req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:     # noqa: S310 (https urls checked by the callers)
            data = resp.read(limit + 1)
            if len(data) > limit:
                raise TeamsAPIError("response is too large")
            return Response(resp.status, data, dict(resp.headers))
    except urllib.error.HTTPError as e:
        return Response(e.code, e.read(64 * 1024), dict(e.headers))


LOCAL_HTTP = ("http://169.254.169.254/", "http://127.0.0.1:", "http://localhost:")   # managed identity endpoints only
RETRY_ANY = (429, 500, 502, 503, 504)
RETRY_POST = (429, 503)     # a POST that may have run (502/504, a reset connection) is not repeated


def request(transport: Transport, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None, *,
            timeout: float = TIMEOUT, attempts: int = ATTEMPTS, sleep: Callable[[float], None] = time.sleep,
            limit: int = 4 * 1024 * 1024) -> Response:
    """One call with bounded retries (429 and 5xx honouring Retry-After, network errors for non-POST)."""
    if not (url.startswith("https://") or url.startswith(LOCAL_HTTP)):
        raise TeamsAPIError("only https urls are allowed")
    retry_on = RETRY_POST if method == "POST" else RETRY_ANY
    for n in range(1, attempts + 1):
        try:
            resp = transport(method, url, headers, body, timeout, limit)
        except TeamsAPIError:
            raise
        except (OSError, urllib.error.URLError) as e:
            if method == "POST" or n == attempts:
                raise TeamsAPIError(f"network error: {type(e).__name__}") from e
            sleep(min(2 ** n * 0.5, 8))
            continue
        if resp.status in retry_on and n < attempts:
            try:
                wait = float({k.lower(): v for k, v in resp.headers.items()}.get("retry-after", ""))
            except ValueError:
                wait = 2 ** n * 0.5
            sleep(min(max(wait, 0), 30))
            continue
        return resp
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------- credentials

def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass
class Token:
    value: str = field(repr=False)
    expires_at: float


class Credential:
    """Proves the app's identity. `token(tenant, scope, transport, now)` returns a Token."""
    allows_file_token = True
    fixed_tenant = False

    def form(self, app_id: str, tenant: str, now: float) -> dict:
        raise NotImplementedError

    def token(self, app_id: str, tenant: str, scope: str, transport: Transport, now: float) -> Token:
        form = {"grant_type": "client_credentials", "client_id": app_id, "scope": scope,
                **self.form(app_id, tenant, now)}
        url = f"{LOGIN}/{quote(tenant, safe='')}/oauth2/v2.0/token"
        resp = request(transport, "POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
                       urllib.parse.urlencode(form).encode())
        data = resp.json()
        if resp.status != 200 or not data.get("access_token"):
            # error and error_description never contain the secret; log the code only
            code = data.get("error", "") if isinstance(data.get("error"), str) else ""
            raise TeamsAuthError(f"token request refused ({resp.status} {code})", resp.status)
        return Token(data["access_token"], now + float(data.get("expires_in", 3600)))


@dataclass
class ClientSecret(Credential):
    secret: str = field(repr=False)
    allows_file_token = False

    def form(self, app_id, tenant, now):
        return {"client_secret": self.secret}


def _assertion_form(assertion: str) -> dict:
    return {"client_assertion_type": ASSERTION_TYPE, "client_assertion": assertion}


@dataclass
class ClientCertificate(Credential):
    private_key_pem: bytes = field(repr=False)
    certificate_pem: bytes

    def __post_init__(self):
        self._key = serialization.load_pem_private_key(self.private_key_pem, password=None)
        self._cert = x509.load_pem_x509_certificate(self.certificate_pem)
        der = self._cert.public_bytes(serialization.Encoding.DER)
        self._x5t_s256 = _b64u(hashlib.sha256(der).digest())
        self._x5t = _b64u(self._cert.fingerprint(hashes.SHA1()))   # noqa: S303 (a thumbprint, not security)

    @classmethod
    def from_pem_file(cls, path: str, key_path: str = "") -> "ClientCertificate":
        """One PEM with the private key and the certificate, or the certificate here and the key at `key_path`."""
        with open(path, "rb") as f:
            cert_pem = f.read()
        key_pem = cert_pem
        if key_path:
            with open(key_path, "rb") as f:
                key_pem = f.read()
        return cls(key_pem, cert_pem)

    def form(self, app_id, tenant, now):
        claims = {"aud": f"{LOGIN}/{tenant}/oauth2/v2.0/token", "iss": app_id, "sub": app_id,
                  "jti": str(uuid.uuid4()), "nbf": int(now) - 30, "exp": int(now) + 600}
        assertion = jwt.encode(claims, self._key, algorithm="RS256",
                               headers={"x5t#S256": self._x5t_s256, "x5t": self._x5t})
        return _assertion_form(assertion)


@dataclass
class FederatedAssertion(Credential):
    """`assertion()` returns a fresh JWT from the identity provider that the app registration trusts
    (a federated identity credential), e.g. a Kubernetes service account token or a managed identity token."""
    assertion: Callable[[], str]

    @classmethod
    def from_file(cls, path: str) -> "FederatedAssertion":
        def read() -> str:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        return cls(read)

    def form(self, app_id, tenant, now):
        return _assertion_form(self.assertion())


@dataclass
class ManagedIdentity(Credential):
    """The platform hands out tokens: no secret to rotate. `client_id` picks a user-assigned identity;
    empty means the system-assigned one. A managed identity only gets tokens for its own tenant."""
    client_id: str = ""
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    fixed_tenant = True

    def token(self, app_id, tenant, scope, transport, now):
        resource = scope[:-len("/.default")] if scope.endswith("/.default") else scope
        endpoint, secret = self.env.get("IDENTITY_ENDPOINT"), self.env.get("IDENTITY_HEADER")
        if endpoint and secret:      # App Service, Functions
            query = {"resource": resource, "api-version": "2019-08-01"}
            headers = {"X-IDENTITY-HEADER": secret}
            if self.client_id:
                query["client_id"] = self.client_id
            url = f"{endpoint}?{urllib.parse.urlencode(query)}"
        else:                        # IMDS on a VM / container host
            query = {"resource": resource, "api-version": "2018-02-01"}
            if self.client_id:
                query["client_id"] = self.client_id
            url = f"http://169.254.169.254/metadata/identity/oauth2/token?{urllib.parse.urlencode(query)}"
            headers = {"Metadata": "true"}
        resp = request(transport, "GET", url, headers, attempts=2)
        data = resp.json()
        if resp.status != 200 or not data.get("access_token"):
            raise TeamsAuthError(f"managed identity refused the token request ({resp.status})", resp.status)
        try:
            life = float(data["expires_in"]) if "expires_in" in data else float(data["expires_on"]) - now
        except (KeyError, ValueError):
            life = 3600.0
        return Token(data["access_token"], now + life)


# --------------------------------------------------------------------------- tokens

class TokenProvider:
    """Caches tokens per (tenant, scope) until shortly before they expire."""

    def __init__(self, app_id: str, bot_credential: Credential, tenant_id: str = MULTI_TENANT,
                 file_credential: Credential | None = None, transport: Transport = urllib_transport,
                 clock: Callable[[], float] = time.time):
        if not app_id:
            raise ValueError("app_id is required")
        self.app_id, self.tenant_id = app_id, tenant_id or MULTI_TENANT
        self.bot_credential = bot_credential
        # a secret cannot get file tokens: use the certificate / identity that was added for them
        self.file_credential = file_credential or (bot_credential if bot_credential.allows_file_token else None)
        self._transport, self._clock = transport, clock
        self._cache: dict[tuple, Token] = {}
        self._lock = threading.Lock()

    def _get(self, cred: Credential, tenant: str, scope: str) -> str:
        key = (id(cred), tenant, scope)
        with self._lock:
            hit = self._cache.get(key)
            now = self._clock()
            if hit and hit.expires_at - TOKEN_SKEW > now:
                return hit.value
            tok = cred.token(self.app_id, tenant, scope, self._transport, now)
            self._cache[key] = tok
            return tok.value

    def bot_token(self) -> str:
        """For the connector (send, update, create conversation, inline attachments)."""
        return self._get(self.bot_credential, self.tenant_id, BOT_SCOPE)

    def file_token(self, host: str, tenant_id: str) -> str:
        """App-only token for `https://<host>/.default` in the file's tenant; never from a client secret."""
        cred = self.file_credential
        if cred is None:
            raise TeamsAuthError("no certificate, federated or managed identity credential for file tokens")
        tenant = self.tenant_id if cred.fixed_tenant else (tenant_id or self.tenant_id)
        return self._get(cred, tenant, f"https://{host}/.default")


def credentials_from_env(env: Mapping[str, str]) -> tuple[str, str, Credential, Credential | None]:
    """(app id, tenant id, bot credential, file credential) from environment variables.

    TEAMS_APP_ID                 the bot's Microsoft App ID (also `bots[].botId` in the manifest)
    TEAMS_APP_TENANT_ID          single-tenant app: its tenant; empty = multi-tenant (botframework.com)
    TEAMS_MANAGED_IDENTITY       `system`, or the client id of a user-assigned managed identity
    TEAMS_CERT_FILE              PEM with the certificate (and the private key unless TEAMS_CERT_KEY_FILE)
    TEAMS_FEDERATED_TOKEN_FILE   file holding a federated identity credential assertion
    TEAMS_APP_SECRET_FILE        file holding a client secret (the Bot Framework token only)
    The first of managed identity, certificate, federated, secret that is set signs the Bot Framework token.
    Secrets are read from files so they never sit in the process environment or a log.
    """
    app_id = env.get("TEAMS_APP_ID", "").strip()
    if not app_id:
        raise ValueError("TEAMS_APP_ID is not set")
    modern: Credential | None = None
    if env.get("TEAMS_MANAGED_IDENTITY"):
        mi = env["TEAMS_MANAGED_IDENTITY"].strip()
        modern = ManagedIdentity("" if mi == "system" else mi)
    elif env.get("TEAMS_CERT_FILE"):
        modern = ClientCertificate.from_pem_file(env["TEAMS_CERT_FILE"], env.get("TEAMS_CERT_KEY_FILE", ""))
    elif env.get("TEAMS_FEDERATED_TOKEN_FILE"):
        modern = FederatedAssertion.from_file(env["TEAMS_FEDERATED_TOKEN_FILE"])
    secret = None
    if env.get("TEAMS_APP_SECRET_FILE"):
        with open(env["TEAMS_APP_SECRET_FILE"], encoding="utf-8") as f:
            secret = ClientSecret(f.read().strip())
    bot = modern or secret
    if bot is None:
        raise ValueError("set one of TEAMS_MANAGED_IDENTITY, TEAMS_CERT_FILE, TEAMS_FEDERATED_TOKEN_FILE, TEAMS_APP_SECRET_FILE")
    return app_id, env.get("TEAMS_APP_TENANT_ID", "").strip(), bot, modern


# --------------------------------------------------------------------------- the connector

def _host_ok(url: str, allowed: tuple[str, ...]) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and not parts.username and any(
        host == a or (a.startswith(".") and host.endswith(a)) for a in allowed)


class TeamsClient:
    def __init__(self, tokens: TokenProvider, *, transport: Transport = urllib_transport,
                 service_hosts: tuple[str, ...] = SERVICE_HOSTS, file_hosts: tuple[str, ...] = FILE_HOSTS,
                 sleep: Callable[[float], None] = time.sleep):
        self.tokens, self._transport, self._sleep = tokens, transport, sleep
        self.service_hosts, self.file_hosts = service_hosts, file_hosts

    # ------------------------------------------------------------ helpers
    def _base(self, service_url: str) -> str:
        if not _host_ok(service_url, self.service_hosts):
            raise TeamsAPIError("serviceUrl is not a Teams connector host")   # the bot token goes only there
        return service_url if service_url.endswith("/") else service_url + "/"

    def _call(self, method: str, url: str, payload: dict | None = None) -> Response:
        headers = {"Authorization": f"Bearer {self.tokens.bot_token()}", "Accept": "application/json"}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        resp = request(self._transport, method, url, headers, body, sleep=self._sleep)
        if resp.status in (401, 403):
            raise TeamsAuthError(f"connector refused the bot token ({resp.status})", resp.status)
        if resp.status >= 300:
            raise TeamsAPIError(f"connector error {resp.status} {_error_code(resp)}", resp.status)
        return resp

    # ------------------------------------------------------------ calls
    def send_activity(self, service_url: str, conversation_id: str, activity: dict, thread: str | None = None) -> str:
        """Post a message; `thread` is a channel thread's root message id. Returns the new activity id."""
        conv = f"{conversation_id};messageid={thread}" if thread else conversation_id
        url = f"{self._base(service_url)}v3/conversations/{quote(conv, safe='')}/activities"
        return str(self._call("POST", url, activity).json().get("id", ""))

    def update_activity(self, service_url: str, conversation_id: str, activity_id: str, activity: dict) -> None:
        url = f"{self._base(service_url)}v3/conversations/{quote(conversation_id, safe='')}/activities/{quote(activity_id, safe='')}"
        self._call("PUT", url, {**activity, "id": activity_id})

    def create_conversation(self, service_url: str, tenant_id: str, member_id: str) -> str:
        """The 1:1 conversation with a person who has the app installed; returns its conversation id."""
        body = {"bot": {"id": f"28:{self.tokens.app_id}"}, "members": [{"id": member_id}], "isGroup": False,
                "tenantId": tenant_id, "channelData": {"tenant": {"id": tenant_id}}}
        resp = self._call("POST", f"{self._base(service_url)}v3/conversations", body).json()
        if not resp.get("id"):
            raise TeamsAPIError("create conversation returned no id")
        return str(resp["id"])

    def download(self, url: str, *, source: str = "file", tenant_id: str = "", service_url: str = "",
                 limit: int = MAX_FILE_BYTES) -> bytes:
        """An inbound file. `source` "file": the attachment's downloadUrl (SharePoint/OneDrive; app-only token for
        its host in the file's tenant, `tempauth` URLs may go without one until 2027-03-01). `source` "connector":
        an inline image on the bot connector (the bot token)."""
        headers: dict[str, str] = {}
        if source == "connector":
            if not _host_ok(url, self.service_hosts):
                raise TeamsAPIError("attachment is not on a Teams connector host")
            headers["Authorization"] = f"Bearer {self.tokens.bot_token()}"
        else:
            if not _host_ok(url, self.file_hosts):
                raise TeamsAPIError("file url is not a SharePoint/OneDrive host")
            parts = urlsplit(url)
            try:
                headers["Authorization"] = f"Bearer {self.tokens.file_token(parts.hostname, tenant_id)}"
            except TeamsAPIError as e:
                if "tempauth" not in urllib.parse.parse_qs(parts.query.lower()):
                    raise TeamsAuthError(f"no file token and the url has no tempauth: {e}") from e
                log.warning("teams: downloading without a file token (tempauth); this stops working on 2027-03-01")
        resp = request(self._transport, "GET", url, headers, limit=limit, sleep=self._sleep)
        if resp.status in (401, 403):
            raise TeamsAuthError(f"file download refused ({resp.status}): check the credential, tenant and RSC permission", resp.status)
        if resp.status >= 300:
            raise TeamsAPIError(f"file download failed ({resp.status})", resp.status)
        if len(resp.body) > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        return resp.body


def _error_code(resp: Response) -> str:
    try:
        err = resp.json().get("error")
        return str(err.get("code", "")) if isinstance(err, dict) else ""
    except TeamsAPIError:
        return ""
