#!/usr/bin/env python3
"""
기존 강의 녹음본(Google Drive)을 일괄로 전체 원문 전사(Verbatim Transcript)하여
`transcripts/<과목명>/<YYYY-MM-DD>_<강의명>.md`에 저장하는 배치 스크립트.

- 이미 전사본 파일이 존재하면 건너뛰므로 중단 후 재실행해도 이어서 처리됩니다.
- 3개마다 중간 커밋·push하여 진행 상황을 안전하게 저장합니다.
"""

import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from google import genai
from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent))

from process_recordings import (  # noqa: E402
    MIME_MAP,
    ROOT_DIR,
    ascii_safe_name,
    discover_candidate_models,
    generate_full_transcript_with_client,
    load_state,
    run_post_sync_maintenance,
    save_state,
    send_slack_notification,
    transcript_path_for_lecture,
    write_transcript_file,
)


def build_drive_id_lookup(drive_ids: Dict[str, Any]) -> Dict[str, str]:
    by_path: Dict[str, str] = {}
    by_name: Dict[str, str] = {}
    for fid, info in drive_ids.items():
        lp = info.get("local_path")
        name = info.get("name")
        if lp:
            by_path[lp] = fid
        if name:
            by_name[name] = fid
    return {"by_path": by_path, "by_name": by_name}  # type: ignore[return-value]


def resolve_drive_id(lecture: Dict[str, Any], lookup: Dict[str, Dict[str, str]]) -> Optional[str]:
    sf = lecture.get("source_file", "")
    if sf in lookup["by_path"]:
        return lookup["by_path"][sf]
    fname = Path(sf).name
    if fname in lookup["by_name"]:
        return lookup["by_name"][fname]
    stripped = re.sub(r"^\d{4}-\d{2}-\d{2}_", "", fname)
    if stripped in lookup["by_name"]:
        return lookup["by_name"][stripped]
    return None


def download_from_drive(drive_id: str, dest_path: Path) -> None:
    sa_json_str = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if sa_json_str:
        try:
            import io
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
            from googleapiclient.http import MediaIoBaseDownload

            creds_dict = json.loads(sa_json_str)
            creds = service_account.Credentials.from_service_account_info(
                creds_dict, scopes=["https://www.googleapis.com/auth/drive.readonly"]
            )
            service = build("drive", "v3", credentials=creds)
            request = service.files().get_media(fileId=drive_id)
            with open(dest_path, "wb") as fh:
                downloader = MediaIoBaseDownload(fh, request)
                done = False
                while not done:
                    _, done = downloader.next_chunk()
            return
        except Exception as e:
            print(f"[WARN] Service Account download failed for {drive_id}, falling back to public URL: {e}")

    dl_url = f"https://drive.usercontent.google.com/download?id={drive_id}&export=download&confirm=t"
    with requests.get(dl_url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)


