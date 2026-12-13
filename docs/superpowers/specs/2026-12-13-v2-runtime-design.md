# 알잘 v2 런타임 설계: Messages API 직접 루프, 3단 실행, 6개 메신저

상태: 제안(사용자 승인 대기). 사용자 선택: 전부 Messages API, 메신저에 카카오워크·네이버웍스·Teams·Telegram 추가, 카카오워크는 알림·승인 채널. 다이어그램: https://claude.ai/artifact/N8aVhWHuWFsNJHxQ4psRtv

## 왜

사용자 요청(2026-12-13): "차별점을 만들고 기획해서 개선. 모든 API에 네이티브하게 작동하고 메모리 관리나
모든 것이 효율적이도록. 레이턴시 최소화." 사용자가 고른 범위: 메신저는 한국 메신저(카카오워크·네이버웍스)와
Teams·Telegram 추가, 실행 구조는 "전부 Messages API"(Agent SDK 제거).

지금 구조의 비용(코드로 확인):

- LLM 흐름마다 `claude-agent-sdk`가 Claude Code CLI 프로세스를 새로 띄운다(`bot/agent.py` `_run`). 프로세스
  시작 + MCP 초기화가 매 요청 지연이고, 메시지 워커가 8개(`discord_adapter.py`)라 최악에 CLI 8개가 동시에 뜬다.
- 영수증처럼 한 번의 추출이면 끝나는 일도 최대 30턴 에이전트 루프를 탄다. 이미지는 Read 도구로 한 턴을 더 쓴다.
- 쓰기마다 `validate.py`·`index.py`(전체 재색인)를 하위 프로세스로 돌리고 git commit(+pull/push)을 전역 RLock 안에서
  기다린 뒤에야 답한다(`bot/store.py`).
- 결과가 끝날 때까지 채팅에 아무 표시가 없다.

## 차별점(무엇으로 이기나)

시장 조사(docs/ledger.md Wave 3)에서 Claude Tag·Slackbot·Copilot·Notion·Granola·Ramp/Brex·카카오워크 2.0·플로우를 봤다.
그들이 못 하거나 안 하는 것만 알잘의 자리다.

1. 한국 소기업 백오피스 전용: 품의서, 홈택스 전자세금계산서, 카드사 CSV, 회의비·기업업무추진비 규칙.
2. 한국 메신저 네이티브: 카카오워크·네이버웍스에서도 같은 카드·버튼·승인 흐름. 해외 비서봇은 지원하지 않는다.
3. 기록은 회사 소유: Markdown + YAML + git. SaaS 잠금 없음, Claude Code로도 같은 skills·scripts.
4. 돈과 확정은 코드가 막는다: LLM은 초안까지, 최종 상태는 클릭한 사람을 확인한 버튼 핸들러만.
5. 규칙 먼저, LLM은 마지막: 대부분의 요청을 코드로 끝내고, 모델은 한 번 호출로, 루프는 정말 필요할 때만.
   건당 비용과 지연을 기록해 보여 준다.

## 목표 / 비목표 / 반목표

목표
- 모든 흐름이 1초 안에 접수 표시(리액션 또는 "처리 중" 메시지).
- L0(코드) 결과 p50 0.3초, L1(단일 호출) 첫 토큰 1.5초·완료 4초, L2(도구 루프) 2초마다 진행 갱신.
- 상시 메모리 600MB 이하(Whisper 미적재 기준). 모델 호출을 위한 하위 프로세스 0개.
- 같은 코어로 Slack·Discord·Telegram·Teams·카카오워크·네이버웍스. 플랫폼마다 그 플랫폼의 네이티브 UI.
- 기존 흐름·가드레일·테스트를 그대로 통과(동작 동일, 더 빠르게).

