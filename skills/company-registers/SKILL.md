---
name: company-registers
description: 회사의 두 가지 목록, 서비스·계정(INV-SAAS)과 구성원(INV-PEOPLE)을 만들고 최신으로 유지한다. 구독을 추가·해지하거나 사람이 들어오고 나갈 때 쓴다. "구독 추가/해지", "서비스 목록에 넣어줘", "이 서비스 누가 관리해?", "구성원 목록 고쳐줘" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljal
  policy: internal-records (auto), secrets (forbid), commitments (approve)
---

# 회사 목록 관리

두 목록은 `records/inventory/`에 하나씩만 둔다. 없으면 `python3 scripts/new.py <saas-inventory|people> --title "<제목>" --owner @<책임자>`로 만든다.

## 가드레일

- 비밀번호, API 키, 카드 전체 번호, 계좌 비밀번호는 적지 않는다. 카드는 끝 4자리까지만 (`secrets`).
- 구독 가입·해지는 하지 않는다. 목록 수정과 초안까지만 (`commitments`).

## 서비스 추가·해지 (INV-SAAS)

- 추가: 관리자를 가능하면 두 명 적는다. 한 명뿐이면 보고에 "관리자가 한 명뿐"을 적는다.
- 해지: 행을 지우지 말고 '갱신일'을 `-`로, '용도' 끝에 `(해지 YYYY-MM-DD)`. 실제 해지는 사람이 한다.
- 사용자 칸이 바뀌면 진행 중인 온보딩·오프보딩 문서와 맞는지 확인한다.

## 구성원 (INV-PEOPLE)

- 입사가 정해지면 핸들, 이름, 부르는 이름, 역할, 입사일을 추가한다. 회의 녹취와 Slack 메시지의 이름을 핸들로 바꿀 때 이 목록을 쓴다.
- `Slack ID` 칸(`U`로 시작), `Discord ID` 칸(17~20자리 숫자), `Telegram ID` 칸(숫자 사용자 ID, @username 아님), `KakaoWork ID` 칸(숫자 사용자 ID, 이메일 아님), `NAVER WORKS ID` 칸(구성원 userId, 8-4-4-4-12 형식)은 봇이 핸들과 메신저 사용자를 잇는 데 쓴다. 사람이 알려 준 값만 적고, 모르면 비워 둔 채 보고에 적는다. 두 사람 줄에 같은 ID를 적으면 검증 오류이고, 봇은 고칠 때까지 두 사람을 알아보지 못한다.
- 퇴사하면 행을 지우지 않고 상태를 "퇴사 YYYY-MM-DD"로 바꾼다. 그 사람이 `aljal.toml`의 품의 승인자면 승인자를 바꿔야 한다고 보고한다. 설정은 직접 고치지 않는다.

## 끝나면

`python3 scripts/validate.py records/`가 통과해야 한다. 보고: 바꾼 줄, `(확인 필요)`를 붙인 곳, 30일 안에 갱신되는 서비스.
