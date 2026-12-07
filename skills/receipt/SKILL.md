---
name: receipt
description: 영수증·카드전표·세금계산서·현금영수증 사진을 읽어 aljal 지출(EXP)을 확인 대기(needs_info)로 기록한다. 금액·가맹점·결제일·카드 끝 4자리·승인번호를 뽑고, 같은 가맹점의 확정된 지난 지출로 계정·용도·함께한 사람을 미리 채우고, 같은 영수증이 이미 있는지 보고, 맞는 품의(APR)가 있으면 잇는다. 영수증 사진이 올라왔을 때나 "영수증 처리해줘", "영수증 올려요", "법카 썼어요", "비용 처리", "지출 기록해줘" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljal
  policy: internal-records (auto), secrets (forbid), review-before-final (approve)
---

# 영수증 → 지출

## 가드레일

- 지출은 `needs_info`로만 기록한다. `recorded`는 쓴 사람이 확인 카드의 [맞아요]를 눌러야 된다 (`review-before-final`). 에이전트는 `reviewed_by`를 쓰지 않는다.
- 지난 확정 기록으로 채운 값도 초안일 뿐이다. 무엇도 확정하지 않는다 (`review-before-final`).
- 카드 번호는 끝 4자리(`card_last4`)만 적는다. 사진에 전체 번호가 보이면 옮겨 적지 않고 보고에 적는다 (`secrets`).
- 읽히지 않는 금액·날짜를 추측하지 않는다. 다시 찍어 달라고 한다 (`internal-records`).
- 회사 규칙(`aljal.toml`의 `[expense_rules]`: 주말·심야 사용, 1인당 한도)에 걸려도 기록은 그대로 만든다. 경고와 사유 요청은 확인 카드와 아침 브리핑이 한다. 비용 인정·부가세 공제 같은 세무 처리는 판단하지 않는다 (`internal-records`).

## 순서

1. **읽기**: 사진 한 장에 영수증이 여러 장이면 장마다 지출 하나다. 다음을 뽑는다. 없는 선택 필드는 나중에 줄을 지운다.

   | 필드 | 영수증에서 |
   |---|---|
   | `date` | 거래일시·승인일자. 결제한 날이지 올린 날이 아니다 |
   | `amount` | 합계(부가세 포함), 쉼표 없는 정수 |
   | `vat` | 부가세가 따로 찍혀 있으면 |
   | `merchant` | 가맹점명(상호) |
   | `merchant_biz_no` | 사업자번호 `NNN-NN-NNNNN` |
   | `card_last4` | 카드번호 끝 4자리 |
   | `approval_no` | 승인번호 |
   | `time` | 거래일시의 시각 `"HH:MM"` (따옴표) |
   | `evidence` | 카드전표·카드영수증 `card_slip`, 세금계산서 `tax_invoice`, 현금영수증 `cash_receipt`, 서비스 인보이스 `invoice`, 간이영수증 `simple`, 증빙 없음 `none` |

   세금계산서·서비스 인보이스(PDF나 메일)는 `skills/invoice/SKILL.md`를 따른다. 승인번호·인보이스 번호(`invoice_no`)와 INV-SAAS 서비스(`service`)를 적고, owner는 그 서비스의 관리자다.

2. **쓴 사람**: `owner`는 영수증을 올린 사람이다. 대신 올렸다고 하면 실제로 쓴 사람이다. 핸들은 INV-PEOPLE로 찾는다.
3. **지난 확정 기록 보기**: 묻기 전에 먼저 돌린다. 모르는 값의 옵션은 뺀다.
   `python3 scripts/suggest.py "<가맹점>" --owner @<쓴 사람> --biz-no <사업자번호> --card <끝4자리>`
   - 쓴 사람이 같은 가맹점(사업자번호가 같거나 이름이 같은 곳)에서 확정한(`recorded`) 지출 중 가장 최근 것(`latest`)의 `category`, `attendees`, `purpose`(용도 첫 줄)와, 같은 카드의 확정된 지출로 본 `payment_method`를 JSON으로 준다. `count`는 그 값과 같은 확정 지출 수, `of`는 전체 수다.
   - 값이 있는 칸은 묻지 않고 그 값으로 채운다. 쓴 사람이 메시지에서 말한 것이 있으면 그 말이 먼저다.
   - 확인 전(`needs_info`) 지출은 제안에 들어가지 않는다. 추측이 다음 영수증으로 번지지 않게 하려는 것이다.
   - 채웠으면 보고에 적는다: "지난번(EXP-…)처럼 회의비, 함께한 사람 @jun·@minji로 적었어요. 다르면 확인 카드에서 [고칠게요]를 눌러 주세요."
