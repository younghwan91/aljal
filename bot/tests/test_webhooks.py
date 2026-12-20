"""webhooks.py: one aiohttp server, a route per platform, verify first, bounded bodies and backlog."""
import json
import socket
import threading
import unittest
import urllib.request

from aiohttp.test_utils import TestClient, TestServer

from bot.webhooks import WebhookServer, Workers

SECRET = "s3cret"


def verify(headers, body):
    return headers.get("X-Secret") == SECRET


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.got = []
        self.done = threading.Event()
        self.web = WebhookServer(max_body=1000)

        def handle(payload, headers):
            self.got.append(payload)
            self.done.set()
        self.web.add("/hooks/test", verify, handle)
        self.web.add("/hooks/reply", lambda h, b: True, lambda payload, headers: {"echo": payload["n"]}, reply=True)
        self.client = TestClient(TestServer(self.web.app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def post(self, path, body, secret=SECRET):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        return await self.client.post(path, data=data, headers={"X-Secret": secret, "Content-Type": "application/json"})

    async def test_verified_payload_reaches_the_handler(self):
        resp = await self.post("/hooks/test", {"update_id": 1})
        self.assertEqual(resp.status, 200)
        self.assertTrue(self.done.wait(5))
        self.assertEqual(self.got, [{"update_id": 1}])

    async def test_wrong_secret_is_refused_and_not_handled(self):
        with self.assertLogs("bot.webhooks", "WARNING") as logs:
            resp = await self.post("/hooks/test", {"update_id": 1}, secret="nope")
        self.assertEqual(resp.status, 401)
        self.assertEqual(self.got, [])
        self.assertNotIn("nope", "\n".join(logs.output))                # headers never reach the log

    async def test_bounds_and_bad_input(self):
        self.assertEqual((await self.post("/hooks/test", b"x" * 2000)).status, 413)
        self.assertEqual((await self.post("/hooks/test", b"{not json")).status, 400)
        self.assertEqual((await self.client.post("/hooks/other", data=b"{}")).status, 404)
        self.assertEqual((await self.client.get("/hooks/test")).status, 405)
        self.assertEqual(await (await self.client.get("/healthz")).text(), "ok")
        self.assertEqual(self.got, [])

    async def test_reply_route_answers_with_the_handlers_json(self):
        resp = await self.post("/hooks/reply", {"n": 7})
        self.assertEqual((resp.status, await resp.json()), (200, {"echo": 7}))

    async def test_full_backlog_asks_to_retry(self):
        release = threading.Event()
        web = WebhookServer()
        web.add("/h", lambda h, b: True, lambda p, h: release.wait(5), workers=Workers(1, 1, "t"))
        async with TestClient(TestServer(web.app())) as client:
            self.assertEqual((await client.post("/h", data=b"{}")).status, 200)
            with self.assertLogs("bot.webhooks", "WARNING") as logs:
                self.assertEqual((await client.post("/h", data=b"{}")).status, 503)
            release.set()
        self.assertEqual(logs.output, ["WARNING:bot.webhooks:webhook /h: busy, asked the platform to retry"])

    def test_paths_are_unique(self):
        with self.assertRaises(ValueError):
            self.web.add("/hooks/test", verify, print)
        with self.assertRaises(ValueError):
            self.web.add("healthz", verify, print)


class ServeTests(unittest.TestCase):
    def test_start_listens_in_its_own_thread(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        web = WebhookServer("127.0.0.1", port)
        web.add("/hooks/x", verify, lambda p, h: None)
        web.start()
        self.addCleanup(web.stop)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
            self.assertEqual(resp.read(), b"ok")
        busy = WebhookServer("127.0.0.1", port)
        with self.assertRaises(RuntimeError):
            busy.start()


if __name__ == "__main__":
    unittest.main()
