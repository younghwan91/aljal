#!/usr/bin/env python3
"""Draws the README's chat scenes (team, approval, dev) and writes each as docs/assets/scene-<name>.gif.

    uv run --no-project --with playwright --with-requirements bot/requirements.txt \
        python docs/assets/scenes/make.py --chrome /path/to/chrome [team approval dev]

Needs Chrome and ffmpeg. The screen is drawn, not recorded, and the company is made up. The cards and notices come
from the bot's own code (bot/cards.py, bot/dev_start.py), so run this again when their text changes. The staff's
answers in `team` are from a live run on examples/records (2026-12-28), with whole sentences left out for length.
"""
from __future__ import annotations

import argparse
import base64
import html
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent
sys.path.insert(0, str(HERE.parents[2]))

from bot import cards, dev_start  # noqa: E402

WIDTH = 760
SPEED = 3   # the scenes below are timed for reading every word; the GIFs play this many times faster
PEOPLE = {"민지": "#8b6f47", "준": "#4a7a8c"}
STAFF = {"aljal": "Secretary · Lead", "Taylor": "Product · Lead", "Casey": "Marketing · Lead"}
CSS = """
*{box-sizing:border-box;margin:0}
body{width:760px;height:100vh;background:#fff;color:#24292f;font:15px/1.55 'Noto Sans KR',sans-serif;
     display:flex;flex-direction:column;overflow:hidden;border:1px solid #d0d7de}
header{height:46px;flex:none;padding:0 20px;border-bottom:1px solid #d0d7de;font-weight:700;display:flex;
       align-items:center;gap:10px;background:#f6f8fa}
header small{font-weight:400;color:#57606a}
main{flex:1;overflow:hidden;display:flex;flex-direction:column;padding:0 20px}
main::after{content:"";flex:none;height:14px}
.m{display:flex;gap:12px;margin-top:13px;flex:none}
.a{width:38px;height:38px;border-radius:50%;flex:none;display:grid;place-items:center;color:#fff;font-weight:700}
.w{font-weight:700}.w small{font-weight:400;color:#57606a;margin-left:6px}
.b{flex:1;min-width:0}
.c div{white-space:pre-wrap}.c .k{white-space:normal}
.c{border-left:4px solid #6d5bd0;background:#f6f8fa;border-radius:4px;padding:9px 14px;margin-top:5px}
.k{display:flex;gap:8px;margin-top:9px;flex-wrap:wrap}
.k span{border:1px solid #d0d7de;background:#fff;border-radius:5px;padding:3px 13px;font-size:14px}
.k .p{background:#2f7de1;border-color:#2f7de1;color:#fff}.k .d{color:#c0362c}
.k .on{outline:3px solid #f2b632}
code{background:#eaeef2;border-radius:4px;padding:1px 5px;font:13px 'Noto Sans KR',sans-serif}
pre{background:#eaeef2;border-radius:5px;padding:8px 12px;margin:5px 0;white-space:pre-wrap;font:14px/1.5 'Noto Sans KR'}
.n{color:#57606a}.l{color:#0969da}
.s{flex:none;margin-top:15px;border-top:1px solid #d0d7de;padding-top:7px;color:#57606a;font-size:13px}
footer{flex:none;margin:0 20px 16px;border:1px solid #d0d7de;border-radius:8px;padding:9px 14px;min-height:43px}
footer.e{color:#8c959f}
"""


def markup(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"```\n(.*?)\n```", r"<pre>\1</pre>", out, flags=re.S)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"`(.+?)`", r"<code>\1</code>", out)
    out = re.sub(r"(https://\S+|(?<![\w&])@[A-Za-z]+)", r'<span class="l">\1</span>', out)
    return re.sub(r"\n?(<pre>.*?</pre>)\n?", r"\1", out, flags=re.S).replace("\n", "<br>") if "<pre>" not in out else out


def card(c: cards.Card, on: str = "") -> str:
    """`on`: the label of the button being pressed."""
    keys = "".join(f'<span class="{ {"primary": "p", "danger": "d"}.get(b.style, "") }{" on" if b.label == on else ""}">'
                   f"{html.escape(b.label)}</span>" for b in c.buttons)
    lines = "".join(f"<div>{markup(line)}</div>" for line in (c.title, *c.lines, c.footer) if line)
    return f'<div class="c">{lines}{f"<div class=k>{keys}</div>" if keys else ""}</div>'


