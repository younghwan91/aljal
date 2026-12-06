---
type: onboarding
id: "{{ONB-YYYYMMDD-handle}}"
title: "{{@입사자}} 온보딩"
date: "{{YYYY-MM-DD}}"
owner: "{{@온보딩 책임자}}"
status: open
created_by: "{{human|agent}}"
reviewed_by: ""
person: "{{@입사자}}"
start_date: "{{YYYY-MM-DD}}"
buddy: "{{@버디}}"
---

<!--
작성 규칙
- `python3 scripts/new.py onboarding --title "@핸들 온보딩" --owner @책임자 --handle 핸들 --date 입사일`
- 항목은 - [ ] 체크박스. 끝난 항목은 [x]. 회사에 맞지 않는 항목은 지운다.
- 계정 생성과 권한 부여는 에이전트가 목록만 만든다. 실제 생성은 관리자가 한다 (policy.yaml: account-change).
- 계정을 만들면 inventory/INV-SAAS.md의 '사용자' 칸도 고친다.
-->

# {{@입사자}} 온보딩

## 입사 전

- [ ] 입사 서류 서명 (계약서, 비밀유지 동의서)
- [ ] INV-PEOPLE에 핸들과 부르는 이름 추가
- [ ] 회사 메일 계정 생성, 2단계 인증은 첫날 본인이 설정
- [ ] 메신저, 문서, 업무 트래커 초대
- [ ] 비밀번호 관리자 계정 생성
- [ ] 장비 준비 (노트북, 모니터)

## 첫날

- [ ] 버디 소개, 점심
- [ ] 2단계 인증과 디스크 암호화 설정
- [ ] 최근 결정 기록 5개 읽기 (records/decisions/)
- [ ] 첫 주 목표 합의

## 첫 주

- [ ] 개발 환경 또는 업무 도구 세팅 완료
- [ ] 작은 작업 하나 끝내기

## 첫 달

- [ ] 첫 달 돌아보기 (책임자와 30분)
- [ ] 온보딩 문서에서 틀리거나 빠진 것 고치기 (PR)
