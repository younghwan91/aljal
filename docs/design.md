# aljal 설계 (v0.1)

알잘딱깔센 스타트업 AI 비서. 사람은 Slack에 사진을 올리거나 한마디 하고 버튼을 누른다. 기록·추적·알림은 비서가 한다.
범위 밖: 법률·세무·노무 판단, 법정 기한, 세무사 전달, 1:1·회고·RFC 같은 관리 의식.

## 1. 구성

```
Slack ──(Socket Mode)──▶ bot/ (Python 프로세스 1개)
                           ├─ router: 코드로 분기 (이미지→영수증, 카드 내역 CSV→소명, 녹취→회의록, 버튼→승인/상태, 멘션→에이전트)
                           ├─ agent: Claude Agent SDK, cwd=기록 레포, 레포 skills 사용, Bash 금지
                           ├─ store: 기록 쓰기 → validate.py → git commit/push (큐 1개, 순서대로)
                           └─ scheduler: 아침 브리핑, 마감 리마인드 (할 일이 있을 때만 LLM 호출)
기록 레포 (git, 원본) ──▶ scripts/index.py ──▶ .aljal/index.db (SQLite, 언제든 다시 만듦)
Claude Code ── 같은 skills/·scripts/ 를 그대로 사용 (봇 없이도 동작)
```

- 승인·완료 같은 상태 변경은 **봇 코드**(버튼 처리기)가 한다. 에이전트는 초안(`draft`, `needs_info`, `proposed`)만 만든다.
- 결제, 메일·문자 발송, 외부 일정 확정 도구는 봇에 **만들지 않는다**. 메일·문자는 초안까지.

## 2. 문서 종류

공통 필드(`_common`): type, id, title, date, owner, status, created_by, reviewed_by, tags.
확정 상태(`x-final-statuses`)는 에이전트가 만든 문서면 `reviewed_by`가 있어야 한다(validate.py).
버튼을 누른 사람이 `reviewed_by`가 된다.

| 종류 | ID | 폴더 | 상태 | 확정 상태 |
|---|---|---|---|---|
| meeting | `MTG-YYYYMMDD-NN` | meetings | draft, final | final |
| external-meeting | `EXT-YYYYMMDD-NN` | external-meetings | draft, final | final |
| decision | `DEC-NNNN` | decisions | (기존) | (기존) |
| task | `TASK-NNNN` | tasks | proposed, open, doing, blocked, done, dropped | done, dropped |
| approval | `APR-NNNN` | approvals | draft, requested, approved, rejected, cancelled, purchased, closed | approved, rejected, cancelled, purchased, closed |
| expense | `EXP-YYYYMMDD-NN` | expenses | needs_info, recorded | recorded |
| onboarding / offboarding / saas-inventory / people | (기존) | | | |

### task (업무 지시)

| 필드 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| owner | `@핸들` | O | 담당자 1명 |
| requested_by | `@핸들` | O | 지시한 사람 |
| due | `YYYY-MM-DD` | O | 기한 (KST) |
| due_text | 문자열 | | 원문 표현 ("금요일까지") |
| source | 문서 ID 또는 `slack` | O | 어디서 나왔는지 |
| quote | 문자열 | | 근거 발화·메시지 원문 |
| done_at | `YYYY-MM-DD` | | 완료일 |
| blocked_reason | 문자열 | | blocked일 때 필수 |
| slack_ts | 문자열 | | 카드 메시지 ts |

본문 섹션: `## 할 일`, `## 완료 기준`.
흐름: proposed →(담당 수락)→ open → doing → done. open/doing ↔ blocked(사유 필수). proposed/open → dropped(요청자에게 알림).

### approval (품의서)

