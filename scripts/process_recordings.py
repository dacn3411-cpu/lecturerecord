#!/usr/bin/env python3
"""
Lecture Recording Automated Analyzer & Sync Engine
- Watches `recordings/` for new audio files (.m4a, .mp3, .wav, .aac, .ogg, .flac, .mp4, .webm)
- Uses Gemini 2.5 Flash API (free tier) to transcribe, summarize, and extract action items/deadlines
- Syncs structured Lecture Notes and To-Do items to Notion
- Updates `docs/calendar.ics` (with VALARM reminders for Samsung Calendar subscription)
  and optionally pushes directly to Google Calendar (which syncs with Samsung Calendar)
- Saves Markdown notes to `notes/<course>/<date>_<title>.md` and updates `docs/data/lectures.json`
"""

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytz
import requests
from google import genai
from google.genai import types
from icalendar import Alarm, Calendar, Event

sys.path.insert(0, str(Path(__file__).resolve().parent))
from taskboard_sync import (  # noqa: E402
    DEFAULT_NOTION_PARENT_PAGE_ID,
    get_notion_headers,
    get_today_kst,
    is_date_expired,
    is_taskboard_title,
    normalize_notion_id,
    process_completed_transcript_days,
    run_daily_task_cleanup,
    sync_action_items_to_taskboard,
)

KST = pytz.timezone("Asia/Seoul")
ROOT_DIR = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT_DIR / "recordings"
PROCESSED_DIR = RECORDINGS_DIR / "processed"
NOTES_DIR = ROOT_DIR / "notes"
TRANSCRIPTS_DIR = ROOT_DIR / "transcripts"
DOCS_DIR = ROOT_DIR / "docs"
DATA_DIR = DOCS_DIR / "data"
STATE_FILE = DATA_DIR / "lectures.json"
ICS_FILE = DOCS_DIR / "calendar.ics"

SUPPORTED_EXTENSIONS = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac", ".mp4", ".webm", ".3gp", ".amr"}

MIME_MAP = {
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp4": "audio/mp4",
    ".webm": "audio/webm",
    ".3gp": "audio/3gpp",
    ".amr": "audio/amr",
}


def load_state() -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[WARN] Failed to load state file: {e}")
    return {"lectures": [], "tasks": [], "processed_hashes": {}}


def save_state(state: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        from lecture_delete import apply_lecture_deletions, load_deleted_ids

        deleted_ids = load_deleted_ids(DATA_DIR / "deleted_lectures.json")
        if deleted_ids:
            removed, _ = apply_lecture_deletions(state, deleted_ids)
            if removed:
                print(f"[INFO] 삭제 목록에 있는 강의 {len(removed)}개를 상태에서 뺐습니다.")
    except Exception as e:
        print(f"[WARN] 삭제한 강의 정리 건너뜀: {e}")
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# 2026년 2학기 공식 시간표 강좌 목록 (고신대학교 작업치료학과 3학년)
OFFICIAL_COURSES = [
    "감각과인지재활",
    "명작의 탄생",
    "삼킴재활",
    "일상생활활동",
    "아동운동재활학",
    "장애아동진단 및 평가",
    "지역사회재활",
    "사례기반 정신사회작업치료학",
]

COURSE_ALIASES = {
    "adl": "일상생활활동",
    "일상생활": "일상생활활동",
    "일상생활활동": "일상생활활동",
    "감인": "감각과인지재활",
    "감각": "감각과인지재활",
    "인지": "감각과인지재활",
    "감각과인지": "감각과인지재활",
    "감각과인지재활": "감각과인지재활",
    "명작": "명작의 탄생",
    "명작의탄생": "명작의 탄생",
    "명작의 탄생": "명작의 탄생",
    "삼킴": "삼킴재활",
    "연하": "삼킴재활",
    "삼킴재활": "삼킴재활",
    "아동운동": "아동운동재활학",
    "아동운동재활": "아동운동재활학",
    "아동운동재활학": "아동운동재활학",
    "장애아동": "장애아동진단 및 평가",
    "아동진단": "장애아동진단 및 평가",
    "아진": "장애아동진단 및 평가",
    "진단및평가": "장애아동진단 및 평가",
    "장애아동진단": "장애아동진단 및 평가",
    "장애아동진단 및 평가": "장애아동진단 및 평가",
    "지역사회": "지역사회재활",
    "지사재": "지역사회재활",
    "지역사회재활": "지역사회재활",
    "사례기반": "사례기반 정신사회작업치료학",
    "정신사회": "사례기반 정신사회작업치료학",
    "정신": "사례기반 정신사회작업치료학",
    "사례기반 정신사회작업치료학": "사례기반 정신사회작업치료학",
}


def normalize_course_name(raw_course: str) -> str:
    if not raw_course:
        return "미분류 강좌"
    cleaned = raw_course.strip()
    key = re.sub(r"\s+", "", cleaned).lower()
    # Check exact or longest alias match first
    for alias_key, official in sorted(COURSE_ALIASES.items(), key=lambda x: len(x[0]), reverse=True):
        alias_norm = re.sub(r"\s+", "", alias_key).lower()
        if key == alias_norm or key.startswith(alias_norm) or alias_norm in key:
            return official
    return cleaned


MP4_EPOCH = datetime(1904, 1, 1, tzinfo=pytz.utc)


def read_mp4_creation_date(path: Path) -> Optional[str]:
    """m4a·mp4 녹음 안에 적힌 녹음 시각(mvhd)을 한국 날짜 'YYYY-MM-DD'로. 없으면 None.

    Drive에 늦게 올리면 Drive 수정일이 녹음 날짜와 달라서, 파일에 적힌 날짜를 먼저 씁니다.
    """
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            head = fh.read(4 * 1024 * 1024)
            tail = b""
            if size > len(head):
                fh.seek(max(len(head), size - 4 * 1024 * 1024))
                tail = fh.read()
    except OSError:
        return None
    for blob in (tail, head):
        idx = blob.find(b"mvhd")
        if idx < 0 or len(blob) < idx + 20:
            continue
        version = blob[idx + 4]
        if version == 1:
            secs = int.from_bytes(blob[idx + 8 : idx + 16], "big")
        else:
            secs = int.from_bytes(blob[idx + 8 : idx + 12], "big")
        if not secs:
            continue
        when = (MP4_EPOCH + timedelta(seconds=secs)).astimezone(KST)
        if 2020 <= when.year <= 2100:
            return when.strftime("%Y-%m-%d")
    return None


def has_explicit_recording_date(name: str) -> bool:
    """파일 이름에 녹음 날짜가 이미 있는지 (2026-12-07_…, 20261207, 삼성 녹음 '음성 261207_163832')."""
    return bool(
        re.search(r"20\d{2}[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])", name)
        or re.search(r"(?<!\d)\d{6}[_-]\d{6}(?!\d)", name)
    )


def dated_recording_path(local_path: Path, original_name: str, real_date: Optional[str]) -> Path:
    """이름에 날짜가 없던 녹음이면 파일에 적힌 녹음 날짜를 앞에 붙인 경로를 돌려줍니다."""
    if not real_date or has_explicit_recording_date(original_name):
        return local_path
    return local_path.parent / f"{real_date}_{original_name}"


def apply_recording_date(local_path: Path, original_name: str) -> Path:
    """받은 녹음 파일 이름을 실제 녹음 날짜로 맞춥니다 (실패하면 그대로)."""
    new_path = dated_recording_path(local_path, original_name, read_mp4_creation_date(local_path))
    if new_path != local_path:
        try:
            if new_path.exists():
                new_path.unlink()
            local_path.rename(new_path)
            print(f"[INFO] 녹음 날짜를 파일 정보에서 읽어 이름을 맞췄습니다: {new_path.name}")
            return new_path
        except OSError as e:
            print(f"[WARN] 녹음 날짜로 이름 바꾸기 실패 ({original_name}): {e}")
    return local_path


def parse_course_and_date(file_path: Path, override_course: str = "") -> Dict[str, str]:
    """
    Infers course name and recording date from directory structure, filename prefix (e.g. ADL -> 일상생활활동, 아진/아동 진단 -> 장애아동진단 및 평가),
    or timetable schedule.
    """
    rel_parts = file_path.relative_to(RECORDINGS_DIR).parts
    course_from_dir = rel_parts[0] if len(rel_parts) > 1 and rel_parts[0] != "processed" else ""

    stem = file_path.stem
    course = override_course.strip() or course_from_dir

    # Try extracting date from filename (YYYY-MM-DD, YYYYMMDD, YYMMDD) first
    now_kst = datetime.now(KST)
    recorded_date = now_kst.strftime("%Y-%m-%d")

    date_match_4 = re.search(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])", stem)
    if date_match_4:
        recorded_date = f"{date_match_4.group(1)}-{date_match_4.group(2)}-{date_match_4.group(3)}"
        # Remove leading date prefix if present (e.g., "2026-11-16_ADL 10")
        stem_without_date = re.sub(r"^20\d{2}[-_.]?\d{2}[-_.]?\d{2}[-_\s]*", "", stem).strip()
        if stem_without_date:
            stem = stem_without_date
    else:
        date_match_2 = re.search(r"(?<!\d)(\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", stem)
        if date_match_2:
            recorded_date = f"20{date_match_2.group(1)}-{date_match_2.group(2)}-{date_match_2.group(3)}"

    # Try prefix pattern: [Course] Title, Course_Date, or "ADL 10", "아동 진단 5", "삼킴1" (Course Name + number)
    if not course:
        bracket_match = re.match(r"^\[([^\]]+)\]\s*(.*)$", stem)
        if bracket_match:
            course = bracket_match.group(1).strip()
            stem = bracket_match.group(2).strip() or stem
        else:
            prefix_num_match = re.match(r"^([A-Za-z가-힣\s]+?)\s*[-_.]?\s*(\d+.*)$", stem)
            if prefix_num_match:
                first_word = prefix_num_match.group(1).strip()
                if not re.match(r"^(음성|녹음|Voice|Record|강의)$", first_word, re.IGNORECASE):
                    course = first_word
            elif "_" in stem:
                first_part = stem.split("_")[0].strip()
                if not re.match(r"^(음성|녹음|Voice|Record|\d+)$", first_part, re.IGNORECASE):
                    course = first_part

    course = normalize_course_name(course)

    return {
        "course": course or "미분류 강좌",
        "date": recorded_date,
        "raw_title": stem,
    }


def ascii_safe_name(name: str) -> str:
    """Percent-encode non-ASCII characters so the name is safe to send in HTTP headers."""
    from urllib.parse import quote

    return quote(name, safe=" ._-()[]")


def analyze_audio_with_gemini(file_path: Path, meta: Dict[str, str]) -> Dict[str, Any]:
    """
    Uploads the audio file to Gemini File API and requests structured JSON analysis:
    - Inferred course name & lecture title
    - Executive summary
    - Detailed section-by-section lecture notes
    - Key concepts & exam tips emphasized by the professor
    - Action items / To-dos (assignments, quizzes, exams, readings) with due dates
    - Full/highlighted transcript
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY 환경변수(GitHub Secret)가 설정되어 있지 않습니다. "
            "Google AI Studio(https://aistudio.google.com/apikey)에서 무료 키를 발급받아 등록해주세요."
        )

    client = genai.Client(api_key=api_key)
    mime_type = MIME_MAP.get(file_path.suffix.lower()) or mimetypes.guess_type(str(file_path))[0] or "audio/mp4"

    print(f"[INFO] Uploading {file_path.name} ({mime_type}) to Gemini File API...")
    # Pass an open file object + ASCII display name: the SDK puts a str path into an
    # HTTP header, which crashes with UnicodeEncodeError on Korean filenames.
    with open(file_path, "rb") as audio_fh:
        uploaded_file = client.files.upload(
            file=audio_fh,
            config=types.UploadFileConfig(mime_type=mime_type, display_name=ascii_safe_name(file_path.name)),
        )

    # Wait until file state is ACTIVE
    while uploaded_file.state.name == "PROCESSING":
        print("[INFO] Waiting for Gemini audio processing...")
        time.sleep(3)
        uploaded_file = client.files.get(name=uploaded_file.name)

    if uploaded_file.state.name != "ACTIVE":
        raise RuntimeError(f"Gemini file upload failed with state: {uploaded_file.state.name}")

    courses_list_str = ", ".join(OFFICIAL_COURSES)
    prompt = f"""
당신은 고신대학교 작업치료학과 3학년 강의를 완벽하게 복기하고 전공 서적·아티클 수준으로 깊이 있게 정리하는 AI 튜터입니다.

[2026년 2학기 수강 과목 목록 (반드시 아래 과목명 중 하나로 분류하세요)]
{courses_list_str}
(참고: ADL = 일상생활활동, 연하/삼킴 = 삼킴재활, 지사재 = 지역사회재활, 정신사회 = 사례기반 정신사회작업치료학)

