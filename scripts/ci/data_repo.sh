#!/usr/bin/env bash
# 비공개 데이터 저장소(lecturerecord-data)를 GitHub Actions 에서 다루는 도우미.
#
# 코드 저장소는 공개, 데이터(노트·전사본·강의 목록·캘린더·녹음)는 비공개 저장소에 있습니다.
# 스크립트는 예전처럼 notes/, transcripts/, docs/data/, docs/calendar.ics, recordings/ 를 그대로 쓰고,
# 이 도우미가 그 자리에 비공개 저장소 폴더를 연결(bind mount)해 줍니다.
#
# 사용법
#   scripts/ci/data_repo.sh setup                 # 비공개 저장소 받기 + 폴더 연결 (DATA_REPO_TOKEN 필요)
#   scripts/ci/data_repo.sh run <이름> -- <명령…>  # 명령 출력은 비공개 저장소 logs/ 에만, 공개 로그엔 요약만
#   scripts/ci/data_repo.sh commit "<메시지>"     # 비공개 저장소에 커밋·push (재시도 3번)
#
# 공개 저장소의 Actions 로그는 누구나 볼 수 있어서, 강의 제목·할 일 같은 내용이 찍히지 않게 합니다.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${DATA_REPO_DIR:-$ROOT/_data}"
DATA_REPO_SLUG="${DATA_REPO_SLUG:-dacn3411-cpu/lecturerecord-data}"
# 비공개 저장소 안의 경로들 (코드 저장소의 같은 경로에 연결)
DIRS=(notes transcripts recordings docs/data)
FILES=(docs/calendar.ics)

cmd="${1:-}"
shift || true

case "$cmd" in
  setup)
    if [ -z "${DATA_REPO_TOKEN:-}" ]; then
      echo "[ERROR] DATA_REPO_TOKEN 비밀값이 없습니다. Settings → Secrets and variables → Actions 에 등록해 주세요."
      exit 1
    fi
    if [ ! -d "$DATA_DIR/.git" ]; then
      git clone --quiet --depth 5 "https://x-access-token:${DATA_REPO_TOKEN}@github.com/${DATA_REPO_SLUG}.git" "$DATA_DIR"
    fi
    git -C "$DATA_DIR" config user.name "Lecture AI Bot"
    git -C "$DATA_DIR" config user.email "actions@github.com"
    for d in "${DIRS[@]}"; do
      mkdir -p "$DATA_DIR/$d" "$ROOT/$d"
      if ! mountpoint -q "$ROOT/$d"; then sudo mount --bind "$DATA_DIR/$d" "$ROOT/$d"; fi
    done
    for f in "${FILES[@]}"; do
      mkdir -p "$(dirname "$DATA_DIR/$f")" "$(dirname "$ROOT/$f")"
      touch "$DATA_DIR/$f" "$ROOT/$f"
      if ! mountpoint -q "$ROOT/$f"; then sudo mount --bind "$DATA_DIR/$f" "$ROOT/$f"; fi
    done
    if [ -n "${GITHUB_ENV:-}" ]; then echo "DATA_REPO_DIR=$DATA_DIR" >> "$GITHUB_ENV"; fi
    echo "[INFO] 비공개 데이터 저장소 연결 완료"
    ;;

  run)
    name="${1:?이름이 필요합니다}"
    shift
    [ "${1:-}" = "--" ] && shift
    log_dir="$DATA_DIR/logs/$name"
    mkdir -p "$log_dir"
    log="$log_dir/$(date -u +%Y-%m-%dT%H%M%SZ).log"
    set +e
    "$@" > "$log" 2>&1
    code=$?
    set -e
    ok=$(grep -c '\[SUCCESS\]' "$log" || true)
    warn=$(grep -c '\[WARN' "$log" || true)
    err=$(grep -c '\[ERROR\]' "$log" || true)
    echo "[INFO] ${name}: 종료 코드 ${code} · 성공 ${ok} · 경고 ${warn} · 오류 ${err} (자세한 로그는 비공개 저장소 logs/${name}/)"
    # 오래된 로그는 최근 60개만 남김
    ls -1t "$log_dir"/*.log 2>/dev/null | tail -n +61 | xargs -r rm -f
    exit "$code"
    ;;

  commit)
    msg="${1:-🤖 Auto-update data [skip ci]}"
    cd "$DATA_DIR"
    # 녹음 원본(recordings/)은 커밋하지 않습니다 (예전과 같음)
    for p in notes transcripts docs logs; do
      if [ -e "$p" ]; then git add -A -- "$p"; fi
    done
    if git diff --staged --quiet; then
      echo "[INFO] 커밋할 변경 없음"
      exit 0
    fi
    git commit --quiet -m "$msg"
    for i in 1 2 3; do
      if git pull --quiet --rebase -X ours origin main && git push --quiet origin HEAD:main; then
        echo "[SUCCESS] 비공개 데이터 저장소에 저장"
        exit 0
      fi
      echo "[WARN] push 재시도 $i"
      sleep 3
    done
    echo "[ERROR] 비공개 데이터 저장소 push 실패"
    exit 1
    ;;

  *)
    echo "사용법: $0 setup | run <이름> -- <명령…> | commit \"<메시지>\""
    exit 2
    ;;
esac
