# Teams로 쓰기

알잘은 Microsoft Teams에서도 같은 일을 합니다. 영수증, 품의, 업무 지시, 질문, 아침 브리핑, 버튼까지 Slack·Discord와 같은 코드로 처리하고, 승인 버튼은 똑같이 승인자 본인만 누를 수 있습니다. 이 문서는 Teams 앱을 만들고 알잘에 연결하는 운영자용 안내입니다.

Teams는 Slack처럼 봇이 밖으로 여는 연결이 없습니다. Teams(Bot Connector)가 알잘의 **공개 HTTPS 주소**로 요청을 보내므로 웹훅 서버가 인터넷에서 닿아야 하고, 모든 요청은 서명된 JWT를 검증한 뒤에만 처리합니다(`bot/teams/verify.py`).

## 1. 앱 등록

1. [Azure Portal](https://portal.azure.com)에서 **Azure Bot** 리소스를 만듭니다(또는 [Teams Developer Portal](https://dev.teams.microsoft.com)의 *Tools → Bot management*). 앱 유형은 **Single Tenant**나 **User-assigned managed identity**를 고릅니다. 회사 테넌트 밖에서는 쓰지 않으므로 Multi Tenant는 권하지 않습니다.
2. **Microsoft App ID**를 적어 둡니다. 매니페스트의 `bots[].botId`와 같은 값입니다.
3. *Configuration*의 **Messaging endpoint**에 `https://<알잘 주소>/hooks/teams`를 넣습니다. 알잘의 공용 웹훅 서버(`WEBHOOK_HOST:WEBHOOK_PORT`, 기본 `0.0.0.0:8080`)가 이 경로를 받으므로, TLS를 처리하는 리버스 프록시(Caddy, nginx, Azure App Service 등)에서 이 포트로 넘깁니다(`deploy/compose.yaml`의 `ports` 주석).
4. *Channels*에서 **Microsoft Teams**를 켭니다.

## 2. 자격 증명: 비밀번호 대신 인증서나 관리 ID

알잘이 Microsoft에 자기 신원을 증명하는 방법은 넷입니다. 위에서부터 먼저 설정된 것이 Bot Framework 토큰에 쓰입니다.

| 환경 변수 | 방식 | 비고 |
|---|---|---|
| `TEAMS_MANAGED_IDENTITY` | 관리 ID(`system` 또는 사용자 할당 ID의 client id) | 비밀이 없습니다. Azure에서 돌릴 때 가장 쉽습니다. 자기 테넌트 파일만 받을 수 있습니다 |
| `TEAMS_CERT_FILE` (+ `TEAMS_CERT_KEY_FILE`) | 인증서. 개인 키와 인증서가 든 PEM 파일 경로, 키가 따로면 `TEAMS_CERT_KEY_FILE` | 인증서는 앱 등록의 *Certificates & secrets*에 올립니다 |
| `TEAMS_FEDERATED_TOKEN_FILE` | 페더레이션 자격 증명(workload identity) | 쿠버네티스 서비스 계정 토큰 같은 파일 경로 |
| `TEAMS_APP_SECRET_FILE` | 클라이언트 비밀번호가 든 **파일** 경로 | 환경 변수에 비밀번호를 직접 넣지 않습니다. 아래 기한을 보세요 |

공통: `TEAMS_APP_ID`(필수), `TEAMS_APP_TENANT_ID`(필수, 회사 Entra 테넌트 ID). 알잘은 이 테넌트에서 온 요청만 받습니다. 다른 테넌트도 받아야 하면 `TEAMS_ALLOWED_TENANTS`에 쉼표로 적습니다.

### 알잘 설정(`deploy/.env`)

```bash
MESSENGER=teams                 # 다른 메신저와 함께면 slack,teams 처럼(순서대로 DM을 보낼 메신저를 고릅니다)
TEAMS_APP_ID=<Microsoft App ID>
TEAMS_APP_TENANT_ID=<회사 테넌트 ID>
TEAMS_CERT_FILE=/run/secrets/teams.pem   # 또는 TEAMS_MANAGED_IDENTITY=system, TEAMS_APP_SECRET_FILE=...
WEBHOOK_PORT=8080
```

인증서·비밀번호 파일은 컨테이너에 읽기 전용으로 마운트합니다(`deploy/compose.yaml`의 주석). 환경 변수에는 파일 경로만 들어갑니다. 1:1 채팅을 처음 여는 데 쓰는 커넥터 주소는 기본이 전역 주소(`https://smba.trafficmanager.net/teams/`)이고, 정부 클라우드라면 `TEAMS_SERVICE_URL`로 바꿉니다. 한 번이라도 말을 건 사람과 대화에는 Teams가 알려 준 주소를 상태 DB(`.aljal/state-teams.db`)에 두고 씁니다.

### 비밀번호는 2027-03-01부터 파일에 못 씁니다

Microsoft 문서(2026-11-20 개정)에 따르면 Teams의 파일 받기·보내기는 **2027-03-01부터 클라이언트 비밀번호로 받은 토큰을 HTTP 401로 거부**합니다. 알잘은 파일 토큰을 비밀번호로 만들지 않습니다.

- 인증서, 페더레이션 자격 증명, 관리 ID 중 하나가 있으면 파일 토큰은 그것으로 만듭니다. Bot Framework 토큰까지 같이 바꾸면 비밀번호를 완전히 없앨 수 있습니다.
- 비밀번호만 설정돼 있으면 지금(2027-03-01 전)은 다운로드 URL의 `tempauth` 값으로 토큰 없이 받고, 로그에 경고를 남깁니다. 3월 1일 이후에는 파일을 받지 못하므로 그 전에 인증서나 관리 ID를 `TEAMS_CERT_FILE`·`TEAMS_MANAGED_IDENTITY`로 추가하십시오(비밀번호는 그대로 둬도 됩니다).
- 파일 토큰은 파일이 있는 테넌트(`attachment.content.tenantId`)와 그 URL의 호스트(`https://<호스트>/.default`)로 받습니다.

## 3. 매니페스트

Teams 앱 매니페스트(`manifest.json`)의 핵심 부분입니다. 아이콘과 이름 등은 [Developer Portal](https://dev.teams.microsoft.com)에서 채웁니다.

```json
{
  "bots": [
    {
      "botId": "<Microsoft App ID>",
      "scopes": ["personal", "team", "groupChat"],
      "supportsFiles": true,
      "isNotificationOnly": false
    }
  ],
  "webApplicationInfo": { "id": "<Microsoft App ID>", "resource": "https://RscBasedStoreApp" },
  "authorization": {
    "permissions": {
      "resourceSpecific": [
        { "name": "ChatMessage.Read.Chat", "type": "Application" },
        { "name": "ChannelMessage.Read.Group", "type": "Application" },
        { "name": "File.ReadSelected.User", "type": "Application" }
      ]
    }
  }
}
```

- **`supportsFiles: true`**: 이게 없으면 사람이 알잘과의 1:1 채팅에 파일을 붙일 수 없습니다.
- **`File.ReadSelected.User`**: **2027-01-15부터** 파일을 받는 봇은 이 RSC 권한을 매니페스트에 선언해야 합니다(알잘이 파일을 올려 보내지는 않으므로 `ReadWrite`는 필요 없습니다). 그 전에는 매니페스트에 넣을 수 없으니, 1월 15일 이후 매니페스트를 갱신해 2027-03-01 전에 전 세계에 게시하십시오. 사람이나 관리자가 앱 설치·업데이트 때 권한 동의를 한 번 더 받을 수 있습니다.
- **`ChatMessage.Read.Chat`, `ChannelMessage.Read.Group`**: 이 둘을 넣지 않으면 그룹 채팅과 채널에서는 **@알잘로 부른 메시지만** 알잘에게 전달됩니다. 넣으면 그 대화의 모든 메시지가 전달되므로(`PROACTIVE_CHANNELS`의 "기록할까요?" 카드, `RECEIPT_CHANNELS`의 사진 영수증이 이 경우에만 동작) 팀 소유자가 설치 때 동의해야 합니다. 다른 봇이 쓴 메시지는 이 권한이 있어도 전달되지 않습니다.

## 4. 사람과 채널 이어 주기

- **INV-PEOPLE의 `Teams ID` 칸**: Teams 사용자 ID(`29:`로 시작)입니다. 메시지의 멘션이 쓰는 ID와 같은 값이고, Entra 개체 ID나 메일 주소가 아닙니다. 사람이 알잘을 개인용으로 설치하거나 1:1 채팅에 `/id`를 보내면 알잘이 그 사람의 Teams ID를 답장으로 알려 줍니다. 그 값을 이 칸에 적습니다. 이 칸이 비어 있는 사람은 카드를 받거나 버튼을 누를 수 없습니다.
- **먼저 설치해야 DM을 보낼 수 있습니다**: 알잘이 먼저 말을 거는 DM(브리핑, 카드)은 그 사람이 앱을 설치했거나 알잘에게 한 번이라도 말을 걸었어야 합니다. 조직 정책으로 앱을 사용자에게 자동 설치할 수 있습니다.
- **허용 테넌트**: 웹훅은 `TEAMS_APP_TENANT_ID`(와 `TEAMS_ALLOWED_TENANTS`) 밖의 테넌트에서 온 요청을 401로 거절합니다.
- **회사 밖 사람이 있는 팀이나 채널에는 넣지 않습니다**: 채널에 올라간 봇의 답은 그곳에 있는 사람이 모두 읽습니다. 게스트가 있는 팀, 다른 조직과 함께 쓰는 공유 채널이 그렇습니다.
- **채널**: `aljal.toml`의 `[brief] channel`, `RECEIPT_CHANNELS`, `PROACTIVE_CHANNELS`에는 Teams 대화 ID(`19:…@thread.tacv2`)를 적습니다. 채널 링크(*채널의 … → 채널 링크 가져오기*)의 `/channel/` 다음 부분을 URL 디코딩한 값입니다. 알잘이 그 팀에 설치돼 있어야 합니다.

## 5. Slack·Discord와 다른 점

- **버튼과 확인**: 카드 버튼은 Adaptive Card의 `Action.Submit`입니다. Teams에는 확인 창도 "누른 사람에게만 보이는 메시지"도 없으므로 [승인] 같은 확인이 필요한 버튼과 [반려]처럼 사유를 받는 버튼은 **대화상자(dialog)**를 엽니다. 확인 대화상자의 [승인]을 눌러야 처리됩니다. 권한 확인은 다른 메신저와 같은 코드가 `Teams ID` 칸으로 합니다.
- **거절·안내**: 대화상자 안에서 누른 버튼의 안내("이 버튼은 @minji만 누를 수 있어요")는 대화상자에 뜨고, 카드에서 바로 누른 버튼의 안내는 누른 사람에게 1:1 메시지로 갑니다. Teams는 대화상자 응답을 몇 초만 기다리므로, 처리가 4.5초를 넘으면 "처리하고 있어요"를 먼저 보이고 결과는 1:1 메시지로 보냅니다.
- **카드 버튼 수**: 한 줄에 6개까지 보이고, 넘는 버튼은 카드 아래쪽에 6개씩 더 놓습니다.
- **한 칸 폼**: Slack 모달 자리에 같은 모양의 대화상자(입력 한 칸)가 뜹니다. 입력이 잘못되면 대화상자에 오류를 붙여 다시 보여 줍니다.
- **카드 수정**: 처리한 카드는 같은 메시지를 고쳐 버튼을 지우고 상태를 적습니다(`updateActivity`).
- **파일**: **1:1 채팅에서만** 받습니다. 그룹 채팅과 채널에 붙인 파일은 일반 봇에는 전달되지 않습니다. 영수증 사진은 DM으로 보내라고 안내합니다. 붙여넣은 이미지는 커넥터 주소로 오고 봇 토큰으로 받습니다(공식 문서에 명시된 흐름이 아니라 확인 필요).
- **스레드**: 채널은 스레드가 있고, 1:1과 그룹 채팅에는 스레드가 없습니다. 질문 답은 그 채팅의 다음 메시지로 받습니다.
- **이모지 반응, 고정(pin), 홈 탭**: 봇이 메시지에 반응을 달거나 고정하거나 홈 화면을 그리는 API는 쓰지 않습니다. 반응 대신 짧은 답장 한 줄, 홈 탭 대신 1:1 채팅의 카드 한 장을 고쳐 쓰는 방식이 코어의 대체 UI입니다.
- **지난 대화 읽기**: 봇 API로는 채널·스레드의 지난 메시지를 읽지 못합니다(Microsoft Graph와 별도 권한이 필요하고, 알잘은 아직 Graph를 쓰지 않습니다). `정리`와 `놓친 거`는 Teams에서는 알잘이 켜진 뒤 받은 메시지만 대상으로 하고(메모리에, 대화마다 300개까지), 다시 시작하면 비워집니다.
- **알림과 멘션**: 사람을 부르는 `<@id>`는 카드와 메시지에서 `<at>이름</at>` 멘션으로 바뀝니다. 이름을 모르면 "사용자"로 보입니다.
- **제한**: 메시지는 약 28KB까지입니다. 그보다 큰 카드는 앞의 10줄만 보내고, 긴 글은 나눠 보냅니다.

## 6. 모듈 위치

| 파일 | 하는 일 |
|---|---|
| `bot/teams/verify.py` | 들어오는 요청의 Bearer JWT 검증(OpenID 키 캐시, `serviceUrl`·테넌트·채널 확인) |
| `bot/teams/render.py` | `Card`/`Form`을 Adaptive Card와 대화상자로, Teams 활동(메시지·클릭·폼)을 중립 dict로 |
| `bot/teams/api.py` | 보내기·고치기·1:1 대화 만들기·파일 받기와 토큰 발급(비밀번호, 인증서, 페더레이션, 관리 ID) |
| `bot/teams_adapter.py` | 위 셋을 코어의 `Messenger`로 잇는다: `/hooks/teams` 웹훅, 대화 위치와 카드 메시지 저장(상태 DB), 대화상자 응답, 1:1 대화 만들기 |

공식 문서: [커넥터 인증](https://learn.microsoft.com/en-us/azure/bot-service/rest-api/bot-framework-rest-connector-authentication), [파일 보내고 받기](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/bots-filesv4), [대화상자(task/fetch)](https://learn.microsoft.com/en-us/microsoftteams/platform/task-modules-and-cards/task-modules/task-modules-bots), [모든 메시지 받기(RSC)](https://learn.microsoft.com/en-us/microsoftteams/platform/agents-in-teams/enable-receive-all-chat-messages).

## 확인하지 못한 것

실제 Teams 테넌트에서 확인하지 않은 부분입니다. 계정이 생기면 확인하십시오.

- task/fetch 요청(`invoke`)에 카드 메시지의 ID(`replyToId`)가 오는지. 오지 않아도 알잘은 보낸 카드의 위치를 (대화, 기록 ID)로 상태 DB에 저장해 두고 찾습니다.
- 채널 스레드 안의 카드를 고칠 때(`PUT …/activities/{id}`) 대화 ID에 `;messageid=`가 필요한지. 지금은 채널 ID 그대로 씁니다.
- 대화상자 응답 시간: 알잘은 4.5초 안에 답합니다. Teams 클라이언트가 실제로 얼마나 기다리는지.
- 관리 ID·인증서로 받은 토큰으로 1:1 대화를 처음 여는 흐름(`POST v3/conversations`)과 전역 커넥터 주소.
- 붙여넣은 이미지의 `contentUrl`을 봇 토큰으로 받는 흐름.
- 대화상자 크기(`height`/`width` 값), 한 카드의 최대 버튼 수(6개)가 지금 Teams 클라이언트에서도 같은지.
- 위 RSC 파일 권한 이름과 날짜는 2026-12-12 판 Microsoft 문서 기준입니다.
