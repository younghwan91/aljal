---
name: ask-records
description: 회사 기록(회의록, 결정, 업무 지시, 품의, 지출, 입퇴사, 서비스·구성원 목록)을 검색해 질문에 답하고 근거 문서 ID를 붙인다. 기록에 없으면 없다고 말한다. "그거 왜 그렇게 정했지?", "이번 달 식대 얼마 썼어?", "준이 맡은 일 뭐 있어?", "한빛정밀이랑 언제 미팅했지?", "노션 누가 관리해?", "기록 찾아줘" 같은 질문에 쓴다.
license: CC0-1.0
metadata:
  repo: https://github.com/younghwan91/aljal
  policy: records-search (auto), internal-records (auto)
---

# 기록 찾기

## 가드레일

- 읽기만 한다. 답하다가 틀린 기록을 찾아도 고치지 않고 답 끝에 알린다 (`records-search`).
- 기록에 있는 것만 답한다. 일반 지식이나 추측으로 채우지 않는다.
- 답의 사실마다 문서 ID를 붙인다.
- 미팅을 앞두고 상대와의 기록을 모아 달라는 요청("한빛정밀 미팅 준비해줘")은 `skills/meeting-prep/SKILL.md`를 따른다.

## 순서

1. **인덱스**: `python3 scripts/index.py`. 기록에서 `.aljal/index.db`를 다시 만든다. 금방 끝난다.
2. **말 바꾸기**: 질문의 말을 기록의 말로 바꾼다.

   | 질문 | 기록 |
   |---|---|
   | 법카 | `payment_method` corp_card |
   | 식대 | 지출 `category` 복리후생비·회의비·기업업무추진비 |
   | 결재, 품의 | `--type approval` |
   | 할 일, 업무, 숙제 | `--type task` |
   | 왜 정했지 | `--type decision` |
   | 누구 (이름) | INV-PEOPLE의 핸들 |

3. **찾기**
   - 말로 찾기: `python3 scripts/search.py "<핵심 단어>" --type <종류>`. 2글자 이하는 LIKE로 찾아 결과가 느슨하다. 결과가 없으면 비슷한 말로 한두 번 더 찾는다. 많으면 `--json`.
   - 합계·목록·기간: `python3 scripts/search.py --sql "<SELECT …>"`. 읽기 전용 연결이다. 표는 `docs`(id, type, title, date, owner, status, path, frontmatter, body)와 `tasks`, `approvals`, `expenses` 뷰다. frontmatter 값은 `json_extract(frontmatter, '$.<필드>')`로 꺼낸다. 예: 12월 회의비
     `python3 scripts/search.py --sql "SELECT id, date, owner, status, json_extract(frontmatter, '$.amount') AS amount FROM docs WHERE type = 'expense' AND date BETWEEN '2026-12-01' AND '2026-12-31' AND json_extract(frontmatter, '$.category') = '회의비'"`
4. **확인**: 답에 쓸 문서는 `path`의 파일을 직접 열어 읽는다. 검색 결과 한 줄만 보고 답하지 않는다.
5. **답하기**
   - 첫 줄에 답. 다음 줄부터 근거를 `EXP-20261205-01`, `DEC-0003`처럼 ID와 한 줄로.
   - 금액 합계는 확인된 것(`recorded`)과 확인 대기(`needs_info`)를 나눠 쓴다. 업무는 열린 것과 끝난 것을 나눈다.
   - "왜"를 물으면 결정 기록(DEC)의 배경과 이유를 인용한다. 결정 기록 없이 회의록에만 있으면 그렇다고 말한다. 대체된 결정은 최신 결정과 함께 보여 준다.
   - 못 찾으면 "기록에서 찾지 못했어요. 찾아본 말: …"이라고 쓰고 다른 검색어를 제안한다.
6. **검증**: `python3 scripts/validate.py records/`. 오류가 있으면 답 끝에 "기록 N개에 형식 오류가 있어 답에서 빠졌을 수 있어요"를 붙인다.

## 끝나면 보고

답 자체가 보고다. 답, 근거 ID, 찾지 못한 것, 고쳐야 할 것 같은 기록(ID와 이유)을 담는다.
