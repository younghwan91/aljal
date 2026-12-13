"""NAVER WORKS callback authentication.

Every callback is an HTTPS POST with `X-WORKS-BotId` and `X-WORKS-Signature`. The signature is
Base64(HMAC-SHA256(raw request body, Bot Secret)). Verify the raw bytes exactly as received,
before parsing the JSON, and answer HTTP 200 quickly (process the event afterwards).
https://developers.worksmobile.com/kr/docs/bot-callback
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Mapping

SIGNATURE_HEADER = "X-WORKS-Signature"
BOT_ID_HEADER = "X-WORKS-BotId"


def sign(body: bytes, secret: str) -> str:
    """The signature NAVER WORKS would send for `body` (also what the tests send)."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _header(headers: Mapping[str, str], name: str) -> str:
    # The docs say header names are case-insensitive and their spelling may change.
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return ""


def verify_signature(body: bytes, signature: str, secret: str) -> bool:
    if not secret or not signature:
        return False
    return hmac.compare_digest(sign(body, secret).encode("ascii"), signature.strip().encode("utf-8", "replace"))


def verify_request(headers: Mapping[str, str], body: bytes, secret: str, bot_id: str | int | None = None) -> bool:
    """True when the signature is valid and, if `bot_id` is given, the callback is for that bot."""
    if not verify_signature(body, _header(headers, SIGNATURE_HEADER), secret):
        return False
    if bot_id is not None and _header(headers, BOT_ID_HEADER) not in ("", str(bot_id)):
        return False
    return True
