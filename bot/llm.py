"""Gateway to the Anthropic Messages API: one place for client, prompt layout, fallback and cost.

Auth is `ANTHROPIC_API_KEY` from the environment (zero-argument client); it is never logged.

Every call is a streamed request. `stream` passes text deltas and tool-call starts to callbacks as they arrive
(the agent's progress message); `call` is the same without callbacks. Both return (Message, Usage), and both
hand the Usage to the meter (meter.py: one JSON line per call, the morning brief's "어제 AI 사용" line).

A failed call raises an `anthropic.APIError` however it failed, also in the middle of the stream (`failure_kind`
says what to tell the person), and `timeout` bounds the whole call, the SDK's retries included. What the API had
counted before the failure is metered and travels on the exception (`spent`).
"""
from __future__ import annotations

import functools
import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

import anthropic
import httpx2

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# When set, every request goes to this model whatever the role or flow asks for (a spending limit for trials
# and tests: ALJALTTAK_ONLY_MODEL=claude-haiku-5-5). A model without a price below is refused.
ONLY_MODEL_ENV = "ALJALTTAK_ONLY_MODEL"

# USD per 1M tokens: (input, output, cache read). Cache write is 1.25 x input.
WEB_SEARCH_USD = 0.01   # per search of the web_search server tool ($10 per 1,000); web_fetch costs only its tokens
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
}
# A request whose prompt (cache reads and writes included) is over this many tokens pays these prices instead.
LONG_PRICES: dict[str, tuple[int, tuple[float, float, float]]] = {
    "claude-haiku-5-5": (100_000, (0.50, 2.50, 0.05)),
}


class ConfigError(ValueError):
    """The bot's own model settings are wrong: no request was sent, and sending it again cannot help."""


def only_model() -> str:
    """The model every request is forced to, or "" (not set). An unknown id raises: a typo must not spend money."""
    name = os.environ.get(ONLY_MODEL_ENV, "").strip()
    if name and name not in PRICES:
        raise ConfigError(f"{ONLY_MODEL_ENV}={name!r} is not one of: {', '.join(PRICES)}")
    return name


@dataclass
class Usage:
    model: str
    input_tokens: int  # uncached input only; cache reads and writes are counted separately
    output_tokens: int
    cache_read: int
    cache_write: int
    ms: int
    first_ms: int | None = None   # to the first text or tool call of the answer (streamed calls with callbacks)
    web_searches: int = 0         # searches the web_search server tool ran in this call
    web_fetches: int = 0          # pages the web_fetch server tool read in this call (their cost is in the tokens)

    def cost_usd(self) -> float | None:
        name = self.model
        if name not in PRICES:  # a dated id such as claude-sonnet-5-5-20261001 is priced as its alias
            name = next((k for k in sorted(PRICES, key=len, reverse=True) if name.startswith(k + "-")), None)
        if name is None:
            return None
        inp, out, read = PRICES[name]
        if name in LONG_PRICES and self.input_tokens + self.cache_read + self.cache_write > LONG_PRICES[name][0]:
            inp, out, read = LONG_PRICES[name][1]
        return ((self.input_tokens * inp + self.output_tokens * out
                 + self.cache_read * read + self.cache_write * inp * 1.25) / 1e6
                + self.web_searches * WEB_SEARCH_USD)


T = TypeVar("T")


class OutputInvalid(Exception):
    """An L1 answer that is not the JSON its schema asks for. `usage` is what the call cost all the same, `stop`
    the answer's stop reason."""

    def __init__(self, reason: str, usage: Usage, stop: str | None = None):
        super().__init__(reason)
        self.usage = usage
        self.stop = stop


def spent(error: BaseException) -> Usage | None:
    """What a failed call cost: the usage the API had reported before it failed, or None (it never began answering)."""
    return getattr(error, "usage", None)


_BUSY_TYPES = ("rate_limit_error", "overloaded_error")
_REJECTED_STATUS = (400, 401, 402, 403, 404, 413)
_REJECTED_TYPES = ("invalid_request_error", "authentication_error", "billing_error", "permission_error",
                   "not_found_error", "request_too_large")


