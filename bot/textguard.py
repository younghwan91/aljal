"""Text the model hands the code to keep: what a person cannot see, and the secrets policy.yaml forbids.

The person who checks a note, a draft or a record reads what their screen shows; the next model run reads every
character. `visible` drops the characters in between (zero width, bidi controls, Unicode tag characters that spell
whole sentences nobody sees), so what is stored is what was read. `folded` is the form patterns are matched
against (fullwidth letters and decomposed Hangul read as usual). `holds_secret` is policy `secrets`: card and
resident registration numbers, API keys and private keys.
"""
from __future__ import annotations

import re
import unicodedata

ZWJ, VS16 = "\u200d", "\ufe0f"   # they make one emoji of several, or show a symbol as one
# invisible characters outside the categories below: fillers, variation selectors, the whole tag block
HIDDEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0"
                    "\U000e0000-\U000e0fff]")
HIDDEN_CATEGORIES = ("Cc", "Cf", "Co", "Cs")   # controls, format characters, private use, lone surrogates

_DIGIT_GAP = r"[- .\u2010-\u2015]?"
# a Hometax 승인번호 (8-8-8) holds 16 digits in a row and is not a card number
TAX_INVOICE_NO = re.compile(r"(?<![\w-])\d{8}-\d{8}-[0-9A-Za-z]{8}(?![\w-])")
CARDS = (
    re.compile(rf"(?<!\d)(?:\d{{4}}{_DIGIT_GAP}){{3}}\d{{4}}(?!\d)"),
    re.compile(rf"(?<!\d)3[47]\d{{2}}{_DIGIT_GAP}\d{{6}}{_DIGIT_GAP}\d{{5}}(?!\d)"),      # 15 digits (Amex)
)
# where a tag such as </thread> or <record id="x"> starts; an address (<a@b.com>, <https://…>) or <@U1> is none
TAG_START = re.compile(r"[<\uff1c\ufe64](?=\s*/|[A-Za-z][\w-]*(?:[\s/>\uff1e\ufe65]|$))")
SECRETS = (
    re.compile(r"(?<!\d)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]) ?[-\u2010-\u2015] ?[1-8]\d{6}(?!\d)"),  # 주민번호
    re.compile(r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}"
               r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})"),
    re.compile(r"(?<!\d)\d{8,10}:AA[A-Za-z0-9_-]{33}"),                                   # Telegram bot token
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def _symbol(text: str, i: int) -> bool:
    return 0 <= i < len(text) and unicodedata.category(text[i]) == "So"


def _kept(text: str, i: int) -> bool:
    ch = text[i]
    if ch in "\t\n\r":
        return True
    if ch == VS16:   # ⚠️, and 1️⃣
        return _symbol(text, i - 1) or text[i + 1:i + 2] == "\u20e3"
    if ch == ZWJ:    # 👨‍👩‍👧: between two symbols (the first may carry VS16 or a skin tone)
        before = i - 2 if text[i - 1:i] == VS16 or "\U0001f3fb" <= text[i - 1:i] <= "\U0001f3ff" else i - 1
        return _symbol(text, before) and _symbol(text, i + 1)
    return not (HIDDEN.match(ch) or unicodedata.category(ch) in HIDDEN_CATEGORIES)


def visible(text: str) -> str:
    """`text` without the characters nobody sees, composed (NFC). Line breaks and tabs stay."""
    return unicodedata.normalize("NFC", "".join(ch for i, ch in enumerate(text) if _kept(text, i)))


def unmarked(text: str) -> str:
    """`text` without HTML comment marks, which no record may hold."""
    while "<!--" in text or "-->" in text:   # again: taking one out can put another together
        text = text.replace("<!--", "").replace("-->", "")
    return text


def untagged(text: str) -> str:
    """Text somebody else wrote, for a `<tag>…</tag>` block of a prompt: `visible`, and no tag in it opens or closes
    a block (`‹/thread>`)."""
    return TAG_START.sub("‹", visible(text))


def folded(text: str) -> str:
    """The form to match patterns against: `visible`, with compatibility characters as their plain ones."""
    return unicodedata.normalize("NFKC", visible(text))


def _luhn(digits: str) -> bool:
    doubled = (int(d) * 2 for d in digits[-2::-2])
    return (sum(map(int, digits[-1::-2])) + sum(n // 10 + n % 10 for n in doubled)) % 10 == 0


def holds_secret(text: str) -> bool:
    plain = TAX_INVOICE_NO.sub(" ", folded(text))
    for pattern in CARDS:
        for m in pattern.finditer(plain):
            # digits in one run are also invoice and order numbers: a card only when its check digit holds
            if not m[0].isdigit() or _luhn(m[0]):
                return True
    return any(p.search(plain) for p in SECRETS)


def _masked_card(m: re.Match) -> str:
    if m[0].isdigit() and not _luhn(m[0]):
        return m[0]
    return "****-" + re.sub(r"\D", "", m[0])[-4:]


def redact(text: str) -> str:
    """`visible(text)` with everything `holds_secret` finds cut out, for text that is kept all the same (a file a
    person sent): a card number to its last 4 digits, anything else hidden."""
    shown = visible(text)
    if not holds_secret(shown):
        return shown
    parts = re.split(f"({TAX_INVOICE_NO.pattern})", folded(shown))   # odd parts: 승인번호, left as they are
    for i in range(0, len(parts), 2):
        for pattern in CARDS:
            parts[i] = pattern.sub(_masked_card, parts[i])
        for pattern in SECRETS:
            parts[i] = pattern.sub("(가림)", parts[i])
    return "".join(parts)
