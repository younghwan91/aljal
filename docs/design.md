# aljal 설계 (v0.1)

알잘딱깔센 스타트업 AI 비서. 사람은 Slack에 사진을 올리거나 한마디 하고 버튼을 누른다. 기록·추적·알림은 비서가 한다.
범위 밖: 법률·세무·노무 판단, 법정 기한, 세무사 전달, 1:1·회고·RFC 같은 관리 의식.

## 1. 구성

```
Slack ──(Socket Mode)──▶ bot/ (Python 프로세스 1개)
                           ├─ router: 코드로 분기 (이미지→영수증, 녹취→회의록, 버튼→승인/상태, 멘션→에이전트)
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
| payment_method | corp_card, personal_card, transfer, cash | O | |
| card_last4 | 숫자 4자리 | | |
| approval_no | 문자열 | | 카드 승인번호 |
| evidence | card_slip, tax_invoice, cash_receipt, simple, none | O | 증빙 종류 |
| category | 아래 13개 중 하나 | O | 계정 |
| approval | `APR-NNNN` | | 연결된 품의 |
| attendees | `[@a, @b]` | | 함께한 사람 (식대·회의비) |
| attachment | 레포 상대 경로 | | 영수증 이미지 |
| sha256 | 64자 hex | | 이미지 해시 (중복 거부) |
| match_state | unmatched, candidate, matched | O | 카드 내역 대조 상태 |
| match_ref | `파일#행` | | 대조된 카드 내역 |

본문 섹션: `## 용도`.
카테고리: 복리후생비, 여비교통비, 기업업무추진비, 회의비, 통신비, 소모품비, 지급수수료, 광고선전비, 도서인쇄비, 교육훈련비, 차량유지비, 외주용역비, 기타.
흐름: 사진 → 에이전트가 읽어 needs_info로 기록 → 쓴 사람에게 확인 카드 [맞아요][고칠게요] → recorded(reviewed_by=쓴 사람).
중복: sha256 또는 (approval_no + card_last4)가 같으면 거부, 날짜·금액·가맹점이 같으면 경고만.

### meeting 변경

frontmatter에 `tasks: [TASK-…]` 추가. 회의록 `## 액션아이템` 줄은 사람이 읽는 사본이고, 추적은 TASK 문서로 한다.
브리핑은 `tasks`가 있는 회의의 액션아이템 줄을 따로 세지 않는다.

