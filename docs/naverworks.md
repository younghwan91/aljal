# 네이버웍스로 쓰기

알잘은 네이버웍스(NAVER WORKS) 대화방에서도 같은 일을 합니다. 영수증 사진, 품의, 업무 지시, 회의 녹취, 질문, 아침 브리핑, 승인 버튼까지 Slack·Discord·Telegram과 같은 코드로 처리하고, 승인 버튼도 똑같이 승인자 본인만 누를 수 있습니다. `.env`에 `MESSENGER=naverworks`를 적거나, 다른 메신저와 함께 `MESSENGER=slack,naverworks`처럼 적습니다.

## 1. 먼저 알아 둘 것

- **공개 HTTPS 주소가 필요합니다.** 네이버웍스가 봇 서버로 콜백을 POST합니다. Slack의 Socket Mode나 Telegram 롱 폴링처럼 밖으로 여는 연결은 없습니다.
- **인증서는 공인 CA가 발급한 것이어야 합니다.** 자체 서명 인증서는 받지 않습니다([Callback](https://developers.worksmobile.com/kr/docs/bot-callback), [봇 등록](https://developers.worksmobile.com/kr/docs/bot)). 사내망 인증서나 `mkcert`로는 연결되지 않습니다. 앞단에 Let's Encrypt 인증서를 쓰는 리버스 프록시를 둡니다.
- 봇은 사용자와 1:1로 대화하고, 정책에서 허용하면 1:N 대화방에도 들어갑니다. 외부 사용자(LINE, 다른 회사 네이버웍스)가 있는 대화방에서는 쓸 수 없습니다.

## 2. 앱과 서비스 계정 만들기

[Developers Console](https://developers.worksmobile.com/console)에서 합니다.

1. *API → App*에서 앱을 만들고 **Client ID**와 **Client Secret**을 적어 둡니다.
2. 같은 앱의 *OAuth Scopes*에 **`bot`**을 추가합니다. 보내기·고치기·첨부 받기에 `bot` 또는 `bot.message`가 필요하고, 알잘은 둘 다 요청합니다.
3. *Service Account*를 발급하고(예: `xxxx.serviceaccount@회사도메인`) **Private Key**(`.key` 파일, PEM)를 받습니다. 키는 한 번만 받을 수 있으니 안전한 곳에 둡니다.
4. *Token 설정*의 Access Token 유효 기간은 1시간과 24시간 중 어느 쪽이든 됩니다. 알잘은 만료 1분 전에 새 JWT로 토큰을 다시 받습니다.

## 3. 봇 만들기

*Bot → 등록하기*에서 만듭니다([봇 등록](https://developers.worksmobile.com/kr/docs/bot)).

| 항목 | 값 |
|---|---|
| 이름·설명·주 담당자 | `aljal` 등 |
| **Callback URL** | *On*, `https://<공개 주소>/hooks/naverworks` (봇당 하나) |
| Callback 이벤트 | 메시지 유형은 텍스트·이미지·파일(필요하면 오디오·동영상)을 켭니다 |
| 정책 → 메시지방 참여 | 팀 대화방에 쓸 때만 허용 |

등록하면 **Bot ID**와 **Bot Secret**이 나옵니다. 마지막으로 **관리자 페이지(Admin) → 봇**에서 이 봇을 추가해야 사람들이 쓸 수 있습니다(Developers Console 등록만으로는 상태가 *준비 중*입니다).

## 4. 환경 변수

`deploy/.env`에 넣습니다. 값은 화면에 찍거나 채팅에 붙이지 않습니다.

| 변수 | 내용 |
|---|---|
| `MESSENGER` | `naverworks`, 또는 `slack,naverworks`처럼 여럿 |
| `NAVERWORKS_BOT_ID` | 봇 ID(숫자) |
| `NAVERWORKS_BOT_SECRET` | Bot Secret. 콜백 서명 검증용 |
| `NAVERWORKS_CLIENT_ID`, `NAVERWORKS_CLIENT_SECRET` | 앱의 Client ID, Client Secret |
| `NAVERWORKS_SERVICE_ACCOUNT` | 서비스 계정(메일 형식) |
| `NAVERWORKS_PRIVATE_KEY` | Private Key 파일 경로(컨테이너 안 경로), 또는 PEM 내용(줄바꿈은 `\n`) |
| `WEBHOOK_PORT` | 콜백을 받는 포트(기본 8080) |

`docker compose`로 띄우면 `deploy/compose.yaml`의 `ports` 주석을 풀어 리버스 프록시가 `127.0.0.1:8080`의 `/hooks/naverworks`로 넘기게 하고, 키 파일은 `volumes`로 읽기 전용 마운트합니다(예: `~/aljal/naverworks.key:/run/secrets/naverworks.key:ro`, `NAVERWORKS_PRIVATE_KEY=/run/secrets/naverworks.key`). 봇은 시작할 때 토큰을 한 번 받아 보고, 값이 틀리면 바로 멈춥니다.

## 5. 사람과 대화방 이어 주기

- **INV-PEOPLE의 `NAVER WORKS ID` 칸**: 그 사람의 **userId**(8-4-4-4-12 형식, 예: `c72af563-0f21-4736-11e4-045237113344`)를 적습니다. 메일 주소가 아닙니다. 각자 봇과의 1:1 대화에서 `/id`를 보내면 봇이 알려 주고, 관리자 페이지의 구성원 정보나 API(`GET /users`)에서도 볼 수 있습니다. 이 칸이 비어 있는 사람은 네이버웍스로 카드를 받거나 버튼을 누를 수 없습니다.
- **대화방 ID**: `aljal.toml`의 `[brief] channel`, `RECEIPT_CHANNELS`, `PROACTIVE_CHANNELS`에는 대화방의 **채널 ID**(대화방 메뉴의 *채널 ID*)를 적습니다.

## 6. 콜백이 검증되는 방식

콜백마다 `X-WORKS-Signature`와 `X-WORKS-BotId` 헤더가 붙습니다. 서명은 `Base64(HMAC-SHA256(요청 본문 그대로, Bot Secret))`입니다. 알잘은 본문을 읽기 전에 서명과 봇 ID를 확인하고, 맞지 않으면 401로 버립니다. 맞으면 곧바로 200을 돌려주고 이벤트는 그 뒤에 처리합니다(응답이 늦으면 뒤따르는 이벤트가 밀립니다). 처리할 일이 쌓여 있으면 503을 돌려주고 네이버웍스가 다시 보냅니다.

## 다른 메신저와 같이 쓰기

`MESSENGER=slack,naverworks`이면 한 프로세스가 두 메신저를 함께 맡고, 기록 레포와 git 쓰기도 하나로 모입니다. DM·카드·브리핑은 그 사람의 INV-PEOPLE에 ID가 있는 메신저 중 `MESSENGER` 순서로 첫 번째로 가고, 팀 브리핑은 첫 번째 메신저의 채널에 올립니다([docs/telegram.md](telegram.md)의 '다른 메신저와 같이 쓰기'와 같습니다).

## Slack과 다른 점

- **버튼을 누르면 라벨이 내 말풍선으로 올라갑니다.** 버튼 템플릿에는 `message`, `uri`, `copy` 동작만 있고(`postback` 동작은 캐러셀·퀵 리플라이 등에만 있습니다), 알잘의 버튼은 `message` 동작에 postback 값을 실어 보냅니다. 누르면 "승인" 같은 라벨이 사용자의 메시지로 보이고, 알잘은 그 메시지에 실린 값으로 처리합니다.
- **버튼 색이 없습니다.** 버튼은 메시지당 최대 10개, 라벨은 20자까지입니다. 버튼이 더 많은 카드(구성원이 7명 이상일 때 회의 할 일 정리 카드 등)는 남은 버튼을 바로 아래 메시지로 이어서 보냅니다.
- **확인 한 번 더**: [승인]·[사후 품의 올리기]·업무 [취소]를 누르면 [승인]/[취소] 버튼이 달린 "승인할까요?" 카드가 한 번 더 오고, 거기서 눌러야 처리됩니다.
- **입력 창 대신 메시지**: 입력 창(모달)이 없습니다. [반려]·[막힘]·[고칠게요]처럼 글을 받는 버튼을 누르면 봇이 질문을 보내고, 누른 사람이 그 대화방에 보내는 다음 메시지를 답으로 받습니다. `취소`라고 보내면 그만둡니다. 그사이 보낸 파일은 답으로 치지 않고 따로 처리합니다. 15분이 지나면 질문은 사라집니다.
- **누른 사람에게만 보이는 안내가 없습니다.** 권한이 없을 때 같은 안내는 누른 사람에게 1:1 메시지로 갑니다.
- **카드 수정은 24시간까지**: 버튼 카드는 처리 뒤 버튼을 빼고 상태 줄을 붙여 고칩니다(버튼이 하나는 있어야 해서 `ID 복사` 버튼 하나가 남습니다, 네이버웍스 3.6 이상). 버튼 없는 알림과 보낸 지 24시간이 지난 카드는 고칠 수 없어 결과를 새 메시지로 보냅니다.
- **파일은 받은 뒤에야 압니다.** 콜백에는 파일 ID만 오므로, 알잘이 먼저 내려받아 이름과 종류를 확인한 뒤 영수증·인보이스·녹취로 나눕니다. 1:1 대화와 `RECEIPT_CHANNELS`의 파일만 받습니다.
- **대화방에서 멘션**: 받은 메시지의 멘션 형식이 문서에 없어, 대화방에서는 `RECEIPT_CHANNELS`(사진 영수증)와 `PROACTIVE_CHANNELS`("기록할까요?")만 읽습니다. 질문과 지시는 봇과의 1:1 대화로 보냅니다.
- **대화 읽기**: 봇은 지난 대화를 읽을 수 없고 스레드도 없습니다. `놓친 거`는 봇이 켜진 뒤 본 메시지만 쓰고(메모리에만, 재시작하면 사라짐), `정리`는 쓸 수 없습니다.
- **이모지 반응·고정이 없습니다.** 받은 표시(👀)는 생략합니다. 카드를 24시간 뒤에는 고칠 수 없어서, 내 할 일은 30분마다 고쳐 쓰는 DM 없이 `내 할 일`이라고 보낼 때만 답합니다.
- **카드 위치**: 카드 메시지 위치와 버튼의 카드 키는 `.aljal/state-naverworks.db`에만 둡니다.

## 실제 계정으로 아직 확인하지 않은 것

공식 문서와 가짜 API 테스트로만 확인했습니다. 처음 붙일 때 다음을 실제 계정으로 봅니다.

- 대화방(1:N)에서 멘션 없이도 모든 메시지가 콜백으로 오는지.
- 버튼 템플릿 `contentText`의 길이 한도(알잘은 2,000자에서 자릅니다).
- `copy` 동작 하나만 남긴 카드 수정이 받아들여지는지.
- 첨부 파일 다운로드가 돌려주는 주소의 도메인과 `Content-Disposition` 파일 이름.