비목표
- 모델 공급자 다변화(Bedrock·Vertex): 이번 범위 밖. 단, 클라이언트 생성 한 곳으로 모아 나중에 넣기 쉽게.
- 업무 SaaS(메일·캘린더 쓰기, Notion) 연동.
- 새 문서 종류나 새 업무 기능(Wave 3 기능은 별도로 머지됨).

반목표(이러면 실패)
- 가드레일 약화: 버튼 없이 최종 상태가 되거나, 모델이 records 밖 파일·비밀(.env, state DB, 캘린더 주소)을 읽을 수 있게 되는 것.
- Claude Code 경로와 갈라짐: skills/·scripts/는 사람이 Claude Code로 쓰는 그대로 유지하고 봇도 같은 파일을 쓴다.
- 빠르게 만들려고 기록 검증을 건너뛰는 것.

## 접근(검토한 셋)

| 접근 | 장점 | 단점 |
|---|---|---|
| A. 3단(코드 → Messages API 1회 → Agent SDK 웜 풀) | 점진 전환, skills 재사용 쉬움 | CLI 프로세스가 남아 메모리·지연 하한이 높음 |
| **B. 전부 Messages API(선택)** | 프로세스 0개, 가장 가볍고 빠름, 도구·권한을 코드가 전부 소유 | Read/Glob/Grep 등 내장 도구를 직접 구현, 큰 재작성 |
| C. Managed Agents | 로컬 메모리 거의 0 | 세션 시작 지연, 런타임 과금, 기록 동기화, 베타 |

사용자가 B를 골랐다. 실행 계층은 B 안에서도 셋으로 나눈다(L0 코드 / L1 단일 호출 / L2 직접 도구 루프).

## 설계

### 1. 실행 계층

- L0 코드: 라우터가 정규식·파일 종류·상태로 흐름을 고르고, 브리핑·내 할 일·버튼·따라잡기 기록·반복 업무 실행 같은
  읽기 흐름을 `scripts/*`를 모듈로 import해 인메모리 인덱스에서 계산한다(하위 프로세스 없음).
- L1 단일 호출: 입력이 정해져 있고 출력이 하나인 흐름. `messages.parse`/구조화 출력(`output_config.format`)으로 JSON을
  받고, 코드가 검증·기록한다. 대상: 영수증(이미지 블록 직접 첨부), 인보이스 PDF(document 블록), 따라잡기 대화 요약,
  반복 업무 문장 해석 보조, 스레드→업무 추출(propose_tasks), 메일 회신 초안. 같은 가맹점 prefill(`suggest`)은 호출
  전에 코드가 계산해 프롬프트에 넣는다.
- L2 도구 루프: 여러 단계가 필요한 흐름만. 회의록(녹취 → 회의·결정·업무), 자유 질문(ask), 품의 작성, 수정 요청.
  수동 루프(`while stop_reason == "tool_use"`)로 직접 돈다. ask_user처럼 사람을 기다리는 도구와 버튼 확인 때문에 SDK의
  tool runner 대신 수동 루프를 쓴다.

어느 흐름이 어느 계층인지는 `bot/flows.py`의 표 한 곳에 둔다(흐름 → 계층, 모델, 프롬프트 템플릿, 도구 집합).

### 2. LLM 게이트웨이(`bot/llm.py`)

- `anthropic` 공식 Python SDK 하나. 클라이언트는 프로세스당 한 개(연결 재사용, HTTP keep-alive).
- 모델은 지금 설정 그대로: `AGENT_MODEL`(기본 claude-sonnet-5-5), `RECEIPT_MODEL`(기본 claude-haiku-5-5).
  흐름 표가 계층별 기본 모델을 고르고 환경변수로 바꿀 수 있다.
- 프롬프트 캐시 배치: tools(고정 순서) → 고정 시스템 프롬프트(가드레일·문서 규칙) → 흐름이 쓰는 SKILL.md 본문 →
  팀 기억(records/memory.md) → [캐시 경계] → 오늘 날짜·요청자·입력. 날짜·경로 같은 가변 값은 경계 뒤로.
  `usage.cache_read_input_tokens`를 기록해 캐시가 실제로 맞는지 본다.