| 필드 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| owner | `@핸들` | O | 요청자 |
| approver | `@핸들` | O | 승인자 (`aljal.toml`의 규칙으로 정함) |
| amount | 정수(원, VAT 포함) | O | 예상 금액 |
| vendor | 문자열 | | 구매처 |
| payment_method | corp_card, transfer, personal_card, cash | O | 결제 방법 |
| needed_by | `YYYY-MM-DD` | | 필요한 날 |
| decided_by | `@핸들` | | 승인·반려한 사람. approved/rejected면 필수이고 approver와 같아야 한다 |
| decided_at | `YYYY-MM-DD HH:MM` | | 결정 시각 |
| approved_amount | 정수 | | 승인 금액 (기본 amount) |
| expenses | `[EXP-…]` | | 연결된 지출 |
| slack_ts | 문자열 | | 승인 카드 ts |

본문 섹션: `## 목적`, `## 품목`(표: `| 품명 | 수량 | 단가 | 금액 |`), `## 첨부`.
흐름: draft → requested → approved | rejected | cancelled. 첫 영수증이 연결되면 purchased, 사람이 끝났다고 하면 closed.
실제 지출 합계가 approved_amount의 110%를 넘으면 브리핑에 "재승인 필요"로 표시한다.
금액이 `approval.threshold` 미만이면 품의 없이 지출만 기록한다(사후 보고).

### expense (지출)

| 필드 | 형식 | 필수 | 뜻 |
|---|---|---|---|
| date | `YYYY-MM-DD` | O | 결제일 (ID의 날짜) |
| owner | `@핸들` | O | 쓴 사람 |
| amount | 정수(원) | O | 합계 |
| vat | 정수 | | 부가세 |
| merchant | 문자열 | O | 가맹점 |
| merchant_biz_no | `NNN-NN-NNNNN` | | 사업자번호 |
| counterparty | 문자열 | | 거래처 (상대 회사와 사람). 기업업무추진비를 확정하려면 필수 |
| payment_method | corp_card, personal_card, transfer, cash | O | |
| card_last4 | 숫자 4자리 | | |
| approval_no | 문자열 | | 카드 승인번호 |
| time | `"HH:MM"` | | 결제 시각 (심야 사용 경고에 씀) |
| evidence | card_slip, tax_invoice, cash_receipt, simple, none | O | 증빙 종류 |
| category | 아래 13개 중 하나 | O | 계정 |
| approval | `APR-NNNN` | | 연결된 품의 |
| attendees | `[@a, @b]` | | 함께한 사람 (식대·회의비). 회의비를 확정하려면 필수 |
| attachment | 레포 상대 경로 | | 영수증 이미지 |
| sha256 | 64자 hex | | 이미지 해시 (중복 거부) |
| match_state | unmatched, candidate, matched | O | 카드 내역 대조 상태 |
| match_ref | `파일#행` | | 대조된 카드 내역 |

본문 섹션: `## 용도`.
카테고리: 복리후생비, 여비교통비, 기업업무추진비, 회의비, 통신비, 소모품비, 지급수수료, 광고선전비, 도서인쇄비, 교육훈련비, 차량유지비, 외주용역비, 기타.
흐름: 사진 → 에이전트가 읽어 needs_info로 기록 → 쓴 사람에게 확인 카드 [맞아요][고칠게요] → recorded(reviewed_by=쓴 사람).
확정된 지출이 곧 기억이다(따로 저장소 없음). 에이전트는 먼저 `scripts/suggest.py`로 쓴 사람이 같은 가맹점에서 확정한 가장 최근 지출의 계정·함께한 사람·용도와 같은 카드의 결제 방법을 보고, 있으면 묻지 않고 채운 뒤 답에 "지난번처럼 적었어요"를 적는다. 확인 카드에서 고치면 그 값이 다음 제안이 된다. 제안은 초안만 채우고, 확정은 여전히 쓴 사람의 버튼으로만 한다.
중복: sha256 또는 (approval_no + card_last4)가 같으면 거부, 날짜·금액·가맹점이 같으면 경고만.

