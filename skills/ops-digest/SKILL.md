---
name: ops-digest
description: aljalttak 기록 전체를 훑어 오늘 사람이 챙길 것(기한 지난 액션아이템, 검토 대기 초안, 다시 볼 결정, 외부 후속 연락, 서비스 갱신)을 요약한다. 매일 아침이나 주간 회의 전에 돌린다. "오늘 챙길 거", "운영 현황", "밀린 거 뭐 있어", "다이제스트", "daily digest" 같은 요청이나 예약 실행에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljalttak
  policy: internal-records (auto), internal-notify (auto), commitments (approve)
---

# 운영 다이제스트

## 가드레일

- 읽기만 한다. 문서를 고치지 않는다.
- 결과를 팀 내부 채널에 올리는 것은 `internal-notify`(auto). 외부로 보내지 않는다.
- 기한 지난 항목의 기한을 에이전트가 바꾸지 않는다. 담당자에게 물어보라고만 쓴다.

## 순서

1. `python3 scripts/validate.py records/` — 오류가 있으면 다이제스트 맨 위에 "기록 오류 N개"와 파일을 적는다.
2. `python3 scripts/report.py records/` (한 사람용이면 `--owner @<핸들>`).
3. 결과를 그대로 붙이지 말고 다시 정리한다.
   - 맨 위 세 줄: 가장 급한 것. 순서는 기한 지난 외부 약속 > 기한 지난 액션아이템 > 검토 대기. 회사 밖 사람에게 한 약속이 먼저다.
   - 사람별로 묶는다: "@jun: 기한 지난 2, 검토 대기 1".
   - 챙길 것이 없으면 한 줄로 끝낸다.
4. 예약 실행이면 팀 채널에 올리고(가능한 경우), 아니면 답변으로 보여준다.

## 매주 월요일에는 추가로

report.py가 월요일에는 관리자가 한 명뿐인 서비스를 함께 보여 준다. 그 밖에:

- 지난주 accepted 된 결정 목록 (`records/decisions/`에서 date가 지난주인 것)
