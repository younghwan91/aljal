---
type: task
id: "{{TASK-NNNN}}"
title: "{{할 일 한 줄}}"
date: "{{YYYY-MM-DD 지시한 날}}"
owner: "{{@담당자}}"
status: proposed
created_by: "{{human|agent}}"
reviewed_by: ""
requested_by: "{{@지시한 사람}}"
due: "{{YYYY-MM-DD}}"
due_text: "{{원문 기한 표현, 없으면 줄 삭제}}"
source: "{{MTG-.../EXT-.../APR-... 또는 slack/discord/telegram/teams/kakaowork/naverworks}}"
quote: "{{근거 발화·메시지 원문, 없으면 줄 삭제}}"
---

<!--
작성 규칙
- `python3 scripts/new.py task --title "할 일" --owner @담당자 --date 지시한날`로 만든다. 할 일 하나에 문서 하나.
- 제목은 동사로 끝나는 한 줄: "견적 양식을 좌석제로 수정" (O), "견적" (X).
- owner는 담당자 1명. 여러 명이면 나눠서 문서를 여러 개 만든다.
- due는 YYYY-MM-DD (KST). "금요일까지"처럼 말했으면 날짜로 바꾸고 원문은 due_text에 남긴다.
  날짜를 확신할 수 없으면 제목 끝에 (확인 필요)를 붙인다. 기한이 아예 없으면 만들지 말고 물어본다.
- source는 이 일이 나온 문서 ID. Slack 메시지에서 나왔으면 slack, Discord 메시지면 discord, Telegram 메시지면 telegram, Teams 메시지면 teams, 카카오워크 양식이면 kakaowork, NAVER WORKS 메시지면 naverworks, 그 메시지 원문은 quote에.
- 에이전트는 proposed로만 만든다. 담당자가 [수락]을 누르면 open, 시작하면 doing, 끝나면 done.
- blocked로 바꿀 땐 blocked_reason이 필수다 (validate.py). 풀리면 open이나 doing으로 되돌린다.
- done_at(완료일), blocked_reason, slack_ts는 봇이나 사람이 상태를 바꿀 때 추가한다.
- 확정 상태(done, dropped)와 reviewed_by는 봇의 버튼 처리기가 누른 사람으로 채운다. 에이전트는 바꾸지 않는다.
- 기한(due)이나 담당(owner)을 바꾸면 본문 맨 끝 `## 변경 기록`에 한 줄을 더한다 (없으면 섹션을 만든다):
  `- YYYY-MM-DD HH:MM @바꾼사람: 기한 2026-12-11 → 2026-12-12 (하루 미루기)`. 봇 버튼은 자동으로 적는다.
-->

# {{할 일 한 줄}}

## 할 일

<!-- 무엇을 하는지 1~3줄. 원자료에 있는 것만. -->
{{할 일}}

## 완료 기준

<!-- 끝났다고 말할 수 있는 상태. 원자료에 없으면 할 일에서 바로 나오는 결과 한 줄 끝에 "(확인 필요)" (skills/task 6단계). -->
- {{완료 기준}}
