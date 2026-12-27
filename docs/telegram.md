# Telegram으로 쓰기

알잘은 Telegram에서도 같은 일을 합니다. 영수증, 품의, 업무 지시, 회의 녹취, 질문, 아침 브리핑, 버튼까지 Slack·Discord와 같은 코드로 처리하고, 승인 버튼도 똑같이 승인자 본인만 누를 수 있습니다. `.env`에 `MESSENGER=telegram`을 적거나, 다른 메신저와 함께 `MESSENGER=slack,telegram`처럼 적습니다.

## 1. 봇 만들기

1. Telegram에서 [@BotFather](https://t.me/BotFather)에게 `/newbot`을 보내고 이름과 사용자명(`..._bot`)을 정합니다. 받은 토큰을 `deploy/.env`의 `TELEGRAM_BOT_TOKEN`에 넣습니다. 토큰은 비밀번호처럼 다룹니다.
2. 회사 밖 사람이 봇을 그룹에 넣지 못하게 BotFather에서 `/setjoingroups` → *Disable*을 고릅니다(회사 그룹에 넣은 뒤에).
3. 그룹에서 사진 영수증(`RECEIPT_CHANNELS`)이나 "기록할까요?" 제안(`PROACTIVE_CHANNELS`)을 쓰려면 BotFather에서 `/setprivacy` → *Disable*을 고릅니다. **privacy mode**가 켜져 있으면(기본값) 그룹에서 봇은 명령, 봇에게 단 답장, `@봇이름` 멘션만 받습니다. DM과 멘션만 쓴다면 그대로 둡니다. 바꾼 뒤에는 봇을 그룹에서 뺐다가 다시 넣어야 적용됩니다.

## 2. 받는 방법: 웹훅 또는 롱 폴링

- **롱 폴링(기본)**: `TELEGRAM_WEBHOOK_URL`을 비워 두면 봇이 Telegram에 새 메시지를 계속 물어봅니다. 공인 URL이나 열린 포트가 필요 없습니다.
- **웹훅**: 공인 HTTPS 주소가 있으면 `TELEGRAM_WEBHOOK_URL=https://<도메인>/hooks/telegram`을 적습니다. 봇은 `WEBHOOK_PORT`(기본 8080)에서 받고, 앞단 리버스 프록시(TLS)가 그 포트의 `/hooks/telegram`으로 넘겨 줘야 합니다. 시작할 때 봇이 `setWebhook`을 부르며 비밀값을 함께 등록하고, 이 값(`X-Telegram-Bot-Api-Secret-Token` 헤더)이 맞지 않는 요청은 버립니다. 비밀값은 `TELEGRAM_WEBHOOK_SECRET`(16~256자, 영문·숫자·`_`·`-`)으로 정하거나 비워 두면 시작할 때마다 새로 만듭니다. `docker compose`에서는 `deploy/compose.yaml`의 `ports` 주석을 풉니다.

## 3. 사람과 채널 이어 주기

- **INV-PEOPLE의 `Telegram ID` 칸**: 각자 봇과의 대화에서 `/start`를 보내면 봇이 그 사람의 숫자 ID를 알려 줍니다. `@username`이 아니라 이 숫자를 적습니다. 이 칸이 비어 있는 사람은 Telegram으로 카드를 받거나 버튼을 누를 수 없습니다.
- **먼저 `/start`**: Telegram 봇은 먼저 말을 건 적 없는 사람에게 DM을 보낼 수 없습니다. 모두 한 번씩 봇에게 `/start`를 보내게 합니다.
- **회사 밖 사람이 있는 그룹에는 넣지 않습니다**: 채널에 올라간 봇의 답은 그곳에 있는 사람이 모두 읽습니다. 그룹은 비공개로 만들고 초대 링크는 직원에게만 줍니다.
- **채널 ID**: 그룹 ID는 `-100`으로 시작하는 숫자입니다. 그룹에서 봇을 멘션하면 로그의 `event ... in <ID>`에서 볼 수 있습니다. `aljal.toml`의 `[brief] channel`, `RECEIPT_CHANNELS`, `PROACTIVE_CHANNELS`에 이 숫자를 적습니다.

## 4. 띄우기

```bash
cd <회사 레포>
git config user.name "aljal" && git config user.email "<봇 메일 주소>"   # 봇이 커밋에 쓰는 이름
cd deploy
cp .env.example .env   # MESSENGER=telegram, TELEGRAM_BOT_TOKEN, ANTHROPIC_API_KEY, RECORDS_HOST_DIR=..
docker compose up -d --build
```

로그에 `aljal Telegram bot up`이 보이면 봇에게 영수증 사진을 한 장 보내 봅니다.

## 다른 메신저와 같이 쓰기

`MESSENGER=slack,telegram`이면 한 프로세스가 두 메신저를 함께 맡고, 기록 레포와 git 쓰기도 하나로 모입니다.

- DM·카드·브리핑은 그 사람의 INV-PEOPLE에 ID가 있는 메신저 중 `MESSENGER` 순서로 첫 번째로 갑니다. Telegram에서 올린 품의라도 승인자가 Slack에만 있으면 승인 카드는 Slack DM으로 갑니다.
- 요청에 대한 답과 채널 카드는 요청이 들어온 메신저에 그립니다.
- 팀 브리핑(`[brief] channel`)은 첫 번째 메신저의 채널에 올립니다.
- 사람별 설정(`내 설정`)과 반복 요청은 그 사람의 첫 메신저에서 정해 주세요. 상태 DB가 메신저마다 따로 있습니다.

## Slack과 다른 점

- **확인 한 번 더**: [승인]·[사후 품의 올리기]·업무 [취소]를 누르면 "승인할까요?" 메시지가 뜨고, 거기서 한 번 더 눌러야 처리됩니다.
- **입력 창 대신 메시지**: Telegram에는 입력 창(모달)이 없습니다. [반려]·[막힘]·[고칠게요]처럼 글을 받는 버튼을 누르면 봇이 질문을 보내고, 누른 사람이 그 대화에 보내는 다음 메시지를 답으로 받습니다. `취소`라고 보내면 그만둡니다. 그사이 보낸 사진이나 파일은 설명글이 있어도 답으로 치지 않고 따로 처리합니다. 15분이 지나면 질문은 사라집니다.
- **누른 사람에게만 보이는 안내**: 권한이 없을 때 같은 안내는 누른 사람 화면의 알림 창으로 뜹니다. 길면 DM으로 갑니다.
- **대화 읽기**: Telegram 봇은 지난 대화를 읽을 수 없습니다. `정리`(답장 사슬)와 `놓친 거`는 봇이 켜진 뒤 본 메시지만 씁니다(메모리에만, 재시작하면 사라짐). 그룹에서는 privacy mode를 꺼야 다른 사람의 메시지도 봅니다.
- **파일**: 봇이 받을 수 있는 파일은 20MB까지입니다.
- **내 할 일**: 홈 탭이 없어서 Discord처럼 DM에 고정한 메시지 하나를 고쳐 씁니다.
- **카드 위치**: 카드 메시지 위치는 `.aljal/state-telegram.db`에만 둡니다.
