"""Inbound request authentication: the Bearer JWT the Bot Connector sends with every activity.

Steps are the ones in "Authenticate requests from the Bot Connector service to your bot":
https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-authentication
  1. OpenID metadata  GET https://login.botframework.com/v1/.well-known/openidconfiguration
  2. keys             GET <jwks_uri> (JWK set; each key also has `endorsements`, the channel ids it may vouch for)
  3. the token: RS256, issuer https://api.botframework.com, audience = the bot's app id, valid time
     (clock skew 5 minutes), and a `serviceUrl` claim equal to the activity's `serviceUrl`.
  4. if the key lists endorsements, the activity's `channelId` ("msteams") must be among them.

The keys are cached with a TTL (Microsoft: refresh at least every 24 hours, new keys may appear at any
time), so an unknown `kid` triggers one refetch, but at most once per `refetch_cooldown` seconds, so a
flood of forged tokens cannot turn into a flood of requests to Microsoft.

There is deliberately no switch to turn validation off, and the Bot Framework Emulator path (a token made
from the bot's own credentials, MSA metadata) is not accepted.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Callable

import jwt

OPENID_METADATA_URL = "https://login.botframework.com/v1/.well-known/openidconfiguration"
ISSUER = "https://api.botframework.com"
ALGORITHM = "RS256"
CLOCK_SKEW = 300            # seconds, "industry-standard clock-skew is 5 minutes"
KEYS_TTL = 6 * 3600         # well inside the 24 hours Microsoft requires
REFETCH_COOLDOWN = 300      # seconds between refetches caused by an unknown kid
FETCH_TIMEOUT = 10


class AuthError(Exception):
    """The request is not from the Bot Connector (answer 401/403, never process it)."""


def fetch_json(url: str) -> dict:
    if not url.startswith("https://"):
        raise ValueError("metadata url must be https")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:  # noqa: S310 (fixed https metadata urls)
        return json.loads(resp.read(1024 * 1024))


def _norm(url: str) -> str:
    return (url or "").rstrip("/").lower()


class Verifier:
    def __init__(self, app_id: str, *, fetch: Callable[[str], dict] = fetch_json,
                 allowed_tenants: tuple[str, ...] = (), metadata_url: str = OPENID_METADATA_URL,
                 clock: Callable[[], float] = time.time, ttl: float = KEYS_TTL,
                 refetch_cooldown: float = REFETCH_COOLDOWN):
        if not app_id:
            raise ValueError("app_id is required")
        self.app_id = app_id
        self.allowed_tenants = tuple(t.lower() for t in allowed_tenants)
        self._fetch, self._metadata_url, self._clock = fetch, metadata_url, clock
        self._ttl, self._cooldown = ttl, refetch_cooldown
        self._keys: dict[str, dict] = {}
        self._loaded = 0.0
        self._attempted = -1e18
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ keys
    def _refresh(self) -> None:
        self._attempted = self._clock()
        meta = self._fetch(self._metadata_url)
        jwks = self._fetch(meta["jwks_uri"])
        keys = {k["kid"]: k for k in jwks.get("keys", []) if k.get("kid") and k.get("kty") == "RSA"}
        if not keys:
            raise AuthError("no signing keys published")
        self._keys, self._loaded = keys, self._clock()

    def _key_for(self, kid: str) -> dict:
        with self._lock:
            now = self._clock()
            try:
                if not self._keys or now - self._loaded > self._ttl:
                    self._refresh()
                elif kid not in self._keys and now - self._attempted >= self._cooldown:
                    self._refresh()
            except AuthError:
                raise
            except Exception as e:   # network, bad metadata: keep serving with cached keys if we have them
                if not self._keys:
                    raise AuthError("cannot load signing keys") from e
            key = self._keys.get(kid)
        if key is None:
            raise AuthError("unknown signing key")
        return key

    # ------------------------------------------------------------------ requests
    def verify(self, authorization: str | None, activity: dict) -> dict:
        """Claims of a valid token for this activity; raises AuthError otherwise."""
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise AuthError("missing bearer token")
        token = token.strip()
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as e:
            raise AuthError("malformed token") from e
        if header.get("alg") != ALGORITHM or not header.get("kid"):
            raise AuthError("unsupported token header")
        jwk = self._key_for(header["kid"])
        try:
            key = jwt.PyJWK(jwk, algorithm=ALGORITHM).key
            claims = jwt.decode(token, key, algorithms=[ALGORITHM], audience=self.app_id, issuer=ISSUER,
                                leeway=CLOCK_SKEW, options={"require": ["exp", "iss", "aud"]})
        except jwt.PyJWTError as e:
            raise AuthError(f"invalid token: {type(e).__name__}") from e
        service_url = activity.get("serviceUrl") or ""
        if not service_url or _norm(claims.get("serviceurl") or claims.get("serviceUrl")) != _norm(service_url):
            raise AuthError("serviceUrl does not match the token")
        channel_id = activity.get("channelId") or ""
        endorsements = jwk.get("endorsements")
        if endorsements and channel_id not in endorsements:
            raise AuthError("channel is not endorsed for this key")
        if self.allowed_tenants:
            tenant = ((activity.get("channelData") or {}).get("tenant") or {}).get("id") \
                or (activity.get("conversation") or {}).get("tenantId") or ""
            if tenant.lower() not in self.allowed_tenants:
                raise AuthError("tenant is not allowed")
        return claims
