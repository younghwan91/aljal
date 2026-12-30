#!/usr/bin/env python3
"""Draws the default staff pictures (original flat characters) as SVG and renders each to PNG with Chrome.

    python3 docs/assets/avatars/make.py --chrome chromium

Discord takes a PNG for a webhook's avatar, so the PNGs are committed next to this file.
"""
from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIZE = 256
TEAM_BG = {"secretary": "#6d5bd0", "product": "#e0764a", "dev": "#2f7de1", "infra": "#2f9e77",
           "marketing": "#d6497a", "sales": "#c08a12", "support": "#2a9bb0"}
SKIN = ("#f6d3b3", "#eab98f", "#d29a6e", "#a8714a", "#7c5136")
HAIR = ("#1f1b1d", "#4a2f23", "#8a5a2b", "#c98b3c", "#8f8f98", "#6b2e3f", "#1d2f55")
SHIRT = ("#ffffff", "#24292f", "#ffd66b", "#bfe3ff", "#ffc7b8", "#c9efd4")

# name: team, lead, skin, hair colour, hair style, shirt, extra, mouth
STAFF = {
    "clara":  ("secretary", True, 0, 1, "long", 4, "earrings", "smile"),
    "taylor": ("product", True, 1, 0, "long", 0, "glasses", "smile"),
    "nora":   ("product", False, 0, 3, "long", 3, "", "open"),
    "iris":   ("product", False, 2, 5, "bun", 2, "beret", "smile"),
    "vera":   ("product", False, 3, 0, "bun", 5, "round", "smile"),
    "jordan": ("dev", True, 2, 1, "short", 1, "headphones", "flat"),
    "alex":   ("dev", False, 0, 2, "spiky", 3, "", "grin"),
    "ben":    ("dev", False, 4, 0, "buzz", 2, "glasses", "smile"),
    "sam":    ("dev", False, 1, 4, "swoop", 0, "round", "flat"),
    "owen":   ("infra", True, 3, 0, "short", 0, "headset", "smile"),
    "kai":    ("infra", False, 1, 6, "spiky", 1, "cap", "grin"),
    "casey":  ("marketing", True, 4, 5, "curly", 2, "earrings", "open"),
    "mika":   ("marketing", False, 0, 5, "bob", 4, "clip", "grin"),
    "quinn":  ("marketing", False, 2, 4, "short", 1, "square", "flat"),
    "leo":    ("sales", True, 1, 2, "swoop", 1, "tie", "grin"),
    "ella":   ("sales", False, 3, 1, "bun", 0, "earrings", "smile"),
    "zoe":    ("support", True, 0, 3, "long", 0, "headset", "open"),
    "finn":   ("support", False, 2, 0, "curly", 3, "headphones", "smile"),
}


def hair(style: str, color: str) -> tuple[str, str]:
    """(behind the head, in front of it)."""
    cap = f'<path d="M70 116c-4-44 22-70 58-70s62 26 58 70c-8-20-16-30-26-36-20 14-52 22-90 36z" fill="{color}"/>'
    if style == "short":
        return "", f'<path d="M72 112c-4-42 20-66 56-66s60 24 56 66c-6-26-18-38-56-38s-50 12-56 38z" fill="{color}"/>'
    if style == "swoop":
        return "", cap
    if style == "bob":
        return f'<rect x="62" y="58" width="132" height="118" rx="58" fill="{color}"/>', cap
    if style == "long":
        return f'<path d="M64 110c0-42 28-64 64-64s64 22 64 64v92H64z" fill="{color}"/>', cap
    if style == "bun":
        return f'<circle cx="128" cy="46" r="26" fill="{color}"/>', cap
    if style == "curly":
        dots = ((78, 98, 22), (86, 70, 24), (112, 54, 26), (144, 54, 26), (170, 70, 24), (178, 98, 22))
        return "", "".join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{color}"/>' for x, y, r in dots)
    if style == "spiky":
        return "", (f'<path d="M72 108l2-40 18 14 6-34 24 24 16-32 14 30 26-18-2 30 14 6-4 24c-12-22-30-30-58-30'
                    f's-46 6-56 26z" fill="{color}"/>')
    return "", f'<path d="M76 100c2-32 24-48 52-48s50 16 52 48c-20-16-84-16-104 0z" fill="{color}"/>'   # buzz


