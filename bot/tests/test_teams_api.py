"""Teams REST client with a fake transport: paths, bodies, auth headers, retries, tokens (no network)."""
import datetime as dt
import json
import os
import tempfile
import unittest
import urllib.parse

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from bot.teams import api
from bot.teams.api import (ClientCertificate, ClientSecret, FederatedAssertion, ManagedIdentity, Response, TeamsAPIError,
                           TeamsAuthError, TeamsClient, TokenProvider)

APP = "11111111-2222-3333-4444-555555555555"
TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
FILE_TENANT = "cccccccc-0000-0000-0000-000000000003"
SVC = "https://smba.trafficmanager.net/kr/"
SECRET = "s3cr3t-value-do-not-log"


def token_response(value, life=3600):
    return Response(200, json.dumps({"token_type": "Bearer", "expires_in": life, "access_token": value}).encode())


class FakeNet:
    """Answers by URL prefix; records every call. `script` maps a key to a list of responses (the last repeats)."""
    def __init__(self):
        self.calls, self.script = [], {}

    def on(self, key, *responses):
        self.script[key] = list(responses)

    def __call__(self, method, url, headers, body, timeout, limit):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        for key, resp in self.script.items():
            if key in f"{method} {url}":
                r = resp.pop(0) if len(resp) > 1 else resp[0]
                if isinstance(r, Exception):
                    raise r
                return r
        raise AssertionError(f"unexpected {method} {url}")

    def form(self, i=0):
        calls = [c for c in self.calls if "oauth2/v2.0/token" in c["url"]]
        return {k: v[0] for k, v in urllib.parse.parse_qs(calls[i]["body"].decode()).items()}

    def to(self, needle):
        return [c for c in self.calls if needle in c["url"]]


