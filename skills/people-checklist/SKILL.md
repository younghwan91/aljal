---
name: people-checklist
description: 입사자 온보딩(ONB)과 퇴사자 오프보딩(OFF) 체크리스트를 회사 서비스 목록(INV-SAAS) 기준으로 만들고 진행 상황을 갱신한다. "온보딩 체크리스트", "신규 입사자 준비", "퇴사 처리", "오프보딩", "계정 회수 목록" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljalttak
  policy: internal-records (auto), account-change (approve), secrets (forbid)
---

# 온보딩·오프보딩 체크리스트

## 가드레일

- 계정 생성·정지·삭제, 권한 변경은 하지 않는다. 체크리스트와 실행 순서까지만 만든다 (`account-change`).
- 비밀번호를 만들거나 전달하지 않는다 (`secrets`).
- 사람이 실제로 처리했다고 말한 항목만 `[x]`로 바꾼다.

## 온보딩

1. `python3 scripts/new.py onboarding --title "@<핸들> 온보딩" --owner @<책임자> --handle <핸들> --date <입사일>`
2. `records/inventory/INV-SAAS.md`의 '목록'을 읽고, 이 사람이 쓸 서비스마다 '입사 전'에 계정 항목을 추가한다: `- [ ] <서비스> 계정 생성 (관리자 @<관리자>)`. 어떤 서비스가 필요한지 모르면 역할을 묻는다.
3. `buddy`를 정하지 않았으면 비워 두지 말고 사람에게 묻는다.
4. 맞지 않는 기본 항목(예: 장비 지급이 없는 회사)은 사람에게 확인하고 지운다.

## 오프보딩

1. `python3 scripts/new.py offboarding --title "@<핸들> 오프보딩" --owner @<책임자> --handle <핸들> --date <마지막 근무일>`
2. INV-SAAS의 '사용자' 칸에 이 핸들이 있는 서비스를 모두 '계정 회수'에 옮긴다. 관리자인 서비스는 '권한과 자산 이전'에도.
3. 이 사람이 맡은 열린 일을 찾아 '인수인계'에 적는다. `python3 scripts/report.py --owner @<핸들>`과 아래 조회를 쓴다(먼저 `python3 scripts/index.py`).
   `python3 scripts/search.py --sql "SELECT id, type, title, status FROM docs WHERE owner = '@<핸들>' AND status IN ('draft', 'proposed', 'open', 'doing', 'blocked', 'requested', 'needs_info')"`
   - 업무 지시(TASK)는 넘겨받을 사람을, 확인 대기 지출(needs_info)은 마지막 근무일 전에 [맞아요]를 누르도록 적는다.
   - 같은 핸들이 품의 승인자(`aljalttak.toml`의 `approver`, `second_approver`)면 보고에 "승인자 설정을 바꿔야 함"을 적는다. 설정은 직접 고치지 않는다.
   - 이 사람이 쓰던 법인카드(그 사람이 owner인 corp_card 지출의 `card_last4`)가 있으면 '계정 회수'에 카드 반납·정지 항목을 넣는다.
4. 실행 순서를 보고에 제안한다: 인수인계 → 권한 이전 → 계정 정지 → 데이터 보관 확인 → 삭제.

## 갱신

사람이 "X 끝났어"라고 하면 그 항목을 `[x]`로 바꾼다. 계정을 만들거나 회수했다면 INV-SAAS '사용자' 칸을 같은 날 고치자고 알린다. 모두 끝나면 status: done은 사람이 검토 후 바꾼다.

오프보딩이 모두 끝나면 `records/inventory/INV-PEOPLE.md`에서 그 사람의 상태를 "퇴사 YYYY-MM-DD"로 바꾸는 수정을 제안한다.

## 끝나면 보고

`python3 scripts/validate.py records/`가 통과해야 한다. 보고: 만들거나 바꾼 문서 ID, 사람이 실행할 계정 작업과 그 순서, 아직 정하지 않은 것(buddy, 필요한 서비스, 넘겨받을 사람).
