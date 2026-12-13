"""Teams inbound JWT verification with generated RSA keys (no network)."""
import json
import time
import unittest

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from bot.teams.verify import ISSUER, AuthError, Verifier

APP = "11111111-2222-3333-4444-555555555555"
SERVICE = "https://smba.trafficmanager.net/kr/"
TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
ACTIVITY = {"type": "message", "channelId": "msteams", "serviceUrl": SERVICE,
            "channelData": {"tenant": {"id": TENANT}}}


def make_key(kid):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    jwk.update({"kid": kid, "use": "sig", "endorsements": ["msteams", "webchat"]})
    return priv, jwk


class Net:
    """Serves the metadata and keys documents and counts fetches."""
    def __init__(self, jwks):
        self.jwks, self.calls = jwks, []

    def __call__(self, url):
        self.calls.append(url)
        if url.endswith("openidconfiguration"):
            return {"issuer": ISSUER, "jwks_uri": "https://login.botframework.com/v1/.well-known/keys"}
        if url.endswith("/keys"):
            return {"keys": self.jwks}
        raise AssertionError(url)


def token(priv, kid="k1", **over):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": APP, "serviceurl": SERVICE, "nbf": now - 10, "exp": now + 3600}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, priv, algorithm="RS256", headers={"kid": kid})


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.priv, jwk = make_key("k1")
        self.net = Net([jwk])
        self.now = 1_000_000.0
        self.v = Verifier(APP, fetch=self.net, clock=lambda: self.now)

    def check(self, auth, activity=ACTIVITY):
        return self.v.verify(auth, activity)

    def test_valid_token(self):
        claims = self.check("Bearer " + token(self.priv))
        self.assertEqual(claims["aud"], APP)

    def test_missing_or_wrong_scheme(self):
        for auth in (None, "", "Basic abc", "Bearer", "Bearer  "):
            with self.assertRaises(AuthError):
                self.check(auth)

    def test_wrong_audience_issuer_expired(self):
        for over in ({"aud": "someone-else"}, {"iss": "https://sts.windows.net/x/"},
                     {"exp": int(time.time()) - 1000}, {"nbf": int(time.time()) + 1000}, {"exp": None}):
            with self.assertRaises(AuthError, msg=str(over)):
                self.check("Bearer " + token(self.priv, **over))

    def test_clock_skew_within_five_minutes_is_accepted(self):
        self.check("Bearer " + token(self.priv, exp=int(time.time()) - 200))

    def test_service_url_must_match_activity(self):
        with self.assertRaises(AuthError):
            self.check("Bearer " + token(self.priv), {**ACTIVITY, "serviceUrl": "https://evil.example/"})
        with self.assertRaises(AuthError):
            self.check("Bearer " + token(self.priv, serviceurl=None))
        self.check("Bearer " + token(self.priv, serviceurl=SERVICE.rstrip("/")))   # trailing slash is not a difference

    def test_signature_from_other_key_or_alg_none(self):
        other, _ = make_key("k1")
        with self.assertRaises(AuthError):
            self.check("Bearer " + token(other))
        none = jwt.encode({"iss": ISSUER, "aud": APP}, None, algorithm="none", headers={"kid": "k1"})
        with self.assertRaises(AuthError):
            self.check("Bearer " + none)
        with self.assertRaises(AuthError):
            self.check("Bearer not.a.jwt")

    def test_hs256_with_public_key_confusion_is_refused(self):
        forged = jwt.encode({"iss": ISSUER, "aud": APP, "serviceurl": SERVICE, "exp": int(time.time()) + 99},
                            "secret-secret-secret-secret-secret-1", algorithm="HS256", headers={"kid": "k1"})
        with self.assertRaises(AuthError):
            self.check("Bearer " + forged)

    def test_unknown_kid_refetches_once_per_cooldown(self):
        p2, jwk2 = make_key("k2")
        t2 = token(p2, kid="k2")
        with self.assertRaises(AuthError):               # k2 not published yet
            self.check("Bearer " + t2)
        self.net.jwks.append(jwk2)
        with self.assertRaises(AuthError):               # inside the cooldown: no refetch
            self.check("Bearer " + t2)
        self.now += 301
        self.check("Bearer " + t2)                       # published and cooldown over
        self.assertEqual(len(self.net.calls), 4)         # 2 loads x (metadata + keys)

    def test_keys_are_cached_then_refreshed_after_ttl(self):
        for _ in range(3):
            self.check("Bearer " + token(self.priv))
        self.assertEqual(len(self.net.calls), 2)
        self.now += 6 * 3600 + 1
        self.check("Bearer " + token(self.priv))
        self.assertEqual(len(self.net.calls), 4)

    def test_endpoint_down_keeps_cached_keys_but_cold_start_fails_closed(self):
        self.check("Bearer " + token(self.priv))
        def down(url):
            raise OSError("down")
        self.v._fetch = down
        self.now += 7 * 3600
        self.check("Bearer " + token(self.priv))         # stale keys still verify
        cold = Verifier(APP, fetch=down)
        with self.assertRaises(AuthError):
            cold.verify("Bearer " + token(self.priv), ACTIVITY)

    def test_endorsement_must_cover_the_channel(self):
        with self.assertRaises(AuthError):
            self.check("Bearer " + token(self.priv), {**ACTIVITY, "channelId": "slack"})

    def test_tenant_allowlist(self):
        v = Verifier(APP, fetch=self.net, allowed_tenants=(TENANT.upper(),))
        v.verify("Bearer " + token(self.priv), ACTIVITY)
        other = {**ACTIVITY, "channelData": {"tenant": {"id": "bbbbbbbb-0000-0000-0000-000000000002"}}}
        with self.assertRaises(AuthError):
            v.verify("Bearer " + token(self.priv), other)
        with self.assertRaises(AuthError):
            v.verify("Bearer " + token(self.priv), {**ACTIVITY, "channelData": {}})

    def test_app_id_required(self):
        with self.assertRaises(ValueError):
            Verifier("")


if __name__ == "__main__":
    unittest.main()
