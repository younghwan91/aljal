# 새 버전으로 올리기

회사 레포는 키트의 복사본이라 새 버전이 저절로 들어오지 않습니다. 어느 버전에서 올리든 아래 순서는 같습니다. 봇이 도는 컴퓨터의 회사 레포에서 합니다. 버전마다 바뀐 것과 따로 할 일은 [릴리스 노트](https://github.com/younghwan91/aljal/releases)에 있습니다.

`aljal.toml`, `records/`, `cards/`, `attachments/`, `drafts/`, `deploy/.env`, `.aljal/`은 회사의 것입니다. **절대 덮어쓰지 않습니다.** 새 키트를 통째로 복사하지 말고 아래에 적힌 것만 옮깁니다.

## 1. 봇 멈추기

```bash
cd <회사 레포>
(cd deploy && docker compose stop)
git status --short   # 아무것도 나오지 않아야 합니다. 나오면 먼저 커밋합니다
```

## 2. 그대로 복사할 것

```bash
git clone --depth 1 https://github.com/younghwan91/aljal.git ../aljal-new
cp -R ../aljal-new/{bot,scripts,schemas,templates,skills,examples} .
cp ../aljal-new/deploy/{Dockerfile,.env.example,slack-manifest.yaml} deploy/
```

## 3. 비교하고 옮길 것

회사에서 고쳤을 수 있는 파일입니다. 먼저 고친 적이 있는지 봅니다.

```bash
git log --oneline -- roles policy.yaml AGENTS.md .github deploy/compose.yaml
```

레포를 만든 첫 커밋과 전에 올린 커밋만 나오면 고친 적이 없으니 그대로 복사합니다.

```bash
cp -R ../aljal-new/{roles,policy.yaml,AGENTS.md,.github} .
cp ../aljal-new/deploy/compose.yaml deploy/
```

다른 커밋이 나오면 덮어쓰지 말고 `git diff --no-index roles ../aljal-new/roles`처럼 하나씩 비교해 새 내용만 옮깁니다. `roles/`의 새 도구를 옮기지 않으면 직원이 새 팀 기능을 쓰지 못합니다. v0.3.x에서 올릴 때는 팀 사이 요청, 협의, 보고가 그렇습니다.

## 4. 다시 띄우기

```bash
python3 scripts/validate.py && python3 scripts/config.py org   # 둘 다 ok여야 합니다
git add -A && git commit -m "chore: upgrade aljal"
cd deploy
docker compose up -d --build --force-recreate
docker compose logs -f bot
```

로그에 `aljal … bot up`이 보이고 DM으로 `내 할 일`을 보냈을 때 답이 오면 끝난 것입니다. `../aljal-new`는 지워도 됩니다.

## 되돌리기

새 버전이 이상하면 올린 커밋만 되돌립니다. 그동안 쌓인 기록은 그대로 남습니다.

```bash
cd <회사 레포>
(cd deploy && docker compose stop)
git log --oneline -3 -- bot   # 맨 위가 올린 커밋입니다
git revert --no-edit <올린 커밋>
cd deploy && docker compose up -d --build --force-recreate
```