def failure_kind(error: BaseException) -> str:
    """What a failed call means for the person: "timeout", "busy" (rate limit, overload: later works), "rejected"
    (a bad key, no credit, a spending cap, an unknown model, a request the API refuses: sending it again cannot
    help) or "failed" (the rest). By error type, not class: an error inside a stream is a plain APIStatusError with
    status 200."""
    if isinstance(error, anthropic.APITimeoutError):
        return "timeout"
    if isinstance(error, ConfigError):
        return "rejected"
    if not isinstance(error, anthropic.APIStatusError):
        return "failed"
    status, kind = error.status_code, getattr(error, "type", None)
    if getattr(error, "error_code", None) == "enforced_spend_limit_reached":   # a 429, but waiting does not help
        return "rejected"
    if kind in _BUSY_TYPES or status in (429, 529):
        return "busy"
    if kind == "timeout_error" or status == 504:
        return "timeout"
    if kind in _REJECTED_TYPES or status in _REJECTED_STATUS:
        return "rejected"
    return "failed"


# 400s about the account, not the request: a spend limit the organization set (documented) and no credit left.
# Neither has an error code, so the message's start is all there is to go by.
_ACCOUNT_400 = ("You have reached your specified", "Your credit balance is too low")


def key_rejected(error: BaseException) -> bool:
    """Whether the API refused the key or the account (authentication, billing, permission, spend limit): every
    call fails until an admin acts. A request the API refuses for what is in it is not one."""
    if not isinstance(error, anthropic.APIStatusError):
        return False
    if getattr(error, "error_code", None) == "enforced_spend_limit_reached":
        return True
    if getattr(error, "type", None) in ("authentication_error", "billing_error", "permission_error") \
            or error.status_code in (401, 402, 403):
        return True
    return error.status_code == 400 and str(getattr(error, "api_message", None) or "").startswith(_ACCOUNT_400)


def _request() -> httpx2.Request:
    """A stand-in for the request of an SDK error raised here."""
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


class _Expired(Exception):
    """The call's time was up before a retry: not an SDK error, so the SDK does not retry it."""


class _TimedStream(httpx2.SyncByteStream):
    """A response body that stops at the deadline. The read timeout alone never does while pings keep arriving."""

    def __init__(self, inner: httpx2.SyncByteStream, deadline: float):
        self.inner, self.deadline = inner, deadline

    def __iter__(self):
        for chunk in self.inner:
            if time.monotonic() > self.deadline:
                raise httpx2.ReadTimeout("the answer ran past the call's time limit")
            yield chunk

    def close(self) -> None:
        self.inner.close()


def _retry_after(headers) -> float | None:
    for name, scale in (("retry-after-ms", 1000), ("retry-after", 1)):
        try:
            return float(headers[name]) / scale
        except (KeyError, ValueError):
            pass
    return None


def _within(deadline: float):
    """SDK middleware (it runs once per attempt) that holds a call to `deadline`. The SDK's own `timeout` is per
    attempt and per read, and it sleeps whatever retry-after says."""
    def middleware(request, call_next):
        left = deadline - time.monotonic()
        if left <= 0:
            raise _Expired
        response = call_next(request.copy(timeout=left))
        http = response.http_response
        if http.is_success:
            http.stream = _TimedStream(http.stream, deadline)
        elif (wait := _retry_after(http.headers)) is not None and time.monotonic() + wait >= deadline:
            http.headers["x-should-retry"] = "false"   # the error itself now, not a sleep past the limit
        return response
    return middleware


def _as_api_error(error: Exception) -> Exception:
    """The SDK wraps a transport failure only until the answer starts: one in the middle of a stream comes out as
    the HTTP library's own exception."""
    if isinstance(error, (_Expired, httpx2.TimeoutException)):
        return anthropic.APITimeoutError(request=_request())
    if isinstance(error, httpx2.HTTPError):
        return anthropic.APIConnectionError(request=_request())
    return error