회의 할 일 정리 카드: 에이전트는 담당과 기한이 둘 다 녹취에 있을 때만 TASK를 만든다. 하나라도 빠진 할 일은 '논의'에 `(담당 미정)`·`(기한 미정)`으로 남기고 `list_open_items` 도구로 봇에 알린다(제목, 근거 발화, 자원한 사람, 아는 기한).
회의록이 저장되면 녹취를 올린 사람이 DM으로 카드 한 장을 받는다. 카드는 항목을 하나씩 보여 주고 버튼을 단다: 담당(INV-PEOPLE 재직자, 자원한 사람은 미리 선택), 기한(이번 주 금 / 다음 주 금 / 직접 입력 폼), [버림].
담당과 기한이 모두 정해지는 순간 봇 코드가 TASK(proposed, `source`=회의 ID, `requested_by`=누른 사람)를 만들고 회의록 `tasks`와 '액션아이템' 줄에 잇는다. 새 담당자는 평소의 업무 카드를 받는다.
누를 수 있는 사람은 녹취를 올린 사람과 회의 진행자(owner)뿐이다. 항목과 고른 값은 봇의 state db(`triage_*` 표)에 둔다. 기록이 아니라 장부라 지워도 회의록은 남는다.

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
date = ["승인일자", "이용일자", "거래일자"]
amount = ["승인금액", "이용금액", "금액"]
merchant = ["가맹점명", "이용가맹점", "가맹점"]
approval_no = ["승인번호"]
card = ["카드번호", "이용카드"]
```

## 4. 스크립트 (stdlib만)

| 스크립트 | 하는 일 |
|---|---|
| `scripts/new.py <type>` | 다음 ID로 문서 생성 (기존) |
| `scripts/validate.py` | 형식·ID·참조·확정 규칙 검사 (기존 + 정수 타입, approval의 decided_by=approver 규칙) |
| `scripts/index.py [root]` | 기록 → `.aljal/index.db`. 표: `docs`(id, type, title, date, owner, status, path, frontmatter JSON, body), `tasks`, `approvals`, `expenses` 뷰, FTS5(trigram) 전문 검색 |
| `scripts/search.py "검색어"` | 전문 검색. 3글자 미만은 LIKE. `--sql "SELECT …"`는 읽기 전용 연결로만, `--type`, `--json` |
| `scripts/match.py card.csv` | 카드 내역과 지출 대조. 1) 승인번호+카드 끝4자리 2) 같은 금액·±3일·가맹점 유사 3) 같은 금액·±7일은 후보. 한 행은 한 번만. 결과를 지출 frontmatter에 쓰고, 영수증 없는 카드 행 목록을 출력 |
| `scripts/report.py` | 아침 브리핑(`--format markdown\|slack\|discord\|json`): 기한 지난·오늘·이번 주 업무 지시(사람별), 승인 대기 품의(승인자별), 확인 대기 지출(쓴 사람별), 영수증 없는 카드 내역, 검토 대기 초안, 서비스 갱신 |

## 5. 스킬 (`skills/<name>/SKILL.md`)

meeting-notes(회의록 + TASK 생성), decision-record, task(업무 지시), approval-request(품의서), receipt(영수증→지출), card-match(카드 내역 대조), mail-draft(메일 초안), sms-draft(문자·알림톡 초안), ask-records(기록 찾기), ops-digest(아침 브리핑), people-checklist, company-registers.
메일·문자 초안은 `drafts/<근거 ID>-mail.md`, `drafts/<근거 ID>-sms.md`에 쓰고 보내지 않는다(policy: external-send).
봇에서는 에이전트가 `write_draft` 도구로 파일 내용을 넘기고, 봇 코드가 경로(이름이 겹치면 `-2`, `-3`)와 `source`·`status: draft`를 정해 커밋한다. 카드 전체 번호나 주민번호 모양이 있으면 쓰지 않는다.

외부 미팅 회신 초안: 에이전트가 `external-meeting` 기록을 만들면 같은 세션에서 mail-draft 스킬의 '외부 미팅 회신'대로 `drafts/<EXT ID>-mail.md`를 쓴다. 쓰지 않았으면 봇이 회신 초안만 쓰는 세션(`reply_draft`)을 한 번 더 돌린다.
내용은 요약, 정한 것, 우리가 약속한 것(날짜), 상대의 다음 단계다. 끝나면 녹취를 올린 사람에게 DM으로 초안 경로와 받는 사람·제목·본문을 보낸다. 보내기는 사람이 자기 메일함에서 한다.

## 6. 봇 (`bot/`)

| 파일 | 하는 일 |
|---|---|
| `bot/main.py` | 설정 로드(.env: MESSENGER=slack\|discord, SLACK_BOT_TOKEN, SLACK_APP_TOKEN 또는 DISCORD_BOT_TOKEN, ANTHROPIC_API_KEY, RECORDS_DIR, GIT_PUSH), 부품 연결, 메신저 어댑터에 넘김. 봇 하나는 메신저 하나만 |
| `bot/messenger.py` | 코어가 메신저에 바라는 것: 중립 카드(제목·줄·버튼·꼬리말), 폼, 받은 메시지, 클릭, DM·채널 보내기·카드 고치기·누른 사람에게만 답하기·폼 열기·반응·첨부 받기 |
| `bot/slack_adapter.py` | Bolt(Socket Mode) 리스너, Slack 이벤트 → 중립 메시지, 중립 카드 → Block Kit |
| `bot/discord_adapter.py` | discord.py(Gateway) 리스너, Discord 메시지 → 중립 메시지, 중립 카드 → 임베드와 버튼(`aljal:<action_id>:<id>` 고정 custom_id, 재시작 뒤에도 동작), 폼 → Modal. [승인]·[반려]는 누른 사람에게만 보이는 확인을 한 번 더 받는다. 설정은 `docs/discord.md` |
| `bot/router.py` | 메시지 분류 (LLM 없음) |
| `bot/agent.py` | Agent SDK 호출. `setting_sources=["project"]`, `permission_mode="dontAsk"`, 허용 도구: Read, Glob, Grep + 봇 내장 도구(create_record, update_record, search, ask_user, list_open_items, write_draft). Bash·Write·Edit·Web 금지 |
| `bot/store.py` | 기록 쓰기 → validate → commit/push. 잠금 1개 |
| `bot/people.py` | INV-PEOPLE의 핸들 ↔ 메신저 사용자 ID |
| `bot/cards.py` | 중립 카드 (품의 승인, 지출 확인, 업무 수락·완료). 그리기는 어댑터가 한다 |
| `bot/actions.py` | 버튼 처리. 누른 사람이 권한자인지(승인자, 담당자, 쓴 사람, 회의 정리 카드는 녹취 올린 사람·회의 진행자) 코드로 확인. 어느 메신저든 같은 코드를 지난다 |
| `bot/triage.py` | 회의 할 일 정리 카드: 담당·기한이 빠진 항목을 하나씩 버튼으로 정하고, 다 정해지면 TASK를 만들어 회의록에 잇는다 |
| `bot/transcripts.py` | 녹음 받아 적기용 이름 사전(`initial_prompt`, 지원하면 `hotwords`)과 녹취의 화자 표시 판별 |
| `bot/drafts.py` | `drafts/` 아래 메일·문자 초안 쓰기(경로·`source`·`status: draft`는 코드가 정함)와 DM용 요약. 보내는 코드는 없다 |
| `bot/scheduler.py` | APScheduler. 평일 브리핑, 30분마다 마감 확인. 보낸 알림은 `.aljal/state.db`(Discord는 `state-discord.db`)에 남겨 중복 방지 |
| `deploy/` | Dockerfile, compose.yaml, slack-manifest.yaml, .env.example |

녹음 파일은 `faster-whisper`가 설치돼 있으면 받아 적고, 없으면 녹취 텍스트를 달라고 한다.
받아 적기 전에 `bot/transcripts.py`가 기록에서 이름 사전을 만든다: INV-PEOPLE의 이름·부르는 이름(님·씨, 직함 제외), 외부 미팅의 상대 회사와 참석자(최근 미팅부터, 직함 괄호 제외), INV-SAAS의 서비스 이름. 쉼표로 이은 220자 안쪽을 `initial_prompt`로 넘기고, 설치된 faster-whisper의 `transcribe`가 `hotwords` 인자를 받으면(시그니처로 확인) 같은 문자열을 `hotwords`에도 넣는다.
화자 표시가 없거나 `화자 1:`처럼 번호뿐인 녹취(받아 적은 녹음 포함)는 에이전트 프롬프트에 메모가 붙는다. 에이전트는 화자를 추측하지 않고 올린 사람에게 `ask_user`로 참석자와 화자를 한 번 묻는다(meeting-notes 3단계).

## 7. 가드레일 (코드로)

- 승인 버튼은 approver의 Slack ID(Discord면 Discord ID)만 누를 수 있다. 다른 사람이 누르면 거절 메시지. 두 메신저 모두 같은 `actions.py` 처리기를 지난다.
- 회의 할 일 정리 카드의 버튼은 녹취를 올린 사람과 회의 진행자만 누를 수 있고, TASK는 버튼으로 담당과 기한이 다 정해졌을 때만 생긴다.
- 에이전트 도구 목록에 결제·발송·삭제가 없다.
- 모든 쓰기는 validate.py 통과 후에만 커밋한다.
- 비밀값은 .env에만. 기록에 카드 전체 번호·주민번호를 쓰지 않는다(카드는 끝 4자리).