[기본 메타데이터]
- 파일명: {file_path.name}
- 폴더/파일 기반 추정 강좌명: {meta['course']}
- 녹음 기준 날짜: {meta['date']} (상대적 날짜 계산 시 이 날짜를 기준으로 YYYY-MM-DD를 계산하세요. 예: '다음 주 수요일까지', '내일까지')

[작성 원칙 — 매우 중요]
- **지나치게 짧게 요약하지 마세요!** 학생이 나중에 시간 내서 천천히 읽으며 수업 전체 흐름과 교수님의 설명, 임상 예시를 생생하게 리마인드(복기)할 수 있도록 **충분히 풍부한 분량과 서술형 문장**으로 자세히 풀어쓰세요.
- 강의에서 다룬 주요 개념들은 단순 단어 뜻풀이에 그치지 말고, 노트 맨 아래에 **별도의 심화 학습 아티클(블로그 포스트/전공 칼럼처럼 술술 읽히는 긴 글 형태)** 로 깊이 있게 작성해주세요.

오디오 전체를 주의 깊게 듣고 다음 JSON 스키마에 맞춰 한국어로 상세하고 풍부하게 응답하세요:
1. `course_name`: 위 [2026년 2학기 수강 과목 목록] 중 가장 일치하는 공식 과목명을 정확히 선택하세요.
2. `lecture_title`: 오늘 강의의 핵심 주제를 담은 명확한 제목 (파일명에 주차나 번호가 있다면 포함, 예: "10주차 - ...")
3. `summary_3lines`: 오늘 수업의 전체 맥락과 핵심 흐름을 1~2문단으로 자연스럽게 정리한 도입 개요
4. `detailed_notes`: 강의 시간 흐름에 따른 섹션별 상세 강의록 (배열: 각 항목은 `section_title`, `timestamp_hint`, `content`).
   - `content`는 개조식 단답형이 아니라, **교수님이 수업 중에 설명하신 원리, 배경, 임상 사례, 환자 적용 예시, 비유 등을 빠짐없이 담아서 읽을거리로서 충분한 분량(섹션당 최소 2~4문단 이상)으로 상세히 서술**하세요.
5. `exam_and_emphasis`: 교수님/강사가 "시험에 나온다", "중요하다", "국가시험(국시) 빈출이다", "꼭 기억해라"라고 강조한 포인트와 그 이유/맥락 (배열)
6. `key_terms`: 핵심 전공 용어 및 상세 정의 (배열: 각 항목은 `term`, `definition`)
7. `concept_articles`: **강의에서 나온 꼭 공부해야 할 핵심 개념들을 선정하여 맨 밑에 읽을 수 있도록 작성한 심화 아티클 시리즈** (배열, 최소 4~6개 핵심 주제).
   - **분량 요구사항**: 아티클 전체 합산 분량이 **최소 A4 용지 2~3페이지 이상(공백 포함 4,000~7,000자 이상)** 이 되도록 절대 축약하지 말고 전공 교과서·임상 리뷰 논문 수준으로 깊이 있게 풀어서 작성하세요.
   - 각 항목은:
     - `article_title`: 아티클 제목 (예: "📖 [심화 아티클 1] 작업치료에서 이동(Transfer) 훈련의 생체역학적 원리와 임상 중재 프로토콜")
     - `why_important`: 이 개념이 임상 실무 및 작업치료사 국가고시/전공 시험에서 왜 중요한지 핵심 포인트
     - `article_body`: 비전공자나 복습하는 학생이 이 글만 읽어도 개념을 100% 완벽히 이해할 수 있도록 ① 개념의 이론적 배경과 정의 → ② 세부 생리학적/해부학적/임상적 기전 및 단계별 분류 → ③ 실제 환자 사례(Case)에서의 평가 도구 및 작업치료 중재 전략 → ④ 임상 주의사항(금기증) 및 국가고시 시험 대비 핵심 암기 팁까지 **각 아티클당 최소 4~7개의 긴 문단으로 구성된 완결성 있는 장문의 아티클(Article)** 로 작성하세요.
8. `action_items`: 학생이 해야 할 일, 과제, 실습 준비, 퀴즈, 시험 일정, 복습할 범위 등 (배열).
   - 각 항목은:
     - `title`: 해야 할 일 제목 (예: "[일상생활활동] 10주차 과제 제출")
     - `category`: "과제" | "시험" | "퀴즈" | "복습/예습" | "기타" 중 택1
     - `priority`: "높음" | "보통" | "낮음"
     - `due_date`: 마감일/일정 날짜 (반드시 `YYYY-MM-DD` 형식. 강의에서 언급이 없으면 녹음일로부터 3일 뒤 날짜로 기본 지정하되 `is_exact_date`를 false로 설정)
     - `due_time`: 마감 시간 (`HH:MM` 24시간 형식, 언급 없으면 `"23:59"` 또는 시험인 경우 `"09:00"`)
     - `is_exact_date`: 강의 중 명시적인 마감일/시험일이 언급되었으면 `true`, 추천 복습 일정이면 `false`
     - `details`: 세부 요구사항 (제출 방식, 분량, 주의사항 등)
9. `transcript_excerpt`: 강의 주요 발언 및 핵심 흐름 녹취록 (시간 흐름순으로 상세히 정리)
"""

    response_schema = {
        "type": "OBJECT",
        "properties": {
            "course_name": {"type": "STRING"},
            "lecture_title": {"type": "STRING"},
            "summary_3lines": {"type": "STRING"},
            "detailed_notes": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "section_title": {"type": "STRING"},
                        "timestamp_hint": {"type": "STRING"},
                        "content": {"type": "STRING"},
                    },
                    "required": ["section_title", "content"],
                },
            },
            "exam_and_emphasis": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
            },
            "key_terms": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "term": {"type": "STRING"},
                        "definition": {"type": "STRING"},
                    },
                    "required": ["term", "definition"],
                },
            },
            "concept_articles": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "article_title": {"type": "STRING"},
                        "why_important": {"type": "STRING"},
                        "article_body": {"type": "STRING"},
                    },
                    "required": ["article_title", "why_important", "article_body"],
                },
            },
            "action_items": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING"},
                        "category": {"type": "STRING"},
                        "priority": {"type": "STRING"},
                        "due_date": {"type": "STRING"},
                        "due_time": {"type": "STRING"},
                        "is_exact_date": {"type": "BOOLEAN"},
                        "details": {"type": "STRING"},
                    },
                    "required": ["title", "category", "priority", "due_date", "due_time", "is_exact_date", "details"],
                },
            },
            "transcript_excerpt": {"type": "STRING"},
        },
        "required": [
            "course_name",
            "lecture_title",
            "summary_3lines",
            "detailed_notes",
            "exam_and_emphasis",
            "key_terms",
            "concept_articles",
            "action_items",
            "transcript_excerpt",
        ],
    }

    candidate_models = discover_candidate_models(client)
    active_models = list(candidate_models)

    result = None
    last_err = None
    try:
        for attempt in range(1, 5):
            if not active_models:
                break
            next_models: List[str] = []
            for model_name in active_models:
                try:
                    print(f"[INFO] Running {model_name} audio analysis (attempt {attempt})...")
                    response = client.models.generate_content(
                        model=model_name,
                        contents=[uploaded_file, prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=response_schema,
                            temperature=0.3,
                        ),
                    )
                    result = json.loads(response.text)
                    break
                except Exception as err:
                    last_err = err
                    err_str = str(err)
                    print(f"[WARN] Model {model_name} failed, switching to next model: {err_str[:220]}")
                    if "404" in err_str or "NOT_FOUND" in err_str or "not supported" in err_str.lower():
                        continue
                    next_models.append(model_name)
                    time.sleep(2)
            if result is not None:
                break
            active_models = next_models
            if not active_models:
                break
            wait_sec = 10 * (2 ** (attempt - 1))
            print(f"[INFO] Waiting {wait_sec}s before retry round {attempt + 1} across {len(active_models)} model(s)...")
            time.sleep(wait_sec)

        if result is None:
            raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")

        try:
            result["full_transcript"] = generate_full_transcript_with_client(
                client,
                uploaded_file,
                candidate_models,
                result.get("course_name", meta["course"]),
                meta["date"],
            )
        except Exception as tx_err:
            print(f"[WARN] Full transcript generation failed (continuing with note): {tx_err}")
            result["full_transcript"] = ""

        result["full_notes"] = ""
        if result["full_transcript"]:
            try:
                result["full_notes"] = generate_full_notes_with_client(
                    client,
                    result["full_transcript"],
                    candidate_models,
                    result.get("course_name", meta["course"]),
                    meta["date"],
                    result.get("lecture_title", ""),
                )
            except Exception as fn_err:
                print(f"[WARN] 전체 정리 노트 생성 실패 (노트는 계속 저장): {fn_err}")

            if result.get("concept_articles"):
                try:
                    result["concept_articles"] = generate_deep_articles_with_client(
                        client,
                        result["full_transcript"],
                        result["concept_articles"],
                        candidate_models,
                        result.get("course_name", meta["course"]),
                        meta["date"],
                        result.get("lecture_title", ""),
                    )
                except Exception as art_err:
                    print(f"[WARN] 심화 아티클 생성 실패 (짧은 아티클로 계속 저장): {art_err}")
    finally:
        try:
            client.files.delete(name=uploaded_file.name)
        except Exception:
            pass

    if meta["course"] != "미분류 강좌":
        result["course_name"] = meta["course"]
    result["course_name"] = normalize_course_name(result.get("course_name", ""))
    result["recorded_date"] = meta["date"]
    result["source_file"] = str(file_path.relative_to(ROOT_DIR))
    return result


def generate_full_transcript_with_client(
    client: Any,
    uploaded_file: Any,
    candidate_models: List[str],
    course_name: str,
    recorded_date: str,
) -> str:
    """Requests a complete verbatim Korean transcript of the uploaded audio from Gemini."""
    tx_prompt = f"""
당신은 대학교 작업치료학과 강의 오디오를 한 문장도 빠짐없이 정확하게 받아적는 전문 속기사입니다.

[강의 정보]
- 과목명: {course_name}
- 녹음 날짜: {recorded_date}

[전사 원칙 — 매우 중요]
1. 요약하거나 생략하지 말고, 오디오 처음부터 끝까지 교수님과 학생의 모든 발화 내용을 **원문 그대로(Verbatim) 빠짐없이** 한국어로 전사하세요.
2. 문단이나 주제가 바뀔 때마다 `[MM:SS]` 형식의 타임스탬프를 달아주세요. (예: `[00:00]`, `[12:35]`)
3. 전공 의학·작업치료 용어(예: ADL, PDMS-2, BOT-2, Cross Midline, Dysphagia, VFSS 등)는 강의에서 말한 대로 한국어 또는 영문 원어를 정확히 표기하세요.
4. 불필요한 해설이나 마크다운 요약 표를 추가하지 말고, 순수 전체 전사본 텍스트만 출력하세요.
"""
    active_models = list(candidate_models)
    last_err = None
    for attempt in range(1, 5):
        if not active_models:
            break
        next_models: List[str] = []
        for model_name in active_models:
            try:
                print(f"[INFO] Generating full transcript with {model_name} (attempt {attempt})...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=[uploaded_file, tx_prompt],
                    config=types.GenerateContentConfig(
                        temperature=0.1,
                        max_output_tokens=65536,
                    ),
                )
                text = (response.text or "").strip()
                if text:
                    return text
                next_models.append(model_name)
            except Exception as err:
                last_err = err
                err_str = str(err)
                print(f"[WARN] Transcript model {model_name} failed, switching to next model: {err_str[:220]}")
                if "404" in err_str or "NOT_FOUND" in err_str or "not supported" in err_str.lower():
                    continue
                next_models.append(model_name)
                time.sleep(2)
        active_models = next_models
        if not active_models:
            break
        wait_sec = 10 * (2 ** (attempt - 1))
        print(f"[INFO] Waiting {wait_sec}s before transcript retry round {attempt + 1}...")
        time.sleep(wait_sec)
    raise RuntimeError(f"Full transcript generation failed. Last error: {last_err}")


FULL_NOTES_DIR = DATA_DIR / "fullnotes"


def strip_transcript_header(text: str) -> str:
    """전사본 파일 맨 위의 제목·메타 블록(첫 `---` 줄까지)을 떼고 본문만 돌려줍니다."""
    lines = (text or "").splitlines()
    for i, line in enumerate(lines[:30]):
        if line.strip() == "---":
            return "\n".join(lines[i + 1 :]).strip()
    return (text or "").strip()


def full_notes_path_for_lecture(lecture_id: str) -> Path:
    """강의 id(해시 앞 12자리)로 웹에서 불러올 전체 정리 노트 경로를 만듭니다."""
    safe_id = re.sub(r"[^0-9A-Za-z_-]", "", lecture_id or "")
    if not safe_id:
        raise ValueError("lecture_id가 비어 있습니다")
    return FULL_NOTES_DIR / f"{safe_id}.md"


def split_transcript_chunks(body: str, max_chars: int = 9000) -> List[str]:
    """긴 전사본을 빈 줄·타임스탬프 경계에서 max_chars 이하 조각으로 나눕니다 (각 조각을 자세히 정리하기 위해)."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n|\n(?=\[\d{1,2}:\d{2}(?::\d{2})?\])", body or "") if b.strip()]
    chunks: List[str] = []
    cur = ""
    for block in blocks:
        while len(block) > max_chars:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(block[:max_chars])
            block = block[max_chars:]
        if cur and len(cur) + len(block) + 2 > max_chars:
            chunks.append(cur)
            cur = block
        else:
            cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        chunks.append(cur)
    return chunks


