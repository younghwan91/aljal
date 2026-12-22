---
type: project
id: "{{PRJ-NNNN}}"
title: "{{일 한 줄}}"
date: "{{YYYY-MM-DD 시작한 날}}"
owner: "{{@일을 맡긴 사람}}"
status: active
created_by: "{{human|agent}}"
reviewed_by: ""
team: "{{팀 이름}}"
lead: "{{@팀장}}"
appetite_usd: "{{이 일에 쓸 비용, USD}}"
appetite_due: "{{YYYY-MM-DD 기한, 없으면 줄 삭제}}"
thread: "{{Discord 스레드 ID, 봇이 씀. 없으면 줄 삭제}}"
---

<!--
작성 규칙
- 팀 모드(AI 팀)에서는 봇 코드가 만들고 쓴다. 일 하나(사람이 시킨 스레드 하나)에 문서 하나.
- 요청은 맡긴 사람의 말 그대로. 목표와 완료 기준은 처음 맡긴 일에서 나온다.
- 작업 줄은 `- [ ] 할 일 (@담당, ~YYYY-MM-DD)`, 날짜는 없어도 된다. 끝낸 줄은 `[x]`로 바꾸고 끝에 `— 근거`(기록 ID, 초안 경로, 맡긴 일 H번호)를 붙인다.
- 팀 합의에는 되돌릴 수 있고 팀 안에서 끝나는 선택만 적는다. 나머지는 DEC(proposed)로.
- done, dropped는 사람이 reviewed_by에 자기 핸들을 적고 바꾼다.
-->

# {{일 한 줄}}

## 요청

{{맡긴 사람의 원래 말}}

## 목표

{{목표}}

## 완료 기준

{{완료 기준}}

## 팀 합의

## 작업

- [ ] {{할 일}} (@{{담당}}, ~{{YYYY-MM-DD}})

## 결정

## 의견

## 보고
