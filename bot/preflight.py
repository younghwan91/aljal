"""What `python -m bot.main` checks before it connects anywhere: the setup mistakes of a first deploy that would
otherwise end in a traceback, or in a bot that looks up and fails on the first message.

`check(settings)` ends the start with a message that says what to fix (SystemExit). It only reads.
"""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from .config import Settings, load_app_config
from .llm import only_model
from .people import People
from .staff import config_script

log = logging.getLogger(__name__)


def check(settings: Settings) -> None:
    _records(settings.records_dir)
    _aljal_toml(settings)
    _slack_tokens(settings)
    _claude(settings)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        raise SystemExit("git is not installed: the bot commits every record it writes") from None


def _records(root: Path) -> None:
    for path in (root, root / "records", root / ".git", root / ".aljal"):
        if path.is_dir() and not os.access(path, os.W_OK | os.X_OK):
            raise SystemExit(
                f"cannot write {path} as uid {os.getuid()} (the owner is uid {path.stat().st_uid}). In Docker set "
                "BOT_UID and BOT_GID in deploy/.env to `id -u` and `id -g` of the records repo's owner, then "
                "`docker compose up -d --build`")
    inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise SystemExit(
            f"RECORDS_DIR={root} is not a git repository, so no record could be committed: clone the company's repo "
            f"and point RECORDS_HOST_DIR (without Docker: RECORDS_DIR) at it. git said: {inside.stderr.strip()}")
    if any(_git(root, "var", ident).returncode != 0 for ident in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")):
        raise SystemExit(
            "the records repo has no commit identity (a container does not see the host's ~/.gitconfig). On the host, "
            "in the records repo: `git config user.name \"aljal\"` and `git config user.email \"<address>\"`")


def _aljal_toml(settings: Settings) -> None:
    path = settings.records_dir / "aljal.toml"
    if not path.is_file():
        return
    try:
        config_script.load(path)
        cfg = load_app_config(settings.records_dir)
    except (ValueError, TypeError, AttributeError, OSError) as e:
        raise SystemExit(f"aljal.toml has an error, fix it and start again: {e}") from None
    people = People(settings.records_dir, platform=settings.platforms[0], order=settings.platforms, today=cfg.today)
    try:
        people.all()
    except UnicodeDecodeError:
        raise SystemExit("records/inventory/INV-PEOPLE.md is not UTF-8: save it again as UTF-8 and start again") from None
    for where, handle in (("aljal.toml [approval] approver", cfg.approval.approver),
                          ("aljal.toml [approval] second_approver", cfg.approval.second_approver),
                          ("GIT_ADMIN", settings.git_admin)):
        if handle and not people.user_for(handle):
            log.warning("%s is %s, who left or has no messenger ID in records/inventory/INV-PEOPLE.md: approvals and "
                        "notices for them reach nobody. Put the right handle there, or their ID in the register", where, handle)
    # Discord knows channels by id only; a name matches nothing and nothing says so
    channels = []
    if settings.platforms[0] == "discord" and cfg.brief.channel:   # the team brief goes to the first messenger
        channels.append(("aljal.toml [brief] channel", [cfg.brief.channel]))
    if settings.platforms == ("discord",):   # with several messengers these lists mix each one's ids
        channels += [("RECEIPT_CHANNELS", sorted(settings.receipt_channels)),
                     ("PROACTIVE_CHANNELS", sorted(settings.proactive_channels))]
    for where, values in channels:
        if wrong := [v for v in values if not v.isdigit()]:
            log.warning("%s: %s is not a Discord channel id (right-click the channel > Copy Channel ID), so the bot "
                        "will not use it", where, ", ".join(wrong))


def _slack_tokens(settings: Settings) -> None:
    if "slack" not in settings.platforms:
        return
    for name, token, prefix in (("SLACK_BOT_TOKEN", settings.slack_bot_token, "xoxb-"),
                                ("SLACK_APP_TOKEN", settings.slack_app_token, "xapp-")):
        if not token.startswith(prefix):
            raise SystemExit(f"{name} must start with {prefix}: copy it again from https://api.slack.com/apps into "
                             "deploy/.env (the bot token is under OAuth & Permissions, the app token under Basic "
                             "Information)")


def _claude(settings: Settings) -> None:
    try:
        only_model()
    except ValueError as e:
        raise SystemExit(f"{e} (deploy/.env)") from None
    if set(settings.platforms) == {"kakaowork"}:   # notifications and approvals: no model call
        return
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise SystemExit("ANTHROPIC_API_KEY is empty: put an Anthropic API key in deploy/.env "
                         "(https://platform.claude.com/settings/keys)")