def build_full_notes_prompt(
    course_name: str,
    recorded_date: str,
    lecture_title: str,
    transcript_body: str,
    part_index: int = 1,
    part_total: int = 1,
) -> str:
    part_note = ""
    if part_total > 1:
        part_note = (
            f"\n[부분 정보] 이 전사본은 강의 전체 {part_total}개 부분 중 {part_index}번째 부분입니다. "
            "앞뒤 부분은 따로 정리되어 이어 붙여지므로, 이 부분에 나온 내용만 빠짐없이 정리하고 강의 전체 소개나 마무리 문장은 쓰지 마세요.\n"
        )
    return f"""
당신은 작업치료학과 학생을 위해 강의 전체를 빠짐없이 정리하는 조교입니다.
아래는 한 강의의 전체 전사본입니다. 이 강의를 듣지 않은 사람도 이 노트만 읽고 강의 내용 전체를 이해하고 시험을 준비할 수 있도록 정리하세요.

[강의 정보]
- 과목명: {course_name}
- 날짜: {recorded_date}
- 강의명: {lecture_title}
{part_note}
[정리 원칙]
1. 강의 처음부터 끝까지 **다룬 순서대로 모든 주제**를 정리하세요. 일부만 고르거나 요약으로 줄이지 마세요.
2. 주제마다 `## 제목` 을 달고, 그 아래에 교수님 설명을 문장과 글머리표(`-`)로 자세히 풀어 쓰세요. 하위 개념은 `###` 를 쓰세요.
3. 정의, 분류, 평가도구 이름과 항목, 절차·순서, 수치·기준, 임상 사례와 예시, 학생 질문과 답변을 모두 포함하세요.
4. 교수님이 "시험에 나온다", "중요하다", "꼭 외워라" 등으로 강조한 부분은 문장 앞에 **[중요]** 를 붙이세요.
5. 전공 용어는 강의에서 말한 대로 한국어와 영문 원어를 함께 적으세요. (예: 편측 무시(Unilateral Neglect))
6. 잡담, 출석, 소음, 기계 조작 같은 강의와 무관한 내용은 빼세요.
7. 분량은 전사본의 약 40~50% 정도로, 충분히 길고 자세하게 쓰세요. 짧게 줄인 요약은 실패입니다.
8. 마크다운 본문만 출력하세요. 맨 앞에 강의 제목(`#`)이나 인사말, 맺음말은 쓰지 마세요.

[전체 전사본]
{transcript_body}
"""


def _generate_notes_part(client: Any, prompt: str, candidate_models: List[str], min_len: int) -> str:
    last_err = None
    active_models = list(candidate_models)
    for attempt in range(1, 4):
        next_models: List[str] = []
        for model_name in active_models:
            try:
                print(f"[INFO] 전체 정리 노트 생성 중: {model_name} (시도 {attempt})")
                response = client.models.generate_content(
                    model=model_name,
                    contents=[prompt],
                    config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=32768),
                )
                text = (response.text or "").strip()
                if len(text) >= min_len:
                    return text
                print(f"[WARN] {model_name} 정리 노트가 너무 짧습니다 ({len(text)}자). 다음 모델로 넘어갑니다.")
                next_models.append(model_name)
            except Exception as err:
                last_err = err
                err_str = str(err)
                print(f"[WARN] 정리 노트 모델 {model_name} 실패: {err_str[:220]}")
                if "404" in err_str or "NOT_FOUND" in err_str or "not supported" in err_str.lower():
                    continue
                next_models.append(model_name)
                time.sleep(2)
        active_models = next_models
        if not active_models:
            break
        wait_sec = 15 * attempt
        print(f"[INFO] {wait_sec}초 기다린 뒤 정리 노트를 다시 시도합니다...")
        time.sleep(wait_sec)
    raise RuntimeError(f"전체 정리 노트 생성 실패. 마지막 오류: {last_err}")


def generate_full_notes_with_client(
    client: Any,
    transcript_text: str,
    candidate_models: List[str],
    course_name: str,
    recorded_date: str,
    lecture_title: str,
) -> str:
    """전체 전사본을 몇 조각으로 나눠 조각마다 자세히 정리한 뒤, 강의 순서대로 이어 붙인 정리 노트(markdown)를 만듭니다."""
    body = strip_transcript_header(transcript_text)
    if len(body) < 200:
        raise ValueError(f"전사본이 너무 짧아 정리 노트를 만들 수 없습니다 ({len(body)}자)")
    # 긴 출력에 강한 모델을 먼저 씁니다 (lite 모델은 정리가 짧아지는 경향)
    preferred = [m for m in candidate_models if "flash" in m and "lite" not in m]
    models = preferred + [m for m in candidate_models if m not in preferred]
    chunks = split_transcript_chunks(body)
    parts: List[str] = []
    for idx, chunk in enumerate(chunks, 1):
        print(f"[INFO] 정리 노트 {idx}/{len(chunks)} 부분 ({len(chunk):,}자)")
        prompt = build_full_notes_prompt(course_name, recorded_date, lecture_title, chunk, idx, len(chunks))
        min_len = max(200, min(1500, len(chunk) // 10))
        parts.append(_generate_notes_part(client, prompt, models, min_len))
        if idx < len(chunks):
            time.sleep(2)
    return "\n\n".join(p.strip() for p in parts)


ARTICLES_DIR = DATA_DIR / "articles"


def articles_path_for_lecture(lecture_id: str) -> Path:
    """강의 id로 웹에서 불러올 심화 아티클(JSON) 경로를 만듭니다."""
    safe_id = re.sub(r"[^0-9A-Za-z_-]", "", lecture_id or "")
    if not safe_id:
        raise ValueError("lecture_id가 비어 있습니다")
    return ARTICLES_DIR / f"{safe_id}.json"


def build_deep_articles_prompt(
    course_name: str,
    recorded_date: str,
    lecture_title: str,
    articles: List[Dict[str, Any]],
    transcript_body: str,
) -> str:
    topic_lines = "\n".join(
        f"{i}. {a.get('article_title', '').strip()} — {a.get('why_important', '').strip()}"
        for i, a in enumerate(articles, 1)
    )
    return f"""
당신은 작업치료학과 교수님의 강의를 바탕으로 학생용 심화 학습 아티클을 쓰는 전문 집필자입니다.
아래 강의 전사본에서 고른 핵심 개념 {len(articles)}개에 대해, 각각 한 편의 완결된 학습 아티클을 쓰세요.

[강의 정보]
- 과목명: {course_name}
- 날짜: {recorded_date}
- 강의명: {lecture_title}

[아티클 주제 (이 순서와 개수 그대로)]
{topic_lines}

[아티클 작성 원칙]
1. 주제마다 **2,000~3,500자** 분량의 마크다운 본문(article_body)을 쓰세요. 짧은 요약은 실패입니다.
2. 본문은 다음 소제목(`###`)으로 구성하세요:
   - `### 개념 정의` — 정확한 정의와 영문 원어
   - `### 강의에서 다룬 내용` — 교수님이 실제로 설명한 내용, 예시, 사례를 전사본에 근거해 자세히
   - `### 핵심 정리` — 분류, 기준, 절차, 평가 항목을 글머리표나 표(`| |`)로
   - `### 임상 적용` — 작업치료 현장에서 어떻게 쓰이는지, 실제 사례 흐름
   - `### 시험 포인트` — 국가고시·중간/기말에 나올 만한 내용, 헷갈리기 쉬운 개념 비교. 교수님이 강조한 부분은 **[중요]** 를 붙이기
3. 강의에서 다룬 내용을 중심으로 쓰되, 이해에 꼭 필요한 일반적인 전공 지식은 보충해도 됩니다. 확실하지 않은 수치나 출처는 지어내지 마세요.
4. article_title 은 주제 제목을 그대로 쓰고, why_important 는 이 개념이 왜 중요한지 2~3문장으로 쓰세요.

[강의 전체 전사본]
{transcript_body}
"""


def merge_deep_articles(original: List[Dict[str, Any]], generated: Any) -> List[Dict[str, Any]]:
    """새로 쓴 아티클을 원래 순서에 맞춰 합칩니다. 새 본문이 더 짧거나 비어 있으면 원래 아티클을 그대로 둡니다."""
    gen_list = generated if isinstance(generated, list) else []
    merged: List[Dict[str, Any]] = []
    for idx, orig in enumerate(original):
        cand = gen_list[idx] if idx < len(gen_list) and isinstance(gen_list[idx], dict) else {}
        body = str(cand.get("article_body", "") or "").strip()
        if len(body) > len(str(orig.get("article_body", "") or "")):
            merged.append(
                {
                    "article_title": orig.get("article_title") or cand.get("article_title", ""),
                    "why_important": str(cand.get("why_important", "") or "").strip() or orig.get("why_important", ""),
                    "article_body": body,
                }
            )
        else:
            merged.append(dict(orig))
    return merged


def generate_deep_articles_with_client(
    client: Any,
    transcript_text: str,
    articles: List[Dict[str, Any]],
    candidate_models: List[str],
    course_name: str,
    recorded_date: str,
    lecture_title: str,
) -> List[Dict[str, Any]]:
    """강의 전사본을 근거로 핵심 개념 아티클을 길고 자세한 학습 아티클로 다시 씁니다."""
    if not articles:
        return []
    body = strip_transcript_header(transcript_text)
    if len(body) < 200:
        raise ValueError(f"전사본이 너무 짧아 아티클을 쓸 수 없습니다 ({len(body)}자)")
    prompt = build_deep_articles_prompt(course_name, recorded_date, lecture_title, articles, body[:120000])
    schema = {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": {
                "article_title": {"type": "STRING"},
                "why_important": {"type": "STRING"},
                "article_body": {"type": "STRING"},
            },
            "required": ["article_title", "why_important", "article_body"],
        },
    }
    preferred = [m for m in candidate_models if "flash" in m and "lite" not in m]
    models = preferred + [m for m in candidate_models if m not in preferred]
    last_err = None
    for attempt in range(1, 4):
        for model_name in models:
            try:
                print(f"[INFO] 심화 아티클 작성 중: {model_name} (시도 {attempt}, {len(articles)}편)")
                response = client.models.generate_content(
                    model=model_name,
                    contents=[prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.3,
                        max_output_tokens=65536,
                    ),
                )
                merged = merge_deep_articles(articles, json.loads(response.text or "[]"))
                grown = sum(
                    1 for o, m in zip(articles, merged) if len(m["article_body"]) > len(o.get("article_body", "")) * 2
                )
                if grown >= max(1, len(articles) // 2):
                    return merged
                print(f"[WARN] {model_name} 아티클이 충분히 길지 않습니다 ({grown}/{len(articles)}편만 길어짐).")
            except Exception as err:
                last_err = err
                print(f"[WARN] 아티클 모델 {model_name} 실패: {str(err)[:220]}")
                time.sleep(2)
        time.sleep(15 * attempt)
    raise RuntimeError(f"심화 아티클 생성 실패. 마지막 오류: {last_err}")


def write_deep_articles_file(lecture_id: str, articles: List[Dict[str, Any]]) -> Path:
    path = articles_path_for_lecture(lecture_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"concept_articles": articles}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[INFO] 심화 아티클 저장: {path.relative_to(ROOT_DIR)}")
    return path


def demote_markdown_headings(md: str, levels: int = 1) -> str:
    """노트 안에 끼워 넣을 때 제목 단계를 한 칸씩 내립니다 (`## 주제` → `### 주제`). 코드 블록 안은 건드리지 않습니다."""
    out: List[str] = []
    in_code = False
    for line in (md or "").splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        if not in_code and re.match(r"^#{1,5}\s", line):
            line = "#" * levels + line
        out.append(line)
    return "\n".join(out)


def write_full_notes_file(lecture_id: str, full_notes: str) -> Path:
    path = full_notes_path_for_lecture(lecture_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(full_notes.strip() + "\n", encoding="utf-8")
    print(f"[INFO] 전체 정리 노트 저장: {path.relative_to(ROOT_DIR)}")
    return path


def discover_candidate_models(client: Any) -> List[str]:
    """Builds an ordered fallback list of working Gemini models (3.x, 2.5, 2.0)."""
    preferred = [
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3.8-flash",
        "gemini-2.5-pro",
        "gemini-3.5-pro",
        "gemini-2.0-flash",
    ]
    available: List[str] = []
    try:
        for m in client.models.list():
            m_name = getattr(m, "name", "")
            if m_name.startswith("models/"):
                m_name = m_name[len("models/") :]
            if any(v in m_name for v in ("gemini-3", "gemini-2.5", "gemini-2.0")) and (
                "flash" in m_name or "pro" in m_name
            ):
                if not any(skip in m_name for skip in ("tts", "image", "embedding", "aqa", "robotics", "thinking")):
                    available.append(m_name)
    except Exception as e:
        print(f"[WARN] Could not list models dynamically: {e}")
        return preferred

    ordered = [m for m in preferred if m in available]
    for m in available:
        if m not in ordered:
            ordered.append(m)
    if not ordered:
        return preferred
    print(f"[INFO] Available Gemini failover models ({len(ordered)}): {ordered}")
    return ordered


def transcript_path_for_lecture(course_name: str, recorded_date: str, lecture_title: str) -> Path:
    course = re.sub(r'[\\/*?:"<>|]', "_", course_name).strip() or "미분류"
    safe_title = re.sub(r'[\\/*?:"<>|]', "_", lecture_title).strip()[:50] or "강의"
    course_dir = TRANSCRIPTS_DIR / course
    return course_dir / f"{recorded_date}_{safe_title}.md"


def write_transcript_file(
    course_name: str,
    recorded_date: str,
    lecture_title: str,
    source_file: str,
    transcript_text: str,
) -> Path:
    tx_path = transcript_path_for_lecture(course_name, recorded_date, lecture_title)
    tx_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# 🎙️ {recorded_date} | [{course_name}] {lecture_title} (전체 전사본)",
        "",
        f"- **녹음 일자**: {recorded_date}",
        f"- **과목명**: {course_name}",
        f"- **원본 파일**: `{source_file}`",
        "",
        "---",
        "",
        transcript_text.strip(),
        "",
    ]
    tx_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[INFO] Saved full transcript: {tx_path.relative_to(ROOT_DIR)}")
    return tx_path


def write_markdown_note(analysis: Dict[str, Any]) -> Path:
    course = re.sub(r'[\\/*?:"<>|]', "_", analysis["course_name"]).strip() or "미분류"
    date_str = analysis["recorded_date"]
    safe_title = re.sub(r'[\\/*?:"<>|]', "_", analysis["lecture_title"]).strip()[:50]

    course_dir = NOTES_DIR / course
    course_dir.mkdir(parents=True, exist_ok=True)
    md_path = course_dir / f"{date_str}_{safe_title}.md"

    lines = [
        f"# 📅 {date_str} | [{analysis['course_name']}] {analysis['lecture_title']}",
        "",
        f"- **녹음 일자**: {date_str}",
        f"- **원본 파일**: `{analysis['source_file']}`",
        "",
        "## 📌 강의 전체 맥락 & 핵심 개요",
        analysis["summary_3lines"],
        "",
    ]
    if analysis.get("full_notes"):
        lines.extend(["## 🧾 강의 전체 정리", "", demote_markdown_headings(analysis["full_notes"].strip()), ""])
    lines += [
        "## ✅ 해야 할 일 (Action Items & 과제/시험)",
    ]

    if analysis.get("action_items"):
        for item in analysis["action_items"]:
            exact_badge = "📅 확정 일정" if item.get("is_exact_date") else "💡 권장 복습/할일"
            lines.append(
                f"- [ ] **[{item['category']}] {item['title']}** "
                f"(마감: `{item['due_date']} {item.get('due_time', '23:59')}` | 중요도: {item['priority']} | {exact_badge})"
            )
            if item.get("details"):
                lines.append(f"  - {item['details']}")
    else:
        lines.append("- 추출된 과제나 특별 할 일이 없습니다.")

    lines.extend(["", "## ⭐ 교수님 강조 & 국가고시/시험 출제 포인트"])
    if analysis.get("exam_and_emphasis"):
        for emp in analysis["exam_and_emphasis"]:
            lines.append(f"- 🔥 {emp}")
    else:
        lines.append("- 별도 시험 강조 사항 없음")

    lines.extend(["", "## 📖 리마인드를 위한 섹션별 상세 강의록"])
    for idx, sec in enumerate(analysis.get("detailed_notes", []), 1):
        ts = f" ({sec['timestamp_hint']})" if sec.get("timestamp_hint") else ""
        lines.append(f"### {idx}. {sec['section_title']}{ts}")
        lines.append(sec["content"])
        lines.append("")

    lines.extend(["## 🔑 핵심 용어 정리", "| 용어 | 설명 |", "| --- | --- |"])
    for kt in analysis.get("key_terms", []):
        term = kt["term"].replace("|", "\\|")
        defn = kt["definition"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| **{term}** | {defn} |")

    if analysis.get("concept_articles"):
        lines.extend(["", "---", "", "## 📚 공부해야 할 핵심 개념 심화 아티클 (Study Articles)"])
        for art in analysis["concept_articles"]:
            lines.append(f"### {art['article_title']}")
            lines.append(f"> 💡 **핵심 중요도**: {art['why_important']}")
            lines.append("")
            lines.append(art["article_body"])
            lines.append("")

    lines.extend(["", "## 🎙️ 주요 녹취록 흐름", analysis.get("transcript_excerpt", "")])

    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[INFO] Saved Markdown lecture note: {md_path.relative_to(ROOT_DIR)}")
    return md_path


def ensure_notion_course_folders() -> Dict[str, str]:
    """
    Ensures that all OFFICIAL_COURSES have a dedicated folder sub-page inside NOTION_PARENT_PAGE_ID.
    Returns a dictionary mapping course_name -> notion_page_id.
    """
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        return {}

    parent_page_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or "424c5c90104580a8a342d929114d2402"
    if "notion." in parent_page_id:
        m = re.search(r"([0-9a-fA-F]{32})", parent_page_id.replace("-", ""))
        if m:
            parent_page_id = m.group(1)

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    course_map: Dict[str, str] = {}
    try:
        blocks_resp = requests.get(
            f"https://api.notion.com/v1/blocks/{parent_page_id}/children?page_size=100",
            headers=headers,
            timeout=20,
        )
        existing_subpages: Dict[str, str] = {}
        if blocks_resp.ok:
            for blk in blocks_resp.json().get("results", []):
                if blk.get("type") == "child_page":
                    cp_title = blk.get("child_page", {}).get("title", "")
                    existing_subpages[cp_title] = blk["id"]

        for course in OFFICIAL_COURSES:
            matched_id = None
            for title, pid in existing_subpages.items():
                if course.lower() in title.lower():
                    matched_id = pid
                    break
            if matched_id:
                course_map[course] = matched_id
            else:
                folder_title = f"[{course}]"
                folder_payload = {
                    "parent": {"page_id": parent_page_id},
                    "icon": {"type": "emoji", "emoji": "📂"},
                    "properties": {
                        "title": {"title": [{"text": {"content": folder_title}}]},
                    },
                }
                f_resp = requests.post(
                    "https://api.notion.com/v1/pages", headers=headers, json=folder_payload, timeout=20
                )
                if f_resp.ok:
                    course_map[course] = f_resp.json()["id"]
                    print(f"[INFO] Pre-created Notion course folder: {folder_title}")
    except Exception as e:
        print(f"[WARN] ensure_notion_course_folders error: {e}")

    return course_map


def append_paragraph_chunks(blocks_list: List[Dict[str, Any]], text: str) -> None:
    """Splits long multi-paragraph text into Notion paragraph blocks respecting the 2000-char limit."""
    for para in text.split("\n\n"):
        cleaned = para.strip()
        if not cleaned:
            continue
        for i in range(0, len(cleaned), 1800):
            blocks_list.append(
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": cleaned[i : i + 1800]}}]
                    },
                }
            )


