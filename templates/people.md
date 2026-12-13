---
type: people
id: INV-PEOPLE
title: 구성원 목록
date: "{{YYYY-MM-DD 마지막 갱신일}}"
owner: "{{@관리 책임자}}"
status: active
created_by: "{{human|agent}}"
reviewed_by: ""
---

<!--
작성 규칙
- 회사에 하나만 둔다. 입사가 정해지거나 퇴사하면 같은 날 고친다.
- '부르는 이름'은 회의에서 실제로 부르는 이름들. 녹취의 "민지:", "준 님"을 핸들로 바꿀 때 에이전트가 이 칸을 본다. 여러 개면 쉼표로.
- 연락처, 주소, 급여는 적지 않는다. 이 목록의 목적(녹취 이름을 핸들로 바꾸기)에 필요 없다. 주민등록번호 같은 고유식별정보는 어디에도 적지 않는다 (policy.yaml: secrets).
- 'Slack ID'는 Slack 프로필 > 더보기 > 멤버 ID 복사로 얻는 U로 시작하는 값. 봇이 이 열로 핸들과 Slack 사용자를 잇는다.
  아직 Slack 계정이 없으면 비워 둔다.
- 'Discord ID'는 Discord 사용자 설정 > 고급 > 개발자 모드를 켠 뒤 이름 우클릭 > 사용자 ID 복사로 얻는 17~20자리 숫자.
  봇을 Discord로 쓸 때(MESSENGER=discord) 이 열을 본다. Discord를 안 쓰면 비워 둔다.
- 'Telegram ID'는 Telegram 사용자 ID(숫자). @username이 아니다. 그 사람이 봇에게 `/start`를 보내면 봇이 답장에 알려 준다.
  봇을 Telegram으로 쓸 때(MESSENGER에 telegram) 이 열을 본다. 안 쓰면 비워 둔다.
- 'KakaoWork ID'는 카카오워크 사용자 ID(숫자). 이메일이 아니다. 관리자가 `python -m bot.kakaowork_adapter find-id <가입 이메일>`로 찾는다.
  봇을 카카오워크로 쓸 때(MESSENGER에 kakaowork) 이 열을 본다. 카카오워크는 알림·승인만 받는다. 안 쓰면 비워 둔다.
- 'Teams ID'는 Teams 사용자 ID(`29:`로 시작). Entra 개체 ID나 메일 주소가 아니다. 그 사람이 봇과의 1:1 채팅에 `/id`를 보내거나 앱을 설치하면 봇이 알려 준다.
  봇을 Teams로 쓸 때(MESSENGER에 teams) 이 열을 본다. 안 쓰면 비워 둔다.
- 'NAVER WORKS ID'는 NAVER WORKS 구성원의 userId(8-4-4-4-12 형식, 예: c72af563-0f21-4736-11e4-045237113344). 메일 주소가 아니다.
  그 사람이 봇에게 `/id`를 보내면 봇이 답장에 알려 준다. 봇을 NAVER WORKS로 쓸 때(MESSENGER에 naverworks) 이 열을 본다. 안 쓰면 비워 둔다.
- 메신저를 여럿 쓰면(MESSENGER=slack,telegram) 봇은 DM·카드·브리핑을 MESSENGER 순서로 ID가 있는 첫 메신저로 보낸다.
- 퇴사자 행은 지우지 않고 상태를 "퇴사 YYYY-MM-DD"로 바꾼다. 옛 문서의 핸들을 읽을 때 필요하다.
-->

# 구성원 목록

## 목록

| 핸들 | 이름 | 부르는 이름 | 역할 | 입사일 | 상태 | Slack ID | Discord ID | Telegram ID | KakaoWork ID | Teams ID | NAVER WORKS ID |
|---|---|---|---|---|---|---|---|---|---|---|---|
| {{@핸들}} | {{실명}} | {{민지, 민지 님, 대표님}} | {{역할}} | {{YYYY-MM-DD}} | {{재직/입사 예정/휴직/퇴사 YYYY-MM-DD}} | {{U로 시작하는 멤버 ID, 모르면 비움}} | {{17~20자리 숫자, 모르면 비움}} | {{숫자 사용자 ID, 모르면 비움}} | {{숫자 사용자 ID, 모르면 비움}} | {{29:로 시작하는 Teams 사용자 ID, 모르면 비움}} | {{8-4-4-4-12 형식 userId, 모르면 비움}} |