- 스트리밍 기본. 응답 텍스트가 길어지는 흐름은 스트림을 채팅 메시지 수정으로 흘린다(2초 간격으로 묶어서).
- 재시도: SDK 기본 재시도(2회)를 쓰고 직접 루프를 짜지 않는다. 429·과부하는 사용자에게 "잠시 뒤" 안내.
- 계측: 흐름별 계층·모델·입출력 토큰·캐시 적중·지연·비용을 구조화 로그로 남기고, 아침 브리핑 끝에 어제 합계 한 줄.
- 인증은 `ANTHROPIC_API_KEY`. Claude 구독 토큰 경로는 쓰지 않는다(정책상 제품에는 API 키).

### 3. 도구(`bot/tools.py`)

지금 MCP 도구 10개(create_record, update_record, search, suggest, ask_user, list_open_items, write_draft,
prep_meeting, propose_tasks, propose_setting)를 Messages API 도구 정의로 옮긴다. 핸들러 코드는 그대로 재사용.
내장 Read/Glob/Grep 대신:

- `read_record(id)`: id로 기록 하나.
- `read_file(path)`: records 레포 안의 허용 목록(`records/`, `skills/`, `templates/`, `schemas/`, `examples/`,
  `aljal.toml`, `policy.yaml`)만. `.env`, `.aljal/`, `.git/`, 심볼릭 링크 밖은 거부. 지금 DENY_RULES를 허용 목록으로 뒤집는다.
- `grep(pattern, path?)`: 같은 허용 목록 안에서만, 결과 줄 수 상한.
- 모든 도구에 `strict: true`. 도구 목록 순서 고정(캐시).
- 흐름별 도구 집합: 읽기 전용 흐름(따라잡기·반복 업무·ask의 질문)은 쓰기 도구가 아예 목록에 없다.
- 가드레일은 핸들러에서: AGENT_STATUSES 밖 상태 거부, reviewed_by/decided_by 쓰기 거부(지금과 같음).

### 4. 기록 저장소 빠른 경로(`bot/store.py`)

- 시작할 때 기록을 한 번 읽어 인메모리 인덱스(id → frontmatter, 경로)를 만든다. 파일의 mtime/해시로 바뀐 것만 다시 읽는다.
- 검증: `scripts/validate.py`를 import해 바뀐 파일만 검증(하위 프로세스 없음). 규칙은 같은 코드라 Claude Code와 동일.
- SQLite 인덱스(.aljal/index.db)는 바뀐 파일의 행만 갱신(WAL).
- 잠금: 전역 RLock 대신 문서 id 단위 잠금 + git 작업용 잠금 하나.
- git: commit은 동기(빠름), pull/push는 백그라운드 큐가 묶어서 처리하고 실패하면 재시도·로그. 답은 commit 직후 보낸다.

### 5. 채널 계층(어댑터 계약 v2)

- 코어는 asyncio 하나. 어댑터는 `Incoming`을 넣고 `Card`/`Form`을 그 플랫폼 UI로 그린다(지금 `messenger.Messenger` 확장).
- `capabilities`: threads, edit, modal, home, pin, reactions, files_in, dm. 없으면 코어가 대체 UI를 쓴다
  (예: modal 없음 → 질문 메시지로 한 칸씩, edit 없음 → 새 메시지).
- 수신: Slack Socket Mode, Discord Gateway는 지금처럼 웹소켓. Telegram·Teams·카카오워크·네이버웍스는 HTTP 웹훅을
  공용 `aiohttp` 서버 하나가 받는다(경로별 라우팅, 플랫폼 서명 검증). Telegram은 long polling도 지원(공인 URL 없을 때).
