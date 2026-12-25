# Discord로 쓰기

알잘은 Slack 대신 Discord에서도 같은 일을 합니다. 영수증, 품의, 업무 지시, 회의 녹취, 질문, 아침 브리핑, 버튼까지 모두 Slack과 같은 코드로 처리하고, 승인 버튼도 똑같이 승인자 본인만 누를 수 있습니다. `.env`에 `MESSENGER=discord`를 적고 띄웁니다. Slack과 함께 쓰려면 `MESSENGER=slack,discord`처럼 적습니다.

## 1. 앱과 봇 만들기

1. [Discord Developer Portal](https://discord.com/developers/applications)에서 *New Application*을 누르고 이름을 `aljal`로 정합니다. *General Information*의 **Application ID**는 초대 링크에 쓰니 적어 둡니다. 앱 아이콘으로 `docs/assets/slack-icon.png`를 올려도 됩니다.
2. *Bot* 탭에서 *Reset Token*을 눌러 토큰을 받습니다. 4절에서 `deploy/.env`의 `DISCORD_BOT_TOKEN`에 넣습니다. 토큰은 한 번만 보여 줍니다.
3. 같은 탭의 *Privileged Gateway Intents*에서 **Message Content Intent**를 켭니다. 영수증 채널에 올린 사진과 서버 채널에서 받는 답을 읽는 데 씁니다. 봇이 이 권한을 요청하므로 꺼져 있으면 접속하지 못합니다(`PrivilegedIntentsRequired`). *Presence Intent*와 *Server Members Intent*는 필요 없습니다.
4. 회사 밖 사람이 봇을 다른 서버에 초대하지 못하게 *Bot* 탭의 **Public Bot**을 끕니다. 포털이 막으면 *Installation* 탭의 *Install Link*를 *None*으로 먼저 바꿉니다.

봇은 Gateway(밖으로 여는 WebSocket)로 붙습니다. Slack의 Socket Mode처럼 공개 URL이나 열린 포트가 필요 없습니다.

## 2. 회사 서버에 초대하기

아래 주소의 `<APPLICATION_ID>`를 바꿔 브라우저에서 열고 회사 서버를 고릅니다.

```
https://discord.com/oauth2/authorize?client_id=<APPLICATION_ID>&scope=bot&permissions=309774601280
```

| 범위·권한 | 쓰는 곳 |
|---|---|
| `bot` scope | 봇 사용자로 서버에 들어옵니다. 슬래시 명령은 쓰지 않아 `applications.commands`는 필요 없습니다 |
| View Channels | 브리핑 채널과 `RECEIPT_CHANNELS`·`PROACTIVE_CHANNELS`를 봅니다 |
| Send Messages, Send Messages in Threads | 답장, 팀 브리핑을 올립니다 |
| Embed Links | 카드(임베드)를 보냅니다 |
| Read Message History | 부른 메시지에 답장으로 붙이고, `정리`를 부른 스레드나 답장 사슬, `놓친 거`를 부른 채널을 읽어 옵니다 |
| Add Reactions | 받은 메시지에 👀를 답니다 |
| Manage Webhooks | 팀 채널에서 AI 직원이 자기 이름(예: `aljal (Secretary · Lead)`)으로 말하게 합니다. 채널마다 `aljal-staff` 웹훅 하나를 만들어 씁니다. 권한이 없으면 봇 이름으로 올리고 이름을 굵게 앞에 붙입니다 |
| Create Public Threads | 요청마다 스레드를 하나씩 엽니다 |

DM은 따로 권한이 없습니다. 봇과 같은 서버에 있는 사람은 멤버 목록에서 `aljal`을 눌러 *메시지 보내기*로 DM을 엽니다. 서버 설정에서 "서버 멤버가 보내는 다이렉트 메시지 허용"을 끈 사람에게는 봇이 카드나 브리핑을 보낼 수 없습니다.

### 누가 볼 수 있나

봇의 답에는 회사 기록이 들어갑니다. 봇에게 말을 걸 수 있는 사람은 명단(`INV-PEOPLE`)에 있는 직원뿐이지만, **채널에 올라간 답은 그 채널을 볼 수 있는 사람이 모두 읽습니다.** 서버에 회사 밖 사람이 있거나 들어올 수 있으면 꼭 아래처럼 합니다.

- 봇이 일하는 채널(팀 브리핑, 영수증, 팀장 회의실, 팀 채널)은 모두 **비공개 채널**로 만들고 직원과 봇만 넣습니다. 채널 편집 → 권한 → *비공개 채널*입니다. 봇은 켤 때 설정에 적힌 채널 가운데 서버의 누구나 볼 수 있는 곳이 있으면 관리자에게 DM으로 알립니다. 설정에 적지 않은 채널은 확인하지 않습니다.
- 봇이 여는 스레드는 공개 스레드입니다. 원래 채널을 볼 수 있는 사람이 모두 읽습니다.
- 팀장 회의실에는 여러 팀의 요청과 답이 올라갑니다. 볼 수 있는 사람을 팀 채널보다 넓게 잡지 않습니다.
- 1절의 **Public Bot**을 끄는 것은 남이 봇을 자기 서버로 데려가지 못하게 할 뿐입니다. 누가 회사 서버에 들어오는지는 막지 않으니, 서버 초대 링크도 직원에게만 줍니다.
- 민감한 것은 DM으로 묻습니다. 회사를 떠난 사람은 `INV-PEOPLE`의 상태를 퇴사로 바꾸고 서버에서도 내보냅니다.

## 3. 사람과 채널 이어 주기

- **INV-PEOPLE의 `Discord ID` 칸**: Discord *사용자 설정 → 고급*에서 *개발자 모드*를 켜고, 사람 이름을 우클릭해 *사용자 ID 복사*를 고릅니다. 17~20자리 숫자입니다. 이 칸이 비어 있는 사람은 카드를 받거나 버튼을 누를 수 없습니다. 명단(`records/inventory/INV-PEOPLE.md`)이 아직 없으면 회사 레포에서 `python3 scripts/new.py people --title "구성원" --owner @<내 핸들> --by human`으로 만들어 표를 채웁니다.
- **팀 브리핑 채널**: `aljal.toml`의 `[brief] channel`에 채널 이름이 아니라 **채널 ID**(채널 우클릭 → *채널 ID 복사*)를 적습니다. 비워 두면 각자 DM으로만 받고, 쓴 사람을 모르는 카드 결제는 `[approval] approver`의 DM에만 나옵니다.
- **`RECEIPT_CHANNELS`**: 사진을 올리기만 해도 영수증으로 받을 채널의 ID를 쉼표로 적습니다.
- **`PROACTIVE_CHANNELS`**: 업무·결정·구매로 보이는 말 아래에 봇이 "기록할까요?" 카드를 먼저 띄울 채널의 ID를 쉼표로 적습니다.

## 4. 띄우기

Docker가 도는 컴퓨터에 회사 레포를 받습니다. 회사 레포를 만드는 법은 [README의 회사에 설치하기](../README.md#회사에-설치하기)에 있습니다. 봇은 이 레포의 git 설정으로 커밋하므로 이름과 메일을 레포에 적어 둡니다. `--global` 설정은 컨테이너에 없습니다.

```bash
cd <회사 레포>
git config user.name "aljal" && git config user.email "<봇 메일 주소>"
cd deploy
cp .env.example .env   # MESSENGER=discord, DISCORD_BOT_TOKEN, ANTHROPIC_API_KEY, RECORDS_HOST_DIR=..
docker compose up -d --build
docker compose logs -f bot
```

- `RECORDS_HOST_DIR`은 회사 레포의 경로입니다. 위처럼 그 레포의 `deploy`에서 실행하면 `..`입니다.
- `id -u`나 `id -g`가 1000이 아니면 `.env`의 `BOT_UID`, `BOT_GID`에 그 값을 적습니다.

로그에 `aljal Discord bot up`이 보이면 알잘에게 DM으로 영수증 사진을 한 장 보내 봅니다. 설정이 틀렸으면 같은 로그에 무엇을 고칠지 나옵니다. `.env`를 고친 뒤에는 `docker compose up -d`를 다시 실행합니다.

## 5. AI 팀으로 쓰기

`aljal.toml`에 팀을 적으면 팀 채널과 팀장 회의실에서 AI 직원이 사람이 준 일을 자기 이름으로 맡습니다. 처음에는 `Secretary` 팀만 켜져 팀장 한 명이 알잘이 하던 일을 합니다. 팀원이 있는 팀을 켜면 팀장이 팀원에게 일을 넘깁니다. 팀을 둘 이상 켜면 팀장이 다른 팀 팀장에게 요청하고 답을 받아 옵니다. 요청은 팀장 회의실에 한 줄과 스레드로 남습니다. 팀장끼리 의견을 맞춰야 하면 팀장 회의실에 협의 스레드를 열고 결론을 일을 시킨 곳에 올립니다. `@Casey @Taylor … 의논해 주세요`처럼 팀장 둘 이상을 부르며 적으면 바로 협의가 열립니다. 이렇게 연 협의의 결론 뒤에 일을 이어 가려면 그 스레드에 말해 주세요. 사람이 정해야 하는 결론이면 `proposed` 결정(DEC)이 생기고 카드가 옵니다.

1. 채널을 두 개 만들고 채널 ID를 복사합니다. 팀장 회의실(`#leads`)과 팀 채널(`#secretary`)입니다. 둘 다 비공개 채널로 만들고 채널 권한에 직원과 봇을 넣습니다([누가 볼 수 있나](#누가-볼-수-있나)).
2. `aljal.toml`의 AI 팀 블록 주석을 모두 풉니다(줄마다 `# `을 한 번 지웁니다. `##`으로 시작하는 설명 줄은 그대로 둡니다). 팀 7개(Secretary, Product, Dev, Infra, Marketing, Sales, Support)와 직원 18명이 들어가고, Secretary만 켜집니다(`active = true`). `owners`에는 일을 줄 사람의 핸들을, `leads_channel`과 Secretary의 `channel`에는 채널 ID를 적습니다. `owners`에 적은 사람은 INV-PEOPLE에 재직으로 있고 Discord ID가 적혀 있어야 합니다. 팀마다 있는 `sponsor`(`@minji`, `@jun`)도 `owners`에 적은 핸들로 바꿉니다. 꺼 둔 팀도 바꿔야 4번 검사를 통과합니다.
3. 봇 권한에 Manage Webhooks와 Create Public Threads가 있는지 확인합니다. 2절의 초대 링크에는 둘 다 들어 있습니다.
4. `python3 scripts/config.py org`로 팀, 직원, 직무, 켜짐 여부와 검사 결과를 봅니다. `ok`가 나오면 봇을 다시 시작합니다. 설정에 오류가 있으면 팀 모드만 꺼지고 나머지 기능은 그대로 돕니다. 오류 내용은 관리자(`GIT_ADMIN`, 없으면 승인자)에게 DM으로 갑니다.

### v0.3.x에서 올리기

회사 저장소가 v0.3.0이나 v0.3.1 키트를 복사한 것이라면, 새 팀 기능(팀 사이 요청, 협의, 프로젝트 기록, 보고 카드)을 쓰기 전에 이 저장소에서 아래를 복사합니다. 봇만 새 버전으로 바꾸면 직원에게 도구가 없어 이 기능을 쓰지 못합니다.

- `roles/` 폴더 전체입니다. 직무 `researcher`가 새로 생겼습니다. `lead/role.toml`의 도구에는 `assign`, `forward`, `ask_team`, `decline_request`, `discuss`, `bring`, `conclude`, `board_check`, `agree`, `report`가 들어갔습니다. 다른 직무에는 `board_check`가, `marketer`와 `account-manager`에는 `web_search`, `web_fetch`도 들어갔습니다. 역할 파일을 고쳐 쓰고 있다면 덮어쓰지 말고 이 도구와 `role.md`의 새 내용을 옮깁니다.
- `schemas/project.schema.json`(새 파일)과 `schemas/role.schema.json`
- `templates/project.md`(새 파일)
- `scripts/`와 `skills/` 폴더 전체
- `policy.yaml`과 `AGENTS.md`입니다. 고친 내용이 있으면 덮어쓰지 말고 합칩니다.
- `records/projects/README.md`(선택)
- `aljal.toml`은 그대로 둬도 됩니다. 모든 팀을 합친 하루 예산을 바꾸려면 `[company]`에 `budget_usd_per_day`를 넣고, 리서처를 두려면 `examples/aljal.toml`의 `@research1`(Vera) 블록을 옮깁니다.

복사한 뒤 `python3 scripts/validate.py`와 `python3 scripts/config.py org`가 모두 `ok`인지 보고 봇을 다시 시작합니다.

### 쓰는 법

- **팀 채널**: `owners`에 있는 사람이 그냥 쓰면 팀장이 맡습니다. 새 메시지마다 스레드가 하나 열리고 그 스레드가 한 건의 대화가 됩니다. 팀장은 `aljal (Secretary · Lead)`, `Taylor (Product · Lead)`처럼 자기 이름으로 답합니다.
- **팀장 회의실**: `@Taylor …`처럼 팀장 이름을 글자로 적습니다. 팀장은 Discord 멘션 목록에 나오지 않으니 그냥 타이핑합니다. 대소문자는 가리지 않습니다(`@taylor`). Secretary 팀장은 이름이 봇과 같은 aljal이라, 목록에서 봇을 고르면 아래의 지금 알잘이 답합니다. Secretary 팀장에게 맡길 일은 Secretary 채널에 씁니다.
- **팀원에게 넘기기**: 팀장은 일을 직접 하거나 자기 팀 직원에게 넘깁니다. 넘겨받은 직원은 팀 스레드에서 자기 이름으로 답하고, 팀장이 결과를 받아 사람에게 보고합니다. 팀 채널이나 팀장 회의실에 `@Nora …`처럼 직원 이름을 적으면 그 팀의 팀장이 받아 넘기고, 직원에게는 적은 말이 그대로 전해집니다. 꺼진 팀의 직원을 부르면 켜 달라고 안내합니다. 팀장 답 아래에는 누구에게 넘겼는지 봇이 적습니다.
- **보고와 승인**: 일이 끝나거나 사람이 정해야 하면 팀장이 일을 시킨 스레드에 보고합니다. 완료 보고에는 [승인] [수정 요청] 카드가 붙고, `owners`가 [승인]을 눌러야 프로젝트가 `done`이 됩니다. 직원 차례가 30번 이어지거나 일의 예산을 다 쓰면 봇이 끝낸 일과 남은 일을 적은 카드를 올립니다. [계속]은 차례와 예산을 더합니다. 예산을 이미 넘게 썼으면 그만큼을 더 얹어 이어지게 합니다. [멈춤]은 기다리던 일(결과를 아직 전하지 않은 팀원의 일과 다른 팀 요청, 열린 협의, 차례를 기다리던 메시지)을 접고, 새 메시지를 쓰면 새 일로 시작합니다. 답이 없으면 멈춰 있습니다. 프로젝트를 `dropped`로 바꿔도 [멈춤]과 같습니다. `done`이나 `dropped`가 된 뒤 같은 스레드에서 일을 더 시키면 새 프로젝트가 열립니다.
- **멈추기**: `owners`에 있는 사람이 일의 스레드에 `멈춰`(`멈춰줘`, `멈춰 줘`, `멈춰 주세요`, `멈춤`)라고만 적으면 [멈춤]처럼 그 일의 남은 작업을 멈춥니다. 이미 쓰고 있던 답은 올라올 수 있지만 거기서 이어지는 일은 없습니다. 스레드 밖에 적으면 일의 스레드에 적어 달라고만 안내합니다. 문장 속에 든 말(`라인이 멈춰 있어요`)은 보통의 일로 받습니다.
- **웹 조사**: 웹 검색을 쓰는 직원은 팀장이 웹 조사로 넘긴 일에서만 검색합니다. 그때는 맡긴 일과 사람이 그 직원에게 한 말만 받고 회사 기록은 읽지 않으며, 실제로 쓴 검색어가 답 아래에 남습니다.
- **지금 알잘**: 봇을 `@aljal`로 부르거나, 파일·사진을 올리거나, DM으로 말하면 지금처럼 알잘이 답합니다. Secretary 팀장 aljal과 하는 일은 같고 대화 기억만 따로 두며, 다음 단계에서 한 직원으로 합칩니다. 영수증, `기억해`, `놓친 거`, 내 설정이 그렇습니다. 파일은 팀 채널과 직원의 스레드에서 `owners`에 있는 사람이 올리면 부르지 않아도 알잘이 읽습니다. 팀장에게는 전해지지 않으니 팀장에게 맡길 일은 파일 없이 글로 적습니다.
- **직원 사진**: 기본 그림 18장이 [`docs/assets/avatars/`](assets/avatars/)에 있습니다. `aljal.toml`의 `[[staff]]`에 `avatar = "https://raw.githubusercontent.com/younghwan91/aljal/develop/docs/assets/avatars/taylor.png"`처럼 적으면 그 직원의 답에 쓰입니다. 자기 그림을 쓰려면 로그인 없이 열리는 `https://` 이미지 주소를 적습니다.

  ![기본 직원 사진](assets/avatars/sheet.png)
- **일을 맡긴 사람이 떠나면**: 일을 맡긴 사람이 퇴사로 바뀌거나 `owners`에서 빠지거나 팀장의 팀을 끄면, 그 일에서 새로 시작하는 작업은 없습니다. 봇이 까닭과 그때까지 나온 답을 일을 맡긴 스레드에 한 번 올립니다. 퇴사한 사람에게 갈 안내와 보고는 그 팀의 `sponsor`(없으면 다른 `owners`)에게 갑니다. 이어 가려면 `owners`에 있는 사람이 새로 맡깁니다.
- **owners 밖의 사람**: 팀 채널에 써도 팀장이 맡지 않습니다. 대화마다 한 번 안내합니다.
- **팀 노트**: 직원은 일하다 알게 된 사실을 팀 노트(`records/teams/<팀>/notes.md`)에 한 줄씩 남기고, 같은 팀 직원은 일할 때마다 이 노트를 참고 자료로 읽습니다. 한 대화(스레드)에서 웹을 검색하거나 읽은 직원, `attachments/`나 `drafts/`의 파일을 읽은 직원, 그런 직원의 글을 넘겨받은 직원이 그 대화에서 남기는 노트는 그 뒤로 바로 남지 않습니다. 바깥 글이 섞였을 수 있어서 스레드에 [저장] [취소] 카드가 뜨고, 일을 맡긴 사람이 [저장]을 눌러야 직원 이름으로 한 줄이 남습니다. 다른 사람이 누르면 그 사람에게만 보이는 안내가 뜹니다.
- **팀 노트 정리**: 팀 채널이나 그 아래 스레드에서 `@aljal 노트 목록`이라고 하면 그 팀의 노트를 보여 줍니다. `@aljal 노트 지워: 내용 일부`라고 하면 그 말이 들어간 줄마다 [n 지우기]와 [그대로 두기]가 붙은 카드가 뜨고, 말한 사람이 [n 지우기]를 누르면 그 줄이 빠지고 커밋됩니다. `owners`에 있는 사람만 쓸 수 있습니다. 노트는 30줄까지라서, 꽉 차면 직원이 이렇게 정리해 달라고 부탁합니다.
- **팀 더 켜기**: 다른 팀은 채널을 만들어 `channel`에 ID를 적고 `active = true`로 바꾼 뒤, `config.py org`가 `ok`면 봇을 다시 시작합니다.

상한

- 한 건의 일(팀원 스레드 포함)에서 직원이 사람 말 없이 30번 이어서 답하면 멈춥니다. 같은 직원의 도구 호출이 3번 연달아 실패해도 사람이 쓸 때까지 멈춥니다. 넘겨받은 일이면 멈추지 않고 팀장에게 실패로 돌아갑니다.
- 팀장은 한 직원에게 한 번에 한 건만 넘기고, 같은 일에서 두 번 끝내지 못하면 더 넘기지 않습니다. 예산이나 상한 때문에 시작하지 못한 것은 세지 않습니다.
- 팀마다 하루 예산(기본 $5)과 대화 한 건의 예산(기본 $10)이 있습니다. `[[team]]`의 `budget_usd_per_day`, `budget_usd_per_project`로 바꿉니다.
- 모든 팀을 합친 하루 예산(기본 $10)은 `[company]`의 `budget_usd_per_day`입니다. 팀 하루 예산의 합보다 작을 수 있습니다. 한 번의 답이 $1을 넘으면 거기서 멈추고 알립니다.
- 웹 도구를 쓰는 직원은 한 번 답하는 동안 웹 검색과 페이지 읽기가 합쳐 20번에 닿으면 거기서 멈추고, 답 끝에 그렇게 적습니다. 예산은 답과 답 사이에만 보므로 한 번의 답이 비용을 키우지 않게 막는 상한입니다.
- `python3 scripts/team_report.py --since 2026-12-01`로 직원별, 팀·프로젝트별 답변 수, 실패(직원별로는 까닭도), 호출 수, 비용, 캐시 읽기 비율과, 사람에게 보낸 카드·DM과 답까지 걸린 시간(중앙값), 팀 사이 `ask_team` 횟수를 봅니다.

## Slack과 다른 점

- **확인 한 번 더**: Discord 버튼에는 Slack 같은 확인 창이 없습니다. [승인]·[사후 품의 올리기]와 업무 [취소]를 누르면 누른 사람에게만 보이는 "승인할까요?" 같은 메시지가 뜨고, 거기서 한 번 더 눌러야 처리됩니다. [반려]는 사유를 적는 창이 열리고, 보내야 처리됩니다.
- **질문에 답하기**: DM에는 스레드가 없어서 알잘이 물으면 그 DM에 보내는 다음 메시지를 답으로 받습니다. 서버 채널에서는 그 채널에 보내는 다음 메시지입니다.
- **내 할 일**: Slack은 앱의 홈 탭에 보여 주고, Discord는 알잘과의 DM에 고정한 메시지 하나를 30분마다 고쳐 씁니다(고쳐도 알림은 가지 않습니다). 처음 보내는 것만 DM이라 낮 시간과 그 사람의 조용한 시간을 지킵니다. 지우면 다음 번에 다시 보내고 고정합니다.
- **카드 위치**: Slack은 카드 메시지 위치를 기록의 `slack_ts`에도 적지만, Discord는 봇의 `.aljal/state-discord.db`에만 둡니다.
- **Slack과 같이 쓰기**: `MESSENGER=slack,discord`로 한 봇이 둘 다 맡습니다. DM·카드는 그 사람의 ID가 있는 메신저 중 `MESSENGER` 순서로 첫 번째로 갑니다([docs/telegram.md](telegram.md)의 '다른 메신저와 같이 쓰기'와 같습니다).
