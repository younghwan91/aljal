"""Gateway to the Anthropic Messages API: one place for client, prompt layout, fallback and cost.

Auth is `ANTHROPIC_API_KEY` from the environment (zero-argument client); it is never logged.
"""
from __future__ import annotations

import functools
import logging
import time
from dataclasses import dataclass
from typing import TypeVar

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD per 1M tokens: (input, output, cache read). Cache write is 1.25 x input.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
}


@dataclass
class Usage:
    model: str
    input_tokens: int  # uncached input only; cache reads and writes are counted separately
    output_tokens: int
    cache_read: int
    cache_write: int
    ms: int

    def cost_usd(self) -> float | None:
        price = PRICES.get(self.model)
        if price is None:  # a dated id such as claude-sonnet-5-5-20261001 is priced as its alias
            price = next((PRICES[k] for k in sorted(PRICES, key=len, reverse=True)
                          if self.model.startswith(k + "-")), None)
        if price is None:
            return None
        inp, out, read = price
        return (self.input_tokens * inp + self.output_tokens * out
                + self.cache_read * read + self.cache_write * inp * 1.25) / 1e6


T = TypeVar("T")


class OutputInvalid(Exception):
    """An L1 answer that is not the JSON its schema asks for. `usage` is what the call cost all the same."""

    def __init__(self, reason: str, usage: Usage):
        super().__init__(reason)
        self.usage = usage


@functools.lru_cache(maxsize=32)
def json_schema(model: type) -> dict:
    """The API's form of a pydantic model's JSON schema (constraints it does not take move into descriptions;
    `parse` still checks them on the answer)."""
    from anthropic import transform_schema
    return transform_schema(model)


def usage_of(message, model: str, start: float) -> Usage:
    u = message.usage
    return Usage(
        model=getattr(message, "model", None) or model,  # a server-side fallback may have answered
        input_tokens=u.input_tokens or 0,
        output_tokens=u.output_tokens or 0,
        cache_read=getattr(u, "cache_read_input_tokens", 0) or 0,
        cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0,
        ms=int((time.monotonic() - start) * 1000),
    )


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
    def __init__(self, client=None):
        self._client = client

    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def call(self, *, model: str, system: list[dict], messages: list[dict],
             tools: list[dict], max_tokens: int = 16000, timeout: float | None = None,
             output_config: dict | None = None):
        n = count_breakpoints(system, messages, tools)
        if n > MAX_BREAKPOINTS:  # the API would answer 400; a bug in how the request was built
            raise ValueError(f"{n} cache breakpoints in one request (at most {MAX_BREAKPOINTS})")
        client = self._get_client()
        kwargs = dict(model=model, system=system, messages=messages, max_tokens=max_tokens)
        if tools:
            kwargs["tools"] = tools
        if output_config is not None:
            kwargs["output_config"] = output_config
        if timeout is not None:
            kwargs["timeout"] = timeout
        if model.startswith("claude-haiku"):
            api = client.messages
        else:
            api = client.beta.messages
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
        start = time.monotonic()
        with api.stream(**kwargs) as stream:
            message = stream.get_final_message()
        usage = usage_of(message, model, start)
        log.info("llm model=%s in=%d out=%d cache_read=%d ms=%d", usage.model, usage.input_tokens,
                 usage.output_tokens, usage.cache_read, usage.ms)
        return message, usage

    def parse(self, *, model: str, system: list[dict], messages: list[dict], output: type[T],
              max_tokens: int = 8000, timeout: float | None = None) -> tuple[T, Usage]:
        """L1: one call whose answer is JSON in the shape of the pydantic model `output` (structured output,
        `output_config.format`), validated here. No tools. Raises `OutputInvalid` (with the usage) when the
        answer is not that shape: a refusal, a cut-off answer, or values the model's validators reject."""
        import pydantic

        message, usage = self.call(model=model, system=system, messages=messages, tools=[],
                                   max_tokens=max_tokens, timeout=timeout,
                                   output_config={"format": {"type": "json_schema", "schema": json_schema(output)}})
        stop = getattr(message, "stop_reason", None)
        if stop in ("refusal", "max_tokens"):
            raise OutputInvalid(f"stop_reason {stop}", usage)
        text = "".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", "") == "text")
        try:
            return output.model_validate_json(text), usage
        except pydantic.ValidationError as e:
            raise OutputInvalid(f"{e.error_count()} validation error(s): {e.errors()[0].get('msg', '')}", usage) from e