- 플랫폼별 네이티브 요소: Slack Block Kit, Discord components, Telegram inline keyboard, Teams Adaptive Card,
  카카오워크 블록킷 + 콜백, 네이버웍스 Bot API 버튼 템플릿(postback 값을 실은 message 동작: 버튼 템플릿은
  message·uri·copy 동작만 받고, postback 동작은 캐러셀·퀵 리플라이 등에만 있다).
- 사람 식별: INV-PEOPLE에 플랫폼별 ID 열 추가(Telegram ID, Teams ID, 카카오워크 ID, 네이버웍스 ID). 버튼 핸들러는
  지금처럼 클릭한 사람의 ID → 핸들로 확인한다.
- 한 프로세스가 여러 메신저를 동시에 서빙할 수 있게 `MESSENGER=slack,kakaowork`처럼 목록을 받는다(내 판단: 웹훅
  서버가 공용이라 프로세스를 나눌 이유가 줄어듦). 상태 DB는 지금처럼 플랫폼별 파일.

### 6. 메모리

- 동시 실행 상한: L2 루프 동시 N개(기본 4) 세마포어, L1은 별도 상한(기본 8). 넘치면 "순서 기다리는 중" 표시.
- Whisper는 녹음이 올 때만 로드하고 10분 유휴 시 해제.
- 첨부는 디스크로 스트리밍, 모델에 보낼 때만 base64(크기 상한).
- 캐시(인덱스, 사람 목록, 설정)는 크기 상한이 있는 구조만.
- CI에 메모리·지연 회귀 검사: 가짜 모델로 대표 흐름을 돌려 RSS와 처리 시간을 기준값과 비교.

## 단계(각각 develop으로 가는 작은 PR, 테스트 포함)