계정별 필수 항목: 회의비는 attendees, 기업업무추진비는 counterparty가 있어야 recorded가 된다(스키마 `x-required-when`의 `when_status: [recorded]`, needs_info 초안은 비어도 됨). 확인 카드는 빠진 칸을 보여 주고 [맞아요]·[이대로 확정]을 숨긴다.
회사 규칙 경고(`aljal.toml [expense_rules]`, 선택): 주말 사용, 심야 사용(결제 시각 time이 있을 때), 회의비·복리후생비 등 계정별 1인당 한도(금액 ÷ 함께한 사람 수, 쓴 사람 포함). `scripts/expense_rules.py` 하나가 계산하고, 확인 카드는 경고와 사유를 묻는 줄을, 아침 브리핑은 해당 지출 옆에 "회사 규칙: …"을 붙인다. 경고는 확정을 막지 않고 세무 처리를 판단하지 않는다.

카드 내역에서 출발하는 흐름(영수증 없는 결제 소명): 누구든 법인카드 이용내역 CSV(UTF-8 또는 CP949, 열 이름은 `[card_csv]`)를 봇에게 DM으로 보내면 코드가(LLM 없이) 처리한다.
1. 파일을 `cards/`에 두고 `match.py --dry-run --json`으로 대조한다. 기존 지출의 `match_state`/`match_ref` 변경을 파일과 함께 커밋한다.
2. 영수증 없는 행마다 카드 주인을 찾는다: 확정된 지출에서 그 카드 끝 4자리를 쓴 사람이 한 명이면 그 사람(`suggest.py --card`). 없거나 여럿이면 올린 사람에게 한 번 묻고, 답이 없으면 그 행은 남긴다(브리핑의 '영수증 없는 카드 내역'). 승인번호 + 카드 끝 4자리가 이미 기록된 행은 건너뛴다.
3. 주인이 정해진 행은 지출 초안이 된다: needs_info, created_by agent, evidence none, payment_method corp_card, 카드 내역의 금액·가맹점·이용일·끝 4자리·승인번호, match_state matched(그 행). 계정·함께한 사람·용도는 주인이 같은 가맹점에서 확정한 지출에서(`suggest.py`), 없으면 `기타`와 "(확인 필요)" 용도.
4. 주인에게 행마다 소명 카드를 DM으로 보낸다. 버튼은 주인만 누를 수 있다.
   - [이대로 확정]: 빠진 것(계정, 용도의 "(확인 필요)")이 없을 때만. 누르면 recorded(reviewed_by=주인).
   - [사진 보낼게요]: 주인의 다음 DM 사진(24시간 안)이 이 지출의 영수증이 된다(attachment, sha256). 에이전트가 사진을 읽어 증빙 등을 고치고(금액·날짜는 카드 내역 그대로), 보통 확인 카드가 다시 간다. 기다리는 사진은 state.db에 둔다.
   - [영수증 없음 + 사유]: 폼. 사유를 `## 용도`에 "영수증 없음: …" 한 줄로 적고 evidence none. 빠진 것이 남으면 [고칠게요]처럼 에이전트가 그 말로 채운 뒤 카드를 다시 보낸다.
5. 아침 브리핑은 이 초안(needs_info, 첨부 없음, 카드 내역과 matched)을 '소명 대기'로 사람마다 센다. 결제일로부터 7일이 지난 것은 브리핑 맨 위 섹션으로 올린다.
돈은 움직이지 않는다. 확정은 주인의 버튼으로만 한다.

### meeting 변경

frontmatter에 `tasks: [TASK-…]` 추가. 회의록 `## 액션아이템` 줄은 사람이 읽는 사본이고, 추적은 TASK 문서로 한다.
브리핑은 `tasks`가 있는 회의의 액션아이템 줄을 따로 세지 않는다.

### people 변경

INV-PEOPLE 표에 `Slack ID` 열(`U…`, 비어도 됨)과 `Discord ID` 열(17~20자리 숫자, 비어도 됨)을 추가한다. 봇은 띄운 메신저의 열로 핸들과 사용자를 잇는다.
task의 `source`는 문서 ID 말고도 메신저 한마디에서 나왔으면 `slack` 또는 `discord`.

## 3. 설정 `aljal.toml` (레포 루트, stdlib `tomllib`)

