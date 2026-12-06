---
type: meeting
id: "{{MTG-YYYYMMDD-NN}}"
title: "{{회의 제목}}"
date: "{{YYYY-MM-DD}}"
owner: "{{@진행자}}"
status: draft
created_by: "{{human|agent}}"
reviewed_by: ""
attendees: ["{{@참석자}}"]
decisions: []
tasks: []
---

<!--
작성 규칙 (에이전트와 사람 모두)
- 새 회의록은 `python3 scripts/new.py meeting --title "..." --owner @진행자`로 만든다.
- 녹취나 메모에 없는 내용은 쓰지 않는다. 불확실하면 문장 끝에 (확인 필요)를 붙인다.
- 결정이 나왔으면 decision 문서를 따로 만들고 그 ID를 frontmatter decisions와 '결정사항'에 적는다.
- 액션아이템마다 task 문서를 만들고 그 ID를 frontmatter tasks에 적는다. 추적은 TASK 문서로 하고,
  '액션아이템' 줄은 사람이 읽는 사본이다. tasks가 있으면 브리핑은 이 줄을 따로 세지 않는다.
- 에이전트는 status를 final로 바꾸지 않는다. 사람이 읽고 reviewed_by를 채운 뒤 바꾼다.
-->

# {{회의 제목}}

## 목적

<!-- 이 회의가 끝나면 무엇이 정해져 있어야 하는지 한 문장. -->
{{목적}}

## 안건

1. {{안건}}

## 논의

<!-- 안건별로 나온 의견과 근거를 짧게. 발언자를 적을 땐 @핸들. 잡담과 반복은 뺀다. -->
### {{안건}}

- {{요점}}

## 결정사항

<!-- 결정마다 한 줄: "DEC-0000: 결정 한 문장". 결정이 없으면 "- 없음". -->
- {{DEC-0000: 결정 한 문장}}

## 액션아이템

<!-- 형식 고정: - [ ] 할 일 (@담당, ~YYYY-MM-DD). 담당자와 기한이 없으면 회의에서 정하지 못한 것이므로 '논의'에 (미정)으로 남긴다. -->
- [ ] {{할 일}} (@{{담당}}, ~{{YYYY-MM-DD}})
