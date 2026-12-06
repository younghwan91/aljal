---
name: card-match
description: 카드사에서 받은 카드 이용내역(CSV)을 aljalttak 지출(EXP)과 대조해 맞은 것, 사람이 확인할 후보, 영수증이 없는 카드 결제를 정리하고 카드 쓴 사람에게 보낼 영수증 리마인드 문구를 만든다. "카드 내역 맞춰줘", "법카 내역 대조", "영수증 빠진 거 찾아줘", "이번 달 카드 정리", "카드 명세서 올려요", "card statement" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljalttak
  policy: internal-records (auto), internal-notify (auto), secrets (forbid)
---

# 카드 내역 대조

## 가드레일

- 카드 번호는 끝 4자리만 다룬다. 내역 파일에 전체 번호가 보이면 멈추고 가린 파일을 달라고 한다 (`secrets`).
- 지출에서는 `match_state`와 `match_ref`만 고친다. 금액·상태는 바꾸지 않는다 (`internal-records`).
- 리마인드는 팀 내부 사람에게만 보낸다 (`internal-notify`).

## 순서

1. **파일 받기**: CSV만 읽는다. 엑셀(.xlsx)이면 엑셀에서 "CSV UTF-8"로 저장해 달라고 한다. 파일은 레포 안에 둔다(예: `records/cards/2026-12-신한.csv`). `match_ref`가 이 경로를 가리킨다.
2. **열 확인**: 첫 줄(열 이름)과 앞 세 줄만 본다.
   - 카드번호 열이 가려져 있는지(`****`) 확인한다. 전체 번호면 멈추고 가린 파일을 달라고 한다.
   - match.py가 열을 찾지 못하면 실제 열 이름을 `aljalttak.toml`의 `[card_csv]` 후보에 넣는 수정을 사람에게 제안한다. 설정 파일은 직접 고치지 않는다.
3. **대조**: `python3 scripts/match.py records/cards/2026-12-신한.csv`
   - 규칙은 1) 승인번호 + 카드 끝 4자리 2) 같은 금액·±3일·가맹점 비슷 3) 같은 금액·±7일은 후보. 한 행은 한 지출에만 쓴다.
   - 스크립트가 지출 frontmatter에 `match_state`, `match_ref`를 쓰고 영수증 없는 카드 행을 출력한다.
4. **후보 확인**: `candidate`인 지출마다 "EXP-… ↔ N행 (날짜, 가맹점, 금액)"을 쓴 사람에게 보여 준다. 맞다고 하면 `match_state: matched`와 `match_ref: <파일>#<행>`을 쓰고, 아니라고 하면 `unmatched`로 돌린다.
5. **영수증 없는 결제 나누기**: 출력된 행을 카드 끝 4자리로 묶고 카드 주인을 찾는다.
   `python3 scripts/search.py --sql "SELECT DISTINCT owner FROM docs WHERE type = 'expense' AND json_extract(frontmatter, '$.card_last4') = '<끝4자리>'"`
   - 주인이 둘 이상이거나 없으면 묻는다.
   - 가맹점이 `records/inventory/INV-SAAS.md`의 서비스면 구독 결제다. 그 서비스 관리자에게 인보이스(결제 메일)를 달라고 한다.
6. **리마인드 초안**: 사람마다 한 덩어리로 쓴다.

   ```
   @jun 님, 카드(끝 4821) 결제 중 영수증이 없는 건이 2건 있어요.
   - 12/03 스타벅스 강남R점 8,900원
   - 12/05 쿠팡 45,000원
   영수증 사진을 이 스레드에 올려 주시면 기록할게요.
   ```

   봇은 이 문구를 담당자 DM으로 보낼 수 있다. Claude Code에서는 보고에 보여 준다.
7. **검증**: `python3 scripts/validate.py records/`. 오류가 없을 때까지 고친다.

## 끝나면 보고

- 맞음 N건, 후보 N건(누가 확인할지), 영수증 없는 카드 결제 N건(사람별), 카드 내역에 없는 법인카드 지출(`unmatched`이면서 corp_card) N건
- 사람별 리마인드 초안
- 제안한 설정 변경(`[card_csv]` 열 이름)
