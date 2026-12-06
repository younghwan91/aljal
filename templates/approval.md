---
type: approval
id: "{{APR-NNNN}}"
title: "{{무엇을 왜 사는지 한 줄}}"
date: "{{YYYY-MM-DD 요청한 날}}"
owner: "{{@요청자}}"
status: draft
created_by: "{{human|agent}}"
reviewed_by: ""
approver: "{{@승인자: python3 scripts/config.py approver 금액}}"
amount: "{{예상 금액, 원, VAT 포함 정수}}"
vendor: "{{구매처, 없으면 줄 삭제}}"
payment_method: "{{corp_card|transfer|personal_card|cash}}"
needed_by: "{{YYYY-MM-DD 필요한 날, 없으면 줄 삭제}}"
decided_by: ""
decided_at: ""
expenses: []
---

<!--
작성 규칙
- 금액이 aljal.toml의 approval.threshold 이상일 때만 품의서를 쓴다. 미만이면 지출(expense)만 기록한다.
- approver는 `python3 scripts/config.py approver <금액>`이 알려 주는 사람. 마음대로 정하지 않는다.
- amount는 원 단위 정수, VAT 포함: 3780000 (O), "3,780,000원" (X).
- 에이전트는 draft로 만든다. 필수 칸이 다 찼고 요청자가 올려 달라고 하면 에이전트가 requested로 바꾸고, 봇이 승인자에게 카드를 보낸다 (skills/approval-request 7단계).
- decided_by, decided_at, reviewed_by는 봇의 버튼 처리기가 [승인]·[반려]를 누른 사람으로 채운다.
  approved/rejected면 decided_by가 필수이고 approver와 같아야 한다 (validate.py). 에이전트는 채우지 않는다.
- approved_amount는 승인자가 금액을 바꿔 승인했을 때만 추가한다. 없으면 amount가 승인 금액이다.
- 영수증이 연결되면 expenses에 EXP ID를 넣고 purchased로 바꾼다. 실제 지출이 승인 금액의 110%를 넘으면 브리핑에 "재승인 필요"로 나온다 (승인·집행·잔액: python3 scripts/spend.py <APR ID>).
- 결제는 사람이 한다. 에이전트는 결제하지 않는다 (policy.yaml: commitments).
-->

# {{무엇을 왜 사는지 한 줄}}

## 목적

<!-- 왜 필요한지, 언제까지 필요한지 1~3문장. -->
{{목적}}

## 품목

<!-- 금액은 원 단위 숫자. 수량 × 단가 = 금액. -->
| 품명 | 수량 | 단가 | 금액 |
|---|---|---|---|
| {{품명}} | {{수량}} | {{단가}} | {{금액}} |

## 첨부

<!-- 견적서, 상품 링크. 없으면 "- 없음". -->
- {{견적서나 링크}}