def commit_transcripts_progress(msg: str) -> None:
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    try:
        # 비공개 데이터 저장소(Actions 의 scripts/ci/data_repo.sh setup)가 있으면 그곳에 커밋합니다
        git_dir = os.environ.get("DATA_REPO_DIR") or None
        subprocess.run(["git", "config", "user.name", "Lecture AI Bot"], check=False, cwd=git_dir)
        subprocess.run(["git", "config", "user.email", "actions@github.com"], check=False, cwd=git_dir)
        subprocess.run(["git", "add", "transcripts/", "docs/data/lectures.json"], check=False, cwd=git_dir)
        diff_res = subprocess.run(["git", "diff", "--staged", "--quiet"], check=False, cwd=git_dir)
        if diff_res.returncode != 0:
            subprocess.run(["git", "commit", "-m", f"{msg} [skip ci]"], check=False, cwd=git_dir)
            subprocess.run(["git", "pull", "--rebase", "-X", "ours", "origin", "main"], check=False, cwd=git_dir)
            subprocess.run(["git", "push"], check=False, cwd=git_dir)
            print(f"[INFO] Committed & pushed progress: {msg}")
    except Exception as e:
        print(f"[WARN] Incremental git push skipped: {e}")


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 환경변수가 설정되어 있지 않습니다.")

    state = load_state()
    lectures = state.get("lectures", [])
    lookup = build_drive_id_lookup(state.get("processed_drive_ids", {}))
    course_filter = os.environ.get("COURSE_FILTER", "").strip()
    try:
        max_files = int(os.environ.get("MAX_FILES", "0").strip() or "0")
    except ValueError:
        max_files = 0

    pending: List[Dict[str, Any]] = []
    for lec in lectures:
        course_name = lec.get("course_name", "미분류")
        if course_filter and course_filter not in course_name:
            continue
        recorded_date = lec.get("recorded_date", "")
        lecture_title = lec.get("lecture_title", "")
        tx_path = transcript_path_for_lecture(course_name, recorded_date, lecture_title)
        if tx_path.exists():
            if not lec.get("transcript_path"):
                lec["transcript_path"] = str(tx_path.relative_to(ROOT_DIR))
            continue
        drive_id = resolve_drive_id(lec, lookup)
        if not drive_id:
            print(f"[WARN] Drive ID not found for {lec.get('source_file')} — skipping")
            continue
        pending.append({"lecture": lec, "drive_id": drive_id, "tx_path": tx_path})

    if not pending:
        print("[INFO] 모든 강의의 전체 전사본이 이미 존재합니다.")
        run_post_sync_maintenance(state)
        save_state(state)
        return

    if max_files > 0:
        pending = pending[:max_files]

    print(f"[INFO] 총 {len(pending)}개 강의를 1개씩 순차 전사합니다.")
    client = genai.Client(api_key=api_key)
    candidate_models = discover_candidate_models(client)
    succeeded = 0
    failed = 0

    for idx, item in enumerate(pending, 1):
        lec = item["lecture"]
        drive_id = item["drive_id"]
        course_name = lec.get("course_name", "미분류")
        recorded_date = lec.get("recorded_date", "")
        lecture_title = lec.get("lecture_title", "")
        source_file = lec.get("source_file", "")
        fname = Path(source_file).name or f"{recorded_date}_{lecture_title}.m4a"

        print(f"\n=== [{idx}/{len(pending)}] {course_name} | {recorded_date} | {lecture_title} ===")
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_audio = Path(tmpdir) / fname
                print(f"[INFO] Downloading Drive file {drive_id} -> {fname}...")
                download_from_drive(drive_id, tmp_audio)

                mime_type = MIME_MAP.get(tmp_audio.suffix.lower()) or mimetypes.guess_type(str(tmp_audio))[0] or "audio/mp4"
                with open(tmp_audio, "rb") as audio_fh:
                    uploaded_file = client.files.upload(
                        file=audio_fh,
                        config=types.UploadFileConfig(mime_type=mime_type, display_name=ascii_safe_name(fname)),
                    )

                try:
                    wait_start = time.time()
                    while uploaded_file.state.name == "PROCESSING":
                        if time.time() - wait_start > 300:
                            raise TimeoutError("Gemini file processing timed out after 300s")
                        time.sleep(3)
                        uploaded_file = client.files.get(name=uploaded_file.name)
                    if uploaded_file.state.name != "ACTIVE":
                        raise RuntimeError(f"Gemini upload state: {uploaded_file.state.name}")

                    transcript_text = generate_full_transcript_with_client(
                        client,
                        uploaded_file,
                        candidate_models,
                        course_name,
                        recorded_date,
                    )
                finally:
                    try:
                        client.files.delete(name=uploaded_file.name)
                    except Exception:
                        pass

            tx_path = write_transcript_file(
                course_name,
                recorded_date,
                lecture_title,
                source_file,
                transcript_text,
            )
            lec["transcript_path"] = str(tx_path.relative_to(ROOT_DIR))
            save_state(state)
            succeeded += 1

            # 1개 완료될 때마다 즉시 커밋·푸시하여 진행 상황 유실 방지
            commit_transcripts_progress(
                f"🤖 Auto-generate transcript ({idx}/{len(pending)}): {course_name} {recorded_date}"
            )
            if idx < len(pending):
                time.sleep(5)
        except Exception as e:
            failed += 1
            print(f"[ERROR] Failed to transcribe {fname}: {type(e).__name__}: {e}")

    if succeeded > 0:
        run_post_sync_maintenance(state)
    save_state(state)
    commit_transcripts_progress(f"🤖 Auto-generate full transcripts ({succeeded}/{len(pending)})")
    print(f"\n[RESULT] {succeeded} succeeded, {failed} failed (of {len(pending)})")
    if failed and not succeeded:
        send_slack_notification(f"❌ [lecturerecord] 전체 전사본 일괄 생성 실패 ({failed}건 실패)")
        sys.exit(1)
    send_slack_notification(
        f"✅ [lecturerecord] 전체 전사본 일괄 생성 완료! (성공 {succeeded}개 / 실패 {failed}개)"
    )
    print("[SUCCESS] Transcript batch finished!")


if __name__ == "__main__":
    main()
