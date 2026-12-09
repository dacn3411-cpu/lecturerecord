#!/usr/bin/env python3
"""
Google Drive 공유 폴더의 강의자료 PDF 목록을 만드는 모듈.

- PDF 파일 자체는 GitHub에 올리지 않습니다. `docs/data/pdfs.json`에는
  파일 이름·과목·Drive 파일 id·날짜/주차 추정만 저장하고,
  학습 워크스페이스(docs/study.html)가 볼 때마다 Drive에서 바로 불러옵니다.
- 과목은 PDF가 들어 있는 폴더 이름으로 정합니다.
  (예: `<공유폴더>/pdf/삼킴재활/12주차.pdf` 또는 `<공유폴더>/삼킴재활/12주차.pdf` → 삼킴재활)
- 서비스 계정(GOOGLE_SERVICE_ACCOUNT_JSON)이 있으면 Drive API로, 없으면 공개 링크 모드로 폴더를 훑습니다.
- `.mp3`·`.m4a` 음성(예: `<과목>_시험대비_01.mp3`)은 PDF와 따로 `audio` 목록에 올립니다.
  사이트 「강좌별 강의 보기」에서 과목마다 「시험 대비 음성」으로 이어 듣습니다.
- zip으로 올린 강의자료도 받아서 안의 PDF를 하나씩 목록에 올립니다. 과목은 zip 이름으로 정합니다
  (예: `강의pdf/삼킴재활.zip` → 삼킴재활). 브라우저가 zip을 받아 해당 PDF만 꺼내 엽니다.
"""

import io
import zipfile

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

KST = timezone(timedelta(hours=9))
# 녹음 공유 폴더와 별도로 강의자료(PDF·zip)를 모아 두는 Drive 폴더. 링크만 알면 받을 수 있어서
# 공개 코드에 두지 않고 비밀값 GOOGLE_DRIVE_PDF_FOLDER_ID 로만 받습니다.
DEFAULT_PDF_FOLDER_ID = ""
DRIVE_DOWNLOAD_URL = "https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t"
ZIP_MAX_BYTES = 300 * 1024 * 1024
# 사용자가 다루지 말라고 한 자료: 목록에 올리지도, 분석하지도 않습니다 (PDF_EXCLUDE_KEYWORDS 로 쉼표 구분 추가 가능)
EXCLUDED_PDF_KEYWORDS = ("정신작업치료사례",)
# 이보다 큰 PDF는 '교재(책)'로 봅니다. 슬라이드 대조 대신 교수님이 말한 쪽을 찾아 연결하는 데 씁니다.
BOOK_MIN_BYTES = 40 * 1024 * 1024


def excluded_keywords() -> List[str]:
    import os

    extra = [k.strip() for k in os.environ.get("PDF_EXCLUDE_KEYWORDS", "").split(",") if k.strip()]
    return [re.sub(r"\s+", "", k).lower() for k in list(EXCLUDED_PDF_KEYWORDS) + extra]


def is_excluded_pdf(name: str) -> bool:
    """제외 키워드가 파일 이름에 들어 있으면 True (띄어쓰기 무시)."""
    key = re.sub(r"\s+", "", str(name or "")).lower()
    return any(k and k in key for k in excluded_keywords())
PDF_CONTAINER_FOLDERS = {"pdf", "pdfs", "강의자료", "교안", "자료"}
SKIP_FOLDERS = {"kakao", "processed"}


def is_pdf_name(name: str) -> bool:
    return str(name or "").lower().endswith(".pdf")


def is_audio_name(name: str) -> bool:
    return str(name or "").lower().endswith((".mp3", ".m4a"))


def is_exam_audio(name: str, folders: List[str]) -> bool:
    """시험 대비 음성인지. 녹음 공유 폴더의 강의 녹음(.m4a)은 빼고, 이름이나 폴더에 '시험 대비'가 있는 것만."""
    if not is_audio_name(name):
        return False
    flat = re.sub(r"\s+", "", " ".join([Path(str(name)).stem] + list(folders or [])))
    return "시험대비" in flat


