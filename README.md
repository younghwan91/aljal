<div align="center">

<img src="docs/assets/logo.svg" alt="aljal 로고" width="96">

# aljal

**알잘딱깔센 AI 직원들의 회사**

팀마다 AI 직원을 두고 사람은 팀장에게 일을 줍니다. 보내기·결제·승인은 사람이 합니다.

[![License: CC0-1.0](https://img.shields.io/badge/license-CC0--1.0-lightgrey.svg)](LICENSE)
[![validate](https://github.com/younghwan91/aljal/actions/workflows/validate.yml/badge.svg)](https://github.com/younghwan91/aljal/actions/workflows/validate.yml)
[![release](https://img.shields.io/github/v/release/younghwan91/aljal)](https://github.com/younghwan91/aljal/releases)

[빠른 시작](#빠른-시작) · [회사에 설치하기](#회사에-설치하기) · [팀과 직원](#팀과-직원) · [비서가 하는 일](#비서가-하는-일) · [Claude Code로 쓰기](#claude-code로-쓰기) · [설계 문서](docs/design.md)

</div>

<p align="center">
  <img src="docs/assets/demo.gif" alt="터미널에서 예시 회사 기록으로 아침 브리핑, 한빛정밀 미팅 준비, 품의 잔액을 차례로 보는 화면" width="760">
</p>

<p align="center"><sub>가상의 회사 예시랩 기록으로 돌린 아침 브리핑, 미팅 준비, 품의 잔액입니다. 화면의 글은 스크립트가 실제로 낸 출력입니다.</sub></p>

알잘(aljal)은 3~5명 스타트업이 AI 직원들과 함께 일하게 하는 키트입니다. 이름은 "알아서, 잘, 딱, 깔끔하고, 센스 있게"를 줄인 말입니다. 회사는 팀으로 나뉘고 팀마다 AI 직원이 있습니다. 직원은 각자 지침과 도구로 일하고 직원이 만든 것은 모두 회사 레포에 기록으로 남습니다.

<p align="center">
  <img src="docs/assets/org.svg" alt="직원 구성도: 사람 아래에 일곱 팀이 있다. Secretary(팀장 aljal, 켜짐, DM으로도 부른다), Product(Taylor; Nora Product Manager, Iris Designer, Vera Researcher), Dev(Jordan; Alex·Ben Engineer, Sam Reviewer), Infra(Owen; Kai SRE), Marketing(Casey; Mika Marketer, Quinn Reviewer), Sales(Leo; Ella Account Manager), Support(Zoe; Finn Support Agent). Secretary 말고는 꺼져 있다" width="675">
</p>

<p align="center"><sub>기본 조직은 팀 7개, 직원 18명입니다. 처음에는 Secretary(비서)만 켜 두고 나머지 팀은 꺼 둡니다.</sub></p>

첫 직원은 비서입니다. 팀원은 각자 Slack, Discord, Telegram, Teams, 네이버웍스 DM으로 비서 aljal을 부릅니다. 사진이나 한마디를 보내면 aljal이 영수증은 지출로, 부탁은 품의서로, 녹취는 회의록으로 만들어 회사 기록에 올리고 담당자나 승인자에게 카드를 보냅니다. DM 대화는 본인만 봅니다. 이어서 하는 말을 알아듣도록 최근 DM 몇 마디는 봇의 상태 DB에 잠시 두고 하루가 지나면 지웁니다.

> [!IMPORTANT]
> 알잘의 AI 직원은 초안과 기록까지만 만듭니다. 메일·문자를 보내거나 결제하는 도구는 봇에 아예 없고, 품의는 승인자가 버튼을 눌러야만 승인됩니다. 법률·세무·노무 판단은 하지 않습니다.

## 빠른 시작

토큰이나 API 키 없이 Python 3.11만 있으면 됩니다. 예시랩의 기록으로 아침 브리핑과 미팅 준비 자료를 봅니다.

```bash
git clone https://github.com/younghwan91/aljal.git && cd aljal
python3 scripts/report.py examples/records --today 2026-12-10
python3 scripts/index.py examples/records && python3 scripts/prep.py 한빛정밀 --today 2026-12-09
```

첫 명령은 그날 마감인 업무, 승인 대기 품의, 확인할 지출을 모아 보여 줍니다. 둘째 명령은 한빛정밀과의 지난 미팅, 결정 대기, 지켜야 할 약속을 근거 문서 ID와 함께 보여 줍니다.

## 회사에 설치하기

1. **회사 레포 만들기**: 이 레포에서 [Use this template](https://github.com/younghwan91/aljal/generate)을 눌러 회사용 **비공개** 레포를 만듭니다. 회사 기록은 모두 여기에 쌓입니다.
2. **메신저 앱 만들기**: Slack은 [api.slack.com/apps](https://api.slack.com/apps)에서 `deploy/slack-manifest.yaml`로 앱을 만들고(`docs/assets/slack-icon.png`), Bot 토큰(`xoxb-`)과 App 토큰(`xapp-`)을 받습니다. Discord는 [Discord 설정](docs/discord.md), Telegram은 [Telegram 설정](docs/telegram.md), Teams는 [Teams 설정](docs/teams.md), 네이버웍스는 [네이버웍스 설정](docs/naverworks.md)을 따릅니다. 카카오워크는 알림과 승인 버튼만 받는 채널로 붙일 수 있습니다([카카오워크 설정](docs/kakaowork.md)).
3. **봇 띄우기**: Docker가 도는 컴퓨터(`scripts/`를 직접 돌리려면 Python 3.11 이상도 필요합니다)에 회사 레포를 받고 커밋에 쓸 이름을 레포에 설정한 뒤 `.env`를 채워 실행합니다.

```bash
git clone https://github.com/<회사>/<레포>.git && cd <레포>
git config user.name "aljal" && git config user.email "<봇 메일 주소>"   # --global 설정은 컨테이너에 없습니다
cd deploy
cp .env.example .env   # MESSENGER=slack|discord|telegram|kakaowork|teams|naverworks (여럿이면 slack,telegram), 토큰, ANTHROPIC_API_KEY, RECORDS_HOST_DIR=..
docker compose up -d --build
docker compose logs -f bot   # 설정이 틀렸으면 무엇을 고칠지 나옵니다
```

기록은 처음에는 이 컴퓨터의 레포에만 커밋됩니다. GitHub에도 올리고 GitHub에서 고친 내용을 받으려면 `.env`에 `GIT_PUSH=1`을 적습니다. 이때 레포 주소는 ssh(`git@github.com:…`)여야 하고, 배포 키와 `known_hosts`를 `deploy/compose.yaml`의 주석대로 연결합니다.

`id -u`나 `id -g`가 1000이 아니면 `.env`의 `BOT_UID`, `BOT_GID`에 그 값을 적습니다. 그다음 `aljal.toml`에 승인자를, 팀원 명단(`INV-PEOPLE`)에 각자의 Slack ID, Discord ID, Telegram ID, Teams ID나 NAVER WORKS ID를 적습니다. 명단이 아직 없으면 `python3 scripts/new.py people --title "구성원" --owner @<내 핸들> --by human`으로 만들어 표를 채우고 커밋합니다. 봇에게 DM으로 영수증 사진을 한 장 보내 보세요. 팀 전체 브리핑도 채널에 올리려면 `aljal.toml`의 `[brief] channel`에 채널(Discord는 채널 ID)을 적고 봇을 그 채널에 초대합니다.

새 버전이 나오면 [새 버전으로 올리기](docs/upgrade.md)를 따라 옮깁니다.

> [!IMPORTANT]
> 채널에 올라간 봇의 답은 그 채널을 볼 수 있는 사람이 모두 읽습니다. 봇이 있는 채널은 **비공개로 만들고 직원만** 넣으세요. 게스트, Slack Connect, 외부 사용자가 있는 채널이나 단체방에는 봇을 넣지 않습니다. 민감한 것은 DM으로 묻습니다.

## 팀과 직원

Discord에서는 채널마다 AI 팀을 둡니다. 사람은 팀장 회의실이나 팀 채널에서 일을 주고 AI 팀장은 자기 이름으로 답합니다. 짧은 대화는 채널에서 바로 하고, 팀에 넘기거나 초안을 쓰는 일은 스레드를 열어 이어 갑니다. 직원마다 지침, 도구, 대화 기억이 따로 있고 팀 예산과 답변 횟수 상한은 코드가 지킵니다.

```text
#secretary
준    모니터 3대 품의 올려줘. 대당 35만 원이고 다음 주 월요일까지 필요해
  └ 스레드
    aljal (Secretary · Lead)
    APR-0005 · 모니터 3대 1,050,000원 초안을 만들었어요. 승인자 민지 님께 카드를 보냈어요.
```

<p align="center"><sub>가상의 회사 예시랩의 팀 채널입니다. 사람과 금액은 지어냈습니다.</sub></p>

기본 조직은 기술 개발 회사에 맞춘 팀 7개, 직원 18명입니다. 팀마다 팀장(Lead)이 일을 받고 팀원은 자기 직무대로 일합니다. 처음에는 Secretary만 켜 둡니다. 팀 구성은 `aljal.toml`의 `[[team]]`과 `[[staff]]`에, 직무 기술서는 `roles/`에 있습니다.

| 팀 | 맡는 일 | 직원 · 직무 |
|---|---|---|
| **Secretary** 비서 (켜 둠) | 영수증, 품의, 회의록, 업무 지시, 입퇴사 | aljal · Lead |
| **Product** 기획 | 시장과 고객을 조사해 무엇을 왜 만들지 정리하고 개발팀에 넘깁니다 | Taylor · Lead, Nora · Product Manager, Iris · Designer, Vera · Researcher |
| **Dev** 개발 | 기획서를 코드 변경안으로 만들고 검토합니다 | Jordan · Lead, Alex · Engineer, Ben · Engineer, Sam · Reviewer |
| **Infra** 인프라 | 배포와 운영 문서, 장애 보고서 | Owen · Lead, Kai · SRE |
| **Marketing** 마케팅 | 블로그, SNS, 뉴스레터, 릴리스 노트 | Casey · Lead, Mika · Marketer, Quinn · Reviewer |
| **Sales** 영업 | 미팅 준비, 제안서, 후속 메일 | Leo · Lead, Ella · Account Manager |
| **Support** 고객지원 | 문의 답장, 버그 제보 정리 | Zoe · Lead, Finn · Support Agent |

<p align="center">
  <img src="docs/assets/avatars/sheet.png" alt="직원 18명의 사진: 색 바탕의 얼굴 그림과 이름. 팀마다 바탕색이 같고, 노란 테두리를 두른 일곱 명(aljal, Taylor, Jordan, Owen, Casey, Leo, Zoe)이 팀장이다" width="675">
</p>

<p align="center"><sub>직원마다 사진이 있습니다. 바탕색이 팀이고 노란 테두리가 팀장입니다. <code>[[staff]]</code>에 <code>avatar</code> 주소를 넣으면 Discord 답글에 붙습니다(<a href="docs/discord.md#5-ai-팀으로-쓰기">넣는 법</a>).</sub></p>

| 직무 | 하는 일 |
|---|---|
| Lead | 일을 받아 직접 하거나 팀원에게 나누고, 결과를 사람에게 보고합니다 |
| Product Manager | 목표, 사용자 흐름, 받아들이는 기준을 담은 기획서를 씁니다 |
| Designer | 화면 목록과 상태, 버튼과 문구를 글로 설계합니다 |
| Researcher | 시장 규모, 경쟁사의 제품과 가격을 웹에서 조사해 출처를 붙인 조사 노트를 씁니다 |
| Engineer | 코드 변경안(패치와 테스트 결과)을 씁니다. 반영은 사람이 합니다 |
| SRE | 런북, 배포 체크리스트, 장애 보고서 초안을 씁니다. 서버에는 접속하지 않습니다 |
| Marketer | 콘텐츠 초안을 씁니다. 경쟁사 콘텐츠는 웹에서 참고합니다. 게시는 사람이 합니다 |
| Account Manager | 미팅 준비 자료, 제안서, 후속 메일 초안을 씁니다. 고객사의 공개 정보는 웹에서 봅니다. 가격과 조건은 기록에 있는 것만 씁니다 |
| Support Agent | 기록에 있는 내용으로 답장 초안을 쓰고 버그 제보를 정리합니다 |
| Reviewer | 체크리스트로 결과물을 판정합니다. 고치지는 않습니다 |

웹 검색은 Researcher, Marketer, Account Manager만 씁니다. 팀장이 웹 조사로 넘긴 일에서만 쓰고, 그때는 회사 기록을 읽지 않습니다. 검색어에는 공개된 이름과 주제만 넣고, 답과 초안에는 출처 주소를 붙입니다. 실제로 쓴 검색어는 답 아래에 남습니다. 검색 비용(1,000건에 $10)도 팀의 하루 예산에 들어갑니다.

꺼 둔 팀은 `active = true`로 바꾸고 채널 ID를 적으면 켜집니다. 팀장은 일을 직접 하거나 자기 팀 직원에게 넘깁니다. 넘겨받은 직원은 팀 스레드에서 자기 이름으로 답하고, 팀장이 결과를 받아 사람에게 보고합니다. `@Nora …`처럼 직원 이름을 적으면 그 팀의 팀장이 받아 그 직원에게 넘깁니다. 다른 팀의 몫은 팀장이 그 팀 팀장에게 요청하고 답을 받아 옵니다. 요청은 팀장 회의실에 남습니다. 팀장끼리 의견을 맞춰야 하면 팀장 회의실에 협의 스레드를 열고 결론을 일을 시킨 곳에 올립니다. `@Casey @Taylor … 의논해 주세요`처럼 팀장 둘 이상을 부르며 적으면 바로 협의가 열립니다. 일을 나눠 맡기거나 협의한 일에는 요청, 목표, 진행 상황을 모은 `PRJ-` 프로젝트 기록이 생깁니다. 팀장이 완료 보고를 올리면 대표가 [승인]이나 [수정 요청]을 누릅니다. 한 가지 일이 사람의 말 없이 직원 답변 30번에 닿거나 예산 상한에 닿으면 봇이 멈추고 [계속] [멈춤]을 묻습니다. 그 전에도 일의 스레드에 `멈춰`라고 적으면 남은 작업을 멈춥니다. Secretary 팀장은 DM 비서와 같은 aljal이라는 이름을 씁니다. 지금은 팀 채널의 aljal과 DM의 aljal이 대화 기억을 따로 두고, 다음 단계에서 한 직원으로 합칩니다. 켜는 법은 [Discord 설정의 AI 팀 절](docs/discord.md#5-ai-팀으로-쓰기)에 있습니다.

### 직원과 직무 바꾸기

회사에 맞게 고칠 곳은 `aljal.toml`과 `roles/` 두 군데입니다. 고친 뒤 `python3 scripts/config.py org`로 조직도와 검사 결과를 보고, `ok`가 나오면 `deploy`에서 `docker compose up -d --force-recreate`로 봇을 다시 시작합니다.

| 하고 싶은 일 | 고칠 곳 |
|---|---|
| 직원 더하기·빼기 | `aljal.toml`의 `[[staff]]` 블록 하나(`handle`, `name`, `role`, `team`, 선택 `avatar`) |
| 팀 더하기·켜기 | `aljal.toml`의 `[[team]]`(`name`, `channel`, `lead`, `active`, 하루 예산 `budget_usd_per_day`) |
| 지침과 말투 바꾸기 | `roles/<직무>/role.md`. 같은 직무의 직원은 같은 지침을 씁니다 |
| 모델과 도구 바꾸기 | `roles/<직무>/role.toml`의 `model`, `effort`, `tools` |
| 새 직무 만들기 | `roles/<새 직무>/`에 `role.md`와 `role.toml`을 두고, `[[staff]]`의 `role`에 그 폴더 이름을 적습니다 |

## 비서가 하는 일

비서는 팀원마다 DM으로 붙는 직원입니다. 대화는 사람마다 따로이고 회사에 내는 것만 기록으로 남습니다.

```text
서연의 DM
서연   [영수증 사진]
aljal  EXP-20261209-01 · 카페 오후 · 팀 회의 커피 18,500원 · 법인카드 끝 1234
       서연 님이 쓰신 게 맞나요?                      [맞아요] [고칠게요]

준의 DM
준     모니터 2대 품의 올려줘. 64만 원이고 다음 주 월요일까지 필요해
aljal  APR-0004 · 모니터 2대 640,000원. 승인자 민지 님께 보냈어요.

민지의 DM
aljal  품의 승인 요청 APR-0004 · 모니터 2대 640,000원 · 요청 @jun   [승인] [반려]
민지   @jun 한빛정밀 견적서 금요일까지
aljal  TASK-0012 · 견적서 · 담당 @jun · 기한 2026-12-11(금). 준 님께 보냈어요.
민지   지난주 한빛정밀이랑 뭐 정했지?
aljal  EXT-20261203-01 도입 미팅에서 견적서와 데이터 삭제 기준을 12월 10일까지
       보내기로 했습니다. 삭제 기준은 DEC-0003 초안이 아직 검토 전입니다.
민지   박 팀장님께 보낼 PoC 일정 안내 메일 써줘
aljal  drafts/EXT-20261203-01-mail.md에 초안을 썼습니다. 보내기는 직접 해 주세요.
```

<p align="center"><sub>가상의 회사 예시랩 세 사람이 각자 aljal과 나눈 DM입니다. 사람, 회사, 금액은 모두 지어냈습니다. 품의 카드는 승인자 민지 님에게만 가고 [승인]도 민지 님만 누를 수 있습니다.</sub></p>

| 잡무 | 메신저에서 | 남는 기록 |
|---|---|---|
| **영수증** | 사진을 올리면 금액·가맹점·계정과목을 읽어 확인받고, 카드 내역 CSV를 보내면 빠진 영수증 소명을 받습니다 | `EXP-` 지출 |
| **품의서** | 승인자만 누를 수 있는 [승인] [반려] 카드를 띄우고 연결된 영수증의 집행·잔액을 계산합니다 | `APR-` 품의 |
| **회의록** | 녹음 파일이나 녹취록을 올리면 회의록·결정·할 일로 나누고, 외부 미팅이면 회신 메일 초안까지 씁니다 | `MTG-` `DEC-` `TASK-` |
| **업무 지시** | "@jun 견적서 금요일까지"를 [수락] [완료] 카드로 만들고 마감 전후에 알려 줍니다 | `TASK-` 업무 |
| **먼저 제안하기** | 켜 둔 채널에서 할 일·결정·구매로 보이는 말 아래에 [업무로 기록] [결정으로 기록] [무시] 카드를 한 번 띄웁니다 | `TASK-` `DEC-` `APR-` |
| **기록 찾기 · 미팅 준비** | "지난달 한빛정밀이랑 뭐 정했지?", "한빛정밀 미팅 준비해줘"에 기록을 근거로 답합니다 | 읽기만 |
| **팀 기억** | "기억해: 한빛정밀 건은 @jun이 담당"을 [저장]하면 직원이 일할 때마다 참고합니다 | `records/memory.md` |
| **아침 브리핑** | 평일 아침마다 각자의 마감, 승인 대기, 확인할 지출을 DM으로 보냅니다 | 읽기만 |
| **반복 요청** | "매주 월요일 9시에 지난주 지출 합계 알려줘"를 등록하면 그 시각마다 기록에서 찾아 답합니다 | 읽기만 |
| **놓친 거** | 채널에서 "놓친 거"라고 하면 마지막으로 말한 뒤의 대화 요약, AI 직원이 한 일, 그사이 바뀐 기록을 DM으로 보냅니다 | 읽기만 |
| **AI 팀 프로젝트** (Discord) | AI 팀에 맡긴 일마다 요청·목표·완료 기준·팀 합의·작업 줄을 한 문서에 모으고, 시작할 때 목표와 완료 기준을 스레드에 알려 줍니다 | `PRJ-` 프로젝트 |
| **메일·문자 초안** | 고객 메일과 문자·알림톡 초안을 씁니다. 보내기는 사람이 합니다 | `drafts/` |
| **입퇴사·서비스 목록** | 입퇴사 체크리스트와 회사가 쓰는 SaaS 목록을 챙깁니다 | `ONB-` `OFF-` `INV-` |

기록은 회사 레포에 Markdown + YAML 파일로 남습니다. 사람이 그대로 읽을 수 있고 바뀐 내용은 git 커밋으로 남습니다. 검색할 때는 이 파일을 SQLite로 색인해 씁니다. 녹음 파일은 `faster-whisper`가 설치돼 있으면 받아 적고 없으면 녹취 텍스트를 달라고 합니다.

<p align="center">
  <img src="docs/assets/guardrail.png" alt="직원이 쓴 품의서를 approved로 바꾸자 validate.py가 사람의 reviewed_by가 없다며 두 건의 오류로 거절하는 터미널 화면" width="760">
</p>

<p align="center"><sub>직원이 쓴 품의서를 사람 확인 없이 <code>approved</code>로 바꾸면 <code>validate.py</code>가 거절하고, 이 기록은 커밋되지 않습니다. 예시 기록의 사본으로 돌린 실제 출력입니다.</sub></p>

## Claude Code로 쓰기

봇 없이도 같은 스킬과 스크립트를 쓸 수 있습니다. 회사 레포를 Claude Code로 열고 플러그인을 설치합니다.

```text
/plugin install aljal --marketplace younghwan91/aljal
```

그다음 "이 영수증 지출로 기록해 줘", "이 녹취록으로 회의록 써 줘"처럼 말하면 됩니다. 스크립트는 직접 돌려도 됩니다.

```bash
python3 scripts/index.py                # 기록을 SQLite로 색인
python3 scripts/search.py "한빛정밀"     # 기록 검색
python3 scripts/match.py 카드내역.csv    # 카드 내역과 지출 대조
python3 scripts/report.py               # 아침 브리핑 내용
```

## 자주 묻는 질문

<details>
<summary><b>비용은 얼마나 드나요?</b></summary>

5명이 각자 하루 10번쯤 부르면 Claude 사용료는 월 $30~80 정도로 추정합니다. 실측값이 아니며 사진과 녹취 길이, 고른 모델에 따라 달라집니다. 이미 있는 서버나 PC에서 돌리면 서버비는 따로 들지 않습니다. 아침 브리핑과 리마인드는 Claude를 부르지 않고 기록만 읽어 보냅니다. AI 팀은 직원이 한 번 답하는 데 약 $0.12가 든다고 추정합니다(역시 실측 아님). 팀마다 하루 $5, 대화 한 건에 $10이 기본 상한이고 `aljal.toml`의 `[[team]]`에서 바꿉니다. 처음 시험할 때는 `deploy/.env`에 `ALJALTTAK_ONLY_MODEL=claude-haiku-5-5`를 적으면 모든 호출이 가장 싼 모델로만 갑니다.
</details>
<details>
<summary><b>직원이 실수하면요?</b></summary>

직원이 만든 기록은 초안(`needs_info`, `proposed`, `draft`)으로 시작합니다. 사람이 [맞아요], [수락], [승인]을 눌러야 확정되고 누른 사람이 `reviewed_by`에 남습니다. 형식이 틀린 기록은 커밋되지 않고 같은 영수증을 두 번 올리면 거절합니다. 모든 변경이 git 커밋이라 언제든 되돌릴 수 있습니다.
</details>
<details>
<summary><b>다른 팀원이 내 대화를 볼 수 있나요?</b></summary>

DM으로 나눈 대화는 본인만 봅니다. "그거 금요일로 바꿔 줘"처럼 이어서 하는 말을 알아듣도록, 봇은 DM으로 주고받은 최근 세 번의 말과 답을 자기 상태 DB(`.aljal/`, 회사 기록 아님)에 둡니다. 다음 질문에는 30분 안의 것만 붙이고, 하루 지난 것은 매일 지웁니다. 채널 대화는 두 경우에만 상태 DB에 둡니다. AI 팀에게 시킨 일의 대화와, 봇이 '기록할까요?'라고 물은 메시지입니다. 이 글은 그 일이 끝난 지 30일이 지나면 지웁니다. 회사에 내는 것(지출, 품의, 회의록, 업무 지시)은 회사 레포에 기록으로 남아 팀 모두가 볼 수 있고, 근거로 원래 말이 한 줄 남기도 합니다. 올린 녹취, 영수증, 청구서 파일도 회사 레포의 `attachments/`에 그대로 커밋됩니다. 레포를 보는 사람은 녹취 전체를 읽을 수 있으니 민감한 회의는 올리기 전에 확인해 주세요. 채널에서 `@aljal`을 부르면 그 채널 사람들이 대화를 봅니다. 봇을 띄운 컴퓨터의 로그는 그 컴퓨터를 관리하는 사람이 볼 수 있습니다.
</details>
<details>
<summary><b>데이터는 어디에 저장되나요?</b></summary>

기록 원본은 회사 비공개 레포의 Markdown 파일입니다. SQLite 인덱스(`.aljal/index.db`)는 이 파일로 언제든 다시 만드는 사본입니다. 봇이 처리하는 메시지와 첨부는 Claude API(Anthropic)로 전달됩니다. 토큰과 API 키는 `.env`에만 둡니다. 봇이 상태 DB(`.aljal/`)에 둔 대화 글은 그 일이 끝난 지 30일이 지나면 지우며, 끝나지 않은 일의 글과 회사 기록(git)은 그대로 둡니다.
</details>

## 문서

| 문서 | 내용 |
|---|---|
| [docs/design.md](docs/design.md) | 구조, 가드레일, 문서 종류와 필드, 설정, 스크립트, 봇 |
| [docs/upgrade.md](docs/upgrade.md) | 새 버전으로 올리기와 되돌리기 |
| [docs/discord.md](docs/discord.md) | Slack 대신 Discord로 쓰기: 앱 만들기, 초대 권한, ID 적기, AI 팀 켜기 |
| [docs/telegram.md](docs/telegram.md) | Telegram으로 쓰기: 봇 만들기, 웹훅·롱 폴링, 여러 메신저 함께 쓰기 |
| [docs/kakaowork.md](docs/kakaowork.md) | 카카오워크로 쓰기: 알림·승인 채널, 봇 만들기, 사람 이어 주기, JWT |
| [docs/teams.md](docs/teams.md) | Microsoft Teams로 쓰기: Azure Bot 등록, 자격 증명, 매니페스트, Teams ID |
| [docs/naverworks.md](docs/naverworks.md) | 네이버웍스로 쓰기: 앱·서비스 계정·봇 등록, 콜백, Slack과 다른 점 |
| [AGENTS.md](AGENTS.md) | 에이전트가 기록을 쓸 때 따르는 규칙 (Codex 같은 다른 에이전트는 `.agents/skills/`도 읽습니다) |
| [policy.yaml](policy.yaml) | 행동별 가드레일 (`auto`, `draft`, `approve`, `forbid`) |
| [examples/](examples/) | 가상의 회사 예시랩이 쓴 기록 |
| [AI 팀 설계](docs/superpowers/specs/2026-12-21-ai-company-design.md) | 디스코드 채널마다 AI 팀을 두고 팀장만 사람에게 보고하는 구조. |
| [docs/research/](docs/research/) | 설계 근거 조사: 에이전트 엔지니어링, 에이전트 기억, 스타트업 조직 구조, AI 비서 시장 |
| [NOTICE.md](NOTICE.md) | 참고한 자료와 라이선스 |

## 기여하기

이슈와 PR을 환영합니다. 고치기 전에 [AGENTS.md](AGENTS.md)의 "Working on this repo itself"를 읽어 주세요. 테스트는 `python3 -m unittest discover -s tests`로 돌립니다. 스키마를 바꿀 때는 템플릿, 예시, 테스트를 같은 PR에서 함께 고칩니다.

## 라이선스

[CC0-1.0](LICENSE). 조건 없이 복사하고 고쳐 써도 됩니다.
