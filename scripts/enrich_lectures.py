#!/usr/bin/env python3
"""
이미 처리된 강의에 '강의 전체 정리' 노트와 길고 자세한 '심화 아티클'을 채워 넣는 배치 스크립트.

- `docs/data/lectures.json`의 각 강의에서 `transcript_path`(전체 전사본)를 읽어
  Gemini(텍스트 전용 호출)로 강의 전체 내용을 순서대로 담은 정리 노트를 만듭니다.
- 결과는 `docs/data/fullnotes/<강의 id>.md`, `docs/data/articles/<강의 id>.json`에 저장하고,
  웹 앱이 강의 개요에서 불러옵니다.
  lectures.json 자체는 바꾸지 않으므로 다른 봇 커밋과 충돌하지 않습니다.
- 이미 파일이 있는 강의는 건너뛰므로 중단 후 다시 실행해도 이어서 처리합니다.
- 5개마다 중간 커밋·push 합니다.

환경변수:
    GEMINI_API_KEY   (필수)
    COURSE_FILTER    특정 과목만 (부분 일치)
    MAX_FILES        최대 처리 개수 (0 = 전체)
    FORCE_REGENERATE true 면 이미 있는 노트도 다시 생성
    ENRICH_MODE      notes(전체 정리) / articles(심화 아티클) / all(둘 다, 기본값)
"""

import os
import subprocess
import sys
import time
from pathlib import Path

from google import genai

sys.path.insert(0, str(Path(__file__).resolve().parent))

from process_recordings import (  # noqa: E402
    ROOT_DIR,
    articles_path_for_lecture,
    discover_candidate_models,
    full_notes_path_for_lecture,
    generate_deep_articles_with_client,
    generate_full_notes_with_client,
    load_state,
    write_deep_articles_file,
    write_full_notes_file,
)


def commit_progress(message: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    # 비공개 데이터 저장소가 연결돼 있으면 그곳에 커밋합니다
    git_dir = os.environ.get("DATA_REPO_DIR") or ROOT_DIR
    try:
        subprocess.run(["git", "add", "docs/data/fullnotes/", "docs/data/articles/"], cwd=git_dir, check=True)
        if subprocess.run(["git", "diff", "--staged", "--quiet"], cwd=git_dir).returncode == 0:
            return
        subprocess.run(["git", "commit", "-m", message], cwd=git_dir, check=True)
        subprocess.run(["git", "pull", "--rebase", "origin", "main"], cwd=git_dir, check=True)
        subprocess.run(["git", "push"], cwd=git_dir, check=True)
        print("[INFO] 중간 저장 push 완료")
    except subprocess.CalledProcessError as e:
        print(f"[WARN] 중간 커밋/push 실패 (다음에 다시 시도): {e}")


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[ERROR] GEMINI_API_KEY가 없습니다.")
        sys.exit(1)

    course_filter = os.environ.get("COURSE_FILTER", "").strip()
    try:
        max_files = int(os.environ.get("MAX_FILES", "0") or 0)
    except ValueError:
        max_files = 0
    force = os.environ.get("FORCE_REGENERATE", "").strip().lower() == "true"
    mode = (os.environ.get("ENRICH_MODE", "") or "all").strip().lower()
    do_notes = mode in ("all", "notes")
    do_articles = mode in ("all", "articles")

    state = load_state()
    targets = []
    for lec in state.get("lectures", []):
        if course_filter and course_filter not in lec.get("course_name", ""):
            continue
        tx_rel = lec.get("transcript_path", "")
        if not lec.get("id") or not tx_rel or not (ROOT_DIR / tx_rel).exists():
            continue
        need_notes = do_notes and (force or not full_notes_path_for_lecture(lec["id"]).exists())
        need_articles = (
            do_articles
            and bool(lec.get("concept_articles"))
            and (force or not articles_path_for_lecture(lec["id"]).exists())
        )
        if need_notes or need_articles:
            targets.append((lec, need_notes, need_articles))
    if max_files > 0:
        targets = targets[:max_files]

    print(f"[INFO] 처리할 강의: {len(targets)}개 (mode={mode})")
    if not targets:
        return

    client = genai.Client(api_key=api_key)
    models = discover_candidate_models(client)
    ok, failed = 0, 0
    for idx, (lec, need_notes, need_articles) in enumerate(targets, 1):
        label = f"[{lec.get('course_name')}] {lec.get('recorded_date')} {lec.get('lecture_title', '')[:40]}"
        print(f"\n===== [{idx}/{len(targets)}] {label} =====")
        transcript = (ROOT_DIR / lec["transcript_path"]).read_text(encoding="utf-8")
        args = (lec.get("course_name", ""), lec.get("recorded_date", ""), lec.get("lecture_title", ""))
        if need_notes:
            try:
                notes = generate_full_notes_with_client(client, transcript, models, *args)
                write_full_notes_file(lec["id"], notes)
                ok += 1
                print(f"[SUCCESS] {len(notes):,}자 정리 노트 생성")
            except Exception as e:
                failed += 1
                print(f"[ERROR] {label} 정리 노트 실패: {e}")
        if need_articles:
            try:
                arts = generate_deep_articles_with_client(client, transcript, lec["concept_articles"], models, *args)
                write_deep_articles_file(lec["id"], arts)
                ok += 1
                sizes = ", ".join(f"{len(a['article_body']):,}" for a in arts)
                print(f"[SUCCESS] 심화 아티클 {len(arts)}편 ({sizes}자)")
            except Exception as e:
                failed += 1
                print(f"[ERROR] {label} 심화 아티클 실패: {e}")
        if idx % 5 == 0:
            commit_progress(f"🤖 강의 정리 노트·심화 아티클 중간 저장 ({idx}/{len(targets)}) [skip ci]")
        time.sleep(3)

    commit_progress(f"🤖 강의 정리 노트·심화 아티클 생성 완료 ({ok}건) [skip ci]")
    print(f"\n[INFO] 완료: 성공 {ok}개, 실패 {failed}개")
    if ok == 0 and failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
