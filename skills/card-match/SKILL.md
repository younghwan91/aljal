---
name: card-match
description: 카드사에서 받은 카드 이용내역(CSV)을 aljal 지출(EXP)과 대조해 맞은 것과 사람이 확인할 후보를 정리하고, 영수증이 없는 카드 결제마다 카드 쓴 사람의 소명 초안(needs_info)을 만들어 확인을 받는다. "카드 내역 맞춰줘", "법카 내역 대조", "영수증 빠진 거 찾아줘", "이번 달 카드 정리", "카드 명세서 올려요", "소명 받아줘", "card statement" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljal
  policy: internal-records (auto), internal-notify (auto), secrets (forbid), review-before-final (approve)
---

# 카드 내역 대조

봇에서는 누구든 카드 이용내역 CSV를 봇에게 DM으로 보내면 이 순서가 코드로(LLM 없이) 돌아간다. Claude Code에서는 아래 순서를 직접 따른다.

## 가드레일

- 카드 번호는 끝 4자리만 다룬다. 내역 파일에 전체 번호가 보이면 멈추고 가린 파일을 달라고 한다 (`secrets`). `match.py`도 가려지지 않은 카드 번호 열이 있으면 읽지 않는다.
- 이미 있는 지출에서는 `match_state`와 `match_ref`만 고친다. 금액·상태는 바꾸지 않는다 (`internal-records`).
- 영수증 없는 결제로 만드는 지출은 `needs_info` 초안뿐이다. 확정(`recorded`)은 카드 쓴 사람이 버튼을 눌러야 된다 (`review-before-final`). 돈은 움직이지 않는다.
- 소명 요청은 팀 내부 사람에게만 보낸다 (`internal-notify`).

## 순서

1. **파일 받기**: CSV만 읽는다(UTF-8 또는 CP949). 엑셀(.xlsx)이면 엑셀에서 "CSV"로 저장해 달라고 한다. 파일은 `records/` 옆의 `cards/`에 둔다(예: `cards/2026-12-신한.csv`). `match_ref`가 이 경로를 가리키고, 아침 브리핑도 이 폴더를 읽는다.
2. **열 확인**: 첫 줄(열 이름)과 앞 세 줄만 본다.
   - 카드번호 열이 가려져 있는지(`****`) 확인한다. 전체 번호면 멈추고 가린 파일을 달라고 한다.
   - match.py가 열을 찾지 못하면 실제 열 이름을 `aljal.toml`의 `[card_csv]` 후보에 넣는 수정을 사람에게 제안한다. 설정 파일은 직접 고치지 않는다.
3. **대조**: `python3 scripts/match.py cards/2026-12-신한.csv`
   - 규칙은 1) 승인번호 + 카드 끝 4자리 2) 같은 금액·±3일·가맹점 비슷 3) 같은 금액·±7일은 후보. 한 행은 한 지출에만 쓴다.
   - 스크립트가 지출 frontmatter에 `match_state`, `match_ref`를 쓰고 영수증 없는 카드 행을 출력한다(`--json`이면 `no_receipt`).
4. **후보 확인**: `candidate`인 지출마다 "EXP-… ↔ N행 (날짜, 가맹점, 금액)"을 쓴 사람에게 보여 준다. 맞다고 하면 `match_state: matched`와 `match_ref: <파일>#<행>`을 쓰고, 아니라고 하면 `unmatched`로 돌린다.
5. **카드 주인 찾기**: 영수증 없는 행을 카드 끝 4자리로 묶고 카드마다 `python3 scripts/suggest.py --card <끝4자리>`를 돌린다.
   - `card_owner.value`가 있으면(확정된 지출에서 그 카드를 쓴 사람이 한 명) 그 사람이 주인이다.
   - 없거나 여럿(`card_owner.owners`)이면 내역을 올린 사람에게 한 번에 묻는다: "끝 4821 3건 (지난 기록: @jun, @minji)은 누가 썼나요? `4821 @jun`처럼 알려 주세요." 모르면 그 행은 남긴다. 아침 브리핑의 '영수증 없는 카드 내역'에 계속 나온다.
   - 승인번호와 카드 끝 4자리가 같은 지출이 이미 있으면 그 행은 건너뛴다(중복 규칙).
6. **소명 초안 만들기**: 주인이 정해진 행마다 지출 하나를 `needs_info`로 만든다.
   `python3 scripts/new.py expense --title "<가맹점> · 카드 결제" --owner @<주인> --date <이용일>`
   - 카드 내역에서: `amount`, `merchant`, `payment_method: corp_card`, `card_last4`, `approval_no`, 승인 시각이 있으면 `time`, `evidence: none`, `match_state: matched`, `match_ref: <파일>#<행>`.
   - 미리 채우기: `python3 scripts/suggest.py "<가맹점>" --card <끝4자리> --owner @<주인>`의 `category`, `attendees`, `purpose`(→ `## 용도`). 없으면 `category: 기타`, 용도는 "누구와, 무슨 일로 썼는지 아직 몰라요 (확인 필요)."
7. **소명 요청**: 봇은 주인에게 행마다 카드 하나를 DM으로 보낸다. 주인만 누를 수 있다.
   - [이대로 확정]: 빠진 것(계정, 용도의 확인 필요, 회의비의 함께한 사람, 기업업무추진비의 거래처)이 없을 때만 보인다. 누르면 `recorded`. 회사 규칙 경고가 있으면 카드에 사유를 묻는 줄이 붙지만 확정을 막지는 않는다.
   - [사진 보낼게요]: 그 사람이 DM으로 보내는 다음 사진(24시간 안)이 이 지출의 영수증이 된다. 에이전트가 사진을 읽어 증빙을 채우고 보통 확인 카드 [맞아요][고칠게요]를 다시 보낸다.
   - [영수증 없음 + 사유]: 입력한 사유를 `## 용도`에 "영수증 없음: …"으로 적고 `evidence: none`을 둔다. 빠진 것이 있으면 에이전트가 그 말로 채운 뒤 카드를 다시 보낸다.

   Claude Code에서는 사람마다 한 덩어리로 리마인드 초안을 쓴다.

   ```
   @jun 님, 카드(끝 4821) 결제 중 영수증이 없는 건이 2건 있어 EXP-20261203-01, EXP-20261205-01로 적어 뒀어요.
   - 12/03 정담한식 54,000원 (지난번처럼 회의비로 적었어요)
   - 12/05 새가게 12,000원 (누구와, 무슨 일로 썼는지 알려 주세요)
   영수증 사진이 있으면 보내 주시고, 없으면 사유를 알려 주세요.
   ```
8. **검증**: `python3 scripts/validate.py records/`. 오류가 없을 때까지 고친다.

아침 브리핑(`scripts/report.py`)은 이렇게 만든 지출을 사람마다 '소명 대기 N건'으로 보여 주고, 결제한 지 7일이 넘은 것은 브리핑 맨 위로 올린다.

## 끝나면 보고

- 맞음 N건, 후보 N건(누가 확인할지), 영수증 없는 카드 결제 N건(사람별 소명 초안 EXP id, 지난 기록으로 채운 것), 주인을 몰라 남긴 결제 N건, 카드 내역에 없는 법인카드 지출(`unmatched`이면서 corp_card) N건
- 사람별 리마인드 초안
- 제안한 설정 변경(`[card_csv]` 열 이름)