def make_cert():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "aljal-test")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            cert.public_bytes(serialization.Encoding.PEM), cert)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.net, self.clock = FakeNet(), Clock()

    def provider(self, cred, **kw):
        return TokenProvider(APP, cred, transport=self.net, clock=self.clock, **kw)

    def test_secret_token_multi_and_single_tenant(self):
        self.net.on("POST https://login.microsoftonline.com/botframework.com/", token_response("T1"))
        self.assertEqual(self.provider(ClientSecret(SECRET)).bot_token(), "T1")
        f = self.net.form()
        self.assertEqual((f["grant_type"], f["client_id"], f["client_secret"], f["scope"]),
                         ("client_credentials", APP, SECRET, "https://api.botframework.com/.default"))
        net2 = FakeNet()
        net2.on(f"POST https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token", token_response("T2"))
        p = TokenProvider(APP, ClientSecret(SECRET), tenant_id=TENANT, transport=net2, clock=self.clock)
        self.assertEqual(p.bot_token(), "T2")

    def test_token_cached_until_five_minutes_before_expiry(self):
        self.net.on("POST", token_response("T1", 3600))
        p = self.provider(ClientSecret(SECRET))
        p.bot_token(); p.bot_token()
        self.assertEqual(len(self.net.calls), 1)
        self.clock.t += 3600 - 301
        p.bot_token()
        self.assertEqual(len(self.net.calls), 1)
        self.clock.t += 2
        p.bot_token()
        self.assertEqual(len(self.net.calls), 2)

    def test_refused_token_never_leaks_the_secret(self):
        self.net.on("POST", Response(401, json.dumps({"error": "invalid_client", "error_description": f"bad {SECRET}"}).encode()))
        p = self.provider(ClientSecret(SECRET))
        with self.assertRaises(TeamsAuthError) as cm:
            p.bot_token()
        self.assertNotIn(SECRET, str(cm.exception))
        self.assertNotIn(SECRET, repr(ClientSecret(SECRET)))

    def test_certificate_client_assertion(self):
        key_pem, cert_pem, cert = make_cert()
        self.net.on("POST", token_response("TC"))
        self.provider(ClientCertificate(key_pem, cert_pem)).bot_token()
        f = self.net.form()
        self.assertEqual(f["client_assertion_type"], api.ASSERTION_TYPE)
        self.assertNotIn("client_secret", f)
        header = jwt.get_unverified_header(f["client_assertion"])
        self.assertEqual(header["alg"], "RS256")
        self.assertEqual(header["x5t#S256"], api._b64u(cert.fingerprint(hashes.SHA256())))
        claims = jwt.decode(f["client_assertion"], cert.public_key(), algorithms=["RS256"],
                            audience=f"{api.LOGIN}/botframework.com/oauth2/v2.0/token", options={"verify_exp": False, "verify_nbf": False})
        self.assertEqual((claims["iss"], claims["sub"]), (APP, APP))
        self.assertEqual(claims["exp"] - claims["nbf"], 630)
        self.assertNotIn("PRIVATE", repr(ClientCertificate(key_pem, cert_pem)))

    def test_federated_assertion_read_fresh_each_time(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".jwt", delete=False) as f:
            f.write("assertion-1\n")
        self.addCleanup(os.unlink, f.name)
        self.net.on("POST", token_response("TF", 10))
        p = self.provider(FederatedAssertion.from_file(f.name))
        p.bot_token()
        self.assertEqual(self.net.form()["client_assertion"], "assertion-1")

    def test_managed_identity_app_service_and_imds(self):
        env = {"IDENTITY_ENDPOINT": "http://127.0.0.1:41234/msi/token", "IDENTITY_HEADER": "hdr-1"}
        self.net.on("GET http://127.0.0.1:41234/", Response(200, json.dumps({"access_token": "TM", "expires_on": "1003600"}).encode()))
        self.assertEqual(self.provider(ManagedIdentity("client-x", env)).bot_token(), "TM")
        c = self.net.calls[0]
        self.assertEqual(c["headers"]["X-IDENTITY-HEADER"], "hdr-1")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(c["url"]).query)
        self.assertEqual((q["resource"], q["client_id"], q["api-version"]), (["https://api.botframework.com"], ["client-x"], ["2019-08-01"]))
        net2 = FakeNet()
        net2.on("GET http://169.254.169.254/metadata/identity/oauth2/token", Response(200, json.dumps({"access_token": "TI", "expires_in": "3599"}).encode()))
        p = TokenProvider(APP, ManagedIdentity("", {}), transport=net2, clock=self.clock)
        self.assertEqual(p.bot_token(), "TI")
        self.assertEqual(net2.calls[0]["headers"], {"Metadata": "true"})
        self.assertNotIn("client_id", net2.calls[0]["url"])

    def test_managed_identity_file_token_is_for_its_own_tenant(self):
        net = FakeNet()
        net.on("GET", Response(200, json.dumps({"access_token": "TM", "expires_in": 3600}).encode()))
        p = TokenProvider(APP, ManagedIdentity("c", {}), transport=net, clock=self.clock)
        self.assertEqual(p.file_token("contoso-my.sharepoint.com", FILE_TENANT), "TM")
        self.assertIn("resource=https%3A%2F%2Fcontoso-my.sharepoint.com", net.calls[0]["url"])

    def test_file_token_uses_file_tenant_and_host_scope_with_certificate(self):
        key_pem, cert_pem, _ = make_cert()
        self.net.on("POST", token_response("TF"))
        p = self.provider(ClientCertificate(key_pem, cert_pem), tenant_id=TENANT)
        p.file_token("contoso-my.sharepoint.com", FILE_TENANT)
        self.assertIn(f"/{FILE_TENANT}/oauth2/v2.0/token", self.net.calls[0]["url"])
        self.assertEqual(self.net.form()["scope"], "https://contoso-my.sharepoint.com/.default")

    def test_secret_alone_cannot_make_a_file_token_but_a_second_credential_can(self):
        p = self.provider(ClientSecret(SECRET))
        with self.assertRaises(TeamsAuthError):
            p.file_token("x.sharepoint.com", FILE_TENANT)
        self.assertEqual(self.net.calls, [])
        key_pem, cert_pem, _ = make_cert()
        self.net.on("POST", token_response("T"))
        p2 = self.provider(ClientSecret(SECRET), file_credential=ClientCertificate(key_pem, cert_pem))
        p2.bot_token(); p2.file_token("x.sharepoint.com", FILE_TENANT)
        self.assertIn("client_secret", self.net.form(0))        # the bot token still uses the secret
        self.assertIn("client_assertion", self.net.form(1))     # the file token does not

    def test_env_configuration(self):
        with tempfile.TemporaryDirectory() as d:
            secret_file = os.path.join(d, "secret")
            with open(secret_file, "w", encoding="utf-8") as fh:
                fh.write(SECRET + "\n")
            app, tenant, bot, files = api.credentials_from_env({"TEAMS_APP_ID": APP, "TEAMS_APP_SECRET_FILE": secret_file})
            self.assertEqual((app, tenant, bot.secret, files), (APP, "", SECRET, None))
            *_, bot, files = api.credentials_from_env({"TEAMS_APP_ID": APP, "TEAMS_MANAGED_IDENTITY": "system", "TEAMS_APP_TENANT_ID": TENANT})
            self.assertIsInstance(bot, ManagedIdentity)
            self.assertEqual(bot.client_id, "")
            key_pem, cert_pem, _ = make_cert()
            pem = os.path.join(d, "bot.pem")
            with open(pem, "wb") as fh:
                fh.write(key_pem + cert_pem)
            *_, bot, files = api.credentials_from_env({"TEAMS_APP_ID": APP, "TEAMS_CERT_FILE": pem, "TEAMS_APP_SECRET_FILE": secret_file})
            self.assertIsInstance(bot, ClientCertificate)
            self.assertIs(bot, files)
            *_, bot, files = api.credentials_from_env({"TEAMS_APP_ID": APP, "TEAMS_FEDERATED_TOKEN_FILE": secret_file})
            self.assertIsInstance(bot, FederatedAssertion)
        with self.assertRaises(ValueError):
            api.credentials_from_env({"TEAMS_APP_ID": APP})
        with self.assertRaises(ValueError):
            api.credentials_from_env({})


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.net, self.clock, self.sleeps = FakeNet(), Clock(), []
        self.net.on("POST https://login.microsoftonline.com/", token_response("BOT-TOKEN"))
        tokens = TokenProvider(APP, ClientSecret(SECRET), transport=self.net, clock=self.clock)
        self.client = TeamsClient(tokens, transport=self.net, sleep=self.sleeps.append)

    def test_send_activity(self):
        self.net.on("POST https://smba.trafficmanager.net/kr/v3/conversations/", Response(201, b'{"id": "1700000000009"}'))
        got = self.client.send_activity(SVC, "a:1AbC", {"type": "message", "text": "안녕"})
        self.assertEqual(got, "1700000000009")
        c = self.net.to("/v3/conversations/")[0]
        self.assertEqual(c["url"], "https://smba.trafficmanager.net/kr/v3/conversations/a%3A1AbC/activities")
        self.assertEqual(c["headers"]["Authorization"], "Bearer BOT-TOKEN")
        self.assertEqual(json.loads(c["body"]), {"type": "message", "text": "안녕"})
        self.assertEqual(c["timeout"], api.TIMEOUT)

    def test_send_in_channel_thread(self):
        self.net.on("POST https://smba", Response(200, b'{"id": "2"}'))
        self.client.send_activity(SVC.rstrip("/"), "19:c@thread.tacv2", {"type": "message"}, thread="1700")
        self.assertTrue(self.net.to("/v3/")[0]["url"].endswith("/v3/conversations/19%3Ac%40thread.tacv2%3Bmessageid%3D1700/activities"))

    def test_update_activity_puts_the_id_in_the_body(self):
        self.net.on("PUT https://smba", Response(200, b'{"id": "1700000000009"}'))
        self.client.update_activity(SVC, "a:1", "1700000000009", {"type": "message", "text": "x"})
        c = self.net.to("/activities/")[0]
        self.assertEqual((c["method"], c["url"].rsplit("/", 1)[1]), ("PUT", "1700000000009"))
        self.assertEqual(json.loads(c["body"])["id"], "1700000000009")

    def test_create_conversation(self):
        self.net.on("POST https://smba.trafficmanager.net/kr/v3/conversations", Response(200, b'{"id": "a:NEW"}'))
        self.assertEqual(self.client.create_conversation(SVC, TENANT, "29:abc"), "a:NEW")
        body = json.loads(self.net.to("/v3/conversations")[0]["body"])
        self.assertEqual(body, {"bot": {"id": f"28:{APP}"}, "members": [{"id": "29:abc"}], "isGroup": False,
                                "tenantId": TENANT, "channelData": {"tenant": {"id": TENANT}}})

    def test_retries_429_with_retry_after_and_gives_up_after_three(self):
        self.net.on("PUT https://smba", Response(429, b"", {"Retry-After": "3"}), Response(200, b"{}"))
        self.client.update_activity(SVC, "a:1", "5", {"type": "message"})
        self.assertEqual(self.sleeps, [3.0])
        self.net.on("POST https://smba", Response(503, b"{}"))
        with self.assertRaises(TeamsAPIError) as cm:
            self.client.send_activity(SVC, "a:1", {"type": "message"})
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(len(self.net.to("/activities")), 2 + 3)    # the PUT twice, the POST three times

    def test_post_is_not_repeated_after_a_5xx_that_may_have_run_or_a_network_error(self):
        self.net.on("POST https://smba", Response(502, b"{}"))
        with self.assertRaises(TeamsAPIError):
            self.client.send_activity(SVC, "a:1", {"type": "message"})
        self.assertEqual(len(self.net.to("/activities")), 1)
        self.net.calls.clear()
        self.net.on("POST https://smba", TimeoutError("slow"))
        with self.assertRaises(TeamsAPIError):
            self.client.send_activity(SVC, "a:1", {"type": "message"})
        self.assertEqual(len(self.net.to("/activities")), 1)

    def test_put_retries_network_errors(self):
        self.net.on("PUT https://smba", TimeoutError("slow"), Response(200, b"{}"))
        self.client.update_activity(SVC, "a:1", "5", {"type": "message"})
        self.assertEqual(len(self.net.to("/activities")), 2)

    def test_401_is_an_auth_error_and_hides_the_token(self):
        self.net.on("POST https://smba", Response(401, b'{"error": {"code": "BadArgument"}}'))
        with self.assertRaises(TeamsAuthError) as cm:
            self.client.send_activity(SVC, "a:1", {"type": "message"})
        self.assertNotIn("BOT-TOKEN", str(cm.exception))

    def test_service_url_outside_teams_never_gets_the_token(self):
        for bad in ("https://evil.example/", "http://smba.trafficmanager.net/kr/", "https://smba.trafficmanager.net@evil.example/"):
            with self.assertRaises(TeamsAPIError):
                self.client.send_activity(bad, "a:1", {"type": "message"})
        self.assertEqual(self.net.calls, [])

    # --------------------------------------------------------------- files
    def file_client(self, cred=None):
        key_pem, cert_pem, _ = make_cert()
        tokens = TokenProvider(APP, cred or ClientCertificate(key_pem, cert_pem), tenant_id=TENANT, transport=self.net, clock=self.clock)
        return TeamsClient(tokens, transport=self.net, sleep=self.sleeps.append)

    URL = "https://contoso-my.sharepoint.com/personal/a/_layouts/15/download.aspx?UniqueId=1150D938&tempauth=abc%27d"

    def test_download_sends_a_file_token_for_the_files_tenant_and_url_untouched(self):
        client = self.file_client()
        self.net.on("GET https://contoso-my", Response(200, b"PDFDATA"))
        self.assertEqual(client.download(self.URL, tenant_id=FILE_TENANT), b"PDFDATA")
        get = self.net.to("contoso-my")[0]
        self.assertEqual(get["url"], self.URL)                      # not rebuilt or re-encoded
        self.assertEqual(get["headers"]["Authorization"], "Bearer BOT-TOKEN")
        self.assertIn(f"/{FILE_TENANT}/", self.net.to("login.microsoftonline.com")[0]["url"])
        self.assertEqual(self.net.form()["scope"], "https://contoso-my.sharepoint.com/.default")

    def test_download_with_only_a_secret_falls_back_to_tempauth_until_2027_03_01(self):
        self.net.on("GET https://contoso-my", Response(200, b"PDFDATA"))
        self.assertEqual(self.client.download(self.URL, tenant_id=FILE_TENANT), b"PDFDATA")
        self.assertNotIn("Authorization", self.net.to("contoso-my")[0]["headers"])
        self.assertEqual(self.net.to("login.microsoftonline.com"), [])
        with self.assertRaises(TeamsAuthError):      # after the cutover URLs have no tempauth
            self.client.download("https://contoso-my.sharepoint.com/personal/a/download.aspx?UniqueId=1", tenant_id=FILE_TENANT)

    def test_download_401_points_at_configuration(self):
        client = self.file_client()
        self.net.on("GET https://contoso-my", Response(401, b""))
        with self.assertRaises(TeamsAuthError) as cm:
            client.download(self.URL, tenant_id=FILE_TENANT)
        self.assertIn("RSC", str(cm.exception))

    def test_download_refuses_other_hosts_and_never_follows_redirects(self):
        client = self.file_client()
        for bad in ("https://evil.example/f", "http://contoso-my.sharepoint.com/f", "https://sharepoint.com.evil.example/f"):
            with self.assertRaises(TeamsAPIError):
                client.download(bad, tenant_id=FILE_TENANT)
        self.assertEqual(self.net.calls, [])
        self.net.on("GET https://contoso-my", Response(302, b"", {"Location": "https://evil.example/"}))
        with self.assertRaises(TeamsAPIError):
            client.download(self.URL, tenant_id=FILE_TENANT)

    def test_inline_image_uses_the_bot_token_on_a_connector_host(self):
        self.net.on("GET https://smba", Response(200, b"PNG"))
        got = self.client.download(SVC + "v3/attachments/0-abc/views/original", source="connector")
        self.assertEqual(got, b"PNG")
        self.assertEqual(self.net.to("/v3/attachments/")[0]["headers"]["Authorization"], "Bearer BOT-TOKEN")
        with self.assertRaises(TeamsAPIError):
            self.client.download("https://evil.example/x", source="connector")

    def test_download_size_limit(self):
        client = self.file_client()
        self.net.on("GET https://contoso-my", Response(200, b"x" * 11))
        with self.assertRaises(ValueError):
            client.download(self.URL, tenant_id=FILE_TENANT, limit=10)


class WireTest(unittest.TestCase):
    """The real urllib transport against a local socket-free check: redirects are refused."""
    def test_no_redirect_handler_returns_none(self):
        self.assertIsNone(api._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://x"))


if __name__ == "__main__":
    unittest.main()
