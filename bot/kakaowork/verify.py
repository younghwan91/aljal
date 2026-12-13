"""Authenticate requests KakaoWork sends to the bot's Request URL and Callback URL.

Docs: https://docs.kakaoi.ai/kakao_work/webapireference/reactive/ and .../auth/
  - the `Authorization: Bearer {JWT}` header is OPTIONAL (it is there only when the bot has it turned on)
  - the JWT is RS256; the public keys come from GET auth.jwks (JWK: kty RSA, use sig, alg RS256, kid, n, e)
  - the token header's `kid` selects the key; when none matches, fetch auth.jwks again (keys rotate)
  - the docs define no claims, so only the signature (and `exp`, if the token has one) is checked
"""
from __future__ import annotations

import json
import time
from typing import Callable

import jwt
from jwt.algorithms import RSAAlgorithm


class AuthError(Exception):
    pass


class Verifier:
    def __init__(self, fetch_keys: Callable[[], list[dict]], required: bool = False,
                 min_refresh: float = 30.0, clock: Callable[[], float] = time.monotonic):
        """`fetch_keys`: KakaoWork.jwks. `required`: reject requests without a token (set once the operator turned the
        bot's JWT on, KAKAOWORK_VERIFY_JWT=1). A request that does carry a token is always verified."""
        self._fetch = fetch_keys
        self.required = required
        self._min_refresh = min_refresh      # a forged kid must not make us call auth.jwks on every request
        self._clock = clock
        self._keys: dict[str, dict] = {}
        self._fetched_at: float | None = None

    def _refresh(self) -> None:
        now = self._clock()
        if self._fetched_at is not None and now - self._fetched_at < self._min_refresh:
            return
        self._fetched_at = now
        self._keys = {k["kid"]: k for k in self._fetch() if k.get("kid")}

    def check(self, authorization: str | None) -> bool:
        """True when the request is authentic. Raises AuthError when it must be refused;
        returns False for an unauthenticated request that is allowed (JWT not required)."""
        if not authorization:
            if self.required:
                raise AuthError("missing Authorization header")
            return False
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise AuthError("not a Bearer token")
        token = token.strip()
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("malformed token") from None
        if header.get("alg") != "RS256":    # never let the token pick the algorithm (no "none", no HS256)
            raise AuthError("unexpected alg")
        kid = header.get("kid")
        if kid not in self._keys:
            self._refresh()
        jwk = self._keys.get(kid)
        if jwk is None:
            raise AuthError("unknown kid")
        try:
            key = RSAAlgorithm.from_jwk(json.dumps(jwk))
            jwt.decode(token, key, algorithms=["RS256"],
                       options={"verify_aud": False, "verify_iss": False, "require": []})
        except jwt.PyJWTError as e:
            raise AuthError(f"invalid token: {type(e).__name__}") from None
        return True