Wave 3 기능 4개(#49–#52)가 머지된 뒤 시작한다.

1. LLM 게이트웨이 + 도구 정의 + 수동 루프로 AgentRunner 교체(인터페이스 `run(prompt, ctx) -> AgentOutcome` 유지).
   `claude-agent-sdk` 의존성 제거, Dockerfile에서 CLI 관련 정리.
2. L1 전환: 영수증·인보이스·추출·요약 흐름을 구조화 출력 단일 호출로.
3. 저장소 빠른 경로: 인메모리 인덱스, 바뀐 파일만 검증·색인, 백그라운드 push.
4. 접수 표시 + 스트리밍 진행 갱신, 비용·지연 계측과 브리핑 한 줄.
5. 어댑터 계약 v2(capabilities, 공용 웹훅 서버, 다중 메신저) + Telegram.
6. Teams.
7. 카카오워크.
8. 네이버웍스.
9. 성능 회귀 검사(CI) + 실제 계정 스모크 스크립트.

## 완료 기준

- 위 9개 PR이 develop에 머지, 각 PR이 레코드 테스트·봇 테스트·ruff·validate 통과.
- 봇 프로세스에 모델용 하위 프로세스 없음(코드에 claude-agent-sdk 없음).
- CI 성능 검사가 목표(접수 1초, L0 0.3초 등, 가짜 모델 기준)와 메모리 예산을 지킴.
- 메신저 어댑터가 가짜 클라이언트 테스트로 각자 지원하는 흐름을 통과: Slack·Discord·Telegram·Teams·네이버웍스는 영수증·품의(버튼 권한 포함)·업무·질문, 카카오워크는 브리핑·품의 승인·업무 모달.
- 실제 계정 확인은 토큰이 필요해 ledger의 Open에 남긴다.

## 정한 것(빌더 점검 후, 설계자 판단)

- 동시성 모델: 바깥(수신·웹훅·스트리밍)만 asyncio, 코어(Secretary·Actions·Scheduler·store)는 지금처럼 스레드.
  async 쪽에서 `asyncio.to_thread`로 코어를 부른다. 전면 async 재작성은 하지 않는다. 잠금은 스레드 잠금.
- 보내는 쪽 라우팅: 사람에게 가는 DM·카드·브리핑은 INV-PEOPLE에서 그 사람의 ID가 있는 메신저 중 `MESSENGER`
  목록 순서로 첫 번째. 채널 카드(품의 등)는 요청이 들어온 메신저에 그린다. 승인자가 그 메신저에 없으면 승인자의
  메신저로 DM 카드를 보낸다. 같은 기록의 카드가 두 메신저에 있으면 확정 시 둘 다 갱신.
- git: 기록을 쓰는 봇 프로세스는 하나(다중 메신저가 이를 가능하게 함). 백그라운드 push가 실패하면 `pull --rebase`
  재시도, 충돌이면 로컬 커밋을 유지하고 관리자에게 DM, 아침 브리핑에 "원격 동기화 실패" 한 줄. 기록을 되돌리지 않는다.
- "동작 동일" 확인: 기존 봇 테스트(가짜 모델) 전부 통과 + 실제 모델로 대표 흐름 5개(영수증·인보이스·회의록·업무·질문)
  스모크. 스모크는 사용자의 API 키로 사용자가 실행(비용 수십 원 수준).
- 프롬프트: SKILL.md 본문을 캐시 구간에 미리 넣는 방식으로 바꾼다. "Read하라" 지시는 지운다. skills 파일은 그대로.
- 인덱스 신선도: 요청마다 git HEAD 해시만 확인(파일 하나 읽기). 바뀌었거나 봇이 직접 쓴 뒤에만 바뀐 파일을 다시 읽는다.
  `scripts/search.py`·`prep.py`는 import해서 봇의 인메모리 인덱스를 넘겨받는 함수 경로를 추가하고, CLI는 index.db 그대로.
- ask_user 대기: 사람 답을 기다리는 동안 L2 슬롯을 놓는다. 답이 오면 다시 슬롯을 얻어 이어 간다(대화 내용은 메모리에 보관,
  ask_timeout 뒤 폐기). 그래서 답을 기다리는 사람이 많아도 다른 요청이 막히지 않는다.
- 시작 시점: Wave 3(#49–#52) 머지 후, 그 코드 위에서.

플랫폼 제약(공식 문서 확인, 2026-12-13):

| | 자유 텍스트 수신 | 파일 수신 | 버튼 콜백 | 폼 입력 | 메시지 수정 | 수신 방식 |
|---|---|---|---|---|---|---|
| Telegram | DM, 그룹은 privacy 해제 시 | 예(20MB) | 예 | 없음(ForceReply) | 예 | 웹훅 또는 long polling |
| Teams | DM, 그룹은 @멘션 | DM만 | Adaptive Card | dialog | 예 | HTTPS 웹훅, JWT 검증 |
| 네이버웍스 | 예 | 예 | message 동작의 postback 값 | 없음 | 템플릿만, 24시간 안 | HTTPS 웹훅(CA 인증서), HMAC 서명 |
| 카카오워크 | 아니오(확인된 이벤트 없음) | 아니오 | 예 | 모달 | 예 | HTTP 콜백, 선택적 JWT |

카카오워크는 알림·승인 채널로만 지원한다(사용자 결정 2026-12-13): 브리핑·리마인드·품의 승인 버튼·업무 등록 모달. 영수증·녹취·자유 질문은 "다른 메신저나 Claude Code로 보내 주세요"로 안내한다.

Teams 파일 수신은 2027-01-15부터 RSC 권한, 2027-03-01부터 client-secret 토큰 거부: 인증서/관리 ID 방식으로 구현.

## 빌더에게 맡기는 것

- 프롬프트 문구 조정, 흐름별 max_tokens·effort 값(측정 후).
- 웹훅 서버 포트·경로 이름, 각 플랫폼 SDK를 쓸지 REST를 직접 부를지(공식 SDK가 있으면 SDK).
- 인메모리 인덱스 자료구조.
