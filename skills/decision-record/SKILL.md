---
name: decision-record
description: 회의·메신저에서 나온 결정을 aljalttak 결정 기록(DEC)으로 남기고, 결정을 바꿀 때는 기존 기록을 고치지 않고 새 기록으로 잇는다. "결정 기록 남겨줘", "이거 결정으로 남겨", "ADR 써줘", "예전 결정 바꾸자" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljalttak
  policy: internal-records (auto), review-before-final (approve)
---

# 결정 기록

## 가드레일

- 에이전트는 `proposed`로만 만든다. `accepted`는 결정한 사람이 `reviewed_by`를 채우고 바꾼다 (`review-before-final`).
- 이미 accepted인 결정의 본문을 고치지 않는다. 바꾸려면 새 결정을 만든다.

## 결정 기록인지 판단

기준: 나중에 "왜?"라는 질문이 나올 것, 돈·고객·채용·계약·보안, 도구 선택, 규칙 변경. 해당하지 않으면 기록하지 않아도 된다고 말한다.

## 새 결정

1. 레포 확인 (`policy.yaml`, `scripts/validate.py`).
2. `records/decisions/`에서 같은 주제의 기존 결정을 찾는다. 있으면 "결정 바꾸기"로 간다.
3. `python3 scripts/new.py decision --title "<결정 한 문장>" --owner @<책임자> --date <결정한 날>`
   - DEC ID에는 날짜가 없지만 `date`는 결정한 날이다. 회의에서 나왔으면 회의일, 메신저면 그 메시지 날짜. 오늘 날짜가 아니다.
   - 책임자가 원자료에 없으면 그 안을 낸 사람이 분명할 때 그 사람, 아니면 회의 진행자(회의록 owner)로 둔다. 보고에 "책임자 @x (확인 필요)"로 적는다.
4. 채우기
   - 제목은 결정 그 자체 ("~한다").
   - 선택지는 최소 2개. 대화에 하나만 나왔으면 "바꾸지 않는다(현행 유지)"를 두 번째 선택지로 둔다.
   - 장점·단점과 버린 이유는 원자료에 나온 것만. 없으면 "(논의되지 않음)". 지어내지 않는다.
   - `source`에 출처 문서 ID. 메신저처럼 문서가 없으면 줄을 지우고 '배경'에 출처를 적는다.
   - `review_by`는 원자료에 다시 볼 시점이 있을 때만 적는다. 다시 볼 만하다고 판단되면 날짜 제안은 보고에만 쓴다.
5. `python3 scripts/validate.py records/`

## 결정 바꾸기

기존 문서는 고치지 않는다. 새 결정을 만들고 '배경'에 무엇이 달라져서 바꾸는지 쓴다.

- **통째로 바꿀 때**: `supersedes: DEC-xxxx`. 보고에 "DEC-xxxx의 status를 superseded로, superseded_by를 새 ID로 바꿔 주세요"를 넣는다.
- **일부만 바꿀 때**: `amends: [DEC-xxxx]`. 기존 결정은 accepted로 남는다. '결정'에 "DEC-xxxx 중 ~ 부분을 ~로 바꾼다"를 쓴다.
- 어느 쪽인지 애매하면 `amends`를 쓰고 보고에 적는다. 남아 있는 규칙을 잘못 무효로 만드는 것보다 안전하다.

## 끝나면 보고

만든 ID, 확인이 필요한 부분(원자료에 없어 정해 둔 책임자 포함), 사람이 바꿔야 할 status.
