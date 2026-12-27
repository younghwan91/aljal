"""Settings from the environment (.env) and company rules from `aljal.toml`.

Secrets live only in the environment. `load_settings` takes the chat tokens out of
`os.environ` once it has read them, so the agent's CLI subprocess, the repo scripts
and git never inherit them.

`MESSENGER` picks the chat platforms this process serves: `slack` (default), `discord`, `telegram`, `kakaowork`,
`teams`, `naverworks`, or several comma separated (`slack,telegram`). The order matters: a person's DMs go to the first
one where INV-PEOPLE has their id (people.py), and the team brief goes to the first one.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .llm import only_model

# what every message that asks for a restart ends with: this command also reads a changed .env, and without Docker the
# words before it are all there is to do
RESTART = "봇을 다시 시작해 주세요 (Docker: `deploy`에서 `docker compose up -d --force-recreate`)."

DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_RECEIPT_MODEL = "claude-haiku-5-5"
SECRET_ENV = ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "DISCORD_BOT_TOKEN", "TELEGRAM_BOT_TOKEN",
              "TELEGRAM_WEBHOOK_SECRET", "KAKAOWORK_APP_KEY",
              "NAVERWORKS_BOT_SECRET", "NAVERWORKS_CLIENT_SECRET", "NAVERWORKS_PRIVATE_KEY")
MESSENGERS = {"slack": ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"), "discord": ("DISCORD_BOT_TOKEN",),
              "telegram": ("TELEGRAM_BOT_TOKEN",),
              "kakaowork": ("KAKAOWORK_APP_KEY",),
              "teams": ("TEAMS_APP_ID", "TEAMS_APP_TENANT_ID"),
              "naverworks": ("NAVERWORKS_BOT_ID", "NAVERWORKS_BOT_SECRET", "NAVERWORKS_CLIENT_ID",
                             "NAVERWORKS_CLIENT_SECRET", "NAVERWORKS_SERVICE_ACCOUNT", "NAVERWORKS_PRIVATE_KEY")}
TEAMS_CREDENTIALS = ("TEAMS_MANAGED_IDENTITY", "TEAMS_CERT_FILE", "TEAMS_FEDERATED_TOKEN_FILE", "TEAMS_APP_SECRET_FILE")
WEBHOOK_SECRET = re.compile(r"^[A-Za-z0-9_-]{16,256}$")   # what Telegram accepts as secret_token (16+ by us)


@dataclass(frozen=True)
class Settings:
    slack_bot_token: str
    slack_app_token: str
    records_dir: Path
    git_push: bool = False
    git_admin: str = ""                # @handle told when the background push fails; empty: the approval approver
    model: str = DEFAULT_MODEL
    receipt_model: str = DEFAULT_RECEIPT_MODEL
    max_turns: int = 30
    agent_timeout: int = 1200          # seconds for one agent run
    ask_timeout: int = 900             # seconds to wait for a person's answer
    receipt_channels: frozenset[str] = frozenset()
    proactive_channels: frozenset[str] = frozenset()   # channels where the bot offers "기록할까요?" (proactive.py)
    whisper_model: str = "small"
    agent_concurrency: int = 4         # agent runs at once; the rest wait ("순서 기다리는 중")
    l1_concurrency: int = 8            # single structured-output calls at once (bot/l1.py), apart from the agent
    download_concurrency: int = 4      # attachment downloads at once
    messenger: str = "slack"           # the chat platform of this core (the first of `messengers`)
    discord_bot_token: str = ""
    messengers: tuple[str, ...] = ()   # MESSENGER in order; empty: just `messenger`
    telegram_bot_token: str = ""
    telegram_webhook_url: str = ""     # https URL Telegram posts to (reaches /hooks/telegram); empty: long polling
    telegram_webhook_secret: str = ""  # X-Telegram-Bot-Api-Secret-Token; empty: a new random one each start
    naverworks_bot_id: str = ""            # docs/naverworks.md
    naverworks_bot_secret: str = ""        # checks X-WORKS-Signature on callbacks
    naverworks_client_id: str = ""
    naverworks_client_secret: str = ""
    naverworks_service_account: str = ""
    naverworks_private_key: str = ""       # the PEM, or the path of the key file
    webhook_host: str = "0.0.0.0"      # the shared webhook server (webhooks.py), only started when a platform needs it
    webhook_port: int = 8080
    kakaowork_app_key: str = ""        # KakaoWork bot App Key (notifications and approvals only; kakaowork_adapter.py)
    kakaowork_verify_jwt: bool = True   # refuse KakaoWork callbacks without a signed JWT (KAKAOWORK_VERIFY_JWT=0: accept)
    teams_env: tuple[tuple[str, str], ...] = ()   # the TEAMS_* variables (ids and file paths, no secrets; teams_adapter.py)

    @property
    def model_in_use(self) -> str:
        """The agent model requests really go to (ALJALTTAK_ONLY_MODEL forces it)."""
        return only_model() or self.model

    @property
    def platforms(self) -> tuple[str, ...]:
        return self.messengers or (self.messenger,)

    @property
    def scripts_dir(self) -> Path:
        return self.records_dir / "scripts"

    @property
    def state_db(self) -> Path:
        """Sent reminders and card messages; one file per platform, as their ids differ."""
        name = "state.db" if self.messenger == "slack" else f"state-{self.messenger}.db"
        return self.records_dir / ".aljal" / name


def read_env_file(path: Path, environ: dict | None = None) -> None:
    """Load KEY=VALUE lines into the environment without overriding what is already set."""
    environ = os.environ if environ is None else environ
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        environ.setdefault(key, value)


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _channels(value: str | None) -> frozenset[str]:
    return frozenset(c.strip() for c in (value or "").split(",") if c.strip())


def _int(env, name: str, default: int) -> int:
    try:
        return int(env.get(name) or default)
    except ValueError:
        raise SystemExit(f"{name} must be a whole number, not {env[name]!r} (deploy/.env)") from None


def load_settings(environ: dict | None = None, scrub: bool = True) -> Settings:
    env = os.environ if environ is None else environ
    names = tuple(dict.fromkeys(m.strip().lower() for m in (env.get("MESSENGER") or "slack").split(",")
                                 if m.strip())) or ("slack",)
    wrong = [m for m in names if m not in MESSENGERS]
    if wrong:
        raise SystemExit(f"MESSENGER must list some of {', '.join(MESSENGERS)}, not {', '.join(map(repr, wrong))}")
    missing = [k for k in (*(k for m in names for k in MESSENGERS[m]), "RECORDS_DIR") if not env.get(k)]
    if missing:
        raise SystemExit(f"missing environment variables: {', '.join(missing)} (see deploy/.env.example)")
    hook_url = (env.get("TELEGRAM_WEBHOOK_URL") or "").strip()
    if hook_url and not hook_url.startswith("https://"):
        raise SystemExit("TELEGRAM_WEBHOOK_URL must be an https:// URL (Telegram posts only to HTTPS)")
    hook_secret = (env.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if hook_secret and not WEBHOOK_SECRET.match(hook_secret):
        raise SystemExit("TELEGRAM_WEBHOOK_SECRET must be 16-256 characters of A-Z, a-z, 0-9, _ and -")
    if "teams" in names and not any(env.get(k) for k in TEAMS_CREDENTIALS):
        raise SystemExit(f"MESSENGER=teams needs one of {', '.join(TEAMS_CREDENTIALS)} (see docs/teams.md)")
    if not env.get("ANTHROPIC_API_KEY"):
        logging.getLogger(__name__).warning("ANTHROPIC_API_KEY is not set; the agent needs Claude credentials")
    git_admin = (env.get("GIT_ADMIN") or "").strip()
    if git_admin and not re.fullmatch(r"@[A-Za-z0-9_.-]+", git_admin):
        raise SystemExit(f"GIT_ADMIN must be an @handle from INV-PEOPLE, not {git_admin!r}")
    records = Path(env["RECORDS_DIR"]).expanduser().resolve()
    if not (records / "scripts" / "validate.py").exists():
        raise SystemExit(f"RECORDS_DIR={records} is not an aljal records repo (no scripts/validate.py). In Docker "
                         "it is the folder RECORDS_HOST_DIR in deploy/.env names: the clone of the company's repo")
    settings = Settings(
        slack_bot_token=env.get("SLACK_BOT_TOKEN", ""),
        slack_app_token=env.get("SLACK_APP_TOKEN", ""),
        records_dir=records,
        git_push=_flag(env.get("GIT_PUSH")),
        git_admin=git_admin,
        model=env.get("AGENT_MODEL") or DEFAULT_MODEL,
        receipt_model=env.get("RECEIPT_MODEL") or DEFAULT_RECEIPT_MODEL,
        max_turns=_int(env, "AGENT_MAX_TURNS", 30),
        agent_timeout=_int(env, "AGENT_TIMEOUT", 1200),
        ask_timeout=_int(env, "ASK_TIMEOUT", 900),
        receipt_channels=_channels(env.get("RECEIPT_CHANNELS")),
        proactive_channels=_channels(env.get("PROACTIVE_CHANNELS")),
        whisper_model=env.get("WHISPER_MODEL") or "small",
        agent_concurrency=max(1, _int(env, "AGENT_CONCURRENCY", 4)),
        l1_concurrency=max(1, _int(env, "L1_CONCURRENCY", 8)),
        download_concurrency=max(1, _int(env, "DOWNLOAD_CONCURRENCY", 4)),
        messenger=names[0],
        discord_bot_token=env.get("DISCORD_BOT_TOKEN", ""),
        messengers=names,
        telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_webhook_url=hook_url,
        telegram_webhook_secret=hook_secret,
        naverworks_bot_id=env.get("NAVERWORKS_BOT_ID", "").strip(),
        naverworks_bot_secret=env.get("NAVERWORKS_BOT_SECRET", ""),
        naverworks_client_id=env.get("NAVERWORKS_CLIENT_ID", "").strip(),
        naverworks_client_secret=env.get("NAVERWORKS_CLIENT_SECRET", ""),
        naverworks_service_account=env.get("NAVERWORKS_SERVICE_ACCOUNT", "").strip(),
        naverworks_private_key=env.get("NAVERWORKS_PRIVATE_KEY", ""),
        webhook_host=env.get("WEBHOOK_HOST") or "0.0.0.0",
        webhook_port=_int(env, "WEBHOOK_PORT", 8080),
        kakaowork_app_key=env.get("KAKAOWORK_APP_KEY", ""),
        kakaowork_verify_jwt=_flag(env.get("KAKAOWORK_VERIFY_JWT") or "1"),
        teams_env=tuple(sorted((k, v) for k, v in env.items() if k.startswith("TEAMS_") and v)),
    )
    if scrub:
        for key in SECRET_ENV:
            env.pop(key, None)
    return settings


# --------------------------------------------------------------------------- aljal.toml

@dataclass(frozen=True)
class ApprovalRules:
    threshold: int = 300000
    approver: str = "@minji"
    second_approver: str = ""
    second_over: int = 3000000

    def chain(self, amount: int) -> list[str]:
        """Approvers in order; the same rule as scripts/config.py `approvers` (two steps at second_over)."""
        chain = [self.approver]
        if self.second_approver and amount >= self.second_over and self.second_approver not in chain:
            chain.append(self.second_approver)
        return chain


@dataclass(frozen=True)
class Brief:
    time: str = "08:30"
    channel: str = ""   # empty: no team post, each person gets their part by DM. Discord: a channel id

    @property
    def hour_minute(self) -> tuple[int, int]:
        h, m = self.time.split(":")
        return int(h), int(m)


@dataclass(frozen=True)
class AppConfig:
    timezone: str = "Asia/Seoul"
    approval: ApprovalRules = field(default_factory=ApprovalRules)
    brief: Brief = field(default_factory=Brief)
    mail_followup_days: int = 3   # [mail_followup] days: business days after a sent mail before "답장 왔나요?"
    dev_repos: tuple[str, ...] = ()   # [dev]: where [개발 시작] may start work (dev_start.py); empty: off
    dev_channel: str = ""

    @property
    def tz(self) -> dt.tzinfo:
        try:
            return ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            # Korea has no daylight saving time, so a fixed offset is exact for the default
            return dt.timezone(dt.timedelta(hours=9), "KST")

    def now(self) -> dt.datetime:
        return dt.datetime.now(self.tz)

    def today(self) -> dt.date:
        return self.now().date()


def load_script(name: str):
    """scripts/<name>.py as it ships with the bot."""
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"aljal_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config_script = load_script("config")


def load_app_config(records_dir: Path) -> AppConfig:
    """aljal.toml, read and checked by scripts/config.py: what the bot takes, the scripts (report.py) take too.
    Its error (a ValueError) names the key."""
    path = Path(records_dir) / "aljal.toml"
    if not path.exists():
        return AppConfig()
    data = config_script.load(path)
    a, b = data["approval"], data["brief"]
    return AppConfig(
        timezone=data["timezone"],
        approval=ApprovalRules(threshold=a["threshold"], approver=a["approver"],
                               second_approver=a["second_approver"] or "", second_over=a["second_over"]),
        brief=Brief(time=b["time"], channel=b["channel"] or ""),
        mail_followup_days=data["mail_followup"]["days"],
        # an older scripts/config.py in the records repo knows no [dev]
        dev_repos=tuple(data.get("dev", {}).get("repos", ())), dev_channel=str(data.get("dev", {}).get("channel", "")),
    )
