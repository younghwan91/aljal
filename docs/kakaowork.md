# 카카오워크로 쓰기

알잘은 카카오워크에서 **알림과 승인 채널**로만 일합니다. 아침 브리핑, 리마인드, 품의 승인·반려 버튼, 업무 카드와 사유를 적는 모달을 보냅니다. 카카오워크 봇은 사람이 보낸 글이나 파일을 받을 수 없어서(받을 수 있는 이벤트가 버튼 클릭과 모달뿐입니다) 영수증 사진, 녹취, 자유 질문, `놓친 거`는 다루지 못합니다. 이런 버튼(예: [사진 보낼게요])을 누르면 "다른 메신저나 Claude Code로 보내 주세요"라고 안내합니다. 승인 버튼은 다른 메신저와 같은 코드로 처리하므로 승인자 본인만 누를 수 있습니다.

그래서 카카오워크는 보통 다른 메신저와 함께 씁니다. 예를 들어 팀원은 Slack으로 영수증과 부탁을 보내고, 대표는 카카오워크로 승인 카드만 받습니다.

## 1. 봇 만들기

1. [카카오워크 관리자 페이지](https://docs.kakaoi.ai/kakao_work/botdevguide/process/)의 *Bot 관리*에서 봇을 새로 만들고 이름을 `aljal`로 정합니다.
2. 만들면 **App Key**가 나옵니다. `deploy/.env`의 `KAKAOWORK_APP_KEY`에 넣습니다. 이 키로 메시지를 보내고 사용자를 찾습니다. 채팅이나 로그에 붙이지 않습니다.
3. 봇 설정에서 두 주소를 적습니다. 둘 다 밖에서 들어올 수 있는 HTTPS 주소여야 하고, 봇의 웹훅 포트(`WEBHOOK_PORT`, 기본 8080)로 이어 줍니다(TLS 역방향 프록시 뒤, `deploy/compose.yaml`의 `ports` 주석).

| 항목 | 주소 | 받는 이벤트 |
|---|---|---|
| Callback URL | `https://<봇 주소>/hooks/kakaowork/callback` | `submit_action`(버튼 클릭), `submit_modal`(모달 제출) |
| Request URL | `https://<봇 주소>/hooks/kakaowork/request` | `request_modal`(모달을 열 때 화면을 돌려줍니다, 10초 안에) |

## 2. 사람 이어 주기

INV-PEOPLE의 `KakaoWork ID` 칸에 각자의 카카오워크 사용자 ID(숫자)를 적습니다. 봇이 글을 받을 수 없어 Telegram의 `/start` 같은 방법이 없으므로, 관리자가 가입 이메일로 찾습니다.

```bash
docker compose -f deploy/compose.yaml exec bot python -m bot.kakaowork_adapter find-id minji@example.com
```

`users.find_by_email`을 부르므로 카카오워크에 가입할 때 쓴 이메일이어야 하고, 프로필의 추가 이메일은 찾지 못합니다. 칸이 비어 있는 사람은 카카오워크로 카드를 받거나 버튼을 누를 수 없습니다. DM은 `conversations.open`으로 사람마다 한 번 열고 그 방 ID를 씁니다.

## 3. 띄우기

```bash
cd <회사 레포>
git config user.name "aljal" && git config user.email "<봇 메일 주소>"   # 봇이 커밋에 쓰는 이름
cd deploy
cp .env.example .env   # MESSENGER=slack,kakaowork, KAKAOWORK_APP_KEY, KAKAOWORK_VERIFY_JWT=1, RECORDS_HOST_DIR=..
docker compose up -d --build
```

`MESSENGER` 순서가 중요합니다. 한 사람의 DM·카드·브리핑은 INV-PEOPLE에 ID가 있는 메신저 중 순서상 첫 번째로 갑니다. 대표가 카카오워크 ID만 적혀 있으면, 팀원이 Slack에서 올린 품의의 승인 카드는 대표의 카카오워크 DM으로 가고, 승인 결과는 요청한 사람에게 Slack으로 갑니다. 팀 브리핑(`[brief] channel`)은 첫 메신저에만 올리므로 카카오워크를 맨 앞에 두지 않는 것을 권합니다.

## 4. 수신 요청 확인(JWT)

카카오워크는 Request URL과 Callback URL로 보내는 요청에 `Authorization: Bearer <JWT>`를 붙일 수 있습니다. 봇 설정에서 켜야 붙고, 봇은 기본으로 이 헤더가 없는 요청을 거절합니다. 토큰은 RS256으로 서명되고, 공개 키는 `GET https://api.kakaowork.com/v1/auth.jwks`(App Key로 호출)가 돌려줍니다.

1. 관리자 페이지의 봇 설정에서 요청 인증(JWT) 항목을 켭니다. 화면 이름은 버전마다 다를 수 있어 확인하지 못했습니다.
2. `deploy/.env`에 `KAKAOWORK_VERIFY_JWT=1`을 적고 봇을 다시 띄웁니다.

켜면 봇은 토큰이 없는 요청을 거절하고(401), 서명이 틀리거나 만료된 토큰도 거절합니다. 키는 `kid`로 고르며, 처음 보는 `kid`가 오면 `auth.jwks`를 다시 읽습니다(키 교체 대응, 30초에 한 번까지). `0`으로 끄면 토큰이 없는 요청도 받되, 토큰을 붙여 보낸 요청은 항상 검증합니다. 문서에 JWT 클레임(발급자, 대상)은 정의되어 있지 않아 서명과 `exp`만 봅니다. JWT를 끄면 Callback URL과 승인자의 카카오워크 ID를 아는 누구나 승인자 이름으로 [승인]을 누를 수 있습니다. 누른 사람의 ID가 그 요청 안에 적혀 오기 때문입니다. 끄지 않는 것을 권합니다.

## Slack과 다른 점

- **확인 한 번 더**: 버튼에 인라인 확인 창이 없어서 [승인] 같은 버튼은 모달(제목, 안내 문구, [승인]/[취소])을 열고, 거기서 누르면 처리됩니다. [반려]와 업무 [막힘]처럼 사유를 받는 버튼은 입력칸이 있는 모달이 열립니다. 누를 권한이 없거나 이미 처리된 카드면 모달 대신 그 안내가 담긴 모달이 열립니다.
- **누른 사람에게만 보이는 안내**: 카카오워크에는 없어서 봇과의 DM으로 보냅니다.
- **한 줄 제한**: 카드 한 줄은 500자, 버튼 이름은 20자, 한 줄에 버튼은 3개까지입니다. 넘으면 잘리거나 다음 줄로 갑니다. 긴 브리핑은 40줄씩 나눠 보냅니다.
- **받지 못하는 것**: 글, 파일, 이모지 반응, 스레드, 대화 기록 읽기(`놓친 거`), 고정, 홈 탭. '내 할 일'은 DM 메시지로 보내고 고쳐 씁니다(고정은 하지 않습니다). 이 기능이 필요한 흐름은 다른 메신저에서 씁니다.
- **모달 오류**: 모달 제출에 "다시 입력하세요"로 답하는 방법이 문서에 없습니다. 입력이 잘못되면 봇이 DM으로 알리고, 카드의 버튼을 다시 누르면 됩니다.

## 확인하지 못한 것

실제 카카오워크 워크스페이스에서는 아직 시험하지 않았습니다. 문서와 가짜 API로 만든 시험만 통과했습니다.

- **Callback URL의 응답 본문**: 문서에 정해진 것이 없어 봇은 바로 200(본문 없음)으로 답하고 처리는 뒤에서 합니다.
- **`value` 길이 제한**: 버튼과 모달에 실어 보내는 `value` 문자열의 길이 제한이 문서에 없습니다. 그래서 동작 이름과 기록 id, 카드 위치(대화·메시지 id)만 싣고, 확인 문구나 폼 내용은 모달을 열 때 기록에서 다시 만듭니다.
- **블록 수 제한**: 메시지 하나의 블록 수 제한을 확인하지 못해 40개씩 나눕니다.
- **안내 모달**: 거절 안내를 모달(라벨과 [확인])로 돌려주는 방식이 실제로 그렇게 보이는지.

## 참고 문서

- [Bot 개발 프로세스](https://docs.kakaoi.ai/kakao_work/botdevguide/bot_dev/)
- [Web API 공통 가이드](https://docs.kakaoi.ai/kakao_work/webapireference/commonguide/): 속도 제한은 워크스페이스별 분당 한도이고, 넘으면 429와 `retry-after`가 옵니다.
- [Messages](https://docs.kakaoi.ai/kakao_work/webapireference/messages/), [Reactive](https://docs.kakaoi.ai/kakao_work/webapireference/reactive/), [Auth](https://docs.kakaoi.ai/kakao_work/webapireference/auth/), [Block Kit](https://docs.kakaoi.ai/kakao_work/blockkit/)
