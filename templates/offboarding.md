---
type: offboarding
id: "{{OFF-YYYYMMDD-handle}}"
title: "{{@퇴사자}} 오프보딩"
date: "{{YYYY-MM-DD}}"
owner: "{{@오프보딩 책임자}}"
status: open
created_by: "{{human|agent}}"
reviewed_by: ""
person: "{{@퇴사자}}"
last_day: "{{YYYY-MM-DD}}"
---

<!--
작성 규칙
- `python3 scripts/new.py offboarding --title "@핸들 오프보딩" --owner @책임자 --handle 핸들 --date 마지막근무일`
- 계정 목록은 inventory/INV-SAAS.md의 '사용자' 칸에서 이 사람이 있는 줄을 모두 옮겨 온다.
- 계정 삭제·권한 회수는 되돌리기 어렵다. 에이전트는 목록과 순서만 만들고 실행은 관리자가 한다 (policy.yaml: account-change).
- 공유 비밀번호를 이 사람이 알았다면 전부 바꾼다.
- 퇴직 사유, 평가, 건강·가족 사정은 이 문서에 적지 않는다 (policy.yaml: internal-records).
-->

# {{@퇴사자}} 오프보딩

## 인수인계

- [ ] 진행 중인 일 목록과 담당 이전
- [ ] 이 사람이 owner인 문서의 owner 변경
- [ ] 외부 연락처(고객, 파트너)에 담당 변경 안내

## 계정 회수

- [ ] 회사 메일: 정지 후 전달 설정, 데이터 보관
- [ ] 메신저, 문서, 업무 트래커
- [ ] 코드 저장소, 클라우드 콘솔
- [ ] 비밀번호 관리자 (공유 볼트 접근 회수)
- [ ] INV-SAAS의 나머지 서비스

## 권한과 자산 이전

- [ ] 관리자 권한이 있던 서비스의 관리자 변경
- [ ] 이 사람이 알던 공유 비밀번호 교체
- [ ] 개인 명의로 결제하던 서비스 확인
- [ ] INV-PEOPLE 상태를 "퇴사 YYYY-MM-DD"로 변경

## 장비와 자료 반납

- [ ] 노트북, 출입카드 반납
- [ ] 회사 자료 개인 기기에서 삭제 확인