AUDIO_PART_RE = re.compile(r"^(?P<course>.+?)[ _-]*시험\s*대비(?:[ _-]*(?P<part>\d+))?$")


def build_audio_entry(
    file_id: str,
    name: str,
    folders: List[str],
    modified: str = "",
    size: Optional[int] = None,
    normalize_course: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """시험 대비 음성 항목. 과목·순서는 파일 이름(`삼킴재활_시험대비_03.mp3`)에서, 없으면 폴더에서 정합니다."""
    stem = Path(str(name or "")).stem.strip()
    m = AUDIO_PART_RE.match(stem)
    raw_course = m.group("course").strip() if m else course_from_folders(folders)
    part = int(m.group("part")) if m and m.group("part") else 1
    course = raw_course
    if normalize_course:
        try:
            course = normalize_course(raw_course) or raw_course
        except Exception:
            pass
    entry: Dict[str, Any] = {"id": file_id, "name": name, "course": course, "part": part, "modified": modified}
    if size is not None:
        entry["size"] = size
    entry["kind"] = "audio"
    return entry


def is_zip_name(name: str) -> bool:
    return str(name or "").lower().endswith(".zip")


def decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    """zip 안 파일 이름을 복원합니다. 윈도우에서 만든 zip은 한글 이름이 cp949라서 깨져 보이므로 다시 풉니다."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode("cp437").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        try:
            return name.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return name


def list_zip_pdf_members(data: bytes) -> List[Dict[str, Any]]:
    """zip 안의 PDF 목록. index 는 중앙 디렉터리 순서(브라우저가 같은 순서로 꺼냄)."""
    out: List[Dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for idx, info in enumerate(zf.infolist()):
            if info.is_dir():
                continue
            name = decode_zip_member_name(info)
            parts = [p for p in re.split(r"[\\/]", name) if p]
            if not parts or parts[0] == "__MACOSX" or parts[-1].startswith("._"):
                continue
            if is_pdf_name(parts[-1]) and not is_excluded_pdf(parts[-1]):
                out.append({"index": idx, "path": "/".join(parts), "name": parts[-1], "folders": parts[:-1], "size": info.file_size})
    return out


def read_zip_member(data: bytes, index: int) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return zf.read(zf.infolist()[index])


def download_drive_file(file_id: str, timeout: int = 120) -> bytes:
    """공개(링크 공유) Drive 파일을 받습니다."""
    import requests

    resp = requests.get(DRIVE_DOWNLOAD_URL.format(id=file_id), timeout=timeout, stream=True)
    if not resp.ok:
        raise RuntimeError(f"Drive 파일을 받을 수 없습니다 (HTTP {resp.status_code}). 링크 공유 설정을 확인하세요.")
    buf = io.BytesIO()
    for chunk in resp.iter_content(1024 * 1024):
        buf.write(chunk)
        if buf.tell() > ZIP_MAX_BYTES:
            raise RuntimeError("파일이 너무 큽니다 (300MB 초과)")
    return buf.getvalue()


def build_zip_entries(
    zip_id: str,
    zip_name: str,
    folders: List[str],
    data: bytes,
    modified: str = "",
    normalize_course: Optional[Callable[[str], str]] = None,
    ref_year: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """zip 안 PDF마다 목록 항목을 만듭니다. 과목은 zip 이름(없으면 상위 폴더)으로 정합니다."""
    zip_stem = Path(zip_name).stem
    entries = []
    for m in list_zip_pdf_members(data):
        entry = build_pdf_entry(
            f"{zip_id}~{m['index']}",
            m["name"],
            folders + [zip_stem],
            modified=modified,
            size=m["size"],
            normalize_course=normalize_course,
            ref_year=ref_year,
        )
        entry.update({"zip_id": zip_id, "zip_name": zip_name, "zip_index": m["index"], "zip_path": m["path"]})
        entries.append(entry)
    return entries


def course_from_folders(folders: List[str]) -> str:
    """PDF가 들어 있는 폴더 경로에서 과목명을 고릅니다. `pdf/`·`강의자료/` 같은 묶음 폴더는 건너뜁니다."""
    for name in reversed(folders):
        clean = str(name or "").strip()
        if clean and clean.lower() not in PDF_CONTAINER_FOLDERS:
            return clean
    return "미분류"


def guess_date_from_name(name: str, ref_year: int) -> str:
    """파일명에서 날짜를 추정합니다. 2026-11-20 / 20261120 / 261120 / 11.20 / 11월 20일 형식."""
    stem = Path(str(name or "")).stem
    m = re.search(r"(20\d{2})[-_.\s]?(\d{1,2})[-_.\s]?(\d{1,2})(?!\d)", stem)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r"(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)", stem)
        if m:
            y, mo, d = 2000 + int(m.group(1)), int(m.group(2)), int(m.group(3))
        else:
            m = re.search(r"(?<!\d)(\d{1,2})\s*(?:월|[./])\s*(\d{1,2})\s*일?(?!\d)", stem)
            if not m:
                return ""
            y, mo, d = ref_year, int(m.group(1)), int(m.group(2))
    try:
        return datetime(y, mo, d).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def guess_week_from_name(name: str) -> Optional[int]:
    """파일명에서 주차를 추정합니다. '12주차', '12주', 'week12', 'W12'."""
    stem = Path(str(name or "")).stem
    m = re.search(r"(?<!\d)(\d{1,2})\s*주(?:차)?", stem) or re.search(r"(?i)(?<![a-z])w(?:eek)?\s*[-_.]?\s*(\d{1,2})(?!\d)", stem)
    if m:
        week = int(m.group(1))
        if 1 <= week <= 20:
            return week
    return None


def build_pdf_entry(
    file_id: str,
    name: str,
    folders: List[str],
    modified: str = "",
    size: Optional[int] = None,
    normalize_course: Optional[Callable[[str], str]] = None,
    ref_year: Optional[int] = None,
) -> Dict[str, Any]:
    course = course_from_folders(folders)
    if normalize_course:
        try:
            course = normalize_course(course) or course
        except Exception:
            pass
        if course == "미분류":
            # 폴더 없이 바로 올린 파일: 파일 이름으로 과목을 추정 ('정신사회작업치료학_인식됨.pdf' → 사례기반 정신사회작업치료학)
            stem = Path(str(name or "")).stem.strip()
            try:
                guessed = normalize_course(stem) if stem else ""
            except Exception:
                guessed = ""
            if guessed and guessed != stem:
                course = guessed
    year = ref_year or datetime.now(KST).year
    entry: Dict[str, Any] = {
        "id": file_id,
        "name": name,
        "course": course,
        "date": guess_date_from_name(name, year),
        "week": guess_week_from_name(name),
        "modified": modified,
    }
    if size is not None:
        entry["size"] = size
    return entry


def is_book_entry(entry: Dict[str, Any]) -> bool:
    """교재(책)처럼 큰 PDF인지. zip 안 PDF는 강의 슬라이드로 봅니다."""
    if entry.get("kind") == "book":
        return True
    size = entry.get("size")
    return not entry.get("zip_id") and isinstance(size, int) and size >= BOOK_MIN_BYTES


def parse_content_range_total(header: str) -> Optional[int]:
    """'bytes 0-0/176748502' → 176748502."""
    m = re.match(r"^\s*bytes\s+(?:\d+-\d+|\*)/(\d+)\s*$", str(header or ""))
    return int(m.group(1)) if m else None


def probe_drive_size(file_id: str, timeout: int = 30) -> Optional[int]:
    """Drive 파일 크기를 첫 1바이트만 받아 알아냅니다 (책처럼 큰 파일을 통째로 받지 않도록)."""
    import requests

    resp = requests.get(DRIVE_DOWNLOAD_URL.format(id=file_id), headers={"Range": "bytes=0-0"}, timeout=timeout, stream=True)
    try:
        if resp.status_code == 206:
            return parse_content_range_total(resp.headers.get("Content-Range", ""))
        if resp.ok and resp.headers.get("Content-Length", "").isdigit():
            return int(resp.headers["Content-Length"])
        return None
    finally:
        resp.close()


def fill_sizes(entries: List[Dict[str, Any]], old_entries: List[Dict[str, Any]], probe=None) -> None:
    """zip 밖 PDF의 크기를 채우고, 큰 PDF는 kind='book'으로 표시합니다. 이미 아는 크기는 다시 묻지 않습니다."""
    probe = probe or probe_drive_size
    known = {o["id"]: o.get("size") for o in old_entries if o.get("id") and isinstance(o.get("size"), int)}
    for e in entries:
        if e.get("zip_id"):
            continue
        if not isinstance(e.get("size"), int):
            size = known.get(e.get("id"))
            if size is None:
                try:
                    size = probe(e["id"])
                except Exception as ex:
                    print(f"[WARN] PDF 크기 확인 실패 ({e.get('name')}): {ex}")
                    size = None
            if isinstance(size, int):
                e["size"] = size
        if is_book_entry(e):
            e["kind"] = "book"


def sort_pdf_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """과목 → 날짜(최신 먼저) → 이름 순. id가 같은 항목은 하나만 남깁니다."""
    seen = set()
    unique = []
    for e in entries:
        if e.get("id") and e["id"] not in seen:
            seen.add(e["id"])
            unique.append(e)
    unique.sort(key=lambda e: (e.get("course", ""), e.get("name", "")))
    unique.sort(key=lambda e: e.get("date") or e.get("modified", "")[:10], reverse=True)
    unique.sort(key=lambda e: e.get("course", ""))
    return unique


def sort_audio_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(entries, key=lambda e: (e.get("course", ""), e.get("part", 0), e.get("name", "")))


def write_pdf_index(path: Path, entries: List[Dict[str, Any]], audio: Optional[List[Dict[str, Any]]] = None) -> bool:
    """목록이 바뀐 경우에만 파일을 씁니다 (15분마다 쓸데없는 커밋 방지). 바뀌었으면 True."""
    files = sort_pdf_entries(entries)
    audio_list = sort_audio_entries(audio or [])
    try:
        old_payload = json.loads(path.read_text(encoding="utf-8"))
        old = old_payload.get("files")
        old_audio = old_payload.get("audio") or []
    except Exception:
        old = None
        old_audio = []
    if old == files and old_audio == audio_list:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"updated_at": datetime.now(KST).isoformat(timespec="seconds"), "files": files}
    if audio_list:
        payload["audio"] = audio_list
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# Drive 폴더 훑기
# ---------------------------------------------------------------------------


def scan_pdfs_with_service_account(folder_id: str, sa_json: str, normalize_course=None) -> List[Dict[str, Any]]:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_info(
        json.loads(sa_json), scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    drive = build("drive", "v3", credentials=creds)
    entries: List[Dict[str, Any]] = []
    zips: List[Any] = []

    def walk(parent_id: str, folders: List[str], depth: int) -> None:
        if depth > 4:
            return
        page_token = None
        while True:
            res = (
                drive.files()
                .list(
                    q=f"'{parent_id}' in parents and trashed = false",
                    fields="nextPageToken, files(id, name, mimeType, modifiedTime, size)",
                    pageSize=200,
                    pageToken=page_token,
                )
                .execute()
            )
            for item in res.get("files", []):
                if item.get("mimeType") == "application/vnd.google-apps.folder":
                    if item["name"].strip().lower() not in SKIP_FOLDERS:
                        walk(item["id"], folders + [item["name"]], depth + 1)
                elif is_exam_audio(item["name"], folders):
                    entries.append(
                        build_audio_entry(
                            item["id"],
                            item["name"],
                            folders,
                            modified=item.get("modifiedTime", ""),
                            size=int(item["size"]) if item.get("size") else None,
                            normalize_course=normalize_course,
                        )
                    )
                elif is_zip_name(item["name"]):
                    zips.append((item["id"], item["name"], folders, item.get("modifiedTime", "")))
                elif (item.get("mimeType") == "application/pdf" or is_pdf_name(item["name"])) and not is_excluded_pdf(item["name"]):
                    entries.append(
                        build_pdf_entry(
                            item["id"],
                            item["name"],
                            folders,
                            modified=item.get("modifiedTime", ""),
                            size=int(item["size"]) if item.get("size") else None,
                            normalize_course=normalize_course,
                        )
                    )
            page_token = res.get("nextPageToken")
            if not page_token:
                break

    walk(folder_id, [], 0)
    return entries, zips


def parse_public_folder_entries(html: str) -> List[Dict[str, str]]:
    """공개 폴더(embeddedfolderview) HTML에서 항목(id, 이름, 폴더 여부)을 뽑습니다."""
    out = []
    for part in html.split('<div class="flip-entry"')[1:]:
        id_m = re.search(r'id="entry-([a-zA-Z0-9_-]+)"', part)
        title_m = re.search(r'<div class="flip-entry-title">([^<]+)</div>', part)
        if not (id_m and title_m):
            continue
        name = title_m.group(1).strip()
        is_folder = "drive.google.com/drive/folders/" in part or (not Path(name).suffix and "." not in name)
        out.append({"id": id_m.group(1), "name": name, "is_folder": is_folder})
    return out


def scan_pdfs_public(folder_id: str, normalize_course=None) -> List[Dict[str, Any]]:
    import html as html_lib

    import requests

    entries: List[Dict[str, Any]] = []
    zips: List[Any] = []

    def walk(current_id: str, folders: List[str], depth: int) -> None:
        if depth > 4:
            return
        resp = requests.get(f"https://drive.google.com/embeddedfolderview?id={current_id}#list", timeout=20)
        if not resp.ok:
            if depth == 0:
                # 최상위 폴더를 못 읽으면 기존 목록을 빈 목록으로 덮어쓰지 않도록 실패로 처리
                raise RuntimeError(f"공유 폴더를 열 수 없습니다 (HTTP {resp.status_code})")
            print(f"[WARN] PDF 목록: 하위 폴더를 열 수 없습니다 (HTTP {resp.status_code})")
            return
        for item in parse_public_folder_entries(resp.text):
            name = html_lib.unescape(item["name"])
            if item["is_folder"]:
                if name.strip().lower() not in SKIP_FOLDERS:
                    walk(item["id"], folders + [name], depth + 1)
            elif is_exam_audio(name, folders):
                entries.append(build_audio_entry(item["id"], name, folders, normalize_course=normalize_course))
            elif is_zip_name(name):
                zips.append((item["id"], name, folders, ""))
            elif is_pdf_name(name) and not is_excluded_pdf(name):
                entries.append(build_pdf_entry(item["id"], name, folders, normalize_course=normalize_course))

    walk(folder_id, [], 0)
    return entries, zips


def load_audio_index(path: Path) -> List[Dict[str, Any]]:
    try:
        audio = json.loads(path.read_text(encoding="utf-8")).get("audio")
        return audio if isinstance(audio, list) else []
    except Exception:
        return []


def load_pdf_index(path: Path) -> List[Dict[str, Any]]:
    try:
        files = json.loads(path.read_text(encoding="utf-8")).get("files")
        return files if isinstance(files, list) else []
    except Exception:
        return []


def expand_zips(zips: List[Any], old_entries: List[Dict[str, Any]], normalize_course=None) -> List[Dict[str, Any]]:
    """zip 안 PDF 목록을 만듭니다. 이미 목록에 있는 zip은 다시 받지 않습니다 (15분마다 큰 파일을 받지 않도록)."""
    cached: Dict[str, List[Dict[str, Any]]] = {}
    for e in old_entries:
        if e.get("zip_id"):
            cached.setdefault(e["zip_id"], []).append(e)
    out: List[Dict[str, Any]] = []
    for zip_id, zip_name, folders, modified in zips:
        old = cached.get(zip_id)
        if old and (not modified or all(o.get("modified", "") == modified for o in old)):
            out.extend(old)
            continue
        try:
            data = download_drive_file(zip_id)
            if not data.startswith(b"PK"):
                raise RuntimeError("zip 파일이 아닙니다 (링크 공유가 꺼져 있으면 Drive가 로그인 화면을 보냅니다)")
            made = build_zip_entries(zip_id, zip_name, folders, data, modified=modified, normalize_course=normalize_course)
            print(f"[INFO] zip 강의자료 '{zip_name}': PDF {len(made)}개")
            out.extend(made)
        except Exception as e:
            print(f"[WARN] zip 강의자료 '{zip_name}'을(를) 열지 못했습니다: {e}")
            out.extend(old or [])
    return out


def scan_folder(folder_id: str, sa_json: str = "", normalize_course=None):
    if sa_json:
        try:
            return scan_pdfs_with_service_account(folder_id, sa_json, normalize_course)
        except Exception as e:
            print(f"[WARN] PDF 목록: 서비스 계정 조회 실패, 공개 링크 모드로 다시 시도합니다: {e}")
    return scan_pdfs_public(folder_id, normalize_course)


def update_pdf_index(folder_ids, index_path: Path, sa_json: str = "", normalize_course=None) -> int:
    """Drive 폴더(들)에서 PDF·zip 목록을 읽어 index_path에 저장합니다. 찾은 PDF 수를 돌려줍니다.

    한 폴더를 읽지 못하면 그 폴더에서 나온 기존 항목은 그대로 둡니다 (목록이 통째로 사라지지 않도록).
    """
    if isinstance(folder_ids, str):
        folder_ids = [folder_ids]
    old_entries = load_pdf_index(index_path)
    old_audio = load_audio_index(index_path)
    roots = list(dict.fromkeys(f for f in (folder_ids or []) if f))
    if not roots:
        # 폴더 ID 비밀값이 빠지면 빈 목록으로 덮어써서 학습 화면의 PDF가 전부 사라졌던 문제(2026-12-04) 방지
        print(f"[WARN] PDF 목록: Drive 폴더 ID 비밀값(GOOGLE_DRIVE_FOLDER_ID·GOOGLE_DRIVE_PDF_FOLDER_ID)이 없어 기존 목록 {len(old_entries)}개를 그대로 둡니다.")
        return len(old_entries)
    all_entries: List[Dict[str, Any]] = []
    all_audio: List[Dict[str, Any]] = []
    # 이번에 읽지 않는 폴더(비밀값이 하나만 빠진 경우 등)에서 나온 기존 항목과 저장소 내 생성 PDF(repo_path)는 지우지 않고 둡니다
    all_entries.extend(o for o in old_entries if o.get("repo_path") or (o.get("root") and o.get("root") not in roots))
    all_audio.extend(o for o in old_audio if o.get("root") and o.get("root") not in roots)
    for root in roots:
        try:
            scanned, zips = scan_folder(root, sa_json, normalize_course)
            audio = [e for e in scanned if e.get("kind") == "audio"]
            entries = [e for e in scanned if e.get("kind") != "audio"]
            entries = entries + expand_zips(zips, old_entries, normalize_course)
            fill_sizes(entries, old_entries)
            for e in entries + audio:
                e["root"] = root
        except Exception as e:
            print(f"[WARN] PDF 목록: 폴더를 읽지 못해 기존 목록을 유지합니다 ({root[:6]}…): {e}")
            entries = [o for o in old_entries if o.get("root") == root]
            audio = [o for o in old_audio if o.get("root") == root]
        all_entries.extend(entries)
        all_audio.extend(audio)
    all_entries = [e for e in all_entries if not is_excluded_pdf(e.get("name", ""))]
    changed = write_pdf_index(index_path, all_entries, all_audio)
    print(f"[INFO] Drive 강의자료 PDF {len(all_entries)}개 · 시험 대비 음성 {len(all_audio)}개 확인{' (목록 갱신)' if changed else ''}")
    return len(all_entries)
