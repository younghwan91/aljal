# aljal bot (Slack, Discord, Telegram, NAVER WORKS; MESSENGER in .env). Build and run from the repository root:
#   cp deploy/.env.example deploy/.env   # fill it in
#   docker compose -f deploy/compose.yaml up -d --build
#
# No Node.js: claude-agent-sdk's wheel ships the Claude Code CLI as a native binary (glibc), which this
# Debian-based image runs as is.
FROM python:3.12-slim

# git: the bot commits records. ripgrep: the agent's Grep tool. openssh-client: GIT_PUSH over ssh.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep openssh-client tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory /records

WORKDIR /app
COPY bot/requirements.txt bot/requirements.txt
RUN pip install --no-cache-dir -r bot/requirements.txt

# Audio transcription is optional and large: docker compose build --build-arg WITH_WHISPER=1
ARG WITH_WHISPER=0
RUN if [ "$WITH_WHISPER" = "1" ]; then pip install --no-cache-dir faster-whisper==1.2.1; fi

COPY bot/ bot/
# the approval money rule (approved / spent / remaining) is shared with scripts/report.py
COPY scripts/spend.py scripts/spend.py

# The mounted records repo must be writable by this uid (1000 by default; see compose.yaml).
RUN useradd --create-home --uid 1000 bot
USER bot
ENV PYTHONUNBUFFERED=1 RECORDS_DIR=/records TZ=Asia/Seoul
CMD ["python", "-m", "bot.main"]
