<div align="center">

<img src="docs/assets/logo.svg" alt="aljal 로고" width="96">

# aljal

**알잘딱깔센 AI 직원들의 회사**

팀마다 AI 직원을 두고 사람은 팀장에게 일을 줍니다. 보내기·결제·승인은 사람이 합니다.

[![License: CC0-1.0](https://img.shields.io/badge/license-CC0--1.0-lightgrey.svg)](LICENSE)
[![validate](https://github.com/younghwan91/aljal/actions/workflows/validate.yml/badge.svg)](https://github.com/younghwan91/aljal/actions/workflows/validate.yml)
[![release](https://img.shields.io/github/v/release/younghwan91/aljal)](https://github.com/younghwan91/aljal/releases)

[빠른 시작](#빠른-시작) · [비서가 하는 일](#비서가-하는-일) · [팀과 직원](#팀과-직원) · [회사에 설치하기](#회사에-설치하기) · [안내서](docs/guide.md) · [설계 문서](docs/design.md)

</div>

<p align="center">
  <img src="docs/assets/scene-team.gif" alt="Discord 팀장 채널에서 You가 이번 주 급한 일을 묻자 Clara가 업무와 품의 세 건을 답하고, 이어 Taylor와 Casey에게 의논을 맡기자 두 팀장이 의견을 나눈 뒤 날짜는 사람이 정해야 한다고 결론 내는 화면" width="760">
</p>

<p align="center"><sub>가상의 회사 예시랩의 팀장 채널입니다. 답은 AI 직원이 실제로 한 말에서 몇 문장을 빼 줄였고, 화면은 새로 그렸습니다.</sub></p>

알잘(aljal)은 3~5명 스타트업이 AI 직원들과 함께 일하게 하는 키트입니다. 이름은 "알아서, 잘, 딱, 깔끔하고, 센스 있게"를 줄인 말입니다.

- **메신저에서 시킵니다**: Slack, Discord, Telegram, Teams, 네이버웍스에서 말 한마디나 사진 한 장을 보냅니다.
- **기록으로 남습니다**: 영수증은 지출로, 부탁은 품의서로, 녹취는 회의록으로 회사 레포에 쌓입니다. 사람이 그대로 읽는 Markdown 파일이고 바뀐 내용은 git에 남습니다.
- **확정은 사람이 합니다**: AI 직원은 초안까지만 만듭니다. 메일을 보내거나 결제하는 도구는 봇에 없고, 품의는 승인자가 버튼을 눌러야 승인됩니다.

## 빠른 시작

토큰이나 API 키 없이 Python 3.11만 있으면 됩니다. 예시랩의 기록으로 아침 브리핑과 미팅 준비 자료를 봅니다.

```bash
git clone https://github.com/younghwan91/aljal.git && cd aljal
python3 scripts/report.py examples/records --today 2026-12-10
python3 scripts/index.py examples/records && python3 scripts/prep.py 한빛정밀 --today 2026-12-09
```

<p align="center">
  <img src="docs/assets/demo.gif" alt="터미널에서 예시 회사 기록으로 아침 브리핑, 한빛정밀 미팅 준비, 품의 잔액을 차례로 보는 화면" width="760">
</p>

<p align="center"><sub>가상의 회사 예시랩 기록으로 돌린 아침 브리핑, 미팅 준비, 품의 잔액입니다. 화면의 글은 스크립트가 실제로 낸 출력입니다.</sub></p>

첫 명령은 그날 마감인 업무, 승인 대기 품의, 확인할 지출을 모아 보여 줍니다. 둘째 명령은 한빛정밀과의 지난 미팅, 결정 대기, 지켜야 할 약속을 근거 문서 ID와 함께 보여 줍니다.

## 비서가 하는 일

첫 직원은 비서 Clara입니다. 팀원마다 DM으로 따로 대화하고 회사에 내는 것만 기록으로 남깁니다.

<p align="center">
  <img src="docs/assets/scene-approval.gif" alt="준이 DM으로 모니터 2대 품의를 부탁하자 승인자(You)의 DM에 승인 카드가 가고, 승인을 누르자 준에게 결과가 오는 화면" width="760">
</p>

<p align="center"><sub>품의가 오가는 모습을 지어낸 대화로 그렸습니다. 카드는 승인자에게만 가고 [승인]도 승인자만 누를 수 있습니다.</sub></p>

| 맡길 일 | 이렇게 됩니다 |
|---|---|
| **영수증** | 사진에서 금액과 가맹점을 읽어 확인받고 카드 내역 CSV와 맞춰 빠진 영수증을 찾습니다 |
| **품의서** | 승인자에게만 [승인] [반려] 카드를 보내고 집행액과 잔액을 계산합니다 |
| **회의록** | 녹음 파일이나 녹취록을 회의록, 결정, 할 일로 나눕니다 |
| **업무 지시** | "@jun 견적서 금요일까지"를 카드로 만들고 마감 전후에 알려 줍니다 |
| **아침 브리핑** | 평일 아침마다 각자의 마감, 승인 대기, 확인할 지출을 DM으로 보냅니다 |
| **기록 찾기** | 지난 미팅과 결정을 근거 문서 번호와 함께 답합니다 |

메일 초안, 반복 요청, 입퇴사 체크리스트까지 [맡길 수 있는 일 전체](docs/guide.md#비서가-하는-일)는 안내서에 있습니다.

<p align="center">
  <img src="docs/assets/guardrail.png" alt="직원이 쓴 품의서를 approved로 바꾸자 validate.py가 사람의 reviewed_by가 없다며 두 건의 오류로 거절하는 터미널 화면" width="760">
</p>

<p align="center"><sub>AI 직원이 쓴 품의서를 사람 확인 없이 <code>approved</code>로 바꾸면 <code>validate.py</code>가 거절하고, 이 기록은 커밋되지 않습니다. 예시 기록의 사본으로 돌린 실제 출력입니다.</sub></p>

## 팀과 직원

Discord에서는 채널마다 AI 팀을 둘 수 있습니다. 팀장에게 일을 주면 팀장이 직접 하거나 팀원에게 나누고 결과를 보고합니다. 여러 팀이 걸린 일은 팀장끼리 의논해 결론을 가져옵니다.

<p align="center">
  <img src="docs/assets/org.svg" alt="직원 구성도: 사람 아래에 일곱 팀이 있다. Secretary(팀장 Clara, 켜짐, DM으로도 부른다), Product(Taylor; Nora Product Manager, Iris Designer, Vera Researcher), Dev(Jordan; Alex·Ben Engineer, Sam Reviewer), Infra(Owen; Kai SRE), Marketing(Casey; Mika Marketer, Quinn Reviewer), Sales(Leo; Ella Account Manager), Support(Zoe; Finn Support Agent). Secretary 말고는 꺼져 있다" width="675">
</p>

<p align="center"><sub>기본 조직은 팀 7개, 직원 18명입니다. 처음에는 Secretary(비서)만 켜 두고 필요한 팀을 하나씩 켭니다.</sub></p>

- **비용 상한**: 팀마다 하루 예산이 있고 사람 말 없이 직원끼리 일을 이어 가는 횟수도 정해져 있습니다. 넘으면 멈추고 계속할지 묻습니다.
- **바꾸기 쉬운 조직**: 직원과 팀은 `aljal.toml`에, 직무별 지침은 `roles/`에 있습니다.
- **실제 개발까지**: 업무 카드에서 [개발 시작]을 누르면 Claude Code가 개발하고 PR 링크를 가져옵니다. [Orca](https://github.com/stablyai/orca)가 있는 컴퓨터에서만 되고 처음에는 꺼져 있습니다([켜는 법](docs/discord.md#업무-카드에서-개발-시작하기)).

<p align="center">
  <img src="docs/assets/scene-dev.gif" alt="Discord 업무 카드에서 개발 시작을 누르고 넘길 내용을 확인한 뒤 이대로 시작을 누르자, 개발이 끝나고 PR 링크가 스레드에 올라오는 화면" width="760">
</p>

<p align="center"><sub>업무 카드에서 개발을 시작하는 모습입니다. 넘길 글을 먼저 보여 주고, 병합은 사람이 합니다. 업무와 PR 주소는 지어냈습니다.</sub></p>

직무마다 하는 일과 바꾸는 법은 [안내서의 팀과 직원](docs/guide.md#팀과-직원), 켜는 법은 [Discord 설정](docs/discord.md#5-ai-팀으로-쓰기)에 있습니다.

## 회사에 설치하기

Docker가 도는 컴퓨터와 [Claude API](https://platform.claude.com/) 키가 필요합니다.

1. [Use this template](https://github.com/younghwan91/aljal/generate)을 눌러 회사용 **비공개** 레포를 만듭니다.
2. 쓸 메신저의 앱을 만들고 토큰을 받습니다: [Slack](docs/guide.md#회사에-설치하기) · [Discord](docs/discord.md) · [Telegram](docs/telegram.md) · [Teams](docs/teams.md) · [네이버웍스](docs/naverworks.md) · [카카오워크](docs/kakaowork.md)(알림과 승인만)
3. 회사 레포를 받아 `.env`를 채우고 봇을 띄웁니다.

```bash
git clone https://github.com/<회사>/<레포>.git && cd <레포>
git config user.name "aljal" && git config user.email "<봇 메일 주소>"   # --global 설정은 컨테이너에 없습니다
cd deploy
cp .env.example .env   # MESSENGER=slack|discord|telegram|kakaowork|teams|naverworks (여럿이면 slack,telegram), 토큰, ANTHROPIC_API_KEY, RECORDS_HOST_DIR=..
docker compose up -d --build
docker compose logs -f bot   # 설정이 틀렸으면 무엇을 고칠지 나옵니다
```

그다음 승인자와 팀원 명단을 적고 봇에게 DM으로 영수증 사진을 한 장 보내 보세요. 적는 곳은 [안내서의 회사에 설치하기](docs/guide.md#회사에-설치하기)에 있습니다.

> [!IMPORTANT]
> 봇이 있는 채널은 **비공개로 만들고 직원만** 넣으세요. 채널에 올라간 답은 그 채널을 볼 수 있는 사람이 모두 읽습니다. 민감한 것은 DM으로 묻습니다.

## Claude Code로 쓰기

봇 없이 Claude Code에서도 같은 일을 시킬 수 있습니다. 회사 레포를 열고 플러그인을 설치한 뒤 "이 영수증 지출로 기록해 줘"처럼 말합니다.

```text
/plugin install aljal --marketplace younghwan91/aljal
```

## 알아 두실 점

- **비용**: 5명이 하루 10번쯤 부르면 Claude 사용료는 월 $30~80로 추정합니다. 실측값은 아닙니다. 아침 브리핑과 마감 알림은 Claude를 부르지 않습니다.
- **데이터**: 기록은 회사 비공개 레포에 있고, 봇이 처리하는 메시지와 첨부는 Claude API(Anthropic)로 전달됩니다.
- **공개 범위**: DM은 본인만 보지만 회사에 낸 기록과 올린 파일은 레포를 볼 수 있는 팀원이 모두 봅니다.
- **한계**: 법률·세무·노무 판단은 하지 않습니다.

자세한 답은 [자주 묻는 질문](docs/guide.md#자주-묻는-질문)에 있습니다.

## 문서

| 문서 | 내용 |
|---|---|
| [docs/guide.md](docs/guide.md) | 안내서: 설치, 팀과 직무 바꾸기, 비서가 하는 일 전체, 자주 묻는 질문 |
| [docs/design.md](docs/design.md) | 구조, 가드레일, 문서 종류와 필드, 설정, 스크립트, 봇 |
| [docs/upgrade.md](docs/upgrade.md) | 새 버전으로 올리기와 되돌리기 |
| [docs/discord.md](docs/discord.md) | Slack 대신 Discord로 쓰기: 앱 만들기, 초대 권한, ID 적기, AI 팀 켜기, 업무 카드에서 개발 시작하기 |
| [docs/telegram.md](docs/telegram.md) | Telegram으로 쓰기: 봇 만들기, 웹훅·롱 폴링, 여러 메신저 함께 쓰기 |
| [docs/kakaowork.md](docs/kakaowork.md) | 카카오워크로 쓰기: 알림·승인 채널, 봇 만들기, 사람 이어 주기, JWT |
| [docs/teams.md](docs/teams.md) | Microsoft Teams로 쓰기: Azure Bot 등록, 자격 증명, 매니페스트, Teams ID |
| [docs/naverworks.md](docs/naverworks.md) | 네이버웍스로 쓰기: 앱·서비스 계정·봇 등록, 콜백, Slack과 다른 점 |
| [AGENTS.md](AGENTS.md) | 에이전트가 기록을 쓸 때 따르는 규칙 (Codex 같은 다른 에이전트는 `.agents/skills/`도 읽습니다) |
| [policy.yaml](policy.yaml) | 행동별 가드레일 (`auto`, `draft`, `approve`, `forbid`) |
| [examples/](examples/) | 가상의 회사 예시랩이 쓴 기록 |
| [AI 팀 설계](docs/superpowers/specs/2026-12-21-ai-company-design.md) | 디스코드 채널마다 AI 팀을 두고 팀장만 사람에게 보고하는 구조 |
| [docs/research/](docs/research/) | 설계 근거 조사: 에이전트 엔지니어링, 에이전트 기억, 스타트업 조직 구조, AI 비서 시장 |
| [NOTICE.md](NOTICE.md) | 참고한 자료와 라이선스 |

## 기여하기

이슈와 PR을 환영합니다. 고치기 전에 [AGENTS.md](AGENTS.md)의 "Working on this repo itself"를 읽어 주세요. 테스트는 `python3 -m unittest discover -s tests`로 돌립니다. 스키마를 바꿀 때는 템플릿, 예시, 테스트를 같은 PR에서 함께 고칩니다.

## 라이선스

[CC0-1.0](LICENSE). 조건 없이 복사하고 고쳐 써도 됩니다.
