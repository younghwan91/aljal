---
name: task
description: 채팅 한 줄이나 회의에서 나온 "누가 언제까지 무엇을" 하라는 지시를 aljal 업무 지시(TASK)로 등록한다. 담당자는 구성원 목록(INV-PEOPLE)으로 찾고 "금요일까지" 같은 말은 KST 날짜로 바꾼다. "준한테 금요일까지 견적서 보내라고 해줘", "이거 할 일로 등록해", "업무 지시", "태스크 만들어줘", "내가 내일까지 할게", "기한 미뤄줘" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljal
  policy: internal-records (auto), review-before-final (approve)
---

# 업무 지시

## 가드레일

- TASK는 `proposed`로만 만든다. 수락(open)은 담당자가, 완료(done)·취소(dropped)는 사람이 버튼으로 한다 (`review-before-final`). 에이전트는 `done_at`, `reviewed_by`를 쓰지 않는다.
- 담당자를 추측하지 않는다. INV-PEOPLE에 없는 이름이면 묻는다 (`internal-records`).

## 순서

1. **업무인지 보기**: 한 사람이 특정한 일을 하기로 했거나 하라고 들은 것만 TASK다. 의견, 질문, "언제 밥 한번" 같은 말은 아니다. 애매하면 "업무 지시로 등록할까요?"라고 묻는다.
2. **사람 찾기**: `records/inventory/INV-PEOPLE.md`의 '부르는 이름' 칸으로 핸들을 찾는다.
   - `owner`: 할 사람 한 명. 여럿이 나오면 누가 맡는지 묻는다. 회사 밖 사람이면 TASK를 만들지 않고 보고에 적는다.
   - `requested_by`: 시킨 사람. Slack이면 메시지를 쓴 사람, 회의면 말한 사람. "내가 할게"처럼 스스로 맡으면 owner와 같다.
3. **기준일**: 채팅이면 메시지를 쓴 날(KST), 회의면 회의일이다. 오늘은 `TZ=Asia/Seoul date +%F`로 확인한다. 서버 시간대를 믿지 않는다.
4. **기한**: 원문 표현을 `due_text`에 그대로 두고 아래 표로 `due`를 정한다. 주는 월요일에 시작한다.

   | 말 | due |
   |---|---|
   | 오늘 (중), 오늘 6시까지 | 기준일 |
   | 내일 | 기준일 + 1일 |
   | 모레 | 기준일 + 2일 |
   | N일 안에, N일 뒤 | 기준일 + N일 |
   | X요일까지 | 기준일 또는 그 뒤로 가장 가까운 그 요일 (기준일이 그 요일이면 기준일) |
   | 이번 주 X요일 | 이번 주 그 요일 |
   | 이번 주 (안) | 이번 주 금요일 |
   | 다음 주 | 다음 주 금요일 |
   | 다음 주 X요일 | 다음 주 그 요일 |
   | 15일까지, 12/15까지 | 그 날짜. 연·월이 없으면 기준일 뒤로 가장 가까운 그 날 |
   | 이번 달, 월말 | 그 달 말일 |
   | 연말 (전) | 12월 31일 |

   - 시각은 `due`에 넣지 않고 `due_text`에 남긴다.
   - 표에 없는 말("빨리", "ASAP", "다음에", "주말")이거나 기한이 없으면 시킨 사람에게 묻는다. 결과가 기준일보다 앞이어도 묻는다.
5. **중복 확인**: `python3 scripts/index.py` 다음 `python3 scripts/search.py "<핵심 단어>" --type task`. 같은 담당의 열린 TASK(proposed, open, doing, blocked)가 같은 일이면 새로 만들지 않고 그 ID를 알린다.
6. **만들기**: `python3 scripts/new.py task --title "<할 일, '~하기'로 끝나게>" --owner @<담당> --date <기준일>`
   - `requested_by`, `due`, `due_text`, `source`(회의에서 나왔으면 회의 ID, 메신저 한마디면 `slack` 또는 `discord`), `quote`(근거 발화 원문 한 줄)를 채운다. `slack_ts`는 봇이 채운다.
   - `## 할 일`: 무엇을, 누구에게, 어디에. 원문에 있는 것만 쓴다.
   - `## 완료 기준`: 원문에 있으면 그대로. 없으면 할 일에서 바로 나오는 결과 한 줄 끝에 `(확인 필요)`를 붙인다. 예: "한빛정밀에 견적서 메일 발송 (확인 필요)".
7. **검증**: `python3 scripts/validate.py records/`. 오류가 없을 때까지 고친다.

## 이미 있는 TASK 바꾸기

- 담당자가 막혔다고 하면 `status: blocked`와 `blocked_reason`을 쓴다. 풀렸다고 하면 전 상태(open 또는 doing)로 돌린다.
- 기한은 시킨 사람이 동의했을 때만 `due`와 `due_text`를 고친다.
- "끝났어", "없던 일로 하자"는 상태를 바꾸지 않는다. Slack·Discord 카드의 [완료]·[취소] 버튼을 누르게 안내한다. 봇 없이 쓰면 사람이 `reviewed_by`에 자기 핸들을 적고 status를 바꾼다.
- 바꾼 뒤에도 `python3 scripts/validate.py records/`.

## 끝나면 보고

- 만든 TASK 한 줄씩: "TASK-0007 @jun 견적서 보내기, 기한 2026-12-11(금) ← '금요일까지'"
- 물어본 것, `(확인 필요)`를 붙인 곳, 중복이라 만들지 않은 것
- "담당자가 수락하면 open이 됩니다."
