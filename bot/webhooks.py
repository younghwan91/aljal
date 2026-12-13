"""One HTTP server for every platform that delivers by webhook (Telegram now; Teams, NAVER WORKS, KakaoWork later).

    web = WebhookServer("0.0.0.0", 8080)
    web.add("/hooks/telegram", verify=lambda headers, body: ..., handle=lambda payload, headers: ...)
    web.start()            # its own thread and asyncio loop; returns once listening

Only this edge is asyncio (spec "동시성 모델"). Per request it

1. refuses bodies over `max_body` (413) and slow bodies (`read_timeout`, 408),
2. runs the route's `verify(headers, body)` off the loop (`asyncio.to_thread`): the platform's
   signature or secret check; False -> 401, nothing else happens,
3. parses JSON (400 when it is not),
4. either hands `handle(payload, headers)` to the route's bounded worker pool and answers 200 at
   once (503 when the pool's backlog is full, so the platform retries later), or, for routes made
   with `reply=True`, runs it in a thread and answers with what it returns as JSON
   (within `reply_timeout`, else 504).

Headers and bodies are never logged: they carry secrets and people's messages.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024        # webhook payloads are small JSON; files are downloaded separately
READ_TIMEOUT = 10.0           # seconds to receive a request body
REPLY_TIMEOUT = 10.0          # seconds a reply=True handler may take

Verify = Callable[[Mapping[str, str], bytes], bool]
Handle = Callable[[Any, Mapping[str, str]], Any]


class Workers:
    """A thread pool with a cap on the work waiting or running in it."""

    def __init__(self, workers: int, backlog: int, name: str):
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name)
        self.slots = threading.BoundedSemaphore(backlog)

    def submit(self, fn: Callable, *args, block: bool = False, timeout: float | None = None) -> bool:
        """Queue fn(*args); False when the backlog is full (after `timeout` when `block`)."""
        if not self.slots.acquire(blocking=block, timeout=timeout if block else None):
            return False

        def run():
            try:
                fn(*args)
            except Exception:
                log.exception("%s failed", getattr(fn, "__name__", "job"))
            finally:
                self.slots.release()
        try:
            self.pool.submit(run)
        except RuntimeError:   # shut down
            self.slots.release()
            return False
        return True


@dataclass
class Route:
    path: str
    verify: Verify
    handle: Handle
    workers: Workers
    reply: bool = False


class WebhookServer:
    def __init__(self, host: str = "0.0.0.0", port: int = 8080, max_body: int = MAX_BODY,
                 read_timeout: float = READ_TIMEOUT, reply_timeout: float = REPLY_TIMEOUT):
        self.host, self.port = host, port
        self.max_body, self.read_timeout, self.reply_timeout = max_body, read_timeout, reply_timeout
        self.routes: dict[str, Route] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self._runner = None

    def add(self, path: str, verify: Verify, handle: Handle, workers: Workers | None = None,
            reply: bool = False) -> Route:
        if not path.startswith("/") or path in self.routes or path == "/healthz":
            raise ValueError(f"webhook path {path!r} is taken or not absolute")
        route = Route(path, verify, handle, workers or Workers(4, 64, "aljal-hook"), reply)
        self.routes[path] = route
        return route

    # ---------------------------------------------------------------- the aiohttp app

    def app(self):
        from aiohttp import web
        app = web.Application(client_max_size=self.max_body)
        app.router.add_get("/healthz", self._health)
        for path in self.routes:
            app.router.add_post(path, self._handle)
        return app

    async def _health(self, request):
        from aiohttp import web
        return web.Response(text="ok")

    async def _handle(self, request):
        from aiohttp import web
        route = self.routes[request.path]
        if request.content_length is not None and request.content_length > self.max_body:
            return web.Response(status=413)
        try:
            body = await asyncio.wait_for(request.read(), self.read_timeout)
        except web.HTTPRequestEntityTooLarge:
            return web.Response(status=413)
        except asyncio.TimeoutError:
            return web.Response(status=408)
        headers = dict(request.headers)
        try:
            ok = await asyncio.to_thread(route.verify, headers, body)
        except Exception:
            log.exception("webhook %s: verify failed", route.path)
            ok = False
        if not ok:
            log.warning("webhook %s: request refused (signature or secret did not match)", route.path)
            return web.Response(status=401)
        try:
            payload = json.loads(body or b"null")
        except ValueError:
            return web.Response(status=400)
        if route.reply:
            try:
                result = await asyncio.wait_for(asyncio.to_thread(route.handle, payload, headers), self.reply_timeout)
            except asyncio.TimeoutError:
                return web.Response(status=504)
            except Exception:
                log.exception("webhook %s failed", route.path)
                return web.Response(status=500)
            return web.json_response(result) if result is not None else web.Response(status=200)
        if not route.workers.submit(route.handle, payload, headers):
            log.warning("webhook %s: busy, asked the platform to retry", route.path)
            return web.Response(status=503)
        return web.Response(status=200)

    # ---------------------------------------------------------------- lifecycle

    def start(self, timeout: float = 30) -> None:
        """Listen on host:port in a background thread with its own event loop."""
        from aiohttp import web
        ready = threading.Event()
        failed: list[BaseException] = []

        async def serve():
            self._runner = web.AppRunner(self.app(), access_log=None, shutdown_timeout=5)
            await self._runner.setup()
            await web.TCPSite(self._runner, self.host, self.port).start()

        def run():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(serve())
            except BaseException as e:   # port taken, bad host
                failed.append(e)
                ready.set()
                self.loop.close()
                return
            ready.set()
            try:
                self.loop.run_forever()
            finally:
                self.loop.close()

        threading.Thread(target=run, name="aljal-webhooks", daemon=True).start()
        if not ready.wait(timeout):
            raise RuntimeError("webhook server did not start")
        if failed:
            raise RuntimeError(f"webhook server could not listen on {self.host}:{self.port}") from failed[0]
        log.info("webhook server on %s:%s: %s", self.host, self.port, ", ".join(sorted(self.routes)))

    def stop(self) -> None:
        if self.loop and self._runner:
            asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self.loop).result(10)
            self.loop.call_soon_threadsafe(self.loop.stop)