class Scene:
    """Collects (page, seconds) while messages are added."""

    def __init__(self, height: int, roles: bool = False):
        """`roles`: staff are shown with their team and job, as the bot posts them in team mode."""
        self.height, self.roles = height, roles
        self.frames: list[tuple[str, float]] = []
        self.head, self.items, self.box = "", [], ""

    def shot(self, seconds: float) -> None:
        foot = f"<footer>{markup(self.box)}▏</footer>" if self.box else "<footer class=e>메시지 보내기</footer>"
        self.frames.append((f"<!doctype html><meta charset=utf-8><style>{CSS}</style><header>{self.head}</header>"
                            f"<main>{''.join(self.items)}</main>{foot}", seconds / SPEED))

    def room(self, name: str, note: str) -> None:
        self.head, self.items = f"{name} <small>{note}</small>", []

    def message(self, who: str, inner: str) -> str:
        if who in PEOPLE:
            face, role = f'<div class=a style="background:{PEOPLE[who]}">{who[0]}</div>', ""
        else:
            data = base64.b64encode((ASSETS / "avatars" / f"{who.lower()}.png").read_bytes()).decode()
            face, role = f'<img class=a src="data:image/png;base64,{data}">', f"<small>{STAFF[who]}</small>" if self.roles else ""
        return f"<div class=m>{face}<div class=b><div class=w>{who}{role}</div>{inner}</div></div>"

    def person(self, who: str, text: str, hold: float = 0.9) -> None:
        for i in range(1, 7):
            self.box = text[:max(1, len(text) * i // 6)]
            self.shot(0.16 if i < 6 else 0.5)
        self.box = ""
        self.say(who, text, hold)

    def say(self, who: str, text: str, hold: float) -> None:
        self.items.append(self.message(who, f"<div>{markup(text)}</div>"))
        self.shot(hold)

    def staff(self, who: str, text: str, hold: float, wait: float = 0.8) -> None:
        self.items.append(self.message(who, "<div class=n>입력 중…</div>"))
        self.shot(wait)
        self.items.pop()
        self.say(who, text, hold)

    def card(self, c: cards.Card, hold: float) -> None:
        self.items.append(self.message("aljal", card(c)))
        self.shot(hold)

    def press(self, c: cards.Card, label: str, then: cards.Card) -> None:
        self.items[-1] = self.message("aljal", card(c, on=label))
        self.shot(0.8)
        self.items[-1] = self.message("aljal", card(then))

    def line(self, text: str) -> None:
        self.items.append(f"<div class=s>{html.escape(text)}</div>")


def team() -> Scene:
    s = Scene(560, roles=True)
    s.room("# leads", "사람과 AI 팀장들이 있는 채널")
    s.shot(0.5)
    s.person("민지", "이번 주 급한 일 세 가지만 짧게 알려 줘")
    s.staff("aljal", "**이번 주 급한 일 세 가지예요.**\n"
            "• **TASK-0005 (open)** 계정 생성 목록 확정 (@jun): 기한 12-18이 지났고 아직 열려 있어요.\n"
            "• **TASK-0006 (blocked)** @dohyun 노트북 초기 설정 (@jun): 막힌 상태이고 기한은 12-31이에요.\n"
            "• **APR-0002 (requested)** 한빛정밀 시험용 태블릿 2대, 1,100,000원: @minji 승인을 기다려요.", 4.2)
    s.person("민지", "@Taylor @Casey 좌석 추가 기능 소식을 고객에게 언제 알릴지 의논해 줘")
    s.line("스레드 · 팀장 협의: Taylor(Product), Casey(Marketing)")
    s.staff("Taylor", "제품 쪽에서는 좌석 추가 기능의 출시일이 기록에서 확인되지 않아요. 그래서 고객 알림은 기능이 실제로 "
            "배포되고 안내 문구와 문의 대응 준비가 끝난 날 이후로 잡고, 날짜는 (확인 필요)로 두는 게 안전하다고 봐요.", 3.6)
    s.staff("Casey", "Taylor 말씀대로 고객 알림은 배포일과 안내 문구, 문의 대응 준비가 모두 끝난 뒤로 잡는 게 맞다고 봐요.", 2.8)
    s.staff("Taylor", "**협의 결론: 사람 결정 필요**\n마케팅은 배포일이 정해지면 발송 문구와 채널을 바로 준비할 수 있어요. "
            "실제 알림 날짜는 @minji가 정해야 해요.", 5)
    return s


def approval() -> Scene:
    doc = {"id": "APR-0004", "type": "approval", "title": "모니터 2대", "owner": "@jun", "approver": "@minji",
           "amount": 640000, "payment_method": "corp_card", "needed_by": "2026-12-14", "status": "requested"}
    body = "## 목적\n\n새 팀원 자리에 놓을 모니터를 삽니다.\n"
    ask, done = cards.approval_card(doc, body), cards.approval_card(doc, body, buttons=False)
    s = Scene(330)
    s.room("준의 DM", "aljal과 둘만 봅니다")
    s.shot(0.5)
    s.person("준", "모니터 2대 품의 올려줘. 64만 원이고 다음 주 월요일까지 필요해. 새 팀원 자리에 놓을 거야")
    s.staff("aljal", "`APR-0004` 모니터 2대 640,000원 품의를 올렸어요. 승인자 민지 님께 보냈어요.", 2.4)
    jun = (s.head, list(s.items))
    s.room("민지의 DM", "승인자에게만 카드가 갑니다")
    s.card(ask, 3)
    s.press(ask, "승인", done.closed("승인됨 — @minji, 2026-12-09 14:20 (승인 금액 640,000원)"))
    s.shot(2.6)
    s.head, s.items = jun
    s.say("aljal", "`APR-0004` 품의가 승인됐어요 (@minji, 640,000원). 구매하고 영수증 사진을 올려 주세요.", 4)
    return s


def dev() -> Scene:
    doc = {"id": "TASK-0012", "type": "task", "title": "점검표 PDF에 회사 로고 넣기", "owner": "@minji",
           "requested_by": "@minji", "due": "2026-12-11", "status": "open"}
    todo, bar = "점검표 PDF 첫 장 오른쪽 위에 회사 로고를 넣는다.", "- 로고가 없는 회사는 지금과 똑같이 나온다"
    repo = "inspect-app"
    task = cards.task_card(doc, f"## 할 일\n\n{todo}\n", header="업무")
    task = cards.replace(task, buttons=(*task.buttons, cards.Button("개발 시작", cards.DEV_ASK, doc["id"])))
    # the confirm card as DevDesk.card builds it, without a running bot behind it
    desk = type("Desk", (), {"repos": (repo,)})()
    ask = dev_start.DevDesk.card(desk, doc, f"## 할 일\n\n{todo}\n\n## 완료 기준\n\n{bar}\n")
    s = Scene(560)
    s.room("# dev", "Dev 팀 채널")
    s.card(task, 2.6)
    s.press(task, "개발 시작", task)
    s.card(ask, 3.6)
    s.press(ask, "이대로 시작", ask.closed("시작을 요청함 — 2026-12-09 14:20"))
    s.shot(0.8)
    s.line("스레드 · TASK-0012 개발")
    s.say("aljal", dev_start.SAY["started"].format(text="TASK-0012"), 2.6)
    s.say("aljal", "@minji " + dev_start.SAY["done"].format(
        url=f"https://github.com/example/{repo}/pull/12", task="TASK-0012",
        text="점검표 PDF 첫 장에 로고를 넣었고, 로고가 없으면 전과 같은 것을 시험으로 확인했습니다."), 5)
    return s


SCENES = {"team": team, "approval": approval, "dev": dev}


def main() -> None:
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="*", metavar="scene", help=f"{', '.join(SCENES)} (default: all)")
    parser.add_argument("--chrome", required=True)
    args = parser.parse_args()
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch(executable_path=args.chrome)
        page = browser.new_page(viewport={"width": WIDTH, "height": 560}, device_scale_factor=1.5)
        for name in args.names or SCENES:
            scene, listing = SCENES[name](), []
            frames = scene.frames
            page.set_viewport_size({"width": WIDTH, "height": scene.height})
            for i, (source, seconds) in enumerate(frames):
                file = Path(tmp) / f"{name}-{i:03}.png"
                page.set_content(source)
                page.evaluate("() => { const m = document.querySelector('main'); m.scrollTop = m.scrollHeight }")
                page.screenshot(path=file)
                listing.append(f"file '{file}'\nduration {seconds}")
            listing.append(f"file '{file}'")   # ffmpeg drops the last duration without a repeat
            (Path(tmp) / f"{name}.txt").write_text("\n".join(listing), encoding="utf-8")
            out = ASSETS / f"scene-{name}.gif"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", f"{tmp}/{name}.txt",
                            "-vf", "fps=25,mpdecimate,split[a][b];[a]palettegen=max_colors=96:stats_mode=full[p];"
                            "[b][p]paletteuse=dither=none:diff_mode=rectangle", "-fps_mode", "vfr",
                            "-final_delay", str(int(frames[-1][1] * 100)), str(out)], check=True)
            print(f"{out.name}: {len(frames)} frames, {sum(f[1] for f in frames):.0f} s, {out.stat().st_size // 1024} KB")
        browser.close()


if __name__ == "__main__":
    main()