```toml
timezone = "Asia/Seoul"

[approval]
threshold = 300000          # 이 금액 이상이면 품의 필요
approver = "@minji"         # 기본 승인자
second_approver = ""        # 비우면 1단계
second_over = 3000000       # 이 금액 이상이면 second_approver도

[brief]
time = "08:30"              # 평일
channel = ""                # 비우면 각자 DM으로만, "#ops"처럼 적으면 팀 브리핑도 그 채널에 (Discord는 채널 ID)

[card_csv]                  # 카드사 엑셀/CSV 열 이름 (여러 후보 중 처음 맞는 것)
date = ["승인일자", "이용일자", "거래일자", "승인일시", "이용일시"]
amount = ["승인금액", "이용금액", "금액"]
merchant = ["가맹점명", "이용가맹점", "가맹점"]
approval_no = ["승인번호"]
card = ["카드번호", "이용카드"]
time = ["승인시간", "이용시간", "승인시각"]   # 결제 시각 (날짜 칸에 시각이 같이 있어도 읽음)

[expense_rules]             # 선택. 걸리면 확인 카드와 브리핑에 경고만 (확인을 막지 않고, 세무 판단은 하지 않음)
weekend = false             # true: 토·일 결제를 표시
late_night = []             # [22, 6]: 22시부터 다음날 6시 전 결제를 표시
per_person = {}             # { "회의비" = 30000, "복리후생비" = 15000 }: 1인당 금액이 넘으면 표시
```

## 4. 스크립트 (stdlib만)

| 스크립트 | 하는 일 |
|---|---|
| `scripts/new.py <type>` | 다음 ID로 문서 생성 (기존) |
| `scripts/validate.py` | 형식·ID·참조·확정 규칙 검사 (기존 + 정수 타입, approval의 decided_by=approver 규칙) |
| `scripts/index.py [root]` | 기록 → `.aljal/index.db`. 표: `docs`(id, type, title, date, owner, status, path, frontmatter JSON, body), `tasks`, `approvals`, `expenses` 뷰, FTS5(trigram) 전문 검색 |
| `scripts/search.py "검색어"` | 전문 검색. 3글자 미만은 LIKE. `--sql "SELECT …"`는 읽기 전용 연결로만, `--type`, `--json` |
| `scripts/suggest.py "가맹점"` | 확정된(`recorded`) 지출에서 같은 가맹점(사업자번호, 또는 이름)의 가장 최근 계정·함께한 사람·용도 한 줄, 같은 카드(`--card`)의 결제 방법과 카드 주인(`card_owner`, 한 명일 때만)을 JSON으로. 값마다 같은 값인 확정 지출 수(`count`/`of`). `--owner @x`면 그 사람 것만. 읽기 전용 |
| `scripts/match.py card.csv` | 카드 내역과 지출 대조. 1) 승인번호+카드 끝4자리 2) 같은 금액·±3일·가맹점 유사 3) 같은 금액·±7일은 후보. 한 행은 한 번만. 결과를 지출 frontmatter에 쓰고, 영수증 없는 카드 행 목록을 출력. 카드번호 열이 가려지지 않았으면 읽지 않음 |
| `scripts/expense_rules.py 파일…` | 지출마다 회사 규칙 경고(`[expense_rules]`)와 확정 전에 필요한 칸(스키마의 계정별 필수)을 JSON으로. report.py와 봇 확인 카드가 같은 함수를 쓴다. 읽기 전용 |
| `scripts/report.py` | 아침 브리핑(`--format markdown\|slack\|discord\|json`): 결제 7일 넘은 소명 대기(맨 위), 기한 지난·오늘·이번 주 업무 지시(사람별), 승인 대기 품의(승인자별), 확인 대기 지출(쓴 사람별), 소명 대기(사람별 N건), 영수증 없는 카드 내역, 검토 대기 초안, 서비스 갱신. 목록의 지출이 회사 규칙에 걸리면 표시 |

## 5. 스킬 (`skills/<name>/SKILL.md`)

