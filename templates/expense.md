---
type: expense
id: "{{EXP-YYYYMMDD-NN}}"
title: "{{가맹점 · 무엇}}"
date: "{{YYYY-MM-DD 결제일}}"
owner: "{{@쓴 사람}}"
status: needs_info
created_by: "{{human|agent}}"
reviewed_by: ""
amount: "{{합계, 원, 정수}}"
vat: "{{부가세, 정수, 없으면 줄 삭제}}"
merchant: "{{가맹점}}"
merchant_biz_no: "{{NNN-NN-NNNNN, 없으면 줄 삭제}}"
counterparty: "{{거래처 회사 (이름 직함), 기업업무추진비가 아니면 줄 삭제}}"
payment_method: "{{corp_card|personal_card|transfer|cash}}"
card_last4: "{{카드 끝 4자리, 없으면 줄 삭제}}"
approval_no: "{{카드 승인번호, 없으면 줄 삭제}}"
invoice_no: "{{세금계산서 승인번호나 인보이스 번호, 없으면 줄 삭제}}"
time: "{{HH:MM 결제 시각, 없으면 줄 삭제}}"
evidence: "{{card_slip|tax_invoice|cash_receipt|invoice|simple|none}}"
category: "{{계정 13개 중 하나}}"
approval: "{{APR-NNNN 연결된 품의, 없으면 줄 삭제}}"
service: "{{INV-SAAS의 서비스 이름, 서비스 인보이스·세금계산서가 아니면 줄 삭제}}"
attendees: ["{{@함께한 사람, 식대·회의비가 아니면 줄 삭제}}"]
attachment: "{{영수증 이미지 경로, 없으면 줄 삭제}}"
sha256: "{{이미지 해시, 없으면 줄 삭제}}"
match_state: unmatched
match_ref: ""
---

<!--
작성 규칙
- `python3 scripts/new.py expense --title "가맹점 · 무엇" --owner @쓴사람 --date 결제일`. 날짜는 결제일이다 (오늘이 아니라).
- 영수증에서 읽은 것만 적는다. 안 보이는 칸은 줄을 지우고, 쓴 사람에게 물어볼 것을 '용도'에 (확인 필요)로 남긴다.
- amount, vat는 원 단위 정수: 54000 (O), "54,000원" (X). card_last4, approval_no는 따옴표로 감싼다 ("0482").
- 카드 번호는 끝 4자리만. 전체 번호, 주민번호는 어디에도 적지 않는다 (policy.yaml: secrets).
- category는 복리후생비, 여비교통비, 기업업무추진비, 회의비, 통신비, 소모품비, 지급수수료, 광고선전비,
  도서인쇄비, 교육훈련비, 차량유지비, 외주용역비, 기타 중 하나. 애매하면 가장 가까운 것을 고르고 '용도'에 (확인 필요).
- 식대·회의비는 attendees에 함께한 사람을 적는다. 회의비는 attendees가 있어야 확정(recorded)할 수 있다.
- 기업업무추진비는 counterparty에 상대 회사와 사람을 적는다 ("한빛정밀 (박상훈 팀장)"). 있어야 확정할 수 있다.
- time은 영수증의 거래일시나 카드 내역의 승인시간(HH:MM, 따옴표). 회사 규칙(aljal.toml [expense_rules])의 심야 사용 경고에 쓴다.
- 품의(APR)를 거친 구매면 approval에 그 ID를 적고, 품의서의 expenses에도 이 ID를 넣는다.
- 에이전트는 needs_info로만 만든다. 쓴 사람이 [맞아요]를 누르면 봇이 recorded로 바꾸고 reviewed_by를 채운다.
- match_state, match_ref는 scripts/match.py가 카드 내역과 대조해 쓴다. 손으로 고치지 않는다. unmatched인데 match_ref가 있으면 쓴 사람이 아니라고 답한 행이다.
- 같은 영수증 이미지(sha256)나 같은 카드 승인(approval_no + card_last4, 카드 끝자리가 없으면 approval_no + 금액 + 날짜)이 이미 있으면 validate.py가 거부한다.
- 세금계산서·서비스 인보이스는 evidence를 tax_invoice·invoice로, 문서의 번호를 invoice_no(따옴표)로 적는다.
  같은 국세청 승인번호, 또는 같은 가맹점의 같은 인보이스 번호가 이미 있으면 validate.py가 거부한다.
- service는 INV-SAAS 목록의 서비스 이름 그대로. 그 서비스 관리자가 owner다. 목록에 없거나 관리자가 여럿이면 묻는다.
- 문서에 있는 것만 적는다. 공제 여부 같은 세무 판단은 적지 않는다.
-->

# {{가맹점 · 무엇}}

## 용도

<!-- 무엇에 썼는지 한두 줄. 누구와, 왜. -->
{{용도}}
