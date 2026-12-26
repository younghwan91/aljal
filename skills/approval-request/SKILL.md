---
name: approval-request
description: 구매·지출 요청 글이나 견적서를 받아 aljal 품의서(APR)를 쓰고 승인자에게 올린다. 기준 금액과 승인자는 aljal.toml에서 정하고, 기준 미만이면 품의 없이 지출만 기록하라고 안내한다. 승인은 하지 않는다. 승인된 품의의 승인·집행·잔액도 알려 준다. "품의 올려줘", "품의서 써줘", "결재 올려줘", "이거 사도 돼요?", "구매 요청", "견적서 받았는데 품의 좀", "모니터 두 대 사야 해요", "품의 얼마 남았어?", "사후 품의" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljal
  policy: internal-records (auto), commitments (approve), review-before-final (approve)
---

# 품의서

## 가드레일

- 승인·반려는 승인자 본인이 Slack·Discord 승인 카드의 버튼으로만 한다 (`commitments`). 에이전트는 `approved`, `rejected`, `cancelled` 상태와 `decided_by`, `decided_at`, `approved_amount`를 쓰지 않는다.
- 주문·결제·이체를 하지 않는다 (`commitments`).
- 에이전트가 쓰는 상태는 `draft`와 `requested`뿐이다 (`internal-records`).

## 순서

1. **설정 읽기**: 레포 루트 `aljal.toml`의 `[approval]`에서 `threshold`, `approver`, `second_approver`, `second_over`를 읽는다. 파일이 없으면 멈추고 승인 기준을 정해 달라고 한다.
2. **내용 뽑기**: 요청 글과 견적서(PDF·사진)에서 품명, 수량, 단가, 금액, 부가세, 구매처, 필요한 날, 결제 방법, 목적을 읽는다.
   - `amount`는 부가세를 포함한 합계, 쉼표 없는 정수(원)다. 견적서가 공급가액과 세액으로 나뉘어 있으면 더한다. '부가세 별도'라고만 있으면 공급가액 × 1.1로 계산하고 보고에 적는다.
   - 읽히지 않는 숫자는 추측하지 않는다.
3. **기준 확인**: `amount`가 `threshold` 미만이면 품의서를 만들지 않는다. "N원은 품의 기준(M원) 미만이라 품의 없이 사셔도 돼요. 사고 나서 영수증 사진을 올려 주시면 지출로 기록할게요."라고 답하고 끝낸다. 영수증이 이미 있으면 receipt 스킬로 기록한다.
4. **빠진 것 묻기**: 결제 방법(법인카드·계좌이체·개인카드·현금)이나 목적이 없으면 한 번에 묶어 묻는다. 필요한 날은 말했을 때만 쓴다.
5. **중복 확인**: `python3 scripts/index.py` 다음 `python3 scripts/search.py "<구매처나 품명>" --type approval`. 같은 물건의 열린 품의(draft, requested, approved)가 있으면 새로 만들지 않고 그 ID를 알린다.
6. **만들기**: `python3 scripts/new.py approval --title "<무엇> 구매" --owner @<요청자> --date <요청한 날, KST>`
   - `approver`: `aljal.toml`의 `approver`. `amount`가 `second_over` 이상이고 `second_approver`가 비어 있지 않으면 2단계 승인 대상이다. `approver`는 그대로 두고 보고에 "2단계 승인: @second_approver"를 적는다.
   - `amount`, `vendor`, `payment_method`(corp_card, transfer, personal_card, cash), `needed_by`를 채운다. 상대 날짜는 task 스킬(`skills/task/SKILL.md`)의 표로 바꾼다.
   - `## 목적`: 왜 필요한지 요청자의 말로 한두 줄.
   - `## 품목`: `| 품명 | 수량 | 단가 | 금액 |` 표. 금액 열의 합이 `amount`와 같아야 한다. 단가가 부가세 별도면 마지막에 `| 부가세 | 1 | 세액 | 세액 |` 줄을 둔다. 배송비·설치비도 한 줄씩.
   - `## 첨부`: 견적서의 레포 안 경로. 봇이 저장한 경로가 있으면 그것, 레포 밖 파일이면 `records/approvals/<APR ID>.<확장자>`로 복사해 그 경로를 쓴다. 없으면 "없음".