meeting-notes(회의록 + TASK 생성), decision-record, task(업무 지시), approval-request(품의서), receipt(영수증→지출), card-match(카드 내역 대조), mail-draft(메일 초안), sms-draft(문자·알림톡 초안), ask-records(기록 찾기), ops-digest(아침 브리핑), people-checklist, company-registers.
메일·문자 초안은 `drafts/<근거 ID>-mail.md`, `drafts/<근거 ID>-sms.md`에 쓰고 보내지 않는다(policy: external-send).

## 6. 봇 (`bot/`)

| 파일 | 하는 일 |
|---|---|
| `bot/main.py` | 설정 로드(.env: MESSENGER=slack\|discord, SLACK_BOT_TOKEN, SLACK_APP_TOKEN 또는 DISCORD_BOT_TOKEN, ANTHROPIC_API_KEY, RECORDS_DIR, GIT_PUSH), 부품 연결, 메신저 어댑터에 넘김. 봇 하나는 메신저 하나만 |
| `bot/messenger.py` | 코어가 메신저에 바라는 것: 중립 카드(제목·줄·버튼·꼬리말), 폼, 받은 메시지, 클릭, DM·채널 보내기·카드 고치기·누른 사람에게만 답하기·폼 열기·반응·첨부 받기 |
| `bot/slack_adapter.py` | Bolt(Socket Mode) 리스너, Slack 이벤트 → 중립 메시지, 중립 카드 → Block Kit |
| `bot/discord_adapter.py` | discord.py(Gateway) 리스너, Discord 메시지 → 중립 메시지, 중립 카드 → 임베드와 버튼(`aljal:<action_id>:<id>` 고정 custom_id, 재시작 뒤에도 동작), 폼 → Modal. [승인]·[반려]는 누른 사람에게만 보이는 확인을 한 번 더 받는다. 설정은 `docs/discord.md` |
| `bot/router.py` | 메시지 분류 (LLM 없음). .csv(또는 엑셀) → 카드 내역 |
| `bot/expense_chase.py` | 카드 내역 DM → 대조 → 영수증 없는 결제마다 주인의 지출 초안과 소명 카드, [사진 보낼게요] 뒤 다음 사진 붙이기 (§2 expense) |
| `bot/agent.py` | Agent SDK 호출. `setting_sources=["project"]`, `permission_mode="dontAsk"`, 허용 도구: Read, Glob, Grep + 봇 내장 도구(create_record, update_record, search, suggest, ask_user). Bash·Write·Edit·Web 금지 |
| `bot/store.py` | 기록 쓰기 → validate → commit/push. 잠금 1개 |
| `bot/people.py` | INV-PEOPLE의 핸들 ↔ 메신저 사용자 ID |
| `bot/expense_checks.py` | 확인 카드에 붙일 회사 규칙 경고와 빠진 필수 칸 (`scripts/expense_rules.py`를 돌림) |
| `bot/cards.py` | 중립 카드 (품의 승인, 지출 확인, 영수증 없는 카드 결제 소명, 업무 수락·완료). 그리기는 어댑터가 한다 |
| `bot/actions.py` | 버튼 처리. 누른 사람이 권한자인지(승인자, 담당자, 쓴 사람) 코드로 확인. 어느 메신저든 같은 코드를 지난다 |
| `bot/scheduler.py` | APScheduler. 평일 브리핑, 30분마다 마감 확인. 보낸 알림은 `.aljal/state.db`(Discord는 `state-discord.db`)에 남겨 중복 방지 |
| `deploy/` | Dockerfile, compose.yaml, slack-manifest.yaml, .env.example |

녹음 파일은 `faster-whisper`가 설치돼 있으면 받아 적고, 없으면 녹취 텍스트를 달라고 한다.

## 7. 가드레일 (코드로)

- 승인 버튼은 approver의 Slack ID(Discord면 Discord ID)만 누를 수 있다. 다른 사람이 누르면 거절 메시지. 두 메신저 모두 같은 `actions.py` 처리기를 지난다.
- 에이전트 도구 목록에 결제·발송·삭제가 없다.
- 모든 쓰기는 validate.py 통과 후에만 커밋한다.
- 비밀값은 .env에만. 기록에 카드 전체 번호·주민번호를 쓰지 않는다(카드는 끝 4자리).
