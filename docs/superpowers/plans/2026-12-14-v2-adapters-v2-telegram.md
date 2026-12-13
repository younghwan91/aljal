# v2 step 5: adapter contract v2 + Telegram

Spec: `docs/superpowers/specs/2026-12-13-v2-runtime-design.md` §5, "보내는 쪽 라우팅", "동시성 모델", platform table.

Done means: fake-client tests for receipt, approval (button permission), task and ask on Telegram pass next to the
Slack/Discord ones; `MESSENGER=slack,telegram` runs both in one process with DMs routed per person; the four checks
(records tests, bot tests, ruff, validate) pass; PR merged into `develop`.

## Tasks

1. **Contract** (`bot/messenger.py`): `Capabilities(threads, edit, modal, home, pin, reactions, files_in, dm)`,
   `Messenger.capabilities`; `home_tab` becomes a read-only property of it. Slack and Discord declare theirs.
   Tests: capability defaults, `home_tab` follows `capabilities.home`.
2. **Core fallbacks + routing** (`bot/hub.py`, new): `Routed(Messenger)` wraps one adapter for one core.
   - no `edit` → `update` posts a new message; no `reactions` / `pin` → skipped; no `modal` → `open_form` asks the
     form's question as a message and the clicker's next message in that chat becomes the `Submission`
     (`PendingForms`, bounded, expires after `ask_timeout`).
   - ids `"<platform>:<id>"` go to that platform's adapter (DMs, posts, updates), mentions are rewritten for it.
   - `Inbox`: what adapters call (`message`, `click`, `form`, `confirm_for`), so pending forms are answered first.
   Tests: each fallback with a fake adapter without the capability; routing of DM/update by prefix.
3. **People routing** (`bot/people.py`): `People(..., order=(...))`; `home(person)` = first platform in `MESSENGER`
   order with an id; `user_for` returns the native id when home is this platform, `"<home>:<id>"` otherwise;
   `is_person` still compares the clicker with this platform's column; `own()` view (scheduler) only reaches
   people whose home is this platform. `Telegram ID` column parsed. Tests.
4. **INV-PEOPLE `Telegram ID` column**: schema, template, example, `tests/test_validate.py`, `scripts/report.py`
   (`--format telegram`, also mywork.py and catchup.py), task `source` may be `telegram`, agent prompt formatting
   entry and deny rules for `state-telegram.db`.
5. **Webhook server** (`bot/webhooks.py`, new): one aiohttp app, `add(path, verify, handle)`, bounded body
   (`client_max_size`), read timeout, verify hook per route, 200 at once and the handler in a bounded worker pool
   (`Workers`: thread pool + pending cap, 503 when full), `/healthz`. Tests with aiohttp's test client.
6. **Telegram adapter** (`bot/telegram_adapter.py`, new): Bot API over HTTPS (stdlib, keep-alive per thread,
   timeouts, token never in errors or logs); update → `Incoming` / `Click`; card → HTML + inline keyboard
   (`callback_data` ≤ 64 bytes, longer ones as a token in the state db); confirm buttons ask first like Discord;
   `answerCallbackQuery` for private notes; `editMessageText`; `setMessageReaction`; `pinChatMessage`;
   `getFile` + download with a 20 MB cap; bounded in-memory history for `read_conversation` / `read_channel`
   (the Bot API has no history); webhook (`X-Telegram-Bot-Api-Secret-Token`) or long polling when
   `TELEGRAM_WEBHOOK_URL` is unset. Fake-API tests: receipt, approval with button permission, task, ask,
   form fallback (reject reason), callback tokens, long-message split, webhook secret.
7. **Multi-messenger wiring** (`bot/config.py`, `bot/main.py`, `bot/scheduler.py`): `MESSENGER=slack,telegram`,
   one shared `RecordStore`, one core (state db) per platform, only the first platform posts the team brief,
   each scheduler reaches only its own people. Adapters expose `endpoint(settings, web) -> Endpoint`.
   Tests: settings parsing, build with two fake messengers, a Telegram-requested approval DMs a Slack-only approver.
8. **Docs**: `docs/telegram.md` (setup, privacy mode, webhook vs polling), `docs/design.md` adapter contract v2
   (what a new adapter implements, capabilities, fallbacks, routing, webhook server), `deploy/.env.example`,
   compose port, README line, `docs/discord.md` "같이 쓰기".

## Interfaces later phases use

- `messenger.Capabilities`, `Messenger.capabilities`.
- `webhooks.WebhookServer.add(path, verify, handle)`; `handle(payload, headers)` runs in a worker thread.
- adapter module: `endpoint(settings, web) -> hub.Endpoint(messenger, serve)`; `serve(inbox)` returns when started
  (or blocks for socket platforms run in their own thread).
- `People` column per platform: `people.ID_COLUMNS[name]`.
