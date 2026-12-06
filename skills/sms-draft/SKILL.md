---
name: sms-draft
description: 고객·거래처에 보낼 문자(SMS·LMS)나 카카오 알림톡 문안 초안을 근거 기록을 바탕으로 drafts/<근거 ID>-sms.md 에 쓰고 글자 수와 바이트 수를 적는다. 보내지 않는다. "문자 초안 써줘", "고객한테 문자 보낼 거 써줘", "알림톡 문구", "안내 문자", "SMS draft" 같은 요청에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljalttak
  policy: external-send (draft), commitments (approve), records-search (auto)
---

# 문자·알림톡 초안

## 가드레일

- 초안 파일까지만 쓴다. 문자·알림톡은 사람이 발송 도구에서 보낸다 (`external-send`).
- 가격, 할인, 일정 확정처럼 회사가 약속하게 되는 문장은 기록에 결정(DEC)이나 승인된 품의(APR)가 있을 때만 쓴다. 없으면 `(확인 필요)`를 붙이고 보고에 적는다 (`commitments`).
- 받는 사람 번호는 원자료에 있을 때만 쓴다. 없으면 이름만 쓴다 (`external-send`).

## 순서

1. **근거 찾기**: 문자가 어느 기록에서 나왔는지 정한다. 모르면 `python3 scripts/index.py` 다음 `python3 scripts/search.py "<상대나 주제>"`. 근거 기록이 없으면 `source: slack`, 파일 이름은 `drafts/slack-YYYYMMDD-<짧은 영문 이름>-sms.md`.
2. **종류 고르기**
   - SMS: 90바이트까지. 한글은 한 글자 2바이트, 영문·숫자·공백·줄바꿈은 1바이트라서 한글로 약 45자다.
   - LMS: 90바이트를 넘으면 LMS다. 2,000바이트까지. 짧게 줄여 SMS로 보낼 수 있으면 줄이는 쪽을 먼저 제안한다.
   - 알림톡: 카카오에 등록하고 검수를 통과한 템플릿만 보낼 수 있다. 정보성 안내(예약 확인, 일정 안내, 결제 완료)만 되고 1,000자까지다. 등록된 템플릿이 있으면 그 문구에 값만 채우고, 없으면 템플릿 신청용 문안으로 쓰고 바뀌는 값은 `#{이름}`처럼 변수로 둔다.
3. **쓰기**: `drafts/<근거 ID>-sms.md`. 같은 이름이 있으면 `-2`, `-3`을 붙인다.

   ```markdown
   ---
   source: TASK-0012
   to: "박상훈 팀장 (한빛정밀)"
   channel: sms
   length: "57자 / 86바이트 (SMS)"
   status: draft
   ---

   [회사명] 박상훈 팀장님, 12/15(화) 14시 PoC 시작 미팅은 본사 3층 회의실에서 진행합니다.
   ```

   - `channel`은 sms, lms, alimtalk 중 하나. 알림톡이면 `template: "<등록된 템플릿 이름>"` 또는 `template: "신규 (검수 필요)"`를 더한다.
   - 첫머리에 `[회사명]`을 붙인다. 이모지와 특수 기호는 쓰지 않는다. 문자에서 깨진다.
   - 홍보·할인 안내처럼 광고성 내용이면 보고에 "광고성 문자 규칙 확인 필요"를 적는다.
4. **길이 재기**: 본문을 쓴 뒤 센다. 이모지가 있으면 오류가 난다.
   `python3 -c 'import sys; b = open(sys.argv[1], encoding="utf-8").read().split("\n---\n", 1)[1].strip(); print(len(b), "자", len(b.encode("cp949")), "바이트")' drafts/<파일>`
   셀 수 없는 환경이면 위 규칙(한글 2바이트, 나머지 1바이트)으로 직접 센다. 결과를 `length`에 적고 종류(SMS·LMS)가 맞는지 다시 본다.
5. **검증**: `python3 scripts/validate.py records/`. 초안은 검사 대상이 아니지만 근거 기록을 건드리지 않았는지 확인한다.

## 끝나면 보고

- 초안 경로, 종류(SMS·LMS·알림톡), 글자 수·바이트 수
- 알림톡이면 "등록·검수된 템플릿만 보낼 수 있어요"와 템플릿 상태
- `(확인 필요)`, 보내기 전에 승인이 필요한 문장, 광고성 여부
- "읽고 고친 뒤 직접 보내 주세요."