def sync_to_notion(analysis: Dict[str, Any]) -> Optional[str]:
    """
    Syncs the analyzed lecture note, detailed reading notes, and bottom concept study articles to Notion.
    Supports multi-batch block appending when total blocks exceed Notion's 100-block per request limit.
    """
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        print("[INFO] NOTION_TOKEN not set; skipping Notion sync.")
        return None

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    lecture_db_id = os.environ.get("NOTION_LECTURE_DB_ID", "").strip()
    task_db_id = os.environ.get("NOTION_TASK_DB_ID", "").strip()
    parent_page_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or "424c5c90104580a8a342d929114d2402"
    if "notion." in parent_page_id:
        m = re.search(r"([0-9a-fA-F]{32})", parent_page_id.replace("-", ""))
        if m:
            parent_page_id = m.group(1)

    weekday_names = ["월", "화", "수", "목", "금", "토", "일"]
    rec_date_str = analysis["recorded_date"]
    try:
        dt_obj = datetime.strptime(rec_date_str, "%Y-%m-%d")
        date_with_day = f"{rec_date_str} ({weekday_names[dt_obj.weekday()]}요일)"
    except ValueError:
        date_with_day = rec_date_str

    # Build rich children blocks for the lecture page (with prominent Date header at top)
    children: List[Dict[str, Any]] = [
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "icon": {"type": "emoji", "emoji": "📅"},
                "rich_text": [
                    {
                        "type": "text",
                        "text": {
                            "content": (
                                f"📅 강의 녹음 일자: {date_with_day}\n"
                                f"🎓 강좌명: {analysis['course_name']} | 원본 파일: {Path(analysis.get('source_file', '')).name}\n\n"
                                f"📌 강의 전체 개요:\n{analysis['summary_3lines'][:1600]}"
                            )
                        },
                    }
                ],
            },
        },
        {
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": "✅ 해야 할 것 (과제 / 시험 / 복습)"}}]},
        },
    ]

    today_kst_str = get_today_kst()
    for item in analysis.get("action_items", []):
        if is_date_expired(item.get("due_date", ""), today_kst_str):
            continue
        todo_text = f"[{item['category']}] {item['title']} (마감: {item['due_date']} {item.get('due_time', '23:59')}) — {item.get('details', '')}"
        children.append(
            {
                "object": "block",
                "type": "to_do",
                "to_do": {
                    "rich_text": [{"type": "text", "text": {"content": todo_text[:1900]}}],
                    "checked": False,
                },
            }
        )

    if analysis.get("exam_and_emphasis"):
        children.append(
            {
                "object": "block",
                "type": "heading_2",
                "heading_2": {"rich_text": [{"type": "text", "text": {"content": "⭐ 교수님 강조 & 국가고시/시험 포인트"}}]},
            }
        )
        for emp in analysis["exam_and_emphasis"]:
            children.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {
                        "rich_text": [{"type": "text", "text": {"content": emp[:1900]}}]
                    },
                }
            )

    children.append(
        {
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": "📖 리마인드를 위한 섹션별 상세 강의록"}}]},
        }
    )

    for sec in analysis.get("detailed_notes", []):
        ts = f" ({sec['timestamp_hint']})" if sec.get("timestamp_hint") else ""
        children.append(
            {
                "object": "block",
                "type": "heading_3",
                "heading_3": {
                    "rich_text": [{"type": "text", "text": {"content": f"{sec['section_title']}{ts}"[:1900]}}]
                },
            }
        )
        append_paragraph_chunks(children, sec["content"])

    if analysis.get("key_terms"):
        children.append(
            {
                "object": "block",
                "type": "heading_2",
                "heading_2": {"rich_text": [{"type": "text", "text": {"content": "🔑 주요 전공 용어 체크"}}]},
            }
        )
        for kt in analysis["key_terms"]:
            children.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {
                        "rich_text": [
                            {"type": "text", "text": {"content": f"{kt['term']}: {kt['definition']}"[:1900]}}
                        ]
                    },
                }
            )

    # Format title concisely for mobile screens: "MM/DD N주차 제목" (e.g., "10/28 1주차 지역사회중심재활(CBR) 운영 예시")
    page_title = build_clean_lecture_page_title(
        rec_date_str=rec_date_str,
        course_name=analysis["course_name"],
        source_file=analysis.get("source_file", ""),
        raw_lecture_title=analysis["lecture_title"],
    )

    created_url = None
    created_page_id = None

    # Create lecture page in Database or Parent Page with first 95 blocks
    if lecture_db_id:
        payload = {
            "parent": {"database_id": lecture_db_id},
            "icon": {"type": "emoji", "emoji": "📝"},
            "properties": {
                "Name": {"title": [{"text": {"content": page_title}}]},
            },
            "children": children[:95],
        }
        resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=30)
        if resp.ok:
            created_url = resp.json().get("url")
            created_page_id = resp.json().get("id")
            print(f"[INFO] Created Notion Lecture DB page: {created_url}")
        else:
            print(f"[WARN] Notion Lecture DB insert failed ({resp.status_code}): {resp.text}")

    elif parent_page_id:
        course_folder_page_id = parent_page_id
        course_folder_title = f"[{analysis['course_name']}]"
        try:
            blocks_resp = requests.get(
                f"https://api.notion.com/v1/blocks/{parent_page_id}/children?page_size=100",
                headers=headers,
                timeout=20,
            )
            if blocks_resp.ok:
                found_subpage = None
                for blk in blocks_resp.json().get("results", []):
                    if blk.get("type") == "child_page":
                        cp_title = blk.get("child_page", {}).get("title", "")
                        if analysis["course_name"].lower() in cp_title.lower():
                            found_subpage = blk["id"]
                            break
                if found_subpage:
                    course_folder_page_id = found_subpage
                else:
                    folder_payload = {
                        "parent": {"page_id": parent_page_id},
                        "icon": {"type": "emoji", "emoji": "📂"},
                        "properties": {
                            "title": {"title": [{"text": {"content": course_folder_title}}]},
                        },
                    }
                    f_resp = requests.post(
                        "https://api.notion.com/v1/pages", headers=headers, json=folder_payload, timeout=20
                    )
                    if f_resp.ok:
                        course_folder_page_id = f_resp.json()["id"]
                        print(f"[INFO] Created Notion course folder page: {course_folder_title}")
        except Exception as e:
            print(f"[WARN] Could not resolve course subfolder in Notion, using root page: {e}")

        payload = {
            "parent": {"page_id": course_folder_page_id},
            "icon": {"type": "emoji", "emoji": "📝"},
            "properties": {
                "title": {"title": [{"text": {"content": page_title}}]},
            },
            "children": children[:95],
        }
        resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=30)
        if resp.ok:
            created_url = resp.json().get("url")
            created_page_id = resp.json().get("id")
            print(f"[INFO] Created Notion child page inside course folder: {created_url}")
        else:
            print(f"[WARN] Notion parent page insert failed ({resp.status_code}): {resp.text}")

    # Append remaining blocks in batches of 90 if the long-form lecture notes exceed 95 blocks
    if created_page_id and len(children) > 95:
        for offset in range(95, len(children), 90):
            batch = children[offset : offset + 90]
            app_resp = requests.patch(
                f"https://api.notion.com/v1/blocks/{created_page_id}/children",
                headers=headers,
                json={"children": batch},
                timeout=30,
            )
            if not app_resp.ok:
                print(f"[WARN] Notion block append failed at offset {offset}: {app_resp.text}")

    # Sync active (non-expired) action items to Notion TASKBOARD (DB or page, auto-discovered or via NOTION_TASK_DB_ID)
    if analysis.get("action_items"):
        try:
            added_tb = sync_action_items_to_taskboard(
                headers=headers,
                parent_page_id=parent_page_id,
                course_name=analysis["course_name"],
                action_items=analysis["action_items"],
            )
            if added_tb > 0:
                print(f"[INFO] Notion TASKBOARD에 새 할 일 {added_tb}건 등록 완료")
        except Exception as tb_err:
            print(f"[WARN] Notion TASKBOARD 동기화 실패 (계속 진행): {tb_err}")

    return created_url


