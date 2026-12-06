---
type: external-meeting
id: "{{EXT-YYYYMMDD-NN}}"
title: "{{회사명 · 미팅 주제}}"
date: "{{YYYY-MM-DD}}"
owner: "{{@담당자}}"
status: draft
created_by: "{{human|agent}}"
reviewed_by: ""
company: "{{상대 회사}}"
counterparts: ["{{이름 (직함)}}"]
attendees: ["{{@우리 쪽 참석자}}"]
followup_due: "{{YYYY-MM-DD}}"
---

<!--
작성 규칙
- 고객·파트너·투자자와의 미팅에 쓴다. 내부 회의는 meeting.
- 상대 쪽 개인 연락처(전화번호, 개인 메일)는 적지 않는다. 회사 대표 연락 경로만.
- '우리가 약속한 것'은 외부에 한 약속이므로 빠짐없이, 담당과 기한까지 적는다.
- 이 노트를 바탕으로 한 후속 메일은 에이전트가 초안까지만 만든다. 발송은 사람이 한다 (policy.yaml: external-send).
-->

# {{회사명 · 미팅 주제}}

## 목적

{{이번 미팅에서 얻으려던 것}}

## 상대가 원하는 것

<!-- 상대가 말한 문제, 요구, 일정, 예산, 의사결정 구조. 추측은 (추정)으로 표시. -->
- {{요구}}

## 우리가 약속한 것

- [ ] {{약속}} (@{{담당}}, ~{{YYYY-MM-DD}})

## 다음 단계

- [ ] {{후속 조치}} (@{{담당}}, ~{{YYYY-MM-DD}})