def extra(kind: str) -> str:
    line = 'fill="none" stroke="#24292f" stroke-width="6"'
    if kind == "glasses":
        return f'<circle cx="105" cy="118" r="17" {line}/><circle cx="151" cy="118" r="17" {line}/>' \
               f'<path d="M122 116h12" {line}/>'
    if kind == "round":
        return f'<circle cx="105" cy="118" r="20" {line}/><circle cx="151" cy="118" r="20" {line}/>' \
               f'<path d="M125 112h6" {line}/>'
    if kind == "square":
        return f'<rect x="86" y="104" width="36" height="28" rx="6" {line}/>' \
               f'<rect x="134" y="104" width="36" height="28" rx="6" {line}/><path d="M122 114h12" {line}/>'
    if kind in ("headphones", "headset"):
        mic = '<path d="M68 138c2 26 18 38 40 38" ' + line + '/><circle cx="112" cy="176" r="9" fill="#24292f"/>'
        return (f'<path d="M66 118c0-92 124-92 124 0" fill="none" stroke="#24292f" stroke-width="10"/>'
                '<rect x="56" y="104" width="22" height="42" rx="11" fill="#24292f"/>'
                '<rect x="178" y="104" width="22" height="42" rx="11" fill="#24292f"/>'
                + (mic if kind == "headset" else ""))
    if kind == "cap":
        return ('<path d="M72 92c2-34 26-50 56-50s54 16 56 50z" fill="#24292f"/>'
                '<rect x="128" y="84" width="80" height="14" rx="7" fill="#24292f"/>')
    if kind == "beret":
        return ('<ellipse cx="120" cy="60" rx="66" ry="24" fill="#c0392b"/><circle cx="120" cy="34" r="8" '
                'fill="#c0392b"/>')
    if kind == "earrings":
        return '<circle cx="70" cy="142" r="8" fill="#ffd66b"/><circle cx="186" cy="142" r="8" fill="#ffd66b"/>'
    if kind == "clip":
        return '<rect x="150" y="70" width="34" height="12" rx="6" fill="#ffd66b" transform="rotate(28 167 76)"/>'
    if kind == "tie":
        return '<path d="M120 192h16l6 40-14 18-14-18z" fill="#c0392b"/>'
    if kind == "star":
        return ('<path d="M196 44l8 18 20 2-15 13 4 20-17-10-17 10 4-20-15-13 20-2z" fill="#ffd66b"/>')
    return ""


MOUTH = {
    "smile": '<path d="M110 144q18 16 36 0" fill="none" stroke="#24292f" stroke-width="6" stroke-linecap="round"/>',
    "grin": '<path d="M106 142q22 28 44 0z" fill="#fff" stroke="#24292f" stroke-width="5" stroke-linejoin="round"/>',
    "open": '<ellipse cx="128" cy="150" rx="11" ry="10" fill="#6b2e3f"/>',
    "flat": '<path d="M114 148h28" stroke="#24292f" stroke-width="6" stroke-linecap="round"/>',
}


def svg(team: str, lead: bool, skin: int, color: int, style: str, shirt: int, item: str, mouth: str) -> str:
    back, front = hair(style, HAIR[color])
    ring = '<circle cx="128" cy="128" r="122" fill="none" stroke="#ffd66b" stroke-width="12"/>' if lead else ""
    under, over = (extra(item), "") if item == "tie" else ("", extra(item))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIZE}" height="{SIZE}" viewBox="0 0 256 256">'
            f'<rect width="256" height="256" fill="{TEAM_BG[team]}"/>{back}'
            f'<path d="M48 256c4-52 38-72 80-72s76 20 80 72z" fill="{SHIRT[shirt]}"/>{under}'
            f'<rect x="112" y="160" width="32" height="34" rx="14" fill="{SKIN[skin]}"/>'
            f'<circle cx="72" cy="122" r="12" fill="{SKIN[skin]}"/><circle cx="184" cy="122" r="12" fill="{SKIN[skin]}"/>'
            f'<ellipse cx="128" cy="118" rx="56" ry="62" fill="{SKIN[skin]}"/>'
            f'<circle cx="105" cy="118" r="7" fill="#24292f"/><circle cx="151" cy="118" r="7" fill="#24292f"/>'
            f'{MOUTH[mouth]}{front}{over}{ring}</svg>')


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--chrome", default="chromium", help="a Chrome or Chromium executable")
    args = ap.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        for name, look in STAFF.items():
            page = Path(tmp) / f"{name}.svg"
            page.write_text(svg(*look), encoding="utf-8")
            subprocess.run([args.chrome, "--headless", "--disable-gpu", "--hide-scrollbars",
                            f"--window-size={SIZE},{SIZE}", f"--screenshot={HERE / name}.png", page.as_uri()],
                           check=True, capture_output=True)
        cells = "".join(f'<figure><img src="{(HERE / n).as_uri()}.png"><figcaption>{n}</figcaption></figure>'
                        for n in STAFF)
        sheet = Path(tmp) / "sheet.html"
        sheet.write_text('<meta charset="utf-8"><body style="margin:0;background:#313338;color:#fff;'
                         'font:20px sans-serif;display:grid;grid-template-columns:repeat(6,200px)">'
                         '<style>figure{margin:20px;text-align:center}img{width:160px;border-radius:50%}</style>'
                         + cells, encoding="utf-8")
        subprocess.run([args.chrome, "--headless", "--disable-gpu", "--hide-scrollbars", "--window-size=1200,660",
                        f"--screenshot={HERE / 'sheet.png'}", sheet.as_uri()], check=True, capture_output=True)


if __name__ == "__main__":
    main()