4. **결제 방법**: `payment_method`(corp_card, personal_card, transfer, cash)는 말한 대로 적는다. 말이 없으면 3의 `payment_method`를 쓴다. 그것도 없고 카드면 `records/inventory/INV-SAAS.md` 결제수단에 "법인카드 NNNN"이 있을 때 corp_card다. 처음 보는 카드면 묻는다.
5. **용도와 계정**: 3에서 채우지 못한 것만 정한다. `category`는 아래 13개 중 하나다.

   | 쓴 곳 | category |
   |---|---|
   | 팀원끼리 식사·간식·커피 (회의 없이) | 복리후생비 |
   | 회의하며 먹은 다과·커피, 회의실 대여 | 회의비 |
   | 고객·거래처와 식사, 선물 | 기업업무추진비 |
   | 택시, 기차, 항공, 숙박, 출장 | 여비교통비 |
   | 회사 차 주유·주차·통행료·수리 | 차량유지비 |
   | 휴대폰·인터넷 요금 | 통신비 |
   | 사무용품, 소모품, 작은 장비 | 소모품비 |
   | SaaS 구독, 송금·결제 수수료, 전문가 용역 수수료 | 지급수수료 |
   | 광고, 홍보물 | 광고선전비 |
   | 책, 인쇄, 명함 | 도서인쇄비 |
   | 강의, 세미나, 교육 | 교육훈련비 |
   | 개발·디자인 외주 | 외주용역비 |
   | 맞는 것이 없을 때 | 기타 |

   - 식당·카페처럼 누구와 왜 썼는지에 따라 계정이 갈리는데 말도 없고 3의 제안도 없으면 쓴 사람에게 묻는다: "누구와, 무슨 일로 쓰셨어요?"
   - 식대·회의비면 함께한 내부 사람을 `attendees`(핸들)에 적는다. 회사 밖 사람은 '용도'에 "이름 (회사)"로 적는다.
   - 캘린더는 보지 않는다. 쓴 사람이 캘린더를 연결했으면 봇 코드가 확인 카드에 결제 시각 근처 일정을 보여 주고, 쓴 사람의 [일정대로 채우기]로 용도·함께한 사람을 채운다. 모르는 함께한 사람은 지금처럼 묻고, 짐작해 넣지 않는다.
   - 계정마다 확정에 필요한 칸이 있다. `회의비`는 `attendees`, `기업업무추진비`는 `counterparty`(상대 회사와 사람, 예: "한빛정밀 (박상훈 팀장)"). 없으면 [맞아요]가 나오지 않으니 만들기 전에 묻는다. `python3 scripts/expense_rules.py <파일>`의 `missing`이 남은 칸을 알려 준다.
   - 묻는 것(결제 방법, 용도, 함께한 사람)은 한 번에 묶어 묻는다.
   - `## 용도`: 쓴 사람의 말로 한 줄. 예: "한빛정밀 미팅 뒤 저녁 (박상훈 팀장, 한빛정밀)".
6. **중복 확인**: 이미지 해시는 봇이 준 값을 쓰고, 없으면 `sha256sum <이미지>`. `python3 scripts/index.py` 다음
   `python3 scripts/search.py --sql "SELECT id FROM docs WHERE type = 'expense' AND (json_extract(frontmatter, '$.sha256') = '<해시>' OR (json_extract(frontmatter, '$.approval_no') = '<승인번호>' AND json_extract(frontmatter, '$.card_last4') = '<끝4자리>'))"`
   - 나오면 만들지 않는다. "이미 EXP-…로 기록된 영수증이에요."라고 답하고 끝낸다.
   - 날짜·금액·가맹점이 같은 지출만 있으면 만들되 보고에 "같은 날 같은 금액 EXP-… 있음, 중복인지 확인"을 적는다.
7. **품의 잇기**: `amount`가 `aljal.toml`의 `[approval] threshold` 이상이거나 쓴 사람이 품의를 말했으면 `python3 scripts/search.py "<가맹점이나 품명>" --type approval`로 찾는다. owner가 같고 status가 approved 또는 purchased인 것 중 구매처·품목이 맞는 것이다.
   - 딱 하나면 `approval: APR-…`를 적는다. 둘 이상이면 묻는다.
   - 기준 이상인데 맞는 품의가 없으면 보고에 "품의 없이 기준 이상 지출"을 적는다.
   - 이 지출까지 더한 합계가 승인 금액(`approved_amount`, 없으면 `amount`)의 110%를 넘으면 보고에 "재승인 필요"를 적는다.
   - APR 문서는 고치지 않는다. 지출이 확인되면 봇이 APR의 `expenses`와 상태를 잇는다.
8. **만들기**: `python3 scripts/new.py expense --title "<가맹점> · <무엇>" --owner @<쓴 사람> --date <결제일>`
   - 제목에 금액을 넣지 않는다. 금액은 `amount`에 있고 브리핑이 따로 찍는다. 예: "카페 오후 역삼점 · 팀 회의 커피".
   - 1–7의 값, `match_state: unmatched`, `sha256`, `attachment`를 채운다. `attachment`는 봇이 저장한 경로, 레포 밖 파일이면 `records/expenses/<EXP ID>.<확장자>`로 복사한 경로다.
   - status는 `needs_info` 그대로 둔다.
9. **검증**: `python3 scripts/validate.py records/`. 오류가 없을 때까지 고친다.

## 끝나면 보고

- "EXP-20261205-01 스타벅스 강남R점 12,800원 (2026-12-05, 회의비, 법인카드 4821)을 확인 대기로 기록했어요. 맞으면 [맞아요]를 눌러 주세요."
- 지난 확정 기록(EXP-…)으로 채운 칸. 쓴 사람이 확인 카드에서 고칠 수 있게 무엇을 가져왔는지 적는다
- 이은 품의, 중복 경고, "재승인 필요", "품의 없이 기준 이상 지출", 카드 전체 번호가 보였는지
- 물어본 것과 아직 답을 기다리는 것