def update_ics_calendar(state: Dict[str, Any]) -> None:
    """
    Generates an iCalendar (.ics) feed at `docs/calendar.ics` containing all extracted action items
    with VALARM notifications (1 day before & 2 hours before).
    Samsung Calendar (via Google Account or URL subscription) automatically syncs this feed and triggers native alarms.
    """
    cal = Calendar()
    cal.add("prodid", "-//LectureRecord AI//Samsung Calendar Feed//KO")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "PUBLISH")
    cal.add("x-wr-calname", "🎓 통합 학업 태스크 (강의·카톡·사캠)")
    cal.add("x-wr-timezone", "Asia/Seoul")

    source_icon = {"kakao": "💬 ", "cybercampus": "🏫 ", "manual": "✍️ ", "lecture": ""}

    for task in state.get("tasks", []):
        event = Event()
        uid = task.get("id") or hashlib.md5(f"{task['course']}_{task['title']}_{task['due_date']}".encode()).hexdigest()
        event.add("uid", f"{uid}@lecturerecord.ai")

        prefix = source_icon.get(task.get("source", "lecture"), "")
        raw_title = task["title"]
        if raw_title.startswith(f"[{task['course']}]"):
            summary = f"{prefix}{raw_title}"
        else:
            summary = f"{prefix}[{task['course']}] {raw_title}"
        event.add("summary", summary)

        due_date_str = task.get("due_date", datetime.now(KST).strftime("%Y-%m-%d"))
        due_time_str = task.get("due_time", "23:59")
        try:
            dt_naive = datetime.strptime(f"{due_date_str} {due_time_str}", "%Y-%m-%d %H:%M")
        except ValueError:
            dt_naive = datetime.now() + timedelta(days=3)

        dt_start = KST.localize(dt_naive - timedelta(hours=1))
        dt_end = KST.localize(dt_naive)

        event.add("dtstart", dt_start)
        event.add("dtend", dt_end)
        event.add("dtstamp", datetime.now(pytz.utc))

        desc_lines = [
            f"출처: {task.get('source_label') or '강의 녹음'}",
            f"강좌: {task['course']}",
            f"강의명: {task.get('lecture_title', '')}",
            f"분류: {task.get('category', '과제')} | 중요도: {task.get('priority', '보통')}",
            f"세부사항: {task.get('details', '')}",
        ]
        if task.get("source_url"):
            desc_lines.append(f"원문 링크: {task['source_url']}")
        if task.get("notion_url"):
            desc_lines.append(f"노션 노트: {task['notion_url']}")
        event.add("description", "\n".join(desc_lines))

        # Alarm 1: 1 day before
        alarm_1d = Alarm()
        alarm_1d.add("action", "DISPLAY")
        alarm_1d.add("description", f"⏰ 내일 마감: {summary}")
        alarm_1d.add("trigger", timedelta(days=-1))
        event.add_component(alarm_1d)

        # Alarm 2: 2 hours before
        alarm_2h = Alarm()
        alarm_2h.add("action", "DISPLAY")
        alarm_2h.add("description", f"🚨 2시간 전: {summary}")
        alarm_2h.add("trigger", timedelta(hours=-2))
        event.add_component(alarm_2h)

        cal.add_component(event)

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    ICS_FILE.write_bytes(cal.to_ical())
    print(f"[INFO] Updated iCalendar feed: {ICS_FILE.relative_to(ROOT_DIR)} ({len(state.get('tasks', []))} events)")


def push_to_google_calendar(analysis: Dict[str, Any], notion_url: Optional[str]) -> None:
    """
    Optional direct push to Google Calendar API if GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_CALENDAR_ID are configured.
    Since Galaxy Samsung Calendar natively syncs with the user's Google Calendar, events appear immediately on the phone with reminders.
    """
    sa_json_str = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
    if not sa_json_str or not calendar_id:
        return

    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        sa_info = json.loads(sa_json_str)
        creds = service_account.Credentials.from_service_account_info(
            sa_info, scopes=["https://www.googleapis.com/auth/calendar"]
        )
        service = build("calendar", "v3", credentials=creds)

        for item in analysis.get("action_items", []):
            due_date_str = item.get("due_date")
            due_time_str = item.get("due_time", "23:59")
            try:
                dt_naive = datetime.strptime(f"{due_date_str} {due_time_str}", "%Y-%m-%d %H:%M")
            except ValueError:
                continue

            dt_end = KST.localize(dt_naive)
            dt_start = dt_end - timedelta(hours=1)

            event_body = {
                "summary": f"[{analysis['course_name']}] {item['title']}",
                "description": (
                    f"분류: {item['category']} | 중요도: {item['priority']}\n"
                    f"세부 내용: {item.get('details', '')}\n"
                    f"강의: {analysis['lecture_title']} ({analysis['recorded_date']})\n"
                    + (f"노션 링크: {notion_url}" if notion_url else "")
                ),
                "start": {"dateTime": dt_start.isoformat(), "timeZone": "Asia/Seoul"},
                "end": {"dateTime": dt_end.isoformat(), "timeZone": "Asia/Seoul"},
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "popup", "minutes": 24 * 60},
                        {"method": "popup", "minutes": 120},
                    ],
                },
            }
            created = service.events().insert(calendarId=calendar_id, body=event_body).execute()
            print(f"[INFO] Pushed event to Google/Samsung Calendar: {created.get('htmlLink')}")
    except Exception as e:
        print(f"[WARN] Google Calendar direct push failed: {e}")


# 공유 폴더 ID 는 링크만 알면 녹음을 받을 수 있어서 공개 코드에 두지 않고 비밀값(GOOGLE_DRIVE_FOLDER_ID)으로만 받습니다.
DEFAULT_GOOGLE_DRIVE_FOLDER_ID = ""


