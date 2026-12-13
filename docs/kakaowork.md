# 카카오워크로 쓰기

알잘은 카카오워크에서 **알림과 승인 채널**로만 일합니다. 아침 브리핑, 리마인드, 품의 승인·반려 버튼, 업무 등록 모달을 보냅니다. 카카오워크 봇은 사람이 보낸 글이나 파일을 받을 수 없어서(받을 수 있는 이벤트가 버튼 클릭과 모달 제출뿐입니다) 영수증 사진, 녹취, 자유 질문은 다루지 못합니다. 이런 요청에는 "다른 메신저나 Claude Code로 보내 주세요"라고 안내합니다. 승인 버튼은 다른 메신저와 같은 코드로 처리하므로 승인자 본인만 누를 수 있습니다.

## 1. 봇 만들기

1. [카카오워크 관리자 페이지](https://docs.kakaoi.ai/kakao_work/botdevguide/process/)의 *Bot 관리*에서 봇을 새로 만들고 이름을 `알잘`로 정합니다.
2. 만들면 **App Key**가 나옵니다. `deploy/.env`의 `KAKAOWORK_APP_KEY`에 넣습니다. 이 키로 메시지를 보내고 사용자를 찾습니다. 채팅이나 로그에 붙이지 않습니다.
3. 봇 설정에서 두 주소를 적습니다. 둘 다 공개된 HTTP(S) 주소여야 합니다.

| 항목 | 주소 | 받는 이벤트 |
|---|---|---|
| Callback URL | `https://<봇 주소>/kakaowork/callback` | `submit_action`(버튼 클릭), `submit_modal`(모달 제출) |
| Request URL | `https://<봇 주소>/kakaowork/request` | `request_modal`(모달을 열 때 화면을 돌려줍니다) |

경로 이름은 웹훅 서버를 붙일 때 정합니다. 위는 예시입니다.

## 2. 사람 이어 주기

INV-PEOPLE의 `카카오워크 ID` 칸에 각자의 카카오워크 사용자 ID를 적습니다. 모르면 봇이 이메일로 찾을 수 있습니다(`users.find_by_email`, 카카오워크에 가입할 때 쓴 이메일이어야 하고 프로필의 추가 이메일은 찾지 못합니다). 칸이 비어 있는 사람은 카드를 받거나 버튼을 누를 수 없습니다. DM은 `conversations.open`으로 사람마다 한 번 열고 그 방 ID를 씁니다.

## 3. 수신 요청 확인(JWT, 선택)

카카오워크는 Request URL과 Callback URL로 보내는 요청에 `Authorization: Bearer <JWT>`를 붙일 수 있습니다. 이 헤더는 선택이고, 봇 설정에서 켜야 붙습니다. 토큰은 RS256으로 서명되고, 공개 키는 `GET https://api.kakaowork.com/v1/auth.jwks`(App Key로 호출, 속도 제한 없음)가 돌려줍니다.

켜는 방법입니다.

1. 관리자 페이지의 봇 설정에서 요청 인증(JWT) 항목을 켭니다. 화면 이름은 버전마다 다를 수 있어 확인하지 못했습니다.
2. `deploy/.env`에 `KAKAOWORK_VERIFY_JWT=1`을 적고 봇을 다시 띄웁니다.

켜면 봇은 토큰이 없는 요청을 거절하고, 서명이 틀리거나 만료된 토큰도 거절합니다. 키는 `kid`로 고르며, 처음 보는 `kid`가 오면 `auth.jwks`를 다시 읽습니다(키 교체 대응, 30초에 한 번까지). 끄면 토큰이 없는 요청은 받되, 토큰을 붙여 보낸 요청은 항상 검증합니다. 공개 주소를 쓴다면 켜는 것을 권합니다. 문서에 JWT 클레임(발급자, 대상)은 정의되어 있지 않아 서명과 `exp`만 봅니다.

## 4. 띄우기

```bash
cd <회사 레포>/deploy
cp .env.example .env   # KAKAOWORK_APP_KEY, KAKAOWORK_VERIFY_JWT=1
docker compose up -d
```

## Slack과 다른 점

- **확인 한 번 더**: 버튼에 인라인 확인 창이 없어서 [승인] 같은 버튼은 모달(제목, 안내 문구, [승인]/[취소])을 열고, 거기서 누르면 처리됩니다. [반려]와 업무 [막힘]처럼 사유를 받는 버튼은 입력칸이 있는 모달이 열립니다.
- **한 줄 제한**: 카드 한 줄은 500자, 버튼 이름은 20자, 한 줄에 버튼은 3개까지입니다. 넘으면 잘리거나 다음 줄로 갑니다.
- **받지 못하는 것**: 글, 파일, 이모지 반응, 스레드 읽기, 고정, 홈 탭. 이 기능이 필요한 흐름은 다른 메신저에서 씁니다.
- **모달 오류**: 모달 제출에 "다시 입력하세요"로 답하는 방법이 문서에 없습니다. 입력이 잘못되면 봇이 DM으로 알립니다.
- **모달 값 길이**: 버튼과 모달에 실어 보내는 `value` 문자열 길이 제한이 문서에 없습니다. 기록 id와 확인 문구 정도로 짧게 유지합니다.

## 참고 문서

- [Bot 개발 프로세스](https://docs.kakaoi.ai/kakao_work/botdevguide/bot_dev/)
- [Web API 공통 가이드](https://docs.kakaoi.ai/kakao_work/webapireference/commonguide/): 속도 제한은 워크스페이스별 분당 한도이고, 넘으면 429와 `retry-after`가 옵니다.
- [Messages](https://docs.kakaoi.ai/kakao_work/webapireference/messages/), [Reactive](https://docs.kakaoi.ai/kakao_work/webapireference/reactive/), [Auth](https://docs.kakaoi.ai/kakao_work/webapireference/auth/), [Block Kit](https://docs.kakaoi.ai/kakao_work/blockkit/)
