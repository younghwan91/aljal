# aljal bot (Slack, Discord, Telegram, NAVER WORKS; MESSENGER in .env). Build and run from the repository root:
#   cp deploy/.env.example deploy/.env   # fill it in
#   docker compose -f deploy/compose.yaml up -d --build
#
# No Node.js and no Claude Code CLI: the bot calls the Anthropic Messages API directly.
FROM python:3.12-slim

# git: the bot commits records. openssh-client: GIT_PUSH over ssh.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates openssh-client tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory /records

WORKDIR /app
COPY bot/requirements.txt bot/requirements.txt
RUN pip install --no-cache-dir -r bot/requirements.txt

# Audio transcription is optional and large: docker compose build --build-arg WITH_WHISPER=1
ARG WITH_WHISPER=0
RUN if [ "$WITH_WHISPER" = "1" ]; then pip install --no-cache-dir faster-whisper==1.2.1; fi

COPY bot/ bot/
# scripts the bot loads from next to bot/, not from the records repo: the approval money rule (approved / spent /
# remaining, shared with scripts/report.py) and the team settings check (scripts/config.py org, team mode)
COPY scripts/spend.py scripts/config.py scripts/org.py scripts/validate.py scripts/
# what scripts/org.py falls back to when the records repo has no roles/: the kit's roles, the skill names a team may
# list, and the role and people schemas
COPY roles/ roles/
COPY skills/ skills/
COPY schemas/ schemas/

# The bot writes and commits in the mounted records repo, so it runs as that repo's owner: BOT_UID and BOT_GID in
# deploy/.env (`id -u`, `id -g` on the host). -o: the number may already belong to a system account.
ARG BOT_UID=1000
ARG BOT_GID=1000
RUN groupadd -o --gid "$BOT_GID" bot && useradd -o --create-home --uid "$BOT_UID" --gid "$BOT_GID" bot
USER bot
ENV PYTHONUNBUFFERED=1 RECORDS_DIR=/records TZ=Asia/Seoul
CMD ["python", "-m", "bot.main"]