def pull_from_google_drive(state: Dict[str, Any]) -> None:
    """
    Pulls new audio recordings uploaded via Galaxy FolderSync from Google Drive into `recordings/`.
    Supports two modes:
    1. Public/Shared Link Mode (Zero-config): Scrapes embeddedfolderview and downloads files directly using file IDs.
    2. Service Account Mode (if GOOGLE_SERVICE_ACCOUNT_JSON is provided): Uses Google Drive API v3.
    """
    folder_id = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "").strip() or DEFAULT_GOOGLE_DRIVE_FOLDER_ID
    if "drive.google.com" in folder_id:
        m = re.search(r"folders/([a-zA-Z0-9_-]+)", folder_id)
        if m:
            folder_id = m.group(1)
    if not folder_id:
        print("[WARN] GOOGLE_DRIVE_FOLDER_ID 비밀값이 없어 Drive 녹음 동기화를 건너뜁니다.")
        return

    sa_json_str = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    downloaded_drive_ids = state.setdefault("processed_drive_ids", {})

    # Mode 1: Service Account API (if configured)
    if sa_json_str:
        try:
            import io
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
            from googleapiclient.http import MediaIoBaseDownload

            sa_info = json.loads(sa_json_str)
            creds = service_account.Credentials.from_service_account_info(
                sa_info, scopes=["https://www.googleapis.com/auth/drive.readonly"]
            )
            drive_service = build("drive", "v3", credentials=creds)

            def scan_drive_folder_api(parent_id: str, course_prefix: str = "") -> None:
                query = f"'{parent_id}' in parents and trashed = false"
                results = (
                    drive_service.files()
                    .list(q=query, fields="files(id, name, mimeType)", pageSize=100)
                    .execute()
                )
                for item in results.get("files", []):
                    f_id = item["id"]
                    f_name = item["name"]
                    f_mime = item.get("mimeType", "")

                    if f_mime == "application/vnd.google-apps.folder":
                        scan_drive_folder_api(f_id, f_name)
                    else:
                        ext = Path(f_name).suffix.lower()
                        if ext in SUPPORTED_EXTENSIONS and not drive_file_is_done(downloaded_drive_ids, f_id):
                            target_dir = RECORDINGS_DIR / course_prefix if course_prefix else RECORDINGS_DIR
                            target_dir.mkdir(parents=True, exist_ok=True)
                            local_path = target_dir / f_name

                            print(f"[INFO] Downloading new recording from Google Drive API: {f_name}")
                            request = drive_service.files().get_media(fileId=f_id)
                            with io.FileIO(str(local_path), "wb") as fh:
                                downloader = MediaIoBaseDownload(fh, request)
                                done = False
                                while not done:
                                    _, done = downloader.next_chunk()
                            local_path = apply_recording_date(local_path, f_name)

                            downloaded_drive_ids[f_id] = {
                                "name": f_name,
                                "downloaded_at": datetime.now(KST).isoformat(),
                                "local_path": str(local_path.relative_to(ROOT_DIR)),
                                "done": False,
                            }

            scan_drive_folder_api(folder_id)
            return
        except Exception as e:
            print(f"[WARN] Service Account Google Drive sync failed, falling back to public link mode: {e}")

    # Mode 2: Zero-auth Public Shared Folder Mode
    def scan_public_folder(current_folder_id: str, course_prefix: str = "") -> None:
        embed_url = f"https://drive.google.com/embeddedfolderview?id={current_folder_id}#list"
        try:
            resp = requests.get(embed_url, timeout=20)
            if not resp.ok:
                print(f"[WARN] Could not access public Drive folder {current_folder_id}: HTTP {resp.status_code}")
                return
            html = resp.text
        except Exception as e:
            print(f"[WARN] Failed to fetch public Drive folder {current_folder_id}: {e}")
            return

        # Split by each flip-entry block
        parts = html.split('<div class="flip-entry"')
        for part in parts[1:]:
            id_m = re.search(r'id="entry-([a-zA-Z0-9_-]+)"', part)
            title_m = re.search(r'<div class="flip-entry-title">([^<]+)</div>', part)
            if id_m and title_m:
                process_public_entry(id_m.group(1), title_m.group(1).strip(), part, course_prefix)

    def parse_drive_mod_date(block_html: str) -> str:
        mod_m = re.search(r'<div class="flip-entry-last-modified"><div>([^<]+)</div>', block_html)
        if not mod_m:
            return datetime.now(KST).strftime("%Y-%m-%d")
        raw_mod = mod_m.group(1).strip()
        now_kst = datetime.now(KST)
        # Format like "Nov 16", "Oct 26"
        for fmt in ["%b %d", "%B %d"]:
            try:
                parsed = datetime.strptime(raw_mod, fmt)
                return f"{now_kst.year}-{parsed.month:02d}-{parsed.day:02d}"
            except ValueError:
                pass
        # Format like "2026. 11. 16." or "11/16/26"
        m_ymd = re.search(r"(\d{2,4})[./\s-]+(\d{1,2})[./\s-]+(\d{1,2})", raw_mod)
        if m_ymd:
            g1, g2, g3 = m_ymd.group(1), int(m_ymd.group(2)), int(m_ymd.group(3))
            if len(g1) == 4:
                y, mo, d = int(g1), g2, g3  # 2026. 11. 16.
            else:
                mo, d, y = int(g1), g2, g3  # 11/16/26 (M/D/YY)
            if y < 100:
                y += 2000
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        return now_kst.strftime("%Y-%m-%d")

    def process_public_entry(f_id: str, f_name: str, block_html: str, course_prefix: str) -> None:
        if "drive.google.com/drive/folders/" in block_html or (not Path(f_name).suffix and "." not in f_name):
            # It's a subfolder (e.g., course folder)
            scan_public_folder(f_id, f_name)
            return

        ext = Path(f_name).suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS or drive_file_is_done(downloaded_drive_ids, f_id):
            return

        try:
            mod_date_str = parse_drive_mod_date(block_html)
        except Exception as e:
            print(f"[WARN] Could not parse modified date for {f_name}, using today: {e}")
            mod_date_str = datetime.now(KST).strftime("%Y-%m-%d")
        local_filename = f_name
        if not re.search(r"20\d{2}[-_.]?\d{2}[-_.]?\d{2}", f_name):
            local_filename = f"{mod_date_str}_{f_name}"

        target_dir = RECORDINGS_DIR / course_prefix if course_prefix else RECORDINGS_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        local_path = target_dir / local_filename
        if local_path.exists():
            return  # already downloaded earlier in this run, waiting for analysis

        print(f"[INFO] Downloading new recording from shared Google Drive folder: {f_name} (Date: {mod_date_str}, ID: {f_id})")
        dl_url = f"https://drive.usercontent.google.com/download?id={f_id}&export=download&confirm=t"
        try:
            with requests.get(dl_url, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(local_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
            if local_filename != f_name:
                # Drive 수정일 대신 파일에 적힌 녹음 날짜가 있으면 그걸로 (늦게 올린 녹음)
                real_date = read_mp4_creation_date(local_path)
                if real_date and real_date != mod_date_str:
                    fixed = dated_recording_path(local_path.parent / f_name, f_name, real_date)
                    if fixed.exists():
                        fixed.unlink()
                    local_path.rename(fixed)
                    print(f"[INFO] 녹음 날짜를 Drive 수정일({mod_date_str}) 대신 파일 정보({real_date})로 맞췄습니다.")
                    local_path, local_filename, mod_date_str = fixed, fixed.name, real_date
            downloaded_drive_ids[f_id] = {
                "name": f_name,
                "recorded_date": mod_date_str,
                "course": course_prefix,
                "downloaded_at": datetime.now(KST).isoformat(),
                "local_path": str(local_path.relative_to(ROOT_DIR)),
                "done": False,  # set True only after successful analysis, so failures retry
            }
            print(f"[INFO] Successfully downloaded {local_filename} ({local_path.stat().st_size} bytes)")
        except Exception as e:
            print(f"[WARN] Failed to download file {f_name} ({f_id}): {e}")

    print(f"[INFO] Checking shared Google Drive folder ({folder_id}) for new recordings...")
    scan_public_folder(folder_id)


def drive_file_is_done(drive_ids: Dict[str, Any], f_id: str) -> bool:
    """True if this Drive file was already analyzed. Entries saved before the
    `done` flag existed count as done (they were committed and processed earlier)."""
    entry = drive_ids.get(f_id)
    return entry is not None and entry.get("done", True)


def mark_drive_file_done(state: Dict[str, Any], file_path: Path) -> None:
    rel = str(file_path.relative_to(ROOT_DIR))
    for entry in state.get("processed_drive_ids", {}).values():
        if entry.get("local_path") == rel:
            entry["done"] = True


def find_unprocessed_files(state: Dict[str, Any], target_file: str = "") -> List[Path]:
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    if target_file:
        candidate = ROOT_DIR / target_file
        if candidate.exists() and candidate.is_file():
            return [candidate]

    files: List[Path] = []
    for p in sorted(RECORDINGS_DIR.rglob("*")):
        if not p.is_file():
            continue
        if "processed" in p.relative_to(RECORDINGS_DIR).parts:
            continue
        if p.suffix.lower() in SUPPORTED_EXTENSIONS:
            file_hash = compute_sha256(p)
            if file_hash not in state.get("processed_hashes", {}):
                files.append(p)
            else:
                mark_drive_file_done(state, p)  # duplicate of an already analyzed recording
    return files


def ensure_local_course_folders() -> None:
    for course in OFFICIAL_COURSES:
        safe_c = re.sub(r'[\\/*?:"<>|]', "_", course).strip()
        c_rec_dir = RECORDINGS_DIR / safe_c
        c_note_dir = NOTES_DIR / safe_c
        c_rec_dir.mkdir(parents=True, exist_ok=True)
        c_note_dir.mkdir(parents=True, exist_ok=True)
        gitkeep_rec = c_rec_dir / ".gitkeep"
        gitkeep_note = c_note_dir / ".gitkeep"
        if not gitkeep_rec.exists():
            gitkeep_rec.write_text(f"# {course} 강의 녹음 폴더\n", encoding="utf-8")
        if not gitkeep_note.exists():
            gitkeep_note.write_text(f"# {course} AI 강의 노트 폴더\n", encoding="utf-8")


def send_slack_notification(message: str) -> None:
    """Sends a Slack notification via SLACK_WEBHOOK_URL if configured. Never raises."""
    webhook_url = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    try:
        resp = requests.post(webhook_url, json={"text": message}, timeout=15)
        if not resp.ok:
            print(f"[WARN] Slack notification failed: HTTP {resp.status_code}")
    except Exception as e:
        print(f"[WARN] Slack notification error: {e}")


def commit_and_push_progress(msg: str) -> None:
    """Commits and pushes state/notes incrementally inside GitHub Actions so progress is saved immediately."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    try:
        import subprocess

        # 비공개 데이터 저장소(Actions 의 scripts/ci/data_repo.sh setup)가 있으면 그곳에 커밋합니다
        git_dir = os.environ.get("DATA_REPO_DIR") or None
        subprocess.run(["git", "config", "user.name", "Lecture AI Bot"], check=False, cwd=git_dir)
        subprocess.run(["git", "config", "user.email", "actions@github.com"], check=False, cwd=git_dir)
        # Audio is not committed: it already lives in Google Drive, and pushing GBs of
        # recordings makes `git push` fail (HTTP 500), which also loses the saved state.
        subprocess.run(["git", "add", "notes/", "docs/", "transcripts/"], check=False, cwd=git_dir)
        diff_res = subprocess.run(["git", "diff", "--staged", "--quiet"], check=False, cwd=git_dir)
        if diff_res.returncode != 0:
            subprocess.run(["git", "commit", "-m", f"{msg} [skip ci]"], check=False, cwd=git_dir)
            subprocess.run(["git", "pull", "--rebase", "-X", "ours", "origin", "main"], check=False, cwd=git_dir)
            subprocess.run(["git", "push"], check=False, cwd=git_dir)
            print(f"[INFO] Incrementally committed & pushed progress: {msg}")
    except Exception as e:
        print(f"[WARN] Incremental git push skipped: {e}")


def run_post_sync_maintenance(
    state: Dict[str, Any],
    already_synced_articles: Optional[set] = None,
) -> None:
    """
    공통 후속 정리 루틴:
    1. 날짜 지난 할 일 자동 삭제 (웹 대시보드 lectures.json, calendar.ics, 노션 TASKBOARD, 강의 페이지 to_do)
    2. GitHub 전사본 하루치 완성 여부 체크 -> 노션 전사본 통합 정리 + 핵심 아티클 정리 + TASKBOARD 완료 체크 + 슬랙 알림
    """
    token = os.environ.get("NOTION_TOKEN", "").strip()
    headers = get_notion_headers(token) if token else None
    parent_page_id = normalize_notion_id(
        os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or DEFAULT_NOTION_PARENT_PAGE_ID
    )
    target_tx_date = os.environ.get("TARGET_TRANSCRIPT_DATE", "").strip()

    try:
        run_daily_task_cleanup(
            state=state,
            headers=headers,
            parent_page_id=parent_page_id,
        )
    except Exception as e:
        print(f"[WARN] 만료 태스크 정리 중 오류 (계속 진행): {e}")

    try:
        process_completed_transcript_days(
            state=state,
            root_dir=ROOT_DIR,
            recordings_dir=RECORDINGS_DIR,
            headers=headers,
            parent_page_id=parent_page_id,
            transcript_path_fn=transcript_path_for_lecture,
            sync_daily_article_fn=sync_daily_consolidated_article,
            cleanup_notion_fn=cleanup_and_rename_existing_notion_pages,
            send_slack_fn=send_slack_notification,
            extract_num_fn=extract_lecture_number_from_stem,
            strip_prefix_fn=strip_redundant_course_and_week_prefix,
            already_synced_articles=already_synced_articles,
            target_date=target_tx_date,
        )
    except Exception as e:
        print(f"[WARN] 하루치 전사본 완료 처리 중 오류 (계속 진행): {e}")


def main() -> None:
    state = load_state()
    target_file = os.environ.get("TARGET_FILE_PATH", "").strip()
    override_course = os.environ.get("OVERRIDE_COURSE_NAME", "").strip()

    ensure_local_course_folders()
    ensure_notion_course_folders()
    cleanup_and_rename_existing_notion_pages()
    pull_from_google_drive(state)
    try:
        from pdf_index import DEFAULT_PDF_FOLDER_ID, update_pdf_index

        def _folder_id(raw: str) -> str:
            m_folder = re.search(r"folders/([a-zA-Z0-9_-]+)", raw)
            return m_folder.group(1) if m_folder else raw

        drive_folder = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "").strip() or DEFAULT_GOOGLE_DRIVE_FOLDER_ID
        pdf_folder = os.environ.get("GOOGLE_DRIVE_PDF_FOLDER_ID", "").strip() or DEFAULT_PDF_FOLDER_ID
        update_pdf_index(
            [_folder_id(f) for f in (drive_folder, pdf_folder) if f],
            DATA_DIR / "pdfs.json",
            sa_json=os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip(),
            normalize_course=normalize_course_name,
        )
    except Exception as e:
        print(f"[WARN] Drive 강의자료 PDF 목록 갱신 건너뜀 (기존 목록 유지): {e}")
    files = find_unprocessed_files(state, target_file)
    if not files:
        print("[INFO] No new unprocessed audio files found in recordings/.")
        run_post_sync_maintenance(state)
        cleanup_and_rename_existing_notion_pages()
        update_ics_calendar(state)
        save_state(state)
        return

    print(f"[INFO] Found {len(files)} new recording(s) to analyze.")
    newly_processed_dates = set()
    failed_count = 0
    today_kst_str = get_today_kst()

    for idx_file, file_path in enumerate(files, 1):
        print(f"\n==================== Processing [{idx_file}/{len(files)}]: {file_path.name} ====================")
        try:
            file_hash = compute_sha256(file_path)
            meta = parse_course_and_date(file_path, override_course)
            analysis = analyze_audio_with_gemini(file_path, meta)

            md_path = write_markdown_note(analysis)
            tx_path = None
            if analysis.get("full_transcript"):
                tx_path = write_transcript_file(
                    analysis["course_name"],
                    analysis["recorded_date"],
                    analysis["lecture_title"],
                    analysis.get("source_file", file_path.name),
                    analysis["full_transcript"],
                )
            notion_url = sync_to_notion(analysis)
            push_to_google_calendar(analysis, notion_url)

            lecture_id = file_hash[:12]
            if analysis.get("full_notes"):
                try:
                    write_full_notes_file(lecture_id, analysis["full_notes"])
                except Exception as fn_err:
                    print(f"[WARN] 전체 정리 노트 파일 저장 실패: {fn_err}")
            lecture_entry = {
                "id": lecture_id,
                "course_name": analysis["course_name"],
                "lecture_title": analysis["lecture_title"],
                "recorded_date": analysis["recorded_date"],
                "source_file": analysis.get("source_file", file_path.name),
                "summary_3lines": analysis["summary_3lines"],
                "exam_and_emphasis": analysis.get("exam_and_emphasis", []),
                "key_terms": analysis.get("key_terms", []),
                "detailed_notes": analysis.get("detailed_notes", []),
                "concept_articles": analysis.get("concept_articles", []),
                "note_path": str(md_path.relative_to(ROOT_DIR)),
                "transcript_path": str(tx_path.relative_to(ROOT_DIR)) if tx_path else "",
                "notion_url": notion_url,
                "processed_at": datetime.now(KST).isoformat(),
            }
            state["lectures"].insert(0, lecture_entry)
            newly_processed_dates.add((analysis["course_name"], analysis["recorded_date"]))

            for idx, item in enumerate(analysis.get("action_items", [])):
                if is_date_expired(item.get("due_date", ""), today_kst_str):
                    continue
                task_entry = {
                    "id": f"{lecture_id}_task_{idx}",
                    "lecture_id": lecture_id,
                    "course": analysis["course_name"],
                    "lecture_title": analysis["lecture_title"],
                    "title": item["title"],
                    "category": item["category"],
                    "priority": item["priority"],
                    "due_date": item["due_date"],
                    "due_time": item.get("due_time", "23:59"),
                    "is_exact_date": item.get("is_exact_date", True),
                    "details": item.get("details", ""),
                    "source": "lecture",
                    "source_label": "강의 녹음",
                    "notion_url": notion_url,
                    "status": "todo",
                    "completed": False,
                }
                state["tasks"].insert(0, task_entry)

            state["processed_hashes"][file_hash] = {
                "file": str(file_path.relative_to(ROOT_DIR)),
                "processed_at": datetime.now(KST).isoformat(),
                "lecture_id": lecture_id,
            }
            mark_drive_file_done(state, file_path)

            # Move processed recording to recordings/processed/<course>/ to keep folder clean
            dest_dir = PROCESSED_DIR / re.sub(r'[\\/*?:"<>|]', "_", analysis["course_name"]).strip()
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path = dest_dir / file_path.name
            shutil.move(str(file_path), str(dest_path))
            print(f"[INFO] Moved processed audio to {dest_path.relative_to(ROOT_DIR)}")

            update_ics_calendar(state)
            save_state(state)
            cleanup_and_rename_existing_notion_pages()
            if idx_file % 3 == 0:
                commit_and_push_progress(f"🤖 Auto-save progress ({idx_file}/{len(files)} lectures)")
        except Exception as e:
            failed_count += 1
            print(f"[ERROR] Failed to process {file_path.name}: {type(e).__name__}: {e}")

    # Create or update the separate standalone Daily Core Study Article page for each date+course
    for c_name, r_date in sorted(newly_processed_dates):
        same_day_lectures = [
            lec
            for lec in state.get("lectures", [])
            if lec.get("course_name") == c_name and lec.get("recorded_date") == r_date
        ]
        if same_day_lectures:
            sync_daily_consolidated_article(c_name, r_date, same_day_lectures)

    run_post_sync_maintenance(state, already_synced_articles=newly_processed_dates)
    cleanup_and_rename_existing_notion_pages()
    update_ics_calendar(state)
    save_state(state)
    commit_and_push_progress("🤖 Auto-analyze lecture recordings & update calendar/notes")
    succeeded = len(files) - failed_count
    print(f"\n[RESULT] {succeeded} succeeded, {failed_count} failed (of {len(files)})")
    if failed_count and not succeeded:
        send_slack_notification(f"❌ [lecturerecord] 녹음 분석 실패 ({failed_count}건 모두 실패)")
        # Every file failed: report the run as failed instead of a misleading success.
        print("[ERROR] All recordings failed to process — see errors above.")
        sys.exit(1)
    if succeeded > 0:
        courses_str = ", ".join(sorted({c for c, _ in newly_processed_dates}))
        send_slack_notification(
            f"✅ [lecturerecord] 새 강의 {succeeded}개 분석·전사 완료!"
            + (f" ({courses_str})" if courses_str else "")
            + (f" / 실패 {failed_count}개" if failed_count else "")
        )
    print("[SUCCESS] Batch processing finished!")


def extract_lecture_number_from_stem(raw_file_stem: str) -> str:
    """
    Extracts the 1~2 digit lecture number from filenames like 'ADL 10', '지역사회 5', '삼킴재활 8',
    while ignoring 6-digit YYMMDD timestamps like '음성 261124_180737'.
    """
    stem = re.sub(r"^20\d{2}[-_.]?\d{2}[-_.]?\d{2}[-_\s]*", "", raw_file_stem).strip()
    if re.match(r"^(?:음성|녹음|Voice|Record)\s*\d{6}", stem, re.IGNORECASE):
        return ""
    m = re.search(r"(?<!\d)(\d{1,2})(?!\d)", stem)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 30:
            return str(val)
    return ""


def strip_redundant_course_and_week_prefix(title: str, course_name: str = "") -> str:
    """
    Removes leading [과목명], 과목명 (when followed by whitespace, separator, or N주차), 'N주차 -', '강의:', etc.
    so '10/28 1주차 지역사회재활 1주차 - 지역사회중심재활' becomes '지역사회중심재활' without eating '지역사회' from '지역사회중심재활'.
    """
    t = title.strip()
    for _ in range(3):
        prev = t
        t = re.sub(r"^\[[^\]]+\]\s*", "", t).strip()
        t = re.sub(r"^\d{2,4}년\s*\d{1,2}월\s*\d{1,2}일\s*", "", t).strip()
        # Strip any official course name or common abbreviation ONLY when followed by separator/whitespace + week or dash
        candidates = list(OFFICIAL_COURSES) + list(COURSE_ALIASES.keys())
        if course_name:
            candidates.append(course_name)
        for c in sorted(set(candidates), key=len, reverse=True):
            # Case A: "지역사회재활 1주차 - ..." or "지역사회재활 - ..." or "[지역사회재활] ..."
            pattern = (
                r"^(?:\[\s*)?"
                + re.escape(c)
                + r"(?:\s*\])?(?:\s*\([A-Za-z]+\))?(?:\s+\d{1,6}\s*(?:주차|강|차시))?\s*[-—:·]\s*"
            )
            t_new = re.sub(pattern, "", t, flags=re.IGNORECASE).strip()
            if t_new and len(t_new) < len(t):
                t = t_new
                continue
            # Case B: "지역사회재활 1주차 ..." (followed by N주차)
            pattern_wk = (
                r"^(?:\[\s*)?"
                + re.escape(c)
                + r"(?:\s*\])?(?:\s*\([A-Za-z]+\))?\s+(?=\d{1,6}\s*(?:주차|강|차시))"
            )
            t_new2 = re.sub(pattern_wk, "", t, flags=re.IGNORECASE).strip()
            if t_new2 and len(t_new2) < len(t):
                t = t_new2
        # Strip leading "N주차", "N강", "N차시", "강의"
        t = re.sub(r"^\d{1,6}\s*(?:주차|강|차시)\s*(?:강의)?\s*[-—:·]?\s*", "", t).strip()
        t = re.sub(r"^강의\s*[-—:·]\s*", "", t).strip()
        if t == prev:
            break
    return t or title.strip()


def build_clean_lecture_page_title(
    rec_date_str: str,
    course_name: str,
    source_file: str,
    raw_lecture_title: str,
) -> str:
    try:
        dt_mmdd = datetime.strptime(rec_date_str, "%Y-%m-%d").strftime("%m/%d")
    except ValueError:
        dt_mmdd = rec_date_str[-5:].replace("-", "/")

    file_num = extract_lecture_number_from_stem(Path(source_file).stem) if source_file else ""
    clean_t = raw_lecture_title.strip()

    # Check if raw_lecture_title had an explicit 1~2 digit week number
    m_wk = re.search(r"(?<!\d)(\d{1,2})\s*(?:주차|강|차시)", clean_t)
    ai_week = m_wk.group(1) if (m_wk and 1 <= int(m_wk.group(1)) <= 30) else ""

    # Prefer the explicit filename number (e.g. '지역사회 5.m4a' -> 5주차) over AI's guess
    week_num = file_num or ai_week
    subject_body = strip_redundant_course_and_week_prefix(clean_t, course_name)

    if week_num:
        return f"{dt_mmdd} {week_num}주차 {subject_body}".strip()
    return f"{dt_mmdd} {subject_body}".strip()


def sync_daily_consolidated_article(course_name: str, recorded_date: str, lectures: List[Dict[str, Any]]) -> None:
    """
    Creates a separate, standalone Notion note specifically for that day's in-depth Concept Study Articles:
    e.g. `11/16 핵심 아티클 (10, 11, 12주차)`
    alongside the individual lecture notes (`11/16 10주차 ...`).
    """
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        return

    parent_page_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or "424c5c90104580a8a342d929114d2402"
    if "notion." in parent_page_id:
        m = re.search(r"([0-9a-fA-F]{32})", parent_page_id.replace("-", ""))
        if m:
            parent_page_id = m.group(1)

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    weekday_names = ["월", "화", "수", "목", "금", "토", "일"]
    try:
        dt_obj = datetime.strptime(recorded_date, "%Y-%m-%d")
        date_with_day = f"{recorded_date} ({weekday_names[dt_obj.weekday()]}요일)"
        dt_short = dt_obj.strftime("%y년 %m월 %d일")
        dt_mmdd = dt_obj.strftime("%m/%d")
    except ValueError:
        date_with_day = recorded_date
        dt_short = recorded_date
        dt_mmdd = recorded_date[-5:].replace("-", "/")

    # Locate course folder page
    course_folder_page_id = parent_page_id
    try:
        blocks_resp = requests.get(
            f"https://api.notion.com/v1/blocks/{parent_page_id}/children?page_size=100",
            headers=headers,
            timeout=20,
        )
        if blocks_resp.ok:
            for blk in blocks_resp.json().get("results", []):
                if blk.get("type") == "child_page":
                    cp_title = blk.get("child_page", {}).get("title", "")
                    if course_name.lower() in cp_title.lower():
                        course_folder_page_id = blk["id"]
                        break
    except Exception:
        pass

    ordered_lectures = list(reversed(lectures))
    lec_nums: List[str] = []
    for lec in ordered_lectures:
        num = extract_lecture_number_from_stem(Path(lec.get("source_file", "")).stem)
        if num and num not in lec_nums:
            lec_nums.append(num)
    lec_nums.sort(key=lambda x: int(x))
    lec_nums_str = ", ".join(lec_nums)
    titles_joined = " / ".join(
        strip_redundant_course_and_week_prefix(lec["lecture_title"], course_name) for lec in ordered_lectures
    )

    if lec_nums_str:
        page_title = f"{dt_mmdd} 핵심 아티클 ({lec_nums_str}주차)"
    else:
        page_title = f"{dt_mmdd} 핵심 아티클"

    children: List[Dict[str, Any]] = [
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "icon": {"type": "emoji", "emoji": "📚"},
                "rich_text": [
                    {
                        "type": "text",
                        "text": {
                            "content": (
                                f"📅 강의 일자: {date_with_day} ({page_title})\n"
                                f"🎓 강좌명: {course_name}\n"
                                f"📖 취합된 강의 범위: {titles_joined[:1400]}\n\n"
                                f"이 노트는 오늘 진행된 모든 강의에서 반드시 공부하고 이해해야 할 핵심 전공 개념들을 "
                                f"A4 2~4페이지 이상의 심화 아티클 형태로 따로 분리하여 깊이 있게 정리한 학습 전용 노트입니다."
                            )
                        },
                    }
                ],
            },
        },
    ]

    art_count = 0
    for lec in ordered_lectures:
        clean_lec_t = strip_redundant_course_and_week_prefix(lec["lecture_title"], course_name)
        children.append({"object": "block", "type": "divider", "divider": {}})
        children.append(
            {
                "object": "block",
                "type": "heading_1",
                "heading_1": {
                    "rich_text": [
                        {
                            "type": "text",
                            "text": {"content": f"📘 [{clean_lec_t}] 핵심 개념 심화 아티클"[:1900]},
                        }
                    ]
                },
            }
        )
        for art in lec.get("concept_articles", []):
            art_count += 1
            children.append(
                {
                    "object": "block",
                    "type": "heading_2",
                    "heading_2": {
                        "rich_text": [
                            {
                                "type": "text",
                                "text": {"content": f"Article {art_count}. {art['article_title']}"[:1900]},
                            }
                        ]
                    },
                }
            )
            children.append(
                {
                    "object": "block",
                    "type": "callout",
                    "callout": {
                        "icon": {"type": "emoji", "emoji": "💡"},
                        "rich_text": [
                            {
                                "type": "text",
                                "text": {"content": f"핵심 학습 & 국가고시 포인트: {art['why_important']}"[:1800]},
                            }
                        ],
                    },
                }
            )
            append_paragraph_chunks(children, art.get("article_body", ""))

    # 기존 같은 날짜 핵심 아티클이 있으면 먼저 아카이브하여 중복 생성 방지
    try:
        existing_resp = requests.get(
            f"https://api.notion.com/v1/blocks/{course_folder_page_id}/children?page_size=100",
            headers=headers,
            timeout=20,
        )
        if existing_resp.ok:
            for sub_blk in existing_resp.json().get("results", []):
                if sub_blk.get("type") == "child_page":
                    sub_title = sub_blk.get("child_page", {}).get("title", "").strip()
                    if sub_title.startswith(f"{dt_mmdd} 핵심 아티클"):
                        requests.patch(
                            f"https://api.notion.com/v1/pages/{sub_blk['id']}",
                            headers=headers,
                            json={"archived": True},
                            timeout=15,
                        )
    except Exception as e:
        print(f"[WARN] 기존 핵심 아티클 중복 확인 중 오류 (계속 진행): {e}")

    payload = {
        "parent": {"page_id": course_folder_page_id},
        "icon": {"type": "emoji", "emoji": "📚"},
        "properties": {
            "title": {"title": [{"text": {"content": page_title}}]},
        },
        "children": children[:95],
    }
    resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=30)
    if resp.ok:
        created_page_id = resp.json().get("id")
        print(f"[INFO] Created Separate Daily Core Study Article in Notion: {resp.json().get('url')}")
        if created_page_id and len(children) > 95:
            for offset in range(95, len(children), 90):
                batch = children[offset : offset + 90]
                requests.patch(
                    f"https://api.notion.com/v1/blocks/{created_page_id}/children",
                    headers=headers,
                    json={"children": batch},
                    timeout=30,
                )


def format_concise_notion_title(old_title: str, course_name: str = "") -> Optional[str]:
    """
    Normalizes any Notion page title (including existing pages with '261124주차' or repeated course names):
    - `10/28 1주차 지역사회재활 1주차 - 지역사회중심...` -> `10/28 1주차 지역사회중심...`
    - `11/24 261124주차 지역사회중심재활(CBR)과...` -> `11/24 지역사회중심재활(CBR)과...`
    - `11/24 핵심 아티클 (261124, 261124주차)` -> `11/24 핵심 아티클`
    - `11/26 핵심 아티클 (10, 9주차)` -> `11/26 핵심 아티클 (9, 10주차)`
    """
    t = old_title.strip()

    # Case 1: Already starts with MM/DD and is a Core Article
    m_art_short = re.match(r"^[📚📰\s]*(\d{1,2})/(\d{1,2})\s*핵심\s*아티클(?:\s*\(([^)]*)\))?$", t)
    if m_art_short:
        mm, dd = int(m_art_short.group(1)), int(m_art_short.group(2))
        raw_nums = m_art_short.group(3) or ""
        valid_nums = []
        for n_str in re.findall(r"\d+", raw_nums):
            val = int(n_str)
            if 1 <= val <= 30 and val not in valid_nums:
                valid_nums.append(val)
        valid_nums.sort()
        if valid_nums:
            nums_joined = ", ".join(str(v) for v in valid_nums)
            return f"{mm:02d}/{dd:02d} 핵심 아티클 ({nums_joined}주차)"
        return f"{mm:02d}/{dd:02d} 핵심 아티클"

    # Case 2: Verbose Core Article ("📚 26년 11월 16일 핵심 심화 아티클...")
    m_art = re.match(r"^[📚📰\s]*(\d{2})년\s*(\d{1,2})월\s*(\d{1,2})일\s*핵심.*?\((?:강의\s*)?([^)]+?)(?:\s*통합|\s*종합)?\)$", t)
    if m_art:
        mm, dd = int(m_art.group(2)), int(m_art.group(3))
        raw_nums = m_art.group(4)
        valid_nums = sorted({int(x) for x in re.findall(r"\d+", raw_nums) if 1 <= int(x) <= 30})
        if valid_nums:
            return f"{mm:02d}/{dd:02d} 핵심 아티클 ({', '.join(str(v) for v in valid_nums)}주차)"
        return f"{mm:02d}/{dd:02d} 핵심 아티클"

    # Case 3: Starts with MM/DD Lecture Note ("10/28 1주차 지역사회재활 1주차 - ..." or "11/24 261124주차 ...")
    m_mmdd = re.match(r"^[📝📅\s]*(\d{1,2})/(\d{1,2})\s+(?:(\d+)\s*(?:주차|강)\s+)?(.*)$", t)
    if m_mmdd:
        mm, dd = int(m_mmdd.group(1)), int(m_mmdd.group(2))
        wk_raw = m_mmdd.group(3) or ""
        rest = m_mmdd.group(4).strip()
        wk = wk_raw if (wk_raw and 1 <= int(wk_raw) <= 30) else ""
        cleaned_body = strip_redundant_course_and_week_prefix(rest, course_name)
        if wk:
            return f"{mm:02d}/{dd:02d} {wk}주차 {cleaned_body}".strip()
        return f"{mm:02d}/{dd:02d} {cleaned_body}".strip()

    # Case 4: "📝 26년 10월 26일 강의2 — 10주차 - 제목"
    m_new = re.match(r"^[📝📅\s]*\d{2,4}년\s*(\d{1,2})월\s*(\d{1,2})일\s*강의(\d+)?\s*[-—|:]\s*(.*)$", t)
    if m_new:
        mm, dd = int(m_new.group(1)), int(m_new.group(2))
        lec_num = m_new.group(3) or ""
        if lec_num and not (1 <= int(lec_num) <= 30):
            lec_num = ""
        rest = strip_redundant_course_and_week_prefix(m_new.group(4).strip(), course_name)
        week_str = f"{lec_num}주차 " if lec_num else ""
        return f"{mm:02d}/{dd:02d} {week_str}{rest}".strip()

    # Case 5: "📅 2026-11-16 | [일상생활활동] 10주차 - 제목"
    m_iso = re.match(r"^[📝📅\s]*20\d{2}-(\d{2})-(\d{2})\s*\|\s*\[[^\]]+\]\s*(.*)$", t)
    if m_iso:
        mm, dd, rest = m_iso.group(1), m_iso.group(2), m_iso.group(3).strip()
        m_wk = re.match(r"^(\d{1,2})\s*(?:주차|강)\s*[-—:]?\s*(.*)$", rest)
        wk = m_wk.group(1) if (m_wk and 1 <= int(m_wk.group(1)) <= 30) else ""
        cleaned_body = strip_redundant_course_and_week_prefix(rest, course_name)
        if wk:
            return f"{mm}/{dd} {wk}주차 {cleaned_body}"
        return f"{mm}/{dd} {cleaned_body}"

    return None


def cleanup_and_rename_existing_notion_pages() -> None:
    """
    Scans all course folder subpages in Notion and:
    1. Archives old duplicate first-pass pages (starting with `[과목명] ...`)
    2. Fixes titles like `261124주차` or duplicated `1주차 지역사회재활 1주차` into clean `00/00 0주차 제목`
    3. Ensures Option 2 ordering: all 📝 Lecture Notes sorted chronologically at the top,
       and all 📚 Core Articles sorted chronologically at the bottom!
    """
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        return

    parent_page_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or "424c5c90104580a8a342d929114d2402"
    if "notion." in parent_page_id:
        m = re.search(r"([0-9a-fA-F]{32})", parent_page_id.replace("-", ""))
        if m:
            parent_page_id = m.group(1)

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    state = load_state()

    try:
        blocks_resp = requests.get(
            f"https://api.notion.com/v1/blocks/{parent_page_id}/children?page_size=100",
            headers=headers,
            timeout=20,
        )
        if not blocks_resp.ok:
            return

        for folder_blk in blocks_resp.json().get("results", []):
            if folder_blk.get("type") != "child_page":
                continue
            folder_id = folder_blk["id"]
            folder_title = folder_blk.get("child_page", {}).get("title", "")

            if is_taskboard_title(folder_title):
                continue

            if "강의 노트 폴더" in folder_title:
                clean_f_title = re.sub(r"^[📂📁\s]*", "", folder_title)
                clean_f_title = clean_f_title.replace("강의 노트 폴더", "").strip()
                requests.patch(
                    f"https://api.notion.com/v1/pages/{folder_id}",
                    headers=headers,
                    json={"properties": {"title": {"title": [{"text": {"content": clean_f_title}}]}}},
                    timeout=15,
                )
                folder_title = clean_f_title

            course_name = folder_title.strip("[]📂📁 ")

            # Lookup table from state for exact filename week numbers
            state_course_lecs = [
                l for l in state.get("lectures", []) if l.get("course_name") == course_name
            ]

            sub_resp = requests.get(
                f"https://api.notion.com/v1/blocks/{folder_id}/children?page_size=100",
                headers=headers,
                timeout=20,
            )
            if not sub_resp.ok:
                continue

            sub_pages = [b for b in sub_resp.json().get("results", []) if b.get("type") == "child_page"]
            seen_titles = set()
            seen_article_weeks = set()

            for blk in reversed(sub_pages):
                p_id = blk["id"]
                cp_title = blk.get("child_page", {}).get("title", "").strip()

                if cp_title.startswith("["):
                    requests.patch(
                        f"https://api.notion.com/v1/pages/{p_id}",
                        headers=headers,
                        json={"archived": True},
                        timeout=15,
                    )
                    continue

                if "전체 전사본" in cp_title:
                    if cp_title in seen_titles:
                        requests.patch(
                            f"https://api.notion.com/v1/pages/{p_id}",
                            headers=headers,
                            json={"archived": True},
                            timeout=15,
                        )
                        print(f"[INFO] Archived duplicate Notion transcript page: {cp_title}")
                    else:
                        seen_titles.add(cp_title)
                    continue

                new_concise_title = format_concise_notion_title(cp_title, course_name)

                # Also match against state_course_lecs to fix wrong AI week numbers (e.g. 11/11 11주차 -> 11/11 5주차)
                for sl in state_course_lecs:
                    s_body = strip_redundant_course_and_week_prefix(sl.get("lecture_title", ""), course_name)
                    if s_body and len(s_body) >= 6 and s_body[:12] in (new_concise_title or cp_title):
                        new_concise_title = build_clean_lecture_page_title(
                            rec_date_str=sl["recorded_date"],
                            course_name=course_name,
                            source_file=sl.get("source_file", ""),
                            raw_lecture_title=sl["lecture_title"],
                        )
                        break

                final_title = new_concise_title or cp_title

                # Deduplicate core articles covering the exact same weeks (e.g. 11/25 핵심 아티클 (9, 10주차) vs 11/26 핵심 아티클 (9, 10주차))
                m_art_wk = re.search(r"핵심\s*아티클\s*\(([^)]+)\)", final_title)
                art_wk_key = m_art_wk.group(1).strip() if m_art_wk else None

                if final_title in seen_titles or (art_wk_key and art_wk_key in seen_article_weeks):
                    requests.patch(
                        f"https://api.notion.com/v1/pages/{p_id}",
                        headers=headers,
                        json={"archived": True},
                        timeout=15,
                    )
                    print(f"[INFO] Archived duplicate Notion page: {cp_title}")
                    continue

                seen_titles.add(final_title)
                if art_wk_key:
                    seen_article_weeks.add(art_wk_key)

                if new_concise_title and new_concise_title != cp_title:
                    requests.patch(
                        f"https://api.notion.com/v1/pages/{p_id}",
                        headers=headers,
                        json={"properties": {"title": {"title": [{"text": {"content": new_concise_title}}]}}},
                        timeout=15,
                    )
                    print(f"[INFO] Renamed Notion page: {cp_title} -> {new_concise_title}")

            # Enforce Option 2 physical ordering:
            # All 📝 Lecture Notes on top (sorted by week/date), all 📚 Core Articles / 🎙️ Daily Transcripts at the bottom.
            # If any 📝 Lecture Note appears below a 📚 Core Article (or if articles are out of date order),
            # regenerate the course folder's 📚 Core Articles cleanly at the bottom from `state_course_lecs`!
            sub_resp2 = requests.get(
                f"https://api.notion.com/v1/blocks/{folder_id}/children?page_size=100",
                headers=headers,
                timeout=20,
            )
            if sub_resp2.ok and state_course_lecs:
                current_children = [b for b in sub_resp2.json().get("results", []) if b.get("type") == "child_page"]
                seen_article = False
                needs_article_move_to_bottom = False
                for b in current_children:
                    t_cur = b.get("child_page", {}).get("title", "")
                    is_bottom_section = "핵심 아티클" in t_cur or "심화 아티클" in t_cur or "전체 전사본" in t_cur
                    if is_bottom_section:
                        seen_article = True
                    elif seen_article and not is_bottom_section:
                        # Found a 📝 Lecture Note positioned BELOW a 📚 Core Article / 🎙️ Transcript!
                        needs_article_move_to_bottom = True
                        break

                if needs_article_move_to_bottom:
                    print(f"[INFO] Reordering [{course_name}] so all 📝 Lecture Notes are on top and 📚 Core Articles at bottom...")
                    for b in current_children:
                        t_cur = b.get("child_page", {}).get("title", "")
                        if "핵심 아티클" in t_cur or "심화 아티클" in t_cur:
                            requests.patch(
                                f"https://api.notion.com/v1/pages/{b['id']}",
                                headers=headers,
                                json={"archived": True},
                                timeout=15,
                            )
                    # Re-create 📚 Core Articles in chronological date order at the bottom
                    by_date: Dict[str, List[Dict[str, Any]]] = {}
                    for sl in state_course_lecs:
                        by_date.setdefault(sl["recorded_date"], []).append(sl)
                    for r_date in sorted(by_date.keys()):
                        sync_daily_consolidated_article(course_name, r_date, by_date[r_date])
    except Exception as e:
        print(f"[WARN] cleanup_and_rename_existing_notion_pages error: {e}")


if __name__ == "__main__":
    main()