def _without_declined(content: list) -> list:
    """An answer a server-side fallback finished partway, without the declined model's thinking and tool calls:
    they must not run or be sent back (its text stays: the fallback model continued it)."""
    last = max((i for i, b in enumerate(content) if getattr(b, "type", "") == "fallback"), default=0)
    return [b for i, b in enumerate(content)
            if i >= last or getattr(b, "type", "") not in ("thinking", "redacted_thinking", "tool_use")]


@functools.lru_cache(maxsize=32)
def json_schema(model: type) -> dict:
    """The API's form of a pydantic model's JSON schema (constraints it does not take move into descriptions;
    `parse` still checks them on the answer)."""
    from anthropic import transform_schema
    return transform_schema(model)


def usage_of(message, model: str, start: float, first: float | None = None) -> Usage:
    u = message.usage
    return Usage(
        model=getattr(message, "model", None) or model,  # a server-side fallback may have answered
        input_tokens=u.input_tokens or 0,
        output_tokens=u.output_tokens or 0,
        cache_read=getattr(u, "cache_read_input_tokens", 0) or 0,
        cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0,
        ms=int((time.monotonic() - start) * 1000),
        first_ms=None if first is None else int((first - start) * 1000),
        web_searches=getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0,
        web_fetches=getattr(getattr(u, "server_tool_use", None), "web_fetch_requests", 0) or 0,
    )


MAX_SOURCES = 8   # cited pages listed under an answer; the rest are counted


def _get(block, key, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def cited_sources(content) -> list[tuple[str, str]]:
    """(url, title) of each web page the answer's text cites (web_search citations), in order, each url once."""
    out: dict[str, str] = {}
    for b in content:
        if _get(b, "type") != "text":
            continue
        for c in _get(b, "citations") or ():
            url = _get(c, "url")
            if url and url not in out:
                out[url] = (_get(c, "title") or "").strip()
    return list(out.items())


def sources_text(sources: list[tuple[str, str]]) -> str:
    """The cited pages as lines under an answer, so the person sees where each fact came from. `<url>` keeps
    Discord and Slack from unfolding a preview of every page."""
    lines = [f"- {title} <{url}>" if title else f"- <{url}>" for url, title in sources[:MAX_SOURCES]]
    if len(sources) > MAX_SOURCES:
        lines.append(f"- 외 {len(sources) - MAX_SOURCES}곳")
    return "출처\n" + "\n".join(lines)


def serialize(content) -> list[dict]:
    """Message content (a string, SDK blocks, test namespaces or dicts) as plain dicts: what the history stores and
    what a person is shown (`answer_text`). Thinking and the web tools' blocks (server_tool_use and their results:
    large, and only valid in the turn that ran them) are dropped. Text blocks next to each other (a sentence the API
    splits around its citations) become one, and the pages the text cites go under it."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out = []
    prev = None
    for b in content:
        kind = _get(b, "type")
        if kind == "text" and prev == "text":
            out[-1]["text"] += _get(b, "text") or ""
        elif kind == "text":
            out.append({"type": "text", "text": _get(b, "text") or ""})
        elif kind == "tool_use":
            out.append({"type": "tool_use", "id": _get(b, "id"), "name": _get(b, "name"),
                        "input": _get(b, "input")})
        elif kind == "tool_result":
            block = {"type": "tool_result", "tool_use_id": _get(b, "tool_use_id"), "content": _get(b, "content")}
            if _get(b, "is_error"):
                block["is_error"] = True
            out.append(block)
        prev = kind
    if sources := cited_sources(content):   # a citation sits on a text block that has text
        last = next(b for b in reversed(out) if b["type"] == "text" and b["text"].strip())
        last["text"] = last["text"].rstrip() + "\n\n" + sources_text(sources)
    return out


def answer_text(content) -> str:
    """What a person is shown of an answer: its text passages one per line (a tool call between them splits them),
    the pages they cite listed under the last."""
    return "\n".join(t for b in serialize(content) if b["type"] == "text" and (t := b["text"].strip()))


MAX_BREAKPOINTS = 4  # the API's limit of cache_control markers per request (tools, system and messages)
EPHEMERAL = {"type": "ephemeral"}


def system_blocks(rules: str, skills: list[tuple[str, str]], memory: str, agents: str = "") -> list[dict]:
    """System prompt as text blocks: rules, the records repo's AGENTS.md, skills, memory.
    One cache breakpoint on the last block, so the whole fixed part is read from cache."""
    blocks = [{"type": "text", "text": rules}]
    if agents:
        blocks.append({"type": "text", "text": f'<document path="AGENTS.md">{agents}</document>'})
    blocks += [{"type": "text", "text": f'<skill path="{path}">{text}</skill>'} for path, text in skills]
    if memory:
        blocks.append({"type": "text", "text": memory})
    blocks[-1]["cache_control"] = dict(EPHEMERAL)
    return blocks


def _has_breakpoint(block) -> bool:
    return isinstance(block, dict) and "cache_control" in block


def with_rolling_breakpoint(messages: list[dict]) -> list[dict]:
    """A copy of messages with one cache breakpoint, on the last content block of the last user message
    (the newest tool_result, or the request on the first call), so earlier turns are read from cache.
    Markers anywhere else are dropped; the caller's list and blocks are left unchanged."""
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=None)
    out = []
    for i, m in enumerate(messages):
        content = m.get("content")
        if m.get("role") != "user" or not content:
            out.append(m)
            continue
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        blocks = [{k: v for k, v in b.items() if k != "cache_control"} if _has_breakpoint(b) else b
                  for b in content]
        if i == last_user and isinstance(blocks[-1], dict):
            blocks[-1] = {**blocks[-1], "cache_control": dict(EPHEMERAL)}
        out.append({**m, "content": blocks})
    return out


