#!/usr/bin/env python3
"""
잘못 올라간 강의를 삭제하는 공용 함수 모음.

- 웹 앱의 [이 강의 삭제] 버튼이 `lecture_delete` repository_dispatch 를 보내면
  `sync_sources.py` 가 이 모듈로 강의를 지웁니다.
- 삭제한 강의 id는 `docs/data/deleted_lectures.json` 에 계속 남겨 둡니다.
  다른 봇 실행이 옛 상태로 lectures.json 을 덮어써도, 다음 실행의 load_state 가
  이 목록을 보고 다시 지우므로 강의가 되살아나지 않습니다.
- `processed_hashes`, `processed_drive_ids` 는 지우지 않습니다.
  지우면 같은 녹음을 Drive에서 다시 받아 다시 분석하기 때문입니다.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple

# 강의와 함께 지워도 되는 폴더 (이 밖의 경로는 절대 지우지 않음)
DELETABLE_PREFIXES = ("notes/", "transcripts/", "docs/data/fullnotes/", "docs/data/articles/", "docs/data/pdfnotes/", "docs/data/booknotes/")
LECTURE_ID_RE = re.compile(r"^[0-9A-Za-z_-]{6,64}$")


def normalize_lecture_ids(raw: Any) -> List[str]:
    """payload 의 lecture_ids(목록 또는 쉼표 문자열)를 안전한 id 목록으로 바꿉니다."""
    if isinstance(raw, str):
        items: Iterable[Any] = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        items = raw
    else:
        return []
    out: List[str] = []
    for item in items:
        lec_id = str(item or "").strip()
        if LECTURE_ID_RE.match(lec_id) and lec_id not in out:
            out.append(lec_id)
    return out


def load_deleted_ids(path: Path) -> Set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except Exception as e:
        print(f"[WARN] 삭제 목록을 읽지 못했습니다 ({path.name}): {e}")
        return set()
    ids = data.get("lecture_ids", []) if isinstance(data, dict) else data
    return set(normalize_lecture_ids(ids))


def save_deleted_ids(path: Path, ids: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"lecture_ids": sorted(set(ids))}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _task_belongs_to(task: Dict[str, Any], ids: Set[str]) -> bool:
    if task.get("lecture_id") in ids:
        return True
    task_id = str(task.get("id", ""))
    return any(task_id.startswith(f"{lec_id}_task_") for lec_id in ids)


def apply_lecture_deletions(state: Dict[str, Any], ids: Iterable[str]) -> Tuple[List[Dict[str, Any]], int]:
    """state 에서 강의와 그 강의에서 나온 할 일을 뺍니다. (지운 강의 목록, 지운 할 일 수)를 돌려줍니다."""
    id_set = set(ids)
    if not id_set:
        return [], 0
    lectures = state.get("lectures", []) or []
    removed = [lec for lec in lectures if lec.get("id") in id_set]
    state["lectures"] = [lec for lec in lectures if lec.get("id") not in id_set]
    tasks = state.get("tasks", []) or []
    kept_tasks = [t for t in tasks if not _task_belongs_to(t, id_set)]
    state["tasks"] = kept_tasks
    return removed, len(tasks) - len(kept_tasks)


def lecture_file_paths(root_dir: Path, lecture: Dict[str, Any]) -> List[Path]:
    """강의와 함께 지울 파일(노트·전사본·전체 정리·심화 아티클). 허용 폴더 밖의 경로는 빼고 돌려줍니다."""
    rels = [lecture.get("note_path", ""), lecture.get("transcript_path", "")]
    lec_id = str(lecture.get("id", ""))
    if LECTURE_ID_RE.match(lec_id):
        rels.append(f"docs/data/fullnotes/{lec_id}.md")
        rels.append(f"docs/data/articles/{lec_id}.json")
        rels.append(f"docs/data/pdfnotes/{lec_id}.json")
        rels.append(f"docs/data/booknotes/{lec_id}.json")
    root = root_dir.resolve()
    out: List[Path] = []
    for rel in rels:
        rel = str(rel or "").strip()
        if not rel or not rel.startswith(DELETABLE_PREFIXES) or ".." in Path(rel).parts:
            continue
        path = (root / rel).resolve()
        if root in path.parents:
            out.append(path)
    return out


def notion_page_id_from_url(url: str) -> str:
    """노션 페이지 주소 끝의 32자리 id 를 뽑습니다. 없으면 빈 문자열."""
    match = re.search(r"([0-9a-fA-F]{32})(?:[?#].*)?$", str(url or "").replace("-", ""))
    return match.group(1).lower() if match else ""


def archive_notion_page(url: str, token: str) -> bool:
    page_id = notion_page_id_from_url(url)
    if not page_id or not token:
        return False
    import requests

    try:
        resp = requests.patch(
            f"https://api.notion.com/v1/pages/{page_id}",
            headers={
                "Authorization": f"Bearer {token}",
                "Notion-Version": "2022-06-28",
                "Content-Type": "application/json",
            },
            json={"archived": True},
            timeout=20,
        )
        if resp.status_code >= 400:
            print(f"[WARN] 노션 강의 페이지 보관 실패 (HTTP {resp.status_code}): {resp.text[:160]}")
            return False
        return True
    except Exception as e:
        print(f"[WARN] 노션 강의 페이지 보관 중 오류: {e}")
        return False


def delete_lectures(
    state: Dict[str, Any],
    lecture_ids: Iterable[str],
    root_dir: Path,
    deleted_file: Path,
    notion_token: str = "",
) -> int:
    """강의를 state·파일·노션에서 지우고 삭제 목록에 기록합니다. 지운 강의 수를 돌려줍니다."""
    ids = normalize_lecture_ids(list(lecture_ids))
    if not ids:
        print("[WARN] 삭제할 강의 id가 없습니다.")
        return 0
    save_deleted_ids(deleted_file, load_deleted_ids(deleted_file) | set(ids))
    removed, task_count = apply_lecture_deletions(state, ids)
    for lec in removed:
        label = f"[{lec.get('course_name')}] {lec.get('recorded_date')} {lec.get('lecture_title', '')[:40]}"
        for path in lecture_file_paths(root_dir, lec):
            try:
                if path.exists():
                    path.unlink()
                    print(f"[INFO] 삭제: {path.relative_to(root_dir.resolve())}")
            except Exception as e:
                print(f"[WARN] 파일 삭제 실패 {path.name}: {e}")
        if lec.get("notion_url") and archive_notion_page(lec["notion_url"], notion_token):
            print(f"[INFO] 노션 강의 페이지 보관함으로 이동: {label}")
        print(f"[SUCCESS] 강의 삭제: {label}")
    missing = set(ids) - {lec.get("id") for lec in removed}
    if missing:
        print(f"[INFO] 이미 없거나 찾지 못한 강의 id {len(missing)}개는 삭제 목록에만 기록했습니다.")
    print(f"[INFO] 강의 {len(removed)}개, 관련 할 일 {task_count}개 삭제")
    return len(removed)
