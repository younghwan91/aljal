"""A fake Messages API on localhost, for the real `anthropic` client: its retries, its stream parsing and its
exception classes are what the tests run.

Each request takes the next reply of the script (the last one repeats). A reply is a function of the request
handler: `status` answers with an error, `answer` streams a whole message, and the pieces (`start`, `text`,
`tool`, `stop`, `drop`, ...) build broken streams with `stream`.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic

MODEL = "claude-sonnet-5-5"


def status(code: int, kind: str, message: str = "nope", headers: dict | None = None, error_code: str = ""):
    """An error answer of the API: `{"type": "error", "error": {"type": kind, ...}}`."""
    def reply(handler):
        error = {"type": kind, "message": message}
        if error_code:
            error["details"] = {"error_code": error_code}
        body = json.dumps({"type": "error", "error": error}).encode()
        handler.send_response(code)
        handler.send_header("content-type", "application/json")
        handler.send_header("content-length", str(len(body)))
        for name, value in (headers or {}).items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(body)
    return reply


def event(name: str, data: dict):
    def step(handler):
        handler.chunk(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
    return step


def start(model: str = MODEL, input_tokens: int = 100, output_tokens: int = 1, cache_read: int = 0):
    return event("message_start", {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens,
                                         "cache_read_input_tokens": cache_read,
                                         "cache_creation_input_tokens": 0}}})


def block(index: int, content: dict, *deltas: dict, stop: bool = True):
    def step(handler):
        event("content_block_start", {"type": "content_block_start", "index": index,
                                      "content_block": content})(handler)
        for delta in deltas:
            event("content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta})(handler)
        if stop:
            event("content_block_stop", {"type": "content_block_stop", "index": index})(handler)
    return step


def text(value: str, index: int = 0, stop: bool = True):
    return block(index, {"type": "text", "text": ""}, {"type": "text_delta", "text": value}, stop=stop)


def thinking(index: int = 0):
    """A thinking block as Haiku 5.5 sends it by default: no text, only a signature."""
    return block(index, {"type": "thinking", "thinking": "", "signature": ""},
                 {"type": "signature_delta", "signature": "sig"})


def tool(name: str, raw_json: str, index: int = 0, stop: bool = True, id: str = "toolu_1"):
    return block(index, {"type": "tool_use", "id": id, "name": name, "input": {}},
                 {"type": "input_json_delta", "partial_json": raw_json}, stop=stop)


def server_tool(name: str = "web_search", index: int = 0):
    return block(index, {"type": "server_tool_use", "id": "srvtoolu_1", "name": name, "input": {}},
                 {"type": "input_json_delta", "partial_json": '{"query": "x"}'})


def stop(reason: str = "end_turn", output_tokens: int = 50):
    def step(handler):
        event("message_delta", {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None},
                                "usage": {"output_tokens": output_tokens}})(handler)
        event("message_stop", {"type": "message_stop"})(handler)
    return step


def error_event(kind: str, message: str = "nope"):
    """An error inside a stream that already answered 200."""
    return event("error", {"type": "error", "error": {"type": kind, "message": message}})


def drop(handler):
    """The connection goes away with the stream unfinished (no last chunk)."""
    handler.wfile.flush()
    handler.connection.shutdown(2)
    handler.dropped = True


def pause(seconds: float):
    def step(handler):
        handler.wfile.flush()
        handler.server.stopping.wait(seconds)
    return step


def pings(seconds: float, every: float = 0.05):
    """The stream stays alive and says nothing."""
    def step(handler):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not handler.server.stopping.wait(every):
            event("ping", {"type": "ping"})(handler)
    return step


def stream(*steps):
    """A 200 event stream of `steps`, sent chunked; `drop` among them leaves it unterminated."""
    def reply(handler):
        handler.send_response(200)
        handler.send_header("content-type", "text/event-stream")
        handler.send_header("transfer-encoding", "chunked")
        handler.end_headers()
        for step in steps:
            step(handler)
            if handler.dropped:
                return
        handler.wfile.write(b"0\r\n\r\n")
    return reply


def answer(*blocks, reason: str = "end_turn", model: str = MODEL, input_tokens: int = 100,
           output_tokens: int = 50):
    return stream(start(model, input_tokens=input_tokens), *blocks, stop(reason, output_tokens))


def silent(seconds: float):
    """No answer at all, not even headers."""
    def reply(handler):
        handler.server.stopping.wait(seconds)
    return reply


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    dropped = False

    def log_message(self, *args):
        pass

    def chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        with server.lock:
            server.requests.append({"path": self.path, "headers": dict(self.headers), "body": body,
                                    "at": time.monotonic()})
            reply = server.script[min(len(server.requests), len(server.script)) - 1]
        self.close_connection = True
        try:
            reply(self)
        except OSError:   # the client hung up first
            pass


class FakeAPI:
    """`with FakeAPI(reply, ...) as api:` then `api.client()` is a real `anthropic.Anthropic` pointed at it."""

    def __init__(self, *script):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.lock = threading.Lock()
        self.server.stopping = threading.Event()
        self.server.requests = []
        self.server.script = list(script) or [answer(text("ok"))]

    @property
    def requests(self) -> list[dict]:
        return self.server.requests

    def script(self, *replies) -> None:
        self.server.script = list(replies)
        self.server.requests.clear()

    def client(self, **kwargs) -> anthropic.Anthropic:
        host, port = self.server.server_address
        return anthropic.Anthropic(api_key="test-key", base_url=f"http://{host}:{port}", **kwargs)

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.stopping.set()
        self.server.shutdown()
        self.server.server_close()
