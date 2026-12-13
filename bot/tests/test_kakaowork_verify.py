import json
import unittest

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from bot.kakaowork.verify import AuthError, Verifier


def make_key(kid):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    jwk.update(kid=kid, use="sig", alg="RS256")
    return priv, jwk


PRIV, JWK = make_key("tiger-ex-v1")
OTHER, _ = make_key("tiger-ex-v1")     # same kid, different key


def token(priv=PRIV, kid="tiger-ex-v1", **claims):
    return jwt.encode(claims or {"sub": "kakaowork"}, priv, algorithm="RS256", headers={"kid": kid})


class Keys:
    def __init__(self, *keys):
        self.keys = list(keys)
        self.fetches = 0

    def __call__(self):
        self.fetches += 1
        return self.keys


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


class VerifyTest(unittest.TestCase):
    def verifier(self, keys, required=True):
        self.clock = Clock()
        return Verifier(keys, required=required, clock=self.clock)

    def test_valid_token(self):
        v = self.verifier(Keys(JWK))
        self.assertTrue(v.check("Bearer " + token()))

    def test_wrong_signature_refused(self):
        v = self.verifier(Keys(JWK))
        with self.assertRaises(AuthError):
            v.check("Bearer " + token(OTHER))

    def test_expired_refused(self):
        v = self.verifier(Keys(JWK))
        with self.assertRaises(AuthError):
            v.check("Bearer " + token(exp=1))

    def test_missing_header_depends_on_required(self):
        with self.assertRaises(AuthError):
            self.verifier(Keys(JWK), required=True).check(None)
        self.assertFalse(self.verifier(Keys(JWK), required=False).check(None))

    def test_token_is_verified_even_when_not_required(self):
        with self.assertRaises(AuthError):
            self.verifier(Keys(JWK), required=False).check("Bearer " + token(OTHER))

    def test_rotated_key_found_after_refresh(self):
        priv2, jwk2 = make_key("v2")
        keys = Keys(JWK)
        v = self.verifier(keys)
        v.check("Bearer " + token())
        keys.keys = [JWK, jwk2]
        self.clock.t = 100
        self.assertTrue(v.check("Bearer " + token(priv2, "v2")))
        self.assertEqual(keys.fetches, 2)

    def test_unknown_kid_does_not_hammer_auth_jwks(self):
        keys = Keys(JWK)
        v = self.verifier(keys)
        for _ in range(5):
            with self.assertRaises(AuthError):
                v.check("Bearer " + token(kid="nope"))
        self.assertEqual(keys.fetches, 1)

    def test_none_and_hs256_refused(self):
        v = self.verifier(Keys(JWK))
        none = jwt.encode({"a": 1}, None, algorithm="none", headers={"kid": "tiger-ex-v1"})
        hs = jwt.encode({"a": 1}, "secret" * 8, algorithm="HS256", headers={"kid": "tiger-ex-v1"})
        for t in (none, hs):
            with self.assertRaises(AuthError):
                v.check("Bearer " + t)

    def test_garbage_refused(self):
        v = self.verifier(Keys(JWK))
        for h in ("Bearer not.a.jwt", "Basic abc", "Bearer "):
            with self.assertRaises(AuthError):
                v.check(h)


if __name__ == "__main__":
    unittest.main()