7. **올리기**: 필수 칸이 다 찼고 요청자가 올려 달라고 했으면 `status: requested`로 바꾼다. 봇이 승인자에게 승인 카드를 보낸다. 요청자가 먼저 보고 싶어 하거나 `(확인 필요)`가 남아 있으면 `draft`로 두고 보여 준다.
8. **검증**: `python3 scripts/validate.py records/`. 오류가 없을 때까지 고친다.

## 이미 있는 품의 바꾸기

- `draft`·`requested`일 때만 고친다. 금액이나 품목을 바꾸면 `requested`를 `draft`로 내리고 요청자에게 다시 올릴지 묻는다.
- 요청자가 "APR-0001 품의 다시 올려줘"라고 하면(승인자가 퇴사했을 때 봇이 이렇게 안내한다) 새로 만들지 않고 그 품의의 `status`만 `requested`로 다시 쓴다. 봇에서는 승인자를 코드가 지금 `aljal.toml`의 승인자로 바꾸고, 봇 밖에서는 `approver`도 그렇게 고친다.
- `approved` 뒤에는 고치지 않는다. 금액이 늘면 새 품의를 쓴다. 실제 지출이 승인 금액의 110%를 넘으면 아침 브리핑이 "재승인 필요"로 알린다.

## 올린 뒤 (봇이 코드로 한다)

- **재촉**: `requested` 카드가 승인자에게 간 지 24시간이 지나면 봇이 평일 낮에 하루 한 번 승인 카드를 다시 보낸다. 에이전트가 따로 재촉 DM을 쓰지 않는다 (`internal-notify`).
- **결과 알림**: 승인·반려되면 봇이 요청자에게 DM을 보낸다. 반려 사유는 승인자가 [반려] 폼에 적고, DM과 품의 본문 끝 `> 반려:` 줄에 남는다.
- **얼마 남았나**: "APR-0001 얼마 남았어?"에는 `python3 scripts/spend.py APR-0001`의 한 줄("승인 64만 / 집행 42만 / 잔액 22만")로 답한다. 승인 금액은 `approved_amount`(없으면 `amount`), 집행은 연결된 지출의 합이고 확인 전(`needs_info`) 금액은 따로 나온다. 승인 카드와 아침 브리핑도 같은 숫자를 쓴다.
- **사후 품의**: 품의 없이 기준 이상을 결제했으면, 영수증 확인 카드의 [사후 품의 올리기]를 쓴 사람이 누른다. 봇이 그 지출로 품의를 만들어(`expenses: [EXP-…]`, 목적에 "사후 품의") 승인자에게 보낸다. 에이전트는 같은 품의를 따로 만들지 않는다. 영수증을 이미 확인했어도 그 카드의 버튼으로 올릴 수 있다. 카드가 없으면 위 순서대로 품의서를 쓰고 `## 목적`에 "사후 품의: <결제일>에 이미 결제했다 (`EXP-…`)"를 적는다.
- 취소 버튼은 없다. 요청자가 취소하려면 승인자가 카드에서 [반려]를 누르거나, 사람이 기록의 `status`를 `cancelled`로 바꾸고 자기 핸들을 `reviewed_by: "@핸들"`처럼 따옴표까지 적는다. 에이전트는 바꾸지 않는다.

## 끝나면 보고

- "APR-0004 노트북 거치대 구매 412,500원 → 승인자 @minji, requested"처럼 ID·금액·승인자·상태
- 2단계 승인 대상, 요청자와 승인자가 같은 사람이면 그 사실, `(확인 필요)`, 부가세를 계산해 넣었는지
- 다음 단계: "승인되면 사고 나서 영수증 사진을 올려 주세요. 이 품의에 이어 기록할게요." 승인이 24시간 넘게 없으면 봇이 승인자에게 다시 알린다는 것