def count_breakpoints(system: list[dict], messages: list[dict], tools: list[dict]) -> int:
    n = sum(_has_breakpoint(b) for b in system) + sum(_has_breakpoint(t) for t in tools)
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            n += sum(_has_breakpoint(b) for b in content)
    return n


class LLM:
    def __init__(self, client=None, meter=None):
        self._client = client
        self.meter = meter   # meter.Meter, or None: no usage log
        # called with each failed call that is `key_rejected` (main.build sets it: a DM to the admin)
        self.on_key_rejected: Callable[[BaseException], None] | None = None

    def _get_client(self):
        if self._client is None:
            self._client = anthropic.Anthropic()
        return self._client

    def call(self, *, model: str, system: list[dict], messages: list[dict],
             tools: list[dict], max_tokens: int = 16000, timeout: float | None = None,
             flow: str = "", tier: str = "", output_config: dict | None = None,
             tags: dict | None = None):
        """One request, read to the end. Returns (Message, Usage)."""
        return self.stream(model=model, system=system, messages=messages, tools=tools, max_tokens=max_tokens,
                           timeout=timeout, flow=flow, tier=tier, output_config=output_config, tags=tags)

    def stream(self, *, model: str, system: list[dict], messages: list[dict],
               tools: list[dict], max_tokens: int = 16000, timeout: float | None = None,
               on_text: Callable[[str], None] | None = None, on_tool: Callable[[str], None] | None = None,
               flow: str = "", tier: str = "", output_config: dict | None = None,
               tags: dict | None = None, container: str | None = None):
        """Like `call`, but `on_text(delta)` gets each piece of answer text and `on_tool(name)` each tool call
        (a server tool's too: web_search) as it starts, while the answer is still being written. A failing callback
        is logged and ignored. `flow` and `tier` ("L1", "L2") label the meter line. `output_config` asks for
        structured output (L1). `tags` (staff, team, prj, turn, owner, span) go into the meter row. `container` is
        the id of the code container an earlier call of the same turn opened (the web tools filter results in one)."""
        n = count_breakpoints(system, messages, tools)
        if n > MAX_BREAKPOINTS:  # the API would answer 400; a bug in how the request was built
            raise ValueError(f"{n} cache breakpoints in one request (at most {MAX_BREAKPOINTS})")
        model = only_model() or model
        client = self._get_client()
        kwargs = dict(model=model, system=system, messages=messages, max_tokens=max_tokens)
        if tools:
            kwargs["tools"] = tools
        if output_config is not None:
            kwargs["output_config"] = output_config
        if timeout is not None:
            kwargs["timeout"] = timeout
            if hasattr(client, "with_middleware"):   # the SDK's client (test doubles have none)
                client = client.with_middleware(_within(time.monotonic() + timeout))
        if container:
            kwargs["container"] = container
        if model.startswith("claude-haiku"):
            api = client.messages
        else:
            api = client.beta.messages
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
        start = time.monotonic()
        first = None
        stream = None
        try:
            with api.stream(**kwargs) as stream:
                if on_text is not None or on_tool is not None:
                    for event in stream:
                        if event.type == "text":
                            first = first if first is not None else time.monotonic()
                            _safe(on_text, event.text)
                        elif (event.type == "content_block_start"
                              and getattr(event.content_block, "type", "") in ("tool_use", "server_tool_use")):
                            first = first if first is not None else time.monotonic()
                            _safe(on_tool, event.content_block.name)
                message = stream.get_final_message()
            if message.stop_reason is None:   # the body ended cleanly, without the end of the answer
                raise anthropic.APIConnectionError(message="the stream ended before the answer did",
                                                   request=_request())
        except Exception as e:
            error = _as_api_error(e)
            try:
                partial = stream.current_message_snapshot
            except (AttributeError, AssertionError):   # it never began answering: nothing was counted
                partial = None
            if partial is not None:
                error.usage = self._count(usage_of(partial, model, start, first), flow, tier, tags)
            if self.on_key_rejected is not None and key_rejected(error):
                try:
                    self.on_key_rejected(error)
                except Exception:   # the caller still gets the API's own error
                    log.exception("could not report the rejected API key")
            if error is e:
                raise
            raise error from e
        message.content = _without_declined(message.content)
        return message, self._count(usage_of(message, model, start, first), flow, tier, tags)

    def _count(self, usage: Usage, flow: str, tier: str, tags: dict | None) -> Usage:
        log.info("llm model=%s in=%d out=%d cache_read=%d ms=%d", usage.model, usage.input_tokens,
                 usage.output_tokens, usage.cache_read, usage.ms)
        if self.meter is not None:
            self.meter.record(usage, flow=flow, tier=tier, **({"tags": tags} if tags else {}))
        return usage

    def parse(self, *, model: str, system: list[dict], messages: list[dict], output: type[T],
              max_tokens: int = 8000, timeout: float | None = None, flow: str = "",
              tags: dict | None = None) -> tuple[T, Usage]:
        """L1: one call whose answer is JSON in the shape of the pydantic model `output` (structured output,
        `output_config.format`), validated here. No tools. Raises `OutputInvalid` (with the usage) when the
        answer is not that shape: a refusal, a cut-off answer, or values the model's validators reject.
        `tags` go into the meter row, as in `stream`."""
        import pydantic

        message, usage = self.call(model=model, system=system, messages=messages, tools=[],
                                   max_tokens=max_tokens, timeout=timeout, flow=flow, tier="L1",
                                   output_config={"format": {"type": "json_schema", "schema": json_schema(output)}},
                                   tags=tags)
        stop = getattr(message, "stop_reason", None)
        if stop in ("refusal", "max_tokens"):
            raise OutputInvalid(f"stop_reason {stop}", usage, stop)
        text = "".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", "") == "text")
        try:
            return output.model_validate_json(text), usage
        except pydantic.ValidationError as e:
            raise OutputInvalid(f"{e.error_count()} validation error(s): {e.errors()[0].get('msg', '')}", usage) from e


def _safe(callback, value) -> None:
    if callback is None:
        return
    try:
        callback(value)
    except Exception:  # a progress message must never break the answer
        log.debug("stream callback failed", exc_info=True)
