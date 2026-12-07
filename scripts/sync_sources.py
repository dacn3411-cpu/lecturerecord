#!/usr/bin/env python3
"""
카카오톡 단체 채팅 & 고신대학교 사이버캠퍼스(LMS) 통합 태스크 동기화 엔진
- 카카오톡 알림(MacroDroid repository_dispatch), 대화 내보내기(.txt), Google Drive kakao/ 폴더,
  웹 대시보드 붙여넣기 텍스트에서 Gemini AI로 과제·시험·공지·일정을 추출합니다.
- 고신대학교 사이버캠퍼스(lms.kosin.ac.kr)의 iCal 피드(.ics), 자동 로그인 수집,
  또는 브라우저 원클릭 북마클릿 스냅샷에서 과제·온라인강의·퀴즈·공지 일정을 추출합니다.
- 추출된 태스크를 중복 제거(fingerprint) 후 아래 3곳에 통합 기록합니다:
  1) 웹 통합 태스크보드 (`docs/data/lectures.json`)
  2) Notion 할 일 DB (`NOTION_TASK_DB_ID`) 또는 통합 태스크 페이지
  3) 삼성 캘린더 피드 (`docs/calendar.ics`) 및 Google Calendar (`GOOGLE_CALENDAR_ID`)
"""

import hashlib
import html as html_lib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import pytz
import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None  # 표준 라이브러리 HTMLParser로 자동 폴백

try:
    from icalendar import Alarm, Calendar, Event
except ImportError:
    Alarm = Calendar = Event = None

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = types = None


KST = pytz.timezone("Asia/Seoul")
ROOT_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT_DIR / "docs"
DATA_DIR = DOCS_DIR / "data"
STATE_FILE = DATA_DIR / "lectures.json"
ICS_FILE = DOCS_DIR / "calendar.ics"
INBOX_DIR = ROOT_DIR / "inbox"

DEFAULT_LMS_BASE_URL = "https://lms.kosin.ac.kr"
# Drive 공유 폴더 ID 는 비밀값(GOOGLE_DRIVE_FOLDER_ID)으로만 받습니다 (공개 코드에 두지 않음)
DEFAULT_GOOGLE_DRIVE_FOLDER_ID = ""
DEFAULT_NOTION_PARENT_PAGE_ID = "424c5c90104580a8a342d929114d2402"

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
]

# 2026년 2학기 공식 수강 과목 목록 (고신대학교 작업치료학과 3학년)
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

# 같은 사캠 계정에 보이지만 수강하지 않는 과목. 이 이름이 들어간 사캠 할 일은 일정에 넣지 않습니다.
NOT_ENROLLED_COURSE_KEYWORDS = [
    "지역사회서번트십",
    "헬라어문법",
    "현대문화의 이해",
    "노화와 의사소통장애",
    "현대세계와 세계선교",
    "선교와커뮤니케이션",
    "푸드리터러시",
    "세계음악여행",
    "개혁주의사상",
]

# 녹음 강의 노트는 남기되, 사이버캠퍼스에서 들어오는 할 일만 받지 않을 과목.
CYBERCAMPUS_EXCLUDED_COURSES = ["지역사회재활"]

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
    "학과공지": "학과/학교 공지",
    "학교공지": "학과/학교 공지",
    "학과/학교 공지": "학과/학교 공지",
    "공지": "학과/학교 공지",
}

VALID_CATEGORIES = {
    "과제",
    "시험",
    "퀴즈",
    "발표",
    "온라인강의",
    "공지/행정",
    "조별활동",
    "복습/예습",
    "실습",
    "준비물",
    "일정",
    "기타",
}

VALID_AREAS = {"학과", "동의병원", "대구산재병원", "실습지"}

VALID_PRIORITIES = {"높음", "보통", "낮음"}
VALID_STATUSES = {"todo", "in_progress", "done"}

# 카카오톡 잡담 사전 필터링용 키워드 (할 일/일정 가능성이 있는 신호)
ACTIONABLE_KEYWORDS = [
    "과제", "제출", "마감", "까지", "시험", "중간", "기말", "퀴즈", "쪽지",
    "발표", "보고서", "레포트", "리포트", "실습", "조별", "팀플", "모임",
    "회의", "공지", "필독", "휴강", "보강", "강의실", "변경", "출석", "출결",
    "수강", "신청", "설문", "준비물", "교재", "프린트", "사이버캠퍼스", "사캠",
    "lms", "이클래스", "녹강", "인강", "영상", "시청", "오후", "오전", "시까지",
    "요일", "내일", "모레", "다음주", "다음 주", "이번주", "이번 주", "장학",
    "등록", "면담", "상담", "특강", "세미나", "국시", "국가고시", "첨부", "pdf",
    "ppt", "한글", "워드", "점수", "성적", "이의신청", "오픈", "기간", "일정",
]

TRIVIAL_MESSAGES = {
    "네", "네!", "네네", "넵", "넵!", "예", "응", "ㅇㅇ", "ㅇㅋ", "오키", "알겠습니다",
    "알겠어요", "감사합니다", "감사합니다!", "감사해요", "고맙습니다", "고마워요",
    "수고하셨습니다", "수고했어요", "확인했습니다", "확인했어요", "좋아요", "화이팅",
    "파이팅", "이모티콘", "사진", "동영상", "음성메시지", "삭제된 메시지입니다.",
    "사진을 보냈습니다.", "동영상을 보냈습니다.", "이모티콘을 보냈습니다.",
}


def load_state() -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            data.setdefault("lectures", [])
            data.setdefault("tasks", [])
            data.setdefault("processed_hashes", {})
            data.setdefault("processed_drive_ids", {})
            data.setdefault("processed_inbox_hashes", {})
            data.setdefault("sync_meta", {})
            return data
        except Exception as e:
            print(f"[WARN] 상태 파일(lectures.json) 로드 실패: {e}")
    return {
        "lectures": [],
        "tasks": [],
        "processed_hashes": {},
        "processed_drive_ids": {},
        "processed_inbox_hashes": {},
        "sync_meta": {},
    }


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


def normalize_course_name(raw_course: str) -> str:
    if not raw_course:
        return "학과/학교 공지"
    cleaned = raw_course.strip()
    text = cleaned.lower()
    for alias_key, official in sorted(COURSE_ALIASES.items(), key=lambda x: len(x[0]), reverse=True):
        alias_norm = re.sub(r"\s+", "", alias_key).lower()
        official_norm = re.sub(r"\s+", "", official).lower()
        pattern = r"\s*".join(re.escape(ch) for ch in alias_norm)
        for m in re.finditer(pattern, text):
            rest = re.sub(r"\s+", "", text[m.end():])
            # 별칭 바로 뒤에 다른 한글이 붙으면 다른 과목일 수 있음
            # (예: '지역사회서번트십'은 '지역사회재활'이 아님). 공식 과목명이 이어지는 경우만 인정합니다.
            if not rest or not re.match(r"[가-힣]", rest):
                return official
            pos = official_norm.find(alias_norm)
            if pos >= 0:
                tail = official_norm[pos + len(alias_norm):]
                if tail and rest.startswith(tail[: min(len(tail), 2)]):
                    return official
    return cleaned


def is_enrolled_course_task(task: Dict[str, Any]) -> bool:
    """사이버캠퍼스 할 일 중 본인이 수강하는 과목(OFFICIAL_COURSES)의 것만 남깁니다.

    사캠은 같은 계정에 보이는 다른 과목(교양 등)의 과제·온라인 강의까지 긁어 오므로,
    과목이 공식 목록에 없거나, 과목을 못 정한 '학과/학교 공지'인데 내용이 과제·강의 같은 수업 활동이면 뺍니다.
    카톡·강의 녹음·직접 추가한 할 일은 그대로 둡니다.
    """
    if task.get("source") != "cybercampus":
        return True
    course = str(task.get("course", "")).strip()
    text = " ".join(str(task.get(k, "")) for k in ("course", "title", "details"))
    compact = re.sub(r"\s+", "", text)
    if any(re.sub(r"\s+", "", kw) in compact for kw in NOT_ENROLLED_COURSE_KEYWORDS):
        return False
    if any(re.sub(r"\s+", "", kw) in compact for kw in CYBERCAMPUS_EXCLUDED_COURSES):
        return False
    if course in OFFICIAL_COURSES:
        return True
    if course == "학과/학교 공지":
        return task.get("category") not in ("과제", "온라인강의", "퀴즈", "시험", "발표", "조별활동")
    return False


def purge_not_enrolled_tasks(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """이미 저장된 할 일 중 수강하지 않는 과목의 사캠 할 일을 지우고, 지운 목록을 돌려줍니다."""
    tasks = state.get("tasks", [])
    kept = [t for t in tasks if is_enrolled_course_task(t)]
    removed = [t for t in tasks if not is_enrolled_course_task(t)]
    if removed:
        state["tasks"] = kept
    return removed


INBOX_ANALYSIS_VERSION = 2  # 분석 규칙이 바뀌면 올립니다. 0건으로 끝난 대화만 다시 분석합니다.


def is_inbox_entry_done(entry: Optional[Dict[str, Any]]) -> bool:
    """이미 AI 분석까지 끝낸 항목인지 확인합니다. (AI 실패 또는 이전 규칙으로 0건 기록된 항목은 다시 분석)"""
    if not entry:
        return False
    if int(entry.get("tasks_added", 0) or 0) > 0:
        return True
    return bool(entry.get("ai_ok")) and int(entry.get("v", 1) or 1) >= INBOX_ANALYSIS_VERSION


def compute_text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_task_fingerprint(course: str, title: str, due_date: str) -> str:
    """과목·제목·마감일 기준으로 중복 태스크를 판별하는 정규화 해시 생성."""
    norm_course = re.sub(r"\s+", "", normalize_course_name(course)).lower()
    # 제목 앞의 [과목명] 또는 [사이버캠퍼스] 등 대괄호 접두어 제거 후 정규화
    clean_title = re.sub(r"^(\[[^\]]+\]\s*)+", "", title or "").strip()
    norm_title = re.sub(r"[\s\[\]()·:_-]+", "", clean_title).lower()
    norm_due = (due_date or "").strip()[:10]
    raw = f"{norm_course}|{norm_title}|{norm_due}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def sanitize_kakao_text(text: str) -> str:
    """공개 저장소·외부 API 전송 전 전화번호, 주민번호, 이메일 등 개인정보를 마스킹합니다."""
    if not text:
        return ""
    masked = re.sub(r"01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}", "[연락처]", text)
    masked = re.sub(r"\b\d{6}[-\s]?[1-4]\d{6}\b", "[민감번호]", masked)
    masked = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[이메일]", masked)
    return masked


def is_actionable_kakao_message(message: str) -> bool:
    """단순 잡담·추임새 메시지를 사전에 걸러내 Gemini API 호출 낭비를 줄입니다."""
    if not message:
        return False
    cleaned = message.strip()
    if len(cleaned) < 5:
        return False
    if cleaned in TRIVIAL_MESSAGES:
        return False
    # 자음/모음 반복만 있는 경우 (예: ㅋㅋㅋ, ㅎㅎㅎㅎ, ㅜㅜ)
    if re.fullmatch(r"[ㅋㅎㅠㅜㅡ!?.~\s]+", cleaned):
        return False
    lower = cleaned.lower()
    if any(kw in lower for kw in ACTIONABLE_KEYWORDS):
        return True
    # 날짜·시간 패턴이 포함된 메시지도 일정 가능성이 높음 (예: 12/5, 12월 5일, 18:00)
    if re.search(r"(\d{1,2}\s*[월/.]\s*\d{1,2}\s*일?|\d{1,2}:\d{2}|\d{1,2}\s*시)", cleaned):
        return True
    # 50자 이상의 긴 메시지는 공지일 가능성이 있으므로 분석 대상으로 통과
    return len(cleaned) >= 50


def parse_korean_date_str(raw: str, ref_dt: Optional[datetime] = None) -> Optional[str]:
    """다양한 한국어/LMS 날짜 문자열을 YYYY-MM-DD로 정규화합니다."""
    if not raw:
        return None
    s = raw.strip()
    ref = ref_dt or datetime.now(KST)

    # 1) YYYY-MM-DD, YYYY.MM.DD, YYYY/MM/DD, YYYY년 MM월 DD일
    m_full = re.search(r"(20\d{2})\s*[년./\s-]+\s*(\d{1,2})\s*[월./\s-]+\s*(\d{1,2})", s)
    if m_full:
        y, mo, d = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"

    # 2) YY.MM.DD 또는 YY-MM-DD (단, 20xx년 가정)
    m_short_y = re.search(r"(?<!\d)(\d{2})[./-](\d{1,2})[./-](\d{1,2})(?!\d)", s)
    if m_short_y:
        y, mo, d = 2000 + int(m_short_y.group(1)), int(m_short_y.group(2)), int(m_short_y.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"

    # 3) MM월 DD일 또는 MM/DD
    m_md = re.search(r"(?<!\d)(\d{1,2})\s*(?:월\s*|/)(\d{1,2})\s*일?(?!\d)", s)
    if m_md:
        mo, d = int(m_md.group(1)), int(m_md.group(2))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            y = ref.year
            # 12월에 1월 일정이 나오면 다음 해로 보정
            if ref.month >= 11 and mo <= 2:
                y += 1
            return f"{y:04d}-{mo:02d}-{d:02d}"

    return None


def parse_korean_time_str(raw: str) -> str:
    """문자열에서 마감 시각(HH:MM)을 추출합니다. 없으면 '23:59' 반환."""
    if not raw:
        return "23:59"
    m_hm = re.search(r"(오전|오후|AM|PM)?\s*(\d{1,2})\s*[:시]\s*(\d{1,2})?", raw, re.IGNORECASE)
    if not m_hm:
        return "23:59"
    ampm = (m_hm.group(1) or "").upper()
    hour = int(m_hm.group(2))
    minute = int(m_hm.group(3) or 0)
    if ampm in ("오후", "PM") and hour < 12:
        hour += 12
    elif ampm in ("오전", "AM") and hour == 12:
        hour = 0
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return "23:59"


def parse_kakao_export_text(
    raw_text: str,
    recent_days: int = 21,
    ref_dt: Optional[datetime] = None,
) -> Tuple[str, List[Dict[str, str]]]:
    """
    카카오톡 대화 내보내기(.txt) — 모바일(Android/iOS) 및 PC 형식 모두 파싱합니다.
    반환값: (채팅방 이름, [{"date": "YYYY-MM-DD", "sender": "...", "text": "..."}])
    """
    ref = ref_dt or datetime.now(KST)
    cutoff_date = (ref - timedelta(days=recent_days)).strftime("%Y-%m-%d")

    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    room_name = ""
    for line in lines[:5]:
        s = line.strip()
        if "님과 카카오톡 대화" in s or "카카오톡 대화" in s:
            room_name = re.sub(r"\s*(님과\s*)?카카오톡 대화.*$", "", s).strip()
            break

    # PC 날짜 구분선: --------------- 2026년 12월 2일 수요일 ---------------
    pc_date_re = re.compile(r"^-+\s*(20\d{2})년\s*(\d{1,2})월\s*(\d{1,2})일.*-+$")
    # PC 메시지: [홍길동] [오후 3:15] 내용
    pc_msg_re = re.compile(r"^\[([^\]]+)\]\s*\[(오전|오후)\s*\d{1,2}:\d{2}\]\s*(.*)$")
    # 모바일(Android/iOS): 2026년 12월 2일 오후 3:15, 홍길동 : 내용  또는  2026. 12. 2. 오후 3:15, 홍길동 : 내용
    mob_msg_re = re.compile(
        r"^(20\d{2})\s*[년.]\s*(\d{1,2})\s*[월.]\s*(\d{1,2})[일.]?\s*(?:오전|오후|AM|PM)?\s*\d{1,2}:\d{2},\s*([^:]+?)\s*:\s*(.*)$"
    )
    # 모바일 날짜 헤더만 있는 줄 (예: 2026년 12월 2일 수요일)
    mob_date_only_re = re.compile(r"^(20\d{2})년\s*(\d{1,2})월\s*(\d{1,2})일\s*[월화수목금토일]요일$")

    current_date = ref.strftime("%Y-%m-%d")
    messages: List[Dict[str, str]] = []

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("저장한 날짜") or "카카오톡 대화" in stripped:
            continue

        m_pc_date = pc_date_re.match(stripped)
        if m_pc_date:
            current_date = f"{int(m_pc_date.group(1)):04d}-{int(m_pc_date.group(2)):02d}-{int(m_pc_date.group(3)):02d}"
            continue

        m_mob_date = mob_date_only_re.match(stripped)
        if m_mob_date:
            current_date = f"{int(m_mob_date.group(1)):04d}-{int(m_mob_date.group(2)):02d}-{int(m_mob_date.group(3)):02d}"
            continue

        m_mob = mob_msg_re.match(stripped)
        if m_mob:
            current_date = f"{int(m_mob.group(1)):04d}-{int(m_mob.group(2)):02d}-{int(m_mob.group(3)):02d}"
            messages.append({
                "date": current_date,
                "sender": m_mob.group(4).strip(),
                "text": m_mob.group(5).strip(),
            })
            continue

        m_pc = pc_msg_re.match(stripped)
        if m_pc:
            messages.append({
                "date": current_date,
                "sender": m_pc.group(1).strip(),
                "text": m_pc.group(3).strip(),
            })
            continue

        # 이전 메시지의 이어지는 줄(멀티라인 공지사항)
        if messages:
            messages[-1]["text"] += "\n" + stripped

    # 최근 N일 이내 메시지만 필터링
    if recent_days > 0:
        messages = [m for m in messages if m["date"] >= cutoff_date]

    return room_name, messages


def room_is_allowed(room_name: str, allowed_rooms_env: str = "") -> bool:
    """KAKAO_ALLOWED_ROOMS 환경변수가 지정된 경우 허용된 단톡방 키워드 포함 여부를 확인합니다."""
    if not allowed_rooms_env.strip():
        return True
    keywords = [k.strip().lower() for k in allowed_rooms_env.split(",") if k.strip()]
    if not keywords:
        return True
    target = (room_name or "").lower()
    return any(kw in target for kw in keywords)


def infer_task_area(title: str, details: str = "", category: str = "", source_label: str = "") -> str:
    """할 일의 구분을 추정합니다: 학과 / 동의병원 / 대구산재병원 / 실습지(기관 미확인)."""
    # 실습기관은 톡방 이름(출처)을 먼저, 그다음 제목·본문에서 찾습니다
    for text in (source_label, f"{title} {details}"):
        if re.search(r"동의\s*(병원|의료)", text):
            return "동의병원"
        if re.search(r"산재|근로복지공단", text):
            return "대구산재병원"
    if category == "실습":
        return "실습지"
    if source_label.startswith("카톡") and "실습" in source_label:
        return "실습지"
    if re.search(r"실습지|실습\s*기관|실습\s*(병원|센터)|슈퍼바이저|임상\s*실습|현장\s*실습", f"{title} {details}"):
        return "실습지"
    return "학과"


def normalize_task_entry(
    raw_item: Dict[str, Any],
    source: str,
    source_label: str,
    source_url: str = "",
    ref_dt: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """추출된 개별 태스크를 lectures.json 표준 스키마로 정규화합니다."""
    ref = ref_dt or datetime.now(KST)
    title = str(raw_item.get("title", "")).strip()
    if not title:
        return None

    course = normalize_course_name(str(raw_item.get("course", "")))
    category = str(raw_item.get("category", "과제")).strip()
    if category not in VALID_CATEGORIES:
        category = "과제"

    priority = str(raw_item.get("priority", "보통")).strip()
    if priority not in VALID_PRIORITIES:
        priority = "보통"

    details_text = sanitize_kakao_text(str(raw_item.get("details", "")).strip())
    area = str(raw_item.get("area", "")).strip()
    if area not in VALID_AREAS:
        area = infer_task_area(title, details_text, category, source_label)
    elif area == "실습지":
        # 실습기관을 알 수 있으면 동의병원/대구산재병원으로 구체화
        inferred = infer_task_area(title, details_text, category, source_label)
        if inferred in ("동의병원", "대구산재병원"):
            area = inferred

    raw_due = str(raw_item.get("due_date", "")).strip()
    due_date = parse_korean_date_str(raw_due, ref) or (ref + timedelta(days=3)).strftime("%Y-%m-%d")
    due_time = parse_korean_time_str(str(raw_item.get("due_time", "23:59")))
    is_exact = bool(raw_item.get("is_exact_date", bool(parse_korean_date_str(raw_due, ref))))

    # 제목에 과목 접두어가 없으면 일관된 형식으로 표시하되 중복 방지
    clean_title = re.sub(r"^\[[^\]]+\]\s*", "", title).strip()
    display_title = f"[{course}] {clean_title}" if clean_title else title

    fp = compute_task_fingerprint(course, display_title, due_date)
    status = str(raw_item.get("status", "todo")).strip()
    if status not in VALID_STATUSES:
        status = "done" if raw_item.get("completed") else "todo"

    return {
        "id": f"{source}_{fp}",
        "lecture_id": "",
        "course": course,
        "lecture_title": source_label,
        "title": display_title,
        "category": category,
        "area": area,
        "priority": priority,
        "due_date": due_date,
        "due_time": due_time,
        "is_exact_date": is_exact,
        "details": details_text,
        "source": source,
        "source_label": source_label,
        "source_url": source_url or str(raw_item.get("source_url", "")).strip(),
        "notion_url": "",
        "status": status,
        "completed": status == "done",
        "fingerprint": fp,
        "created_at": ref.isoformat(),
    }


def filter_upcoming_tasks(tasks: List[Dict[str, Any]], today_str: str) -> List[Dict[str, Any]]:
    """마감일이 오늘 이전인 후보를 제외하고 앞으로 해야 할 일정만 남깁니다."""
    upcoming: List[Dict[str, Any]] = []
    for t in tasks:
        due = str(t.get("due_date", "")).strip()[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", due) and due < today_str:
            continue
        upcoming.append(t)
    return upcoming


def merge_tasks_into_state(state: Dict[str, Any], candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    후보 태스크 목록을 state['tasks']에 중복 없이 병합하고, 새로 추가된 태스크 목록만 반환합니다.
    기존 강의 녹음 태스크(fingerprint 미보유 항목 포함)와 완벽하게 호환됩니다.
    """
    existing_tasks = state.setdefault("tasks", [])
    fp_index: Dict[str, Dict[str, Any]] = {}
    for t in existing_tasks:
        fp = t.get("fingerprint") or compute_task_fingerprint(
            t.get("course", ""), t.get("title", ""), t.get("due_date", "")
        )
        fp_index[fp] = t

    # 사용자가 웹에서 삭제한 할 일은 카톡·사이버캠퍼스 재동기화 때 다시 생기지 않게 합니다
    deleted_fps = set(state.get("deleted_task_fingerprints", []))

    newly_added: List[Dict[str, Any]] = []
    for cand in candidates:
        fp = cand.get("fingerprint") or compute_task_fingerprint(
            cand.get("course", ""), cand.get("title", ""), cand.get("due_date", "")
        )
        if fp in deleted_fps:
            continue
        if fp in fp_index:
            # 기존 항목이 있더라도 원문 URL이나 세부 설명이 비어 있었으면 보강
            prev = fp_index[fp]
            if cand.get("source_url") and not prev.get("source_url"):
                prev["source_url"] = cand["source_url"]
            if cand.get("details") and len(cand["details"]) > len(prev.get("details", "")):
                prev["details"] = cand["details"]
            continue

        cand["fingerprint"] = fp
        existing_tasks.insert(0, cand)
        fp_index[fp] = cand
        newly_added.append(cand)

    return newly_added


def extract_tasks_with_gemini(
    source: str,
    source_label: str,
    content_text: str,
    reference_date: str,
    default_course: str = "",
    source_url: str = "",
) -> List[Dict[str, Any]]:
    """Gemini로 카카오톡/사이버캠퍼스 텍스트에서 구조화된 할 일을 추출합니다. AI 호출이 실패하면 None, 할 일이 없으면 빈 목록을 반환합니다."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or genai is None:
        print("[WARN] GEMINI_API_KEY가 없거나 google-genai가 설치되지 않아 AI 추출을 건너뜁니다.")
        return None

    cleaned_content = sanitize_kakao_text(content_text).strip()
    if not cleaned_content:
        return []

    # 과도한 길이 방지 (최대 30,000자)
    if len(cleaned_content) > 30000:
        cleaned_content = cleaned_content[-30000:]

    courses_str = ", ".join(OFFICIAL_COURSES) + ", 학과/학교 공지"
    source_desc = "카카오톡 단체 채팅방 공지/대화" if source == "kakao" else "고신대학교 사이버캠퍼스(LMS) 과제/강의/공지 화면"

    prompt = f"""당신은 고신대학교 작업치료학과 3학년 학생의 학업 태스크보드를 관리하는 AI 비서입니다.
아래 [{source_desc}] 내용을 분석해서 학생이 **실제로 해야 할 일, 제출해야 할 과제, 시청해야 할 온라인 강의, 시험/퀴즈/발표/실습/모임 일정, 필수 학과 공지**만 정확하게 추출하세요.

[수강 과목 목록 (반드시 아래 중 가장 알맞은 이름으로 분류, 과목 특정이 안 되면 '학과/학교 공지')]
{courses_str}
[수강하지 않는 과목 — 이 과목들의 과제·온라인 강의·시험은 절대 추출하지 마세요]
{", ".join(NOT_ENROLLED_COURSE_KEYWORDS + CYBERCAMPUS_EXCLUDED_COURSES)}, 그 밖에 위 수강 과목 목록에 없는 모든 과목
(약어 참고: ADL=일상생활활동, 감인=감각과인지재활, 삼킴/연하=삼킴재활, 아진=장애아동진단 및 평가, 지사재=지역사회재활, 정신/사례기반=사례기반 정신사회작업치료학)

[기준 정보]
- 출처: {source_label}
- 기준 날짜(오늘/수신일): {reference_date} (상대 날짜 '내일', '이번 주 금요일', '다음 주 수요일' 등을 이 날짜 기준으로 YYYY-MM-DD 계산)
- 기본 추정 과목: {default_course or '자동 추론'}

[엄격한 규칙]
1. 단순 잡담, 인사, 감정 표현, 이미 끝난 과거 이야기, 할 일이 아닌 내용이면 반드시 빈 배열 `{{"action_items": []}}`을 반환하세요. 단, 실습 준비물, 제출 서류(예방접종증명서, 확인서, 서약서 등), 지참물, 복장·명찰, 실습 시작 전 안내처럼 **앞으로도 유효한 안내는 대화가 올라온 날짜가 과거여도 반드시 포함**하세요. 시작일이 따로 없으면 마감일은 기준 날짜로부터 3일 뒤로 두고 `is_exact_date: false`로 표시하세요.
2. 개인정보 보호: 채팅 발신자 실명, 연락처, 개인 사생활은 결과에 절대 포함하지 말고 객관적인 할 일과 마감 정보만 작성하세요.
3. 같은 과제가 여러 번 언급되었으면 하나로 합치세요. 기준 날짜({reference_date}) 이전에 이미 끝났거나 마감이 지난 일정은 제외하고, 앞으로 해야 할 일정만 추출하세요.
4. 마감 날짜가 명시되지 않았으면 기준 날짜로부터 3일 뒤를 임시 마감일로 넣고 `is_exact_date: false`로 표시하세요.
5. `area`는 학과(교수·학과사무실·학생회 소관)에서 온 내용이면 "학과", 동의병원 실습 관련이면 "동의병원", 대구산재병원(근로복지공단 대구병원) 실습 관련이면 "대구산재병원", 어느 실습기관인지 알 수 없는 실습 내용이면 "실습지"로 분류하세요. 준비물(지참물, 복장, 서류 등)은 category를 "준비물", 실습·행사 날짜 안내는 "일정", 단순 안내는 "공지/행정"으로 하세요.
6. 출력은 반드시 아래 JSON 스키마만 반환하세요.

{{
  "action_items": [
    {{
      "course": "공식 과목명 또는 학과/학교 공지",
      "title": "명확하고 간결한 할 일 제목 (과목명 중복 제외)",
      "category": "과제 | 시험 | 퀴즈 | 발표 | 온라인강의 | 공지/행정 | 조별활동 | 복습/예습 | 실습 | 준비물 | 일정",
      "area": "학과 | 동의병원 | 대구산재병원 | 실습지",
      "priority": "높음 | 보통 | 낮음",
      "due_date": "YYYY-MM-DD",
      "due_time": "HH:MM (미명시 시 23:59)",
      "is_exact_date": true,
      "details": "제출 방법, 분량, 범위, 준비물 등 핵심 세부사항 요약 (1~3문장)",
      "source_url": "본문에 관련 링크가 있으면 기재, 없으면 빈 문자열"
    }}
  ]
}}

[분석할 원문]
{cleaned_content}
"""

    client = genai.Client(api_key=api_key)
    raw_response_text = ""
    last_err: Optional[Exception] = None

    for model_name in GEMINI_MODELS:
        # 일시적 혼잡(503/429)이면 같은 모델을 짧게 두 번 더 시도한 뒤 다음 모델로 넘어갑니다.
        for attempt in range(3):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.1,
                    ),
                )
                raw_response_text = (resp.text or "").strip()
                if raw_response_text:
                    print(f"[INFO] Gemini({model_name})로 {source_label} 분석 완료")
                break
            except Exception as e:
                last_err = e
                transient = "503" in str(e) or "429" in str(e)
                if transient and attempt < 2:
                    print(f"[WARN] Gemini 모델 {model_name} 일시 오류, {5 * (attempt + 1)}초 뒤 재시도: {str(e)[:80]}")
                    time.sleep(5 * (attempt + 1))
                    continue
                print(f"[WARN] Gemini 모델 {model_name} 호출 실패, 다음 모델 시도: {str(e)[:120]}")
                time.sleep(1)
                break
        if raw_response_text:
            break

    if not raw_response_text:
        print(f"[ERROR] 모든 Gemini 모델 호출 실패: {last_err}")
        return None

    try:
        parsed = json.loads(raw_response_text)
    except json.JSONDecodeError:
        m_json = re.search(r"\{.*\}", raw_response_text, re.DOTALL)
        if not m_json:
            print("[WARN] Gemini 응답에서 JSON을 파싱하지 못했습니다.")
            return None
        try:
            parsed = json.loads(m_json.group(0))
        except json.JSONDecodeError as e:
            print(f"[WARN] Gemini JSON 파싱 오류: {e}")
            return None

    ref_dt = None
    try:
        ref_dt = KST.localize(datetime.strptime(reference_date[:10], "%Y-%m-%d"))
    except ValueError:
        ref_dt = datetime.now(KST)

    normalized: List[Dict[str, Any]] = []
    for item in parsed.get("action_items", []):
        if default_course and not item.get("course"):
            item["course"] = default_course
        entry = normalize_task_entry(
            item,
            source=source,
            source_label=source_label,
            source_url=source_url or item.get("source_url", ""),
            ref_dt=ref_dt,
        )
        if entry:
            normalized.append(entry)

    return normalized


# ==============================================================================
# 사이버캠퍼스(LMS) 파싱 및 자동 수집 (iCal / HTML / 북마클릿 JSON)
# ==============================================================================


class _PlainTextHTMLParser(HTMLParser):
    """BeautifulSoup 미설치 환경에서도 동작하는 경량 HTML 텍스트/링크 추출기."""

    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.texts: List[str] = []
        self.links: List[Tuple[str, str]] = []
        self._cur_href: Optional[str] = None
        self._cur_link_text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = True
        if tag == "a":
            attr_map = dict(attrs)
            self._cur_href = attr_map.get("href")
            self._cur_link_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = False
        if tag == "a" and self._cur_href:
            label = " ".join(self._cur_link_text).strip()
            if label:
                self.links.append((label, self._cur_href))
            self._cur_href = None
            self._cur_link_text = []

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        cleaned = data.strip()
        if cleaned:
            self.texts.append(cleaned)
            if self._cur_href is not None:
                self._cur_link_text.append(cleaned)


def html_to_clean_text_and_links(raw_html: str, base_url: str = DEFAULT_LMS_BASE_URL) -> Tuple[str, List[Tuple[str, str]]]:
    """HTML에서 불필요한 스크립트/스타일을 제거하고 읽기 쉬운 텍스트와 링크 목록을 추출합니다."""
    if BeautifulSoup is not None:
        soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        links: List[Tuple[str, str]] = []
        for a in soup.find_all("a", href=True):
            txt = " ".join(a.get_text(" ", strip=True).split())
            if txt:
                links.append((txt, urljoin(base_url, a["href"])))
        lines = [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
        return "\n".join(lines), links

    parser = _PlainTextHTMLParser()
    parser.feed(raw_html)
    links = [(t, urljoin(base_url, href)) for t, href in parser.links]
    return "\n".join(parser.texts), links


def parse_ics_feed_to_tasks(
    ics_bytes: bytes,
    source: str = "cybercampus",
    source_label: str = "사이버캠퍼스 캘린더",
    ref_dt: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """사이버캠퍼스(Moodle/Coursemos 등)에서 내보낸 iCal(.ics) 피드를 태스크 목록으로 변환합니다."""
    if Calendar is None:
        print("[WARN] icalendar 패키지가 없어 .ics 파싱을 건너뜁니다.")
        return []
    ref = ref_dt or datetime.now(KST)
    cutoff = (ref - timedelta(days=14)).strftime("%Y-%m-%d")

    cal = Calendar.from_ical(ics_bytes)
    tasks: List[Dict[str, Any]] = []

    for comp in cal.walk():
        if comp.name != "VEVENT":
            continue
        summary = str(comp.get("summary", "")).strip()
        if not summary:
            continue
        description = str(comp.get("description", "")).strip()
        categories = str(comp.get("categories", "")).strip()
        url_val = str(comp.get("url", "")).strip()

        dt_prop = comp.get("dtend") or comp.get("dtstart")
        due_date = ref.strftime("%Y-%m-%d")
        due_time = "23:59"
        if dt_prop is not None:
            dt_val = dt_prop.dt
            if isinstance(dt_val, datetime):
                if dt_val.tzinfo is not None:
                    dt_kst = dt_val.astimezone(KST)
                else:
                    dt_kst = KST.localize(dt_val)
                due_date = dt_kst.strftime("%Y-%m-%d")
                due_time = dt_kst.strftime("%H:%M")
            else:
                due_date = dt_val.strftime("%Y-%m-%d")

        if due_date < cutoff:
            continue

        # 과목명 추론: CATEGORIES -> SUMMARY 내 대괄호/과목 별칭 -> DESCRIPTION 순
        inferred_course = "학과/학교 공지"
        for probe in (categories, summary, description):
            if not probe:
                continue
            cand = normalize_course_name(probe)
            if cand in OFFICIAL_COURSES:
                inferred_course = cand
                break

        # 카테고리 추론
        category = "과제"
        combined = f"{summary} {description}".lower()
        if any(k in combined for k in ("시험", "중간", "기말", "exam")):
            category = "시험"
        elif any(k in combined for k in ("퀴즈", "quiz")):
            category = "퀴즈"
        elif any(k in combined for k in ("동영상", "vod", "온라인", "강의", "시청", "출석")):
            category = "온라인강의"
        elif any(k in combined for k in ("공지", "안내")):
            category = "공지/행정"

        entry = normalize_task_entry(
            {
                "course": inferred_course,
                "title": summary,
                "category": category,
                "priority": "높음" if category in ("시험", "과제") else "보통",
                "due_date": due_date,
                "due_time": due_time,
                "is_exact_date": True,
                "details": description[:300],
            },
            source=source,
            source_label=source_label,
            source_url=url_val,
            ref_dt=ref,
        )
        if entry:
            tasks.append(entry)

    return tasks


def parse_cybercampus_structured_payload(
    payload: Dict[str, Any],
    ref_dt: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """
    브라우저 원클릭 북마클릿 또는 사이버캠퍼스 스냅샷 JSON 페이로드를 파싱합니다.
    1) payload['items']에 구조화된 항목이 있으면 바로 정규화하고,
    2) payload['raw_text']가 있으면 Gemini AI로 과제/강의/공지를 추가 추출합니다.
    """
    ref = ref_dt or datetime.now(KST)
    page_url = str(payload.get("page_url", DEFAULT_LMS_BASE_URL)).strip()
    page_title = str(payload.get("page_title", "사이버캠퍼스")).strip()
    source_label = f"사이버캠퍼스 ({page_title[:30]})" if page_title and page_title != "사이버캠퍼스" else "사이버캠퍼스"

    results: List[Dict[str, Any]] = []
    for item in payload.get("items", []):
        if not isinstance(item, dict):
            continue
        entry = normalize_task_entry(
            item,
            source="cybercampus",
            source_label=source_label,
            source_url=str(item.get("url") or item.get("source_url") or page_url),
            ref_dt=ref,
        )
        if entry:
            results.append(entry)

    raw_text = str(payload.get("raw_text", "")).strip()
    if raw_text:
        ai_tasks = extract_tasks_with_gemini(
            source="cybercampus",
            source_label=source_label,
            content_text=raw_text,
            reference_date=ref.strftime("%Y-%m-%d"),
            source_url=page_url,
        )
        results.extend(ai_tasks or [])

    return results


def _detect_login_form_and_captcha(login_html: str, base_url: str) -> Tuple[Optional[str], Dict[str, str], str, str, bool]:
    """
    로그인 페이지 HTML에서 form action, hidden input, 아이디/비밀번호 필드명, 캡차 존재 여부를 탐지합니다.
    캡차·2차인증이 감지되면 우회하지 않고 안전하게 중단합니다.
    """
    lower_html = login_html.lower()
    has_captcha = any(
        marker in lower_html
        for marker in ("g-recaptcha", "h-captcha", "turnstile", "captcha_img", "보안문자", "자동입력방지")
    )

    action_url = urljoin(base_url, "/login/index.php")
    hidden_fields: Dict[str, str] = {}
    id_field = "username"
    pw_field = "password"

    if BeautifulSoup is not None:
        soup = BeautifulSoup(login_html, "html.parser")
        target_form = None
        for form in soup.find_all("form"):
            if form.find("input", {"type": "password"}):
                target_form = form
                break
        if target_form is None:
            return None, {}, id_field, pw_field, has_captcha

        raw_action = target_form.get("action") or ""
        action_url = urljoin(base_url, raw_action) if raw_action else base_url
        for inp in target_form.find_all("input"):
            inp_type = (inp.get("type") or "text").lower()
            inp_name = inp.get("name") or ""
            if not inp_name:
                continue
            if inp_type == "hidden":
                hidden_fields[inp_name] = inp.get("value") or ""
            elif inp_type == "password":
                pw_field = inp_name
            elif inp_type in ("text", "email") and any(
                k in inp_name.lower() for k in ("id", "user", "login", "uid", "학번")
            ):
                id_field = inp_name
    else:
        m_action = re.search(r'<form[^>]+action=["\']([^"\']+)["\']', login_html, re.IGNORECASE)
        if m_action:
            action_url = urljoin(base_url, html_lib.unescape(m_action.group(1)))
        for m_hid in re.finditer(
            r'<input[^>]+type=["\']hidden["\'][^>]+name=["\']([^"\']+)["\'][^>]*value=["\']([^"\']*)["\']',
            login_html,
            re.IGNORECASE,
        ):
            hidden_fields[m_hid.group(1)] = html_lib.unescape(m_hid.group(2))

    return action_url, hidden_fields, id_field, pw_field, has_captcha


def sync_cybercampus_auto() -> List[Dict[str, Any]]:
    """
    고신대학교 사이버캠퍼스(lms.kosin.ac.kr)에서 과제/강의/공지를 자동 수집합니다.
    우선순위:
      1) LMS_ICAL_URL (iCal 구독 링크가 있으면 로그인 없이 가장 안정적으로 수집)
      2) LMS_SESSION_COOKIE 또는 LMS_USER_ID + LMS_USER_PW (로그인 세션으로 대시보드/예정 활동 수집)
    """
    base_url = (os.environ.get("LMS_BASE_URL", "").strip() or DEFAULT_LMS_BASE_URL).rstrip("/")
    ical_url = os.environ.get("LMS_ICAL_URL", "").strip()
    session_cookie = os.environ.get("LMS_SESSION_COOKIE", "").strip()
    user_id = os.environ.get("LMS_USER_ID", "").strip()
    user_pw = os.environ.get("LMS_USER_PW", "").strip()

    collected: List[Dict[str, Any]] = []
    now_kst = datetime.now(KST)

    # 1) iCal 피드 모드
    if ical_url:
        try:
            print("[INFO] 사이버캠퍼스 iCal 피드(.ics) 동기화 시작...")
            resp = requests.get(ical_url, timeout=25)
            resp.raise_for_status()
            ics_tasks = parse_ics_feed_to_tasks(
                resp.content,
                source="cybercampus",
                source_label="사이버캠퍼스 캘린더",
                ref_dt=now_kst,
            )
            print(f"[INFO] 사이버캠퍼스 iCal에서 {len(ics_tasks)}개 일정 추출")
            collected.extend(ics_tasks)
        except Exception as e:
            print(f"[WARN] 사이버캠퍼스 iCal 피드 수집 실패: {e}")

    # 2) 로그인 / 쿠키 세션 모드
    if not session_cookie and not (user_id and user_pw):
        if not ical_url:
            print("[INFO] 사이버캠퍼스 자동 수집 환경변수(LMS_ICAL_URL / LMS_USER_ID+LMS_USER_PW / LMS_SESSION_COOKIE)가 없어 건너뜁니다.")
        return collected

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
    })

    try:
        redirect_landing = ""
        if session_cookie:
            print("[INFO] 사이버캠퍼스 세션 쿠키로 접속 시도...")
            session.headers["Cookie"] = session_cookie
        else:
            print(f"[INFO] 사이버캠퍼스({base_url}) 로그인 시도...")
            login_candidates = [
                f"{base_url}/home/mainHome/Form/main",
                f"{base_url}/login/index.php",
                f"{base_url}/login.php",
                f"{base_url}/",
            ]
            login_page_html = ""
            login_page_url = base_url
            for candidate_url in login_candidates:
                r = session.get(candidate_url, timeout=20, allow_redirects=True)
                if not r.ok:
                    continue
                # JS 리다이렉트(document.location.href = "...") 추적
                js_redir = re.search(r'document\.location\.href\s*=\s*["\']([^"\']+)["\']', r.text)
                if js_redir and 'type="password"' not in r.text.lower():
                    next_url = urljoin(r.url, js_redir.group(1))
                    r = session.get(next_url, timeout=20, allow_redirects=True)
                if r.ok and ('type="password"' in r.text.lower() or "type='password'" in r.text.lower()):
                    login_page_html = r.text
                    login_page_url = r.url
                    break

            if not login_page_html:
                print("[WARN] 사이버캠퍼스 로그인 폼을 찾지 못했습니다. 브라우저 북마클릿 동기화를 이용해 주세요.")
                return collected

            # 고신대 사이버캠퍼스 전용 encryptData + CSRF 로그인 분기
            if "/user/userHome/login" in login_page_html and "makeSendInfo" in login_page_html:
                import subprocess

                csrf_m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', login_page_html, re.IGNORECASE)
                csrf_token = csrf_m.group(1) if csrf_m else ""

                crypto_js = session.get(urljoin(base_url, "/assets/js/nuguya/nice.nuguya.oivs.crypto.js"), timeout=15).text
                util_js = session.get(urljoin(base_url, "/assets/js/nuguya/nice.nuguya.oivs.util.js"), timeout=15).text

                node_runner = (
                    "const vm = require('vm');"
                    "const ctx = { navigator: { userAgent: '' }, window: {}, encodeURIComponent, decodeURIComponent, Error, Array, Object, String, Math };"
                    "vm.createContext(ctx);"
                    "vm.runInContext(process.env.KL_CRYPTO + '\\n' + process.env.KL_UTIL, ctx);"
                    "process.stdout.write(ctx.makeSendInfo(process.env.KL_ID, ctx.encode(process.env.KL_PW)));"
                )
                enc_env = os.environ.copy()
                enc_env["KL_CRYPTO"] = crypto_js
                enc_env["KL_UTIL"] = util_js
                enc_env["KL_ID"] = user_id
                enc_env["KL_PW"] = user_pw

                enc_res = subprocess.run(["node", "-e", node_runner], env=enc_env, capture_output=True, text=True, timeout=15)
                if enc_res.returncode != 0 or not enc_res.stdout.strip():
                    print(f"[WARN] 사이버캠퍼스 로그인 암호화 생성 실패: {enc_res.stderr[:200]}")
                    return collected

                login_headers = {
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": login_page_url,
                }
                if csrf_token:
                    login_headers["X-CSRF-TOKEN"] = csrf_token

                post_resp = session.post(
                    urljoin(base_url, "/user/userHome/login"),
                    data={"encryptData": enc_res.stdout.strip(), "csrfToken": csrf_token},
                    headers=login_headers,
                    timeout=25,
                )
                if not post_resp.ok:
                    print(f"[WARN] 사이버캠퍼스 로그인 API 오류: HTTP {post_resp.status_code}")
                    return collected

                try:
                    login_json = post_resp.json()
                except Exception:
                    login_json = {}

                if login_json.get("redirectUrl"):
                    redirect_landing = urljoin(base_url, login_json["redirectUrl"])
                    print(f"[INFO] 사이버캠퍼스 로그인 성공! 대시보드 이동: {redirect_landing}")
                else:
                    err_msg = login_json.get("message") or "학번 또는 비밀번호를 확인해 주세요."
                    print(f"[WARN] 사이버캠퍼스 로그인 실패: {err_msg}")
                    return collected
            else:
                action_url, hidden_fields, id_field, pw_field, has_captcha = _detect_login_form_and_captcha(
                    login_page_html, login_page_url
                )
                if has_captcha:
                    print("[WARN] 사이버캠퍼스 로그인 페이지에 보안문자(CAPTCHA)가 감지되어 자동 로그인을 중단합니다. 브라우저 북마클릿 또는 LMS_ICAL_URL 방식을 사용해 주세요.")
                    return collected

                form_data = dict(hidden_fields)
                form_data[id_field] = user_id
                form_data[pw_field] = user_pw

                post_resp = session.post(action_url or login_page_url, data=form_data, timeout=25, allow_redirects=True)
                if not post_resp.ok:
                    print(f"[WARN] 사이버캠퍼스 로그인 응답 오류: HTTP {post_resp.status_code}")
                    return collected

                if 'type="password"' in post_resp.text.lower() and "logout" not in post_resp.text.lower() and "로그아웃" not in post_resp.text:
                    print("[WARN] 사이버캠퍼스 로그인에 실패했습니다. 학번/비밀번호(Secrets) 또는 2차인증 여부를 확인하고, 필요 시 북마클릿 동기화를 사용해 주세요.")
                    return collected

        # 로그인 성공 후 대시보드·수강과목·학습활동(과제/퀴즈/강의) 전체 수집
        gathered_sections: List[str] = []
        visited_urls = set()

        def _extract_csrf(html_text: str, fallback: str = "") -> str:
            m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html_text, re.IGNORECASE)
            return m.group(1) if m else fallback

        def _fetch_page(url_or_path: str, method: str = "GET", data: Optional[Dict[str, Any]] = None, csrf: str = "") -> Optional[requests.Response]:
            full_url = url_or_path if url_or_path.startswith("http") else urljoin(base_url + "/", url_or_path.lstrip("/"))
            try:
                hdrs = {}
                if csrf:
                    hdrs["X-CSRF-TOKEN"] = csrf
                if method.upper() == "POST":
                    hdrs["X-Requested-With"] = "XMLHttpRequest"
                    r = session.post(full_url, data=data or {}, headers=hdrs, timeout=20, allow_redirects=True)
                else:
                    r = session.get(full_url, headers=hdrs, timeout=20, allow_redirects=True)
                js_redir = re.search(r'document\.location\.href\s*=\s*["\']([^"\']+)["\']', r.text)
                if js_redir and len(r.text) < 500:
                    r = session.get(urljoin(r.url, js_redir.group(1)), timeout=20, allow_redirects=True)
                if not r.ok:
                    return None
                if 'type="password"' in r.text.lower() and "로그아웃" not in r.text and "logout" not in r.text.lower():
                    return None
                return r
            except Exception as e:
                print(f"[WARN] 사이버캠퍼스 페이지({url_or_path}) 조회 실패: {e}")
                return None

        # 1단계: 메인/마이페이지 및 기본 대시보드 수집
        seed_paths = [
            redirect_landing or "/home/mainHome/Form/myPage",
            "/dashboard/dashHome/Form/main",
            "/my/",
            "/calendar/view.php?view=upcoming",
        ]
        seed_htmls: List[Tuple[str, str]] = []
        active_csrf = ""

        for path in seed_paths:
            if not path:
                continue
            r = _fetch_page(path)
            if r is None or r.url in visited_urls:
                continue
            visited_urls.add(r.url)
            active_csrf = _extract_csrf(r.text, active_csrf)
            seed_htmls.append((r.url, r.text))
            clean_text, _ = html_to_clean_text_and_links(r.text, base_url=base_url)
            if len(clean_text) > 100:
                gathered_sections.append(f"=== 대시보드: {r.url} ===\n{clean_text[:10000]}")

        # 2단계: 마이페이지 HTML/JS에서 수강과목 링크, 강의실 코드(crsCreCd 등), AJAX 엔드포인트 자동 탐지
        discovered_course_urls: List[str] = []
        discovered_ajax_urls: List[str] = []
        discovered_crs_codes: List[str] = []

        course_kw_re = re.compile(
            r"(crs|course|subject|lect|lecAct|creMyPage|std|class|room|myPage|dash|asmt|assign|quiz|lesson|study|act|learn|schedule)",
            re.IGNORECASE,
        )

        # 공개강좌/수강신청 목록(전체 학교 과목)은 제외하고 본인 수강 과목만 탐색
        exclude_url_kw = ("openlist", "enrlaplc", "creaplc", "openform")

        for page_url, html_txt in seed_htmls:
            _, links = html_to_clean_text_and_links(html_txt, base_url=page_url)
            for label, href in links:
                if href.startswith("javascript:") or "#" == href or "javascript:" in href:
                    continue
                if any(ex in href.lower() for ex in exclude_url_kw):
                    continue
                if any(k in (label + " " + href).lower() for k in ("crs", "course", "lect", "std", "room", "학습", "강의실", "과제", "학습활동", "퀴즈")):
                    if href not in visited_urls and href not in discovered_course_urls:
                        discovered_course_urls.append(href)

            # JS 내부 cUrl("..."), url: "...", .load("..."), ajaxCall("...") 및 경로 리터럴 추출
            for m_js_url in re.finditer(r'["\'](/[A-Za-z0-9_./?=&-]+)["\']', html_txt):
                cand_path = m_js_url.group(1)
                if any(ex in cand_path.lower() for ex in exclude_url_kw):
                    continue
                if course_kw_re.search(cand_path) and not cand_path.endswith((".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2")):
                    full_u = urljoin(base_url, cand_path)
                    if full_u not in visited_urls and full_u not in discovered_ajax_urls:
                        discovered_ajax_urls.append(full_u)

            # 강의실 코드 패턴 추출 (정확한 crsCreCd 키만 추출)
            for m_code in re.finditer(r'(?:crsCreCd)\s*[=:]\s*["\']?([A-Za-z0-9_-]{6,40})["\']?', html_txt):
                code = m_code.group(1)
                if code not in discovered_crs_codes and code.lower() not in ("undefined", "null", "crscrecd"):
                    discovered_crs_codes.append(code)

        print(
            f"[INFO] 사캠 탐색 결과 — 링크 {len(discovered_course_urls)}개, "
            f"AJAX {len(discovered_ajax_urls)}개, 강의코드 {len(discovered_crs_codes)}개"
        )
        if discovered_ajax_urls:
            print("[INFO] 사캠 발견 엔드포인트: " + ", ".join(u.replace(base_url, "") for u in discovered_ajax_urls[:15]))

        # 현재 학기(termCd) 조회 (/crs/termHome/listHomeTermStatus)
        current_term_cd = ""
        term_resp = _fetch_page(
            "/crs/termHome/listHomeTermStatus",
            method="POST",
            data={"csrfToken": active_csrf},
            csrf=active_csrf,
        )
        if term_resp is not None and term_resp.text.strip().startswith(("{", "[")):
            try:
                tdata = json.loads(term_resp.text)
                terms_found: List[Dict[str, Any]] = []
                def _find_terms(obj: Any) -> None:
                    if isinstance(obj, dict):
                        if obj.get("termCd"):
                            terms_found.append(obj)
                        for v in obj.values():
                            _find_terms(v)
                    elif isinstance(obj, list):
                        for it in obj:
                            _find_terms(it)
                _find_terms(tdata)
                # 2026년 2학기 또는 svcYn/curYn이 Y인 최신 학기 선택
                for t in terms_found:
                    t_str = json.dumps(t, ensure_ascii=False)
                    if "2026" in t_str and ("2학기" in t_str or "20" in str(t.get("termType", "")) or "2" in str(t.get("haksaTerm", ""))):
                        current_term_cd = str(t["termCd"])
                        break
                if not current_term_cd and terms_found:
                    current_term_cd = str(terms_found[0]["termCd"])
                if current_term_cd:
                    print(f"[INFO] 사캠 현재 학기(termCd) 확인: {current_term_cd}")
            except Exception:
                pass

        # 3단계: 발견된 AJAX 엔드포인트 조회 (2단계 연쇄 AJAX 탐색 포함)
        ajax_queue = list(discovered_ajax_urls[:30])
        second_level_urls: List[str] = []
        while ajax_queue and len(visited_urls) < 70:
            ajax_u = ajax_queue.pop(0)
            if ajax_u in visited_urls or any(ex in ajax_u.lower() for ex in exclude_url_kw):
                continue
            visited_urls.add(ajax_u)
            post_data = {"csrfToken": active_csrf}
            if current_term_cd:
                post_data["termCd"] = current_term_cd
            r = _fetch_page(ajax_u, method="POST", data=post_data, csrf=active_csrf)
            if r is None or not r.text.strip():
                r = _fetch_page(ajax_u, method="GET", csrf=active_csrf)
            if r is None:
                continue
            body_txt = r.text.strip()
            is_catalog_url = any(
                cat in r.url.lower() for cat in ("classroomcrscrelist", "openlist", "enrlaplc")
            )

            if any(ep in r.url.lower() for ep in ("classroomcrscrelist", "usercrecrslist", "cremypagelist", "lecactlistmypage", "listhometermstatus")):
                print(f"[INFO] 사캠 응답 확인: {r.url.replace(base_url, '')} ({len(body_txt)}자, json={body_txt.startswith(('{', '['))})")

            # JSON 응답에서 (crsCreCd, 과목명) 매핑 추출 — 본인 수강 과목(OFFICIAL_COURSES)만 선별
            if body_txt.startswith("{") or body_txt.startswith("["):
                try:
                    jdata = json.loads(body_txt)
                    def _walk_json_courses(obj: Any) -> None:
                        if isinstance(obj, dict):
                            cd = obj.get("crsCreCd")
                            if cd and isinstance(cd, str) and len(cd) >= 6:
                                matched_course = ""
                                for k, v in obj.items():
                                    if isinstance(v, str) and v.strip() and k != "crsCreCd":
                                        norm_v = normalize_course_name(v)
                                        if norm_v in OFFICIAL_COURSES:
                                            matched_course = norm_v
                                            break
                                if matched_course:
                                    row_str = json.dumps(obj, ensure_ascii=False)
                                    if cd not in discovered_crs_codes:
                                        if "2026" in row_str or not re.search(r"202[0-5]", row_str):
                                            discovered_crs_codes.insert(0, cd)
                                        else:
                                            discovered_crs_codes.append(cd)
                                        print(f"[INFO] 사캠 본인 수강 과목 매칭: {matched_course} ({cd})")
                            for v in obj.values():
                                _walk_json_courses(v)
                        elif isinstance(obj, list):
                            for it in obj:
                                _walk_json_courses(it)
                    _walk_json_courses(jdata)
                except Exception:
                    pass

                if len(body_txt) > 30 and not is_catalog_url:
                    gathered_sections.append(f"=== API: {r.url} ===\n{body_txt[:12000]}")
            else:
                # HTML에서도 <option value="CODE">과목명</option> 및 creMypageList/userCreCrsList 내 onclick/javascript 인자 추출
                for m_opt in re.finditer(r'<option[^>]+value=["\']([A-Za-z0-9_-]{5,40})["\'][^>]*>([^<]+)</option>', body_txt, re.IGNORECASE):
                    cd, label = m_opt.group(1).strip(), m_opt.group(2).strip()
                    norm_lbl = normalize_course_name(label)
                    if norm_lbl in OFFICIAL_COURSES and cd not in discovered_crs_codes:
                        discovered_crs_codes.append(cd)
                        print(f"[INFO] 사캠 본인 수강 과목(HTML option) 매칭: {norm_lbl} ({cd})")

                if any(ep in r.url.lower() for ep in ("usercrecrslist", "cremypagelist")):
                    # 본인 수강과목 목록 HTML 내부의 강의실 이동 함수 인자 추출 (예: goCrs('CRS...'), viewCrs('...'))
                    for m_js_cd in re.finditer(r'(?:crs|cre|room|class|lect|move|go)[A-Za-z0-9_]*\s*\(\s*["\']([A-Za-z0-9_-]{6,35})["\']', body_txt, re.IGNORECASE):
                        cd = m_js_cd.group(1)
                        if cd not in discovered_crs_codes and cd.lower() not in ("undefined", "null", "crscrecd", "lecactmypage", "cremypagelist"):
                            discovered_crs_codes.append(cd)
                    for m_attr_cd in re.finditer(r'data-[a-z-]*crs[a-z-]*=["\']([A-Za-z0-9_-]{6,35})["\']', body_txt, re.IGNORECASE):
                        cd = m_attr_cd.group(1)
                        if cd not in discovered_crs_codes:
                            discovered_crs_codes.append(cd)

                if not is_catalog_url:
                    for m_code2 in re.finditer(r'crsCreCd=([A-Za-z0-9_-]{6,40})', body_txt):
                        if m_code2.group(1) not in discovered_crs_codes:
                            discovered_crs_codes.append(m_code2.group(1))
                # HTML 프래그먼트(creMypageListForm, lecActMyPage 등) 내부의 2차 AJAX 경로 추출
                for m_js_url in re.finditer(r'["\'](/[A-Za-z0-9_./?=&-]+)["\']', body_txt):
                    cand_path = m_js_url.group(1)
                    if any(ex in cand_path.lower() for ex in exclude_url_kw):
                        continue
                    if course_kw_re.search(cand_path) and not cand_path.endswith((".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2")):
                        full_u = urljoin(base_url, cand_path)
                        if full_u not in visited_urls and full_u not in ajax_queue and full_u not in second_level_urls:
                            second_level_urls.append(full_u)
                            ajax_queue.append(full_u)

                clean_text, sub_links = html_to_clean_text_and_links(body_txt, base_url=r.url)
                if len(clean_text) > 80 and not is_catalog_url:
                    gathered_sections.append(f"=== 섹션: {r.url} ===\n{clean_text[:12000]}")
                for label, href in sub_links:
                    if href.startswith("javascript:") or "javascript:" in href or "#" == href:
                        continue
                    if any(ex in href.lower() for ex in exclude_url_kw):
                        continue
                    if any(k in (label + " " + href).lower() for k in ("학습", "과제", "퀴즈", "강의", "asmt", "asmnt", "crs", "lect", "study")):
                        if href not in visited_urls and href not in discovered_course_urls:
                            discovered_course_urls.append(href)

        if second_level_urls:
            print("[INFO] 사캠 2차 AJAX 엔드포인트: " + ", ".join(u.replace(base_url, "") for u in second_level_urls[:15]))

        # 4단계: 발견된 강의실 코드(crsCreCd)마다 강의별 학습활동·과제·온라인강의 직접 조회
        print(f"[INFO] 사캠 선별된 수강 강의코드(crsCreCd): {len(discovered_crs_codes)}개")
        for code in discovered_crs_codes[:15]:
            # 강의별 학습활동 데이터 API (/home/mainHome/lecActListMyPage)
            la_resp = _fetch_page(
                "/home/mainHome/lecActListMyPage",
                method="POST",
                data={"crsCreCd": code, "csrfToken": active_csrf},
                csrf=active_csrf,
            )
            if la_resp is not None and la_resp.text.strip():
                la_body = la_resp.text.strip()
                if la_body.startswith("{") or la_body.startswith("["):
                    if len(la_body) > 30:
                        gathered_sections.append(f"=== 강의별 학습활동 API ({code}) ===\n{la_body[:10000]}")
                else:
                    la_clean, _ = html_to_clean_text_and_links(la_body, base_url=base_url)
                    if len(la_clean) > 40:
                        gathered_sections.append(f"=== 강의별 학습활동 ({code}) ===\n{la_clean[:10000]}")

            # 과목별 과제함·퀴즈·토론·강의·강의실 페이지 (고신대 LMS 실제 경로) — 최우선 순회
            for tmpl in (
                f"/asmnt/asmntLect/Form/asmntStuMain?crsCreCd={code}",
                f"/quiz/quizLect/Form/quizStuMain?crsCreCd={code}",
                f"/forum/forumLect/Form/forumStuMain?crsCreCd={code}",
                f"/lesson/lessonLect/Form/mainLesson?crsCreCd={code}",
                f"/crs/creCrsLect/Form/classRoomMainForm?crsCreCd={code}",
            ):
                u = urljoin(base_url, tmpl)
                if u not in discovered_course_urls:
                    discovered_course_urls.insert(0, u)

        # 5단계: 각 강의실 및 '학습활동/과제/퀴즈' 하위 페이지 순회 (최대 120개 페이지)
        activity_queue: List[str] = list(discovered_course_urls)
        processed_course_pages = 0
        while activity_queue and processed_course_pages < 120:
            target_u = activity_queue.pop(0)
            if target_u in visited_urls or "javascript:" in target_u:
                continue
            visited_urls.add(target_u)
            r = _fetch_page(target_u, csrf=active_csrf)
            if r is None:
                continue
            processed_course_pages += 1
            active_csrf = _extract_csrf(r.text, active_csrf)

            # 과제함/강의실 페이지 내부의 과제 목록 AJAX 엔드포인트도 과목코드(crsCreCd)별로 각각 호출
            code_m = re.search(r"crsCreCd=([A-Za-z0-9_-]+)", target_u)
            code_val = code_m.group(1) if code_m else ""
            for m_sub_api in re.finditer(r'["\'](/(?:asmnt|quiz|lesson|forum|bbs|team|proj|resch|crs)/[A-Za-z0-9_./?=&-]+)["\']', r.text):
                sub_path = m_sub_api.group(1)
                if sub_path.endswith((".js", ".css", ".png", ".jpg", ".svg", ".gif")) or any(ex in sub_path.lower() for ex in exclude_url_kw):
                    continue
                sub_u = urljoin(base_url, sub_path)
                sub_key = f"{sub_u}|{code_val}"
                if sub_key not in visited_urls:
                    visited_urls.add(sub_key)
                    sub_data = {
                        "csrfToken": active_csrf,
                        "pageIndex": "1",
                        "listScale": "100",
                    }
                    if code_val:
                        sub_data["crsCreCd"] = code_val
                    sr = _fetch_page(sub_u, method="POST", data=sub_data, csrf=active_csrf)
                    if sr is not None and sr.text.strip():
                        sb = sr.text.strip()
                        if sb.startswith("{") or sb.startswith("["):
                            if len(sb) > 30:
                                gathered_sections.append(f"=== 과제/활동 API ({code_val} {sub_path}) ===\n{sb[:10000]}")
                        else:
                            sc, _ = html_to_clean_text_and_links(sb, base_url=sr.url)
                            if len(sc) > 80:
                                gathered_sections.append(f"=== 과제/활동 ({code_val} {sub_path}) ===\n{sc[:10000]}")

            clean_text, sub_links = html_to_clean_text_and_links(r.text, base_url=r.url)
            if len(clean_text) > 80:
                gathered_sections.append(f"=== 강의/학습활동: {r.url} ===\n{clean_text[:8000]}")

            for label, href in sub_links:
                if href.startswith("javascript:") or "javascript:" in href or "#" == href:
                    continue
                if any(ex in href.lower() for ex in exclude_url_kw):
                    continue
                if any(k in (label + " " + href).lower() for k in ("학습활동", "과제", "퀴즈", "시험", "토론", "asmt", "asmnt", "assign", "quiz", "study", "act", "lesson")):
                    if href not in visited_urls and href not in activity_queue:
                        activity_queue.append(href)

        sec_summary = ", ".join(f"{s.splitlines()[0][:40]}({len(s)}자)" for s in gathered_sections[:12])
        print(f"[INFO] 사캠 총 {len(gathered_sections)}개 섹션 수집 완료 (방문 URL {len(visited_urls)}개): {sec_summary}")

        if not gathered_sections:
            print("[WARN] 사이버캠퍼스 대시보드 콘텐츠를 가져오지 못했습니다.")
            return collected

        # 섹션이 길어도 잘리지 않도록 24,000자 단위 배치로 나누어 Gemini 분석
        batches: List[str] = []
        cur_batch: List[str] = []
        cur_len = 0
        for sec in gathered_sections:
            if cur_len + len(sec) > 24000 and cur_batch:
                batches.append("\n\n".join(cur_batch))
                cur_batch = []
                cur_len = 0
            cur_batch.append(sec)
            cur_len += len(sec) + 2
        if cur_batch:
            batches.append("\n\n".join(cur_batch))

        print(f"[INFO] 사캠 수집 텍스트 {len(batches)}개 배치로 분할하여 AI 분석 시작")
        for b_idx, batch_text in enumerate(batches, 1):
            ai_tasks = extract_tasks_with_gemini(
                source="cybercampus",
                source_label="사이버캠퍼스 자동 동기화",
                content_text=batch_text,
                reference_date=now_kst.strftime("%Y-%m-%d"),
                source_url=base_url,
            ) or []
            print(f"[INFO] 사캠 배치 {b_idx}/{len(batches)}에서 {len(ai_tasks)}개 할 일 추출")
            collected.extend(ai_tasks)

    except Exception as e:
        print(f"[WARN] 사이버캠퍼스 자동 동기화 중 오류 발생: {e}")

    return collected


# ==============================================================================
# 카카오톡 Google Drive 폴더(kakao/) 및 로컬 inbox/ 스캔
# ==============================================================================


def pull_kakao_files_from_google_drive(state: Dict[str, Any]) -> List[Tuple[str, str]]:
    """
    Google Drive 공유 폴더 내 'kakao' / '카카오톡' 하위 폴더가 있으면 .txt/.json 파일을 읽어옵니다.
    (원문 보호를 위해 git에 커밋하지 않고 메모리에서 바로 분석 후 해시만 기록합니다.)
    """
    folder_id = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "").strip() or DEFAULT_GOOGLE_DRIVE_FOLDER_ID
    if "drive.google.com" in folder_id:
        m = re.search(r"folders/([a-zA-Z0-9_-]+)", folder_id)
        if m:
            folder_id = m.group(1)
    if not folder_id:
        print("[WARN] GOOGLE_DRIVE_FOLDER_ID 비밀값이 없어 Drive 카톡 파일 동기화를 건너뜁니다.")
        return []

    processed_hashes = state.setdefault("processed_inbox_hashes", {})
    results: List[Tuple[str, str]] = []

    embed_url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    try:
        resp = requests.get(embed_url, timeout=20)
        if not resp.ok:
            return results
    except Exception as e:
        print(f"[WARN] Google Drive 폴더 스캔 실패: {e}")
        return results

    # 루트 폴더에서 kakao / 카카오톡 / 카톡 폴더 찾기
    kakao_folder_ids: List[Tuple[str, str]] = []
    for part in resp.text.split('<div class="flip-entry"')[1:]:
        id_m = re.search(r'id="entry-([a-zA-Z0-9_-]+)"', part)
        title_m = re.search(r'<div class="flip-entry-title">([^<]+)</div>', part)
        if not (id_m and title_m):
            continue
        f_id, f_name = id_m.group(1), title_m.group(1).strip()
        if "drive.google.com/drive/folders/" in part and any(
            k in f_name.lower() for k in ("kakao", "카카오", "카톡")
        ):
            kakao_folder_ids.append((f_id, f_name))

    for kf_id, kf_name in kakao_folder_ids:
        try:
            sub_resp = requests.get(f"https://drive.google.com/embeddedfolderview?id={kf_id}#list", timeout=20)
            if not sub_resp.ok:
                continue
            for part in sub_resp.text.split('<div class="flip-entry"')[1:]:
                id_m = re.search(r'id="entry-([a-zA-Z0-9_-]+)"', part)
                title_m = re.search(r'<div class="flip-entry-title">([^<]+)</div>', part)
                if not (id_m and title_m):
                    continue
                f_id, f_name = id_m.group(1), title_m.group(1).strip()
                ext = Path(f_name).suffix.lower()
                # 폰에서 내보낸 카톡 대화는 확장자가 없는 경우가 많아 이름으로도 인정
                is_chat_name = "카카오톡" in f_name or "kakaotalk" in f_name.lower()
                if ext not in (".txt", ".json", "") and not is_chat_name:
                    continue
                dl_url = f"https://drive.usercontent.google.com/download?id={f_id}&export=download&confirm=t"
                dl = requests.get(dl_url, timeout=30)
                if not dl.ok:
                    continue
                content = dl.content.decode("utf-8-sig", errors="replace")
                h = compute_text_sha256(content)
                if h in processed_hashes:
                    continue
                print(f"[INFO] Google Drive({kf_name})에서 새 카톡 파일 발견: {f_name}")
                results.append((f_name, content))
        except Exception as e:
            print(f"[WARN] Google Drive 카톡 폴더({kf_name}) 처리 실패: {e}")

    return results


def process_kakao_payload(
    payload: Dict[str, Any],
    state: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    카카오톡 단건 알림 또는 대화 내보내기(.txt)/공지 텍스트 페이로드를 처리합니다.
    """
    allowed_rooms = os.environ.get("KAKAO_ALLOWED_ROOMS", "")
    room = str(payload.get("room", "")).strip()
    sender = str(payload.get("sender", "")).strip()
    text = str(payload.get("text") or payload.get("message") or "").strip()
    default_course = str(payload.get("course", "")).strip()
    received_at = str(payload.get("received_at", "")).strip()
    recent_days = int(payload.get("recent_days", 21) or 21)

    if not text:
        print("[INFO] 비어 있는 카카오톡 페이로드입니다.")
        return []

    # 중복 처리 방지 (동일 원문 재전송 시 스킵)
    processed_hashes = state.setdefault("processed_inbox_hashes", {})
    payload_hash = compute_text_sha256(f"{room}|{text}")
    if is_inbox_entry_done(processed_hashes.get(payload_hash)) and not payload.get("force"):
        print("[INFO] 이미 처리된 카카오톡 메시지/파일입니다. 건너뜁니다.")
        return []

    now_kst = datetime.now(KST)
    ref_date = parse_korean_date_str(received_at, now_kst) or now_kst.strftime("%Y-%m-%d")

    # 대화 내보내기(.txt) 형식인지 판별
    export_room, parsed_msgs = parse_kakao_export_text(text, recent_days=recent_days, ref_dt=now_kst)
    if export_room and not room:
        room = export_room

    if not room_is_allowed(room, allowed_rooms):
        print(f"[INFO] 허용되지 않은 채팅방('{room}') 메시지이므로 건너뜁니다.")
        return []

    source_label = f"카톡: {room}" if room else "카카오톡 단체 채팅"

    if len(parsed_msgs) >= 2:
        # 대화 내보내기 파일: 액션 가능한 메시지만 모아서 컨텍스트 압축
        actionable_lines: List[str] = []
        for idx, msg in enumerate(parsed_msgs):
            if is_actionable_kakao_message(msg["text"]):
                # 앞뒤 맥락 1줄씩 함께 보존하면 날짜/과목 추론 정확도가 높아짐
                context_block = f"[{msg['date']}] {msg['text']}"
                actionable_lines.append(context_block)

        if not actionable_lines:
            print(f"[INFO] '{source_label}' 대화에서 할 일/일정 관련 메시지가 발견되지 않았습니다.")
            processed_hashes[payload_hash] = {
                "source": "kakao",
                "room": room,
                "processed_at": now_kst.isoformat(),
                "tasks_added": 0,
                "ai_ok": True,
                "v": INBOX_ANALYSIS_VERSION,
            }
            return []

        analysis_text = "\n---\n".join(actionable_lines)
        print(f"[INFO] '{source_label}' 대화 {len(parsed_msgs)}건 중 핵심 후보 {len(actionable_lines)}건 추출 → AI 분석")
    else:
        # 단건 알림 또는 공지 텍스트 붙여넣기
        if not payload.get("skip_filter") and not is_actionable_kakao_message(text):
            print(f"[INFO] 잡담/단순 응답으로 판단되어 스킵: ({len(text)}자)")
            return []
        analysis_text = f"[채팅방: {room or '단체채팅'}]\n{text}"

    tasks = extract_tasks_with_gemini(
        source="kakao",
        source_label=source_label,
        content_text=analysis_text,
        reference_date=ref_date,
        default_course=default_course,
    )
    if tasks is None:
        print(f"[WARN] '{source_label}' AI 분석에 실패해 처리 완료로 기록하지 않습니다. 다음 실행에서 다시 시도합니다.")
        return []

    processed_hashes[payload_hash] = {
        "source": "kakao",
        "room": room,
        "processed_at": now_kst.isoformat(),
        "tasks_added": len(tasks),
        "ai_ok": True,
        "v": INBOX_ANALYSIS_VERSION,
    }
    return tasks


def process_kakao_batch_payload(
    payload: Dict[str, Any],
    state: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    카톡 봇(메신저봇R 등)이 지정된 방의 채팅 내용을 일정 주기(예: 15~30분)마다
    모아서 한 번에 업로드한 배치 페이로드를 처리합니다.
    지원 형식:
      - {"rooms": [{"room": "방이름", "messages": [{"time": "...", "text": "..."}]}]}
      - {"room": "방이름", "messages": [{"time": "...", "text": "..."}]}
    """
    allowed_rooms = os.environ.get("KAKAO_ALLOWED_ROOMS", "")
    now_kst = datetime.now(KST)
    processed_hashes = state.setdefault("processed_inbox_hashes", {})

    raw_rooms: List[Dict[str, Any]] = []
    if isinstance(payload.get("rooms"), list):
        raw_rooms = [r for r in payload["rooms"] if isinstance(r, dict)]
    elif payload.get("room") or payload.get("messages"):
        raw_rooms = [payload]

    if not raw_rooms:
        print("[INFO] 비어 있는 카톡 배치 페이로드입니다.")
        return []

    all_tasks: List[Dict[str, Any]] = []
    for room_obj in raw_rooms:
        room = str(room_obj.get("room", "")).strip() or "카카오톡 단톡방"
        if not room_is_allowed(room, allowed_rooms):
            print(f"[INFO] 허용되지 않은 채팅방('{room}') 배치이므로 건너뜁니다.")
            continue

        messages = room_obj.get("messages") or []
        if not isinstance(messages, list) or not messages:
            continue

        # 메시지 정규화 및 해시 기반 중복 방지
        normalized_msgs: List[Dict[str, str]] = []
        for m in messages:
            if isinstance(m, str):
                txt = m.strip()
                ts = now_kst.strftime("%Y-%m-%d %H:%M")
            elif isinstance(m, dict):
                txt = str(m.get("text") or m.get("msg") or "").strip()
                ts = str(m.get("time") or m.get("timestamp") or now_kst.strftime("%Y-%m-%d %H:%M")).strip()
            else:
                continue
            if txt:
                normalized_msgs.append({"time": ts, "text": txt})

        if not normalized_msgs:
            continue

        raw_block = "\n".join(f"[{m['time']}] {m['text']}" for m in normalized_msgs)
        batch_hash = compute_text_sha256(f"batch|{room}|{raw_block}")
        if is_inbox_entry_done(processed_hashes.get(batch_hash)) and not payload.get("force"):
            print(f"[INFO] '{room}' 배치는 이미 처리되었습니다. 건너뜁니다.")
            continue

        # 할 일/공지 키워드가 있는 줄 + 바로 앞뒤 문맥 1줄씩 함께 보존
        keep_indices = set()
        for idx, m in enumerate(normalized_msgs):
            if is_actionable_kakao_message(m["text"]):
                keep_indices.add(idx)
                if idx > 0:
                    keep_indices.add(idx - 1)
                if idx + 1 < len(normalized_msgs):
                    keep_indices.add(idx + 1)

        if not keep_indices:
            print(f"[INFO] '{room}' 배치({len(normalized_msgs)}건)에 할 일/공지 내용이 없습니다.")
            processed_hashes[batch_hash] = {
                "source": "kakao_batch",
                "room": room,
                "processed_at": now_kst.isoformat(),
                "tasks_added": 0,
                "ai_ok": True,
                "v": INBOX_ANALYSIS_VERSION,
            }
            continue

        selected_lines = [
            f"[{normalized_msgs[i]['time']}] {normalized_msgs[i]['text']}"
            for i in sorted(keep_indices)
        ]
        source_label = f"카톡: {room}"
        analysis_text = f"[채팅방: {room}]\n" + "\n".join(selected_lines)
        print(f"[INFO] '{source_label}' 배치 {len(normalized_msgs)}건 중 문맥 포함 {len(selected_lines)}줄 AI 분석")

        tasks = extract_tasks_with_gemini(
            source="kakao",
            source_label=source_label,
            content_text=analysis_text,
            reference_date=now_kst.strftime("%Y-%m-%d"),
            default_course=str(room_obj.get("course", "")).strip(),
        )
        if tasks is None:
            print(f"[WARN] '{source_label}' AI 분석에 실패해 처리 완료로 기록하지 않습니다.")
            continue
        all_tasks.extend(tasks)

        processed_hashes[batch_hash] = {
            "source": "kakao_batch",
            "room": room,
            "processed_at": now_kst.isoformat(),
            "tasks_added": len(tasks),
            "ai_ok": True,
            "v": INBOX_ANALYSIS_VERSION,
        }

    return all_tasks



# ==============================================================================
# Notion · Samsung/Google Calendar 통합 동기화
# ==============================================================================


def sync_tasks_to_notion(new_tasks: List[Dict[str, Any]]) -> None:
    """신규 추출된 태스크를 Notion Task DB 또는 통합 태스크보드 페이지에 기록합니다."""
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token or not new_tasks:
        return

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }
    task_db_id = os.environ.get("NOTION_TASK_DB_ID", "").strip()
    parent_page_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or DEFAULT_NOTION_PARENT_PAGE_ID
    if "notion." in parent_page_id:
        m = re.search(r"([0-9a-fA-F]{32})", parent_page_id.replace("-", ""))
        if m:
            parent_page_id = m.group(1)

    source_icon = {"kakao": "💬", "cybercampus": "🏫", "lecture": "🎙️", "manual": "✍️"}

    # 1) NOTION_TASK_DB_ID가 있으면 각 태스크를 DB Row로 생성
    if task_db_id:
        for task in new_tasks:
            icon = source_icon.get(task.get("source", ""), "✅")
            title_text = f"{icon} {task['title']} (마감: {task['due_date']})"
            body_lines = [
                f"출처: {task.get('source_label', task.get('source', ''))}",
                f"과목: {task['course']} | 분류: {task['category']} | 중요도: {task['priority']}",
                f"마감일: {task['due_date']} {task.get('due_time', '23:59')}",
                f"세부내용: {task.get('details', '')}",
            ]
            if task.get("source_url"):
                body_lines.append(f"바로가기: {task['source_url']}")

            payload = {
                "parent": {"database_id": task_db_id},
                "icon": {"type": "emoji", "emoji": icon},
                "properties": {
                    "Name": {"title": [{"text": {"content": title_text[:200]}}]},
                },
                "children": [
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {
                            "rich_text": [{"type": "text", "text": {"content": "\n".join(body_lines)[:1900]}}]
                        },
                    }
                ],
            }
            try:
                resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=payload, timeout=20)
                if resp.ok:
                    task["notion_url"] = resp.json().get("url", "")
                    print(f"[INFO] Notion Task DB 등록 완료: {title_text}")
                else:
                    print(f"[WARN] Notion Task DB 등록 실패 ({resp.status_code}): {resp.text[:200]}")
            except Exception as e:
                print(f"[WARN] Notion Task DB 요청 오류: {e}")
        return

    # 2) NOTION_TASK_DB_ID가 없으면 부모 페이지 아래 [통합 태스크보드] 페이지에 to_do 체크리스트 추가
    if not parent_page_id:
        return

    board_page_id = None
    board_title = "📋 통합 태스크보드 (카톡 · 사이버캠퍼스)"
    try:
        r = requests.get(
            f"https://api.notion.com/v1/blocks/{parent_page_id}/children?page_size=100",
            headers=headers,
            timeout=20,
        )
        if r.ok:
            for blk in r.json().get("results", []):
                if blk.get("type") == "child_page":
                    t = blk.get("child_page", {}).get("title", "")
                    if "통합 태스크보드" in t:
                        board_page_id = blk["id"]
                        break
        if not board_page_id:
            cr = requests.post(
                "https://api.notion.com/v1/pages",
                headers=headers,
                json={
                    "parent": {"page_id": parent_page_id},
                    "icon": {"type": "emoji", "emoji": "📋"},
                    "properties": {"title": {"title": [{"text": {"content": board_title}}]}},
                },
                timeout=20,
            )
            if cr.ok:
                board_page_id = cr.json()["id"]
                print(f"[INFO] Notion 통합 태스크보드 페이지 생성: {board_title}")
    except Exception as e:
        print(f"[WARN] Notion 통합 태스크보드 페이지 조회/생성 실패: {e}")
        return

    if not board_page_id:
        return

    todo_blocks = []
    for task in new_tasks:
        icon = source_icon.get(task.get("source", ""), "✅")
        line = (
            f"{icon} [{task.get('source_label', '')}] {task['title']} "
            f"(마감: {task['due_date']} {task.get('due_time', '23:59')} | {task['category']})"
        )
        if task.get("details"):
            line += f" — {task['details']}"
        todo_blocks.append({
            "object": "block",
            "type": "to_do",
            "to_do": {
                "rich_text": [{"type": "text", "text": {"content": line[:1900]}}],
                "checked": False,
            },
        })

    try:
        app_resp = requests.patch(
            f"https://api.notion.com/v1/blocks/{board_page_id}/children",
            headers=headers,
            json={"children": todo_blocks[:90]},
            timeout=20,
        )
        if app_resp.ok:
            board_url = f"https://www.notion.so/{board_page_id.replace('-', '')}"
            for task in new_tasks:
                task["notion_url"] = board_url
            print(f"[INFO] Notion 통합 태스크보드에 {len(todo_blocks)}개 할 일 추가 완료")
        else:
            print(f"[WARN] Notion 체크리스트 추가 실패 ({app_resp.status_code}): {app_resp.text[:200]}")
    except Exception as e:
        print(f"[WARN] Notion 체크리스트 추가 오류: {e}")


def push_tasks_to_google_calendar(new_tasks: List[Dict[str, Any]]) -> None:
    """신규 추출된 태스크를 Google Calendar(삼성 캘린더 연동)에 직접 등록합니다."""
    sa_json_str = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
    if not sa_json_str or not calendar_id or not new_tasks:
        return

    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        sa_info = json.loads(sa_json_str)
        creds = service_account.Credentials.from_service_account_info(
            sa_info, scopes=["https://www.googleapis.com/auth/calendar"]
        )
        service = build("calendar", "v3", credentials=creds)
        source_icon = {"kakao": "💬", "cybercampus": "🏫", "lecture": "🎙️", "manual": "✍️"}

        for task in new_tasks:
            try:
                dt_naive = datetime.strptime(
                    f"{task['due_date']} {task.get('due_time', '23:59')}", "%Y-%m-%d %H:%M"
                )
            except ValueError:
                continue
            dt_end = KST.localize(dt_naive)
            dt_start = dt_end - timedelta(hours=1)
            icon = source_icon.get(task.get("source", ""), "✅")
            desc_parts = [
                f"출처: {task.get('source_label', task.get('source', ''))}",
                f"분류: {task['category']} | 중요도: {task['priority']}",
                f"세부 내용: {task.get('details', '')}",
            ]
            if task.get("source_url"):
                desc_parts.append(f"원문 링크: {task['source_url']}")
            if task.get("notion_url"):
                desc_parts.append(f"노션 링크: {task['notion_url']}")

            event_body = {
                "summary": f"{icon} {task['title']}",
                "description": "\n".join(desc_parts),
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
            service.events().insert(calendarId=calendar_id, body=event_body).execute()
        print(f"[INFO] Google Calendar에 {len(new_tasks)}개 신규 일정 등록 완료")
    except Exception as e:
        print(f"[WARN] Google Calendar 직접 등록 실패: {e}")


def mentions_not_enrolled_course(text: str) -> bool:
    """제목·설명에 수강하지 않는 과목 이름이 들어 있으면 True (띄어쓰기 무시)."""
    flat = re.sub(r"\s+", "", str(text or ""))
    return any(re.sub(r"\s+", "", kw) in flat for kw in NOT_ENROLLED_COURSE_KEYWORDS)


def sweep_not_enrolled_from_google_calendar() -> None:
    """Google Calendar 전체에서 수강하지 않는 과목 이름이 들어간 일정을 찾아 지웁니다(설정이 없으면 건너뜀)."""
    sa_json_str = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
    if not sa_json_str or not calendar_id:
        return
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_info(
            json.loads(sa_json_str), scopes=["https://www.googleapis.com/auth/calendar"]
        )
        service = build("calendar", "v3", credentials=creds)
        now = datetime.now(KST)
        time_min = (now - timedelta(days=120)).isoformat()
        time_max = (now + timedelta(days=365)).isoformat()
        removed = 0
        scanned = 0
        page_token = None
        while True:
            resp = service.events().list(
                calendarId=calendar_id, timeMin=time_min, timeMax=time_max,
                singleEvents=True, maxResults=2500, pageToken=page_token,
            ).execute()
            for ev in resp.get("items", []):
                scanned += 1
                summary = str(ev.get("summary", ""))
                text = f"{summary} {ev.get('description', '')}"
                flat_summary = re.sub(r"\s+", "", summary)
                from_lms = summary.startswith("🏫") and any(
                    re.sub(r"\s+", "", kw) in flat_summary for kw in CYBERCAMPUS_EXCLUDED_COURSES
                )
                if not mentions_not_enrolled_course(text) and not from_lms:
                    continue
                try:
                    service.events().delete(calendarId=calendar_id, eventId=ev["id"]).execute()
                    removed += 1
                except Exception as e:
                    print(f"[WARN] Google Calendar 일정 삭제 실패: {e}")
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        print(f"[INFO] Google Calendar 전체 {scanned}건 확인, 수강하지 않는 과목 일정 {removed}건 삭제")
    except Exception as e:
        print(f"[WARN] Google Calendar 전체 정리 건너뜀: {e}")


def remove_tasks_from_google_calendar(tasks: List[Dict[str, Any]]) -> None:
    """push_tasks_to_google_calendar 가 만든 일정을 제목·날짜로 찾아 지웁니다(설정이 없으면 건너뜀)."""
    sa_json_str = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    calendar_id = os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
    if not sa_json_str or not calendar_id or not tasks:
        return
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_info(
            json.loads(sa_json_str), scopes=["https://www.googleapis.com/auth/calendar"]
        )
        service = build("calendar", "v3", credentials=creds)
        removed = 0
        for task in tasks:
            try:
                day = datetime.strptime(task.get("due_date", ""), "%Y-%m-%d")
            except ValueError:
                continue
            start = KST.localize(day - timedelta(days=1)).isoformat()
            end = KST.localize(day + timedelta(days=2)).isoformat()
            try:
                resp = service.events().list(
                    calendarId=calendar_id, timeMin=start, timeMax=end, singleEvents=True, maxResults=250
                ).execute()
                for ev in resp.get("items", []):
                    if str(ev.get("summary", "")).endswith(task.get("title", "\x00")):
                        service.events().delete(calendarId=calendar_id, eventId=ev["id"]).execute()
                        removed += 1
            except Exception as e:
                print(f"[WARN] Google Calendar 일정 삭제 실패 ({task.get('title', '')[:30]}): {e}")
        print(f"[INFO] Google Calendar에서 수강하지 않는 과목 일정 {removed}건 삭제")
    except Exception as e:
        print(f"[WARN] Google Calendar 정리 건너뜀: {e}")


def remove_tasks_from_notion(tasks: List[Dict[str, Any]]) -> None:
    """sync_tasks_to_notion 이 넣은 Task DB 행 또는 통합 태스크보드 체크리스트를 제목으로 찾아 지웁니다."""
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token or not tasks:
        return
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }
    titles = [t.get("title", "") for t in tasks if t.get("title")]

    def _matches(text: str) -> bool:
        return any(title and title in text for title in titles)

    removed = 0
    try:
        task_db_id = os.environ.get("NOTION_TASK_DB_ID", "").strip()
        if task_db_id:
            cursor = None
            while True:
                body: Dict[str, Any] = {"page_size": 100}
                if cursor:
                    body["start_cursor"] = cursor
                r = requests.post(f"https://api.notion.com/v1/databases/{task_db_id}/query", headers=headers, json=body, timeout=30)
                if not r.ok:
                    print(f"[WARN] Notion Task DB 조회 실패 ({r.status_code})")
                    break
                data = r.json()
                for row in data.get("results", []):
                    name = "".join(x.get("plain_text", "") for x in row.get("properties", {}).get("Name", {}).get("title", []))
                    if name.startswith("🏫") and _matches(name):
                        if requests.patch(f"https://api.notion.com/v1/pages/{row['id']}", headers=headers, json={"archived": True}, timeout=20).ok:
                            removed += 1
                if not data.get("has_more"):
                    break
                cursor = data.get("next_cursor")
        else:
            parent_page_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip() or DEFAULT_NOTION_PARENT_PAGE_ID
            m = re.search(r"([0-9a-fA-F]{32})", parent_page_id.replace("-", ""))
            if m:
                parent_page_id = m.group(1)
            r = requests.get(f"https://api.notion.com/v1/blocks/{parent_page_id}/children?page_size=100", headers=headers, timeout=20)
            board_id = None
            if r.ok:
                for blk in r.json().get("results", []):
                    if blk.get("type") == "child_page" and "통합 태스크보드" in blk.get("child_page", {}).get("title", ""):
                        board_id = blk["id"]
                        break
            cursor = None
            while board_id:
                url = f"https://api.notion.com/v1/blocks/{board_id}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
                r = requests.get(url, headers=headers, timeout=30)
                if not r.ok:
                    break
                data = r.json()
                for blk in data.get("results", []):
                    if blk.get("type") != "to_do":
                        continue
                    text = "".join(x.get("plain_text", "") for x in blk.get("to_do", {}).get("rich_text", []))
                    if text.startswith("🏫") and _matches(text):
                        if requests.delete(f"https://api.notion.com/v1/blocks/{blk['id']}", headers=headers, timeout=20).ok:
                            removed += 1
                if not data.get("has_more"):
                    break
                cursor = data.get("next_cursor")
        print(f"[INFO] Notion에서 수강하지 않는 과목 할 일 {removed}건 삭제")
    except Exception as e:
        print(f"[WARN] Notion 정리 건너뜀: {e}")


def update_ics_calendar(state: Dict[str, Any]) -> None:
    """강의 녹음 + 카카오톡 + 사이버캠퍼스 모든 태스크를 포함한 docs/calendar.ics를 재생성합니다."""
    if Calendar is None:
        print("[WARN] icalendar 패키지가 없어 calendar.ics 생성을 건너뜁니다.")
        return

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
        uid = task.get("id") or compute_task_fingerprint(
            task.get("course", ""), task.get("title", ""), task.get("due_date", "")
        )
        event.add("uid", f"{uid}@lecturerecord.ai")

        prefix = source_icon.get(task.get("source", "lecture"), "")
        raw_title = task.get("title", "")
        course = task.get("course", "")
        if raw_title.startswith(f"[{course}]"):
            summary = f"{prefix}{raw_title}"
        else:
            summary = f"{prefix}[{course}] {raw_title}"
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
            f"강좌: {course}",
            f"분류: {task.get('category', '과제')} | 중요도: {task.get('priority', '보통')}",
            f"세부사항: {task.get('details', '')}",
        ]
        if task.get("source_url"):
            desc_lines.append(f"원문 링크: {task['source_url']}")
        if task.get("notion_url"):
            desc_lines.append(f"노션 노트: {task['notion_url']}")
        event.add("description", "\n".join(desc_lines))

        alarm_1d = Alarm()
        alarm_1d.add("action", "DISPLAY")
        alarm_1d.add("description", f"⏰ 내일 마감: {summary}")
        alarm_1d.add("trigger", timedelta(days=-1))
        event.add_component(alarm_1d)

        alarm_2h = Alarm()
        alarm_2h.add("action", "DISPLAY")
        alarm_2h.add("description", f"🚨 2시간 전: {summary}")
        alarm_2h.add("trigger", timedelta(hours=-2))
        event.add_component(alarm_2h)

        cal.add_component(event)

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    ICS_FILE.write_bytes(cal.to_ical())
    print(f"[INFO] 통합 캘린더 피드 갱신 완료: {ICS_FILE.relative_to(ROOT_DIR)} (총 {len(state.get('tasks', []))}건)")


def apply_task_status_updates(state: Dict[str, Any], updates: List[Dict[str, Any]]) -> int:
    """웹 태스크보드에서 전달된 태스크 상태(todo/in_progress/done) 변경과 삭제(deleted)를 반영합니다."""
    if not updates:
        return 0
    by_id = {t.get("id"): t for t in state.get("tasks", []) if t.get("id")}
    changed = 0
    for upd in updates:
        tid = upd.get("id")
        new_status = upd.get("status")
        if tid not in by_id:
            continue
        if new_status == "deleted":
            task = by_id[tid]
            fp = task.get("fingerprint") or compute_task_fingerprint(
                task.get("course", ""), task.get("title", ""), task.get("due_date", "")
            )
            deleted_fps = state.setdefault("deleted_task_fingerprints", [])
            if fp not in deleted_fps:
                deleted_fps.append(fp)
            state["tasks"] = [t for t in state.get("tasks", []) if t.get("id") != tid]
            del by_id[tid]
            changed += 1
        elif new_status in VALID_STATUSES:
            by_id[tid]["status"] = new_status
            by_id[tid]["completed"] = new_status == "done"
            changed += 1
    return changed


def send_slack_notification(message: str) -> None:
    webhook_url = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    try:
        resp = requests.post(webhook_url, json={"text": message}, timeout=15)
        if not resp.ok:
            print(f"[WARN] Slack 알림 실패: HTTP {resp.status_code}")
    except Exception as e:
        print(f"[WARN] Slack 알림 오류: {e}")


def main() -> None:
    state = load_state()
    now_kst = datetime.now(KST)
    sync_meta = state.setdefault("sync_meta", {})

    event_type = os.environ.get("SYNC_EVENT_TYPE", "").strip() or os.environ.get("SYNC_MODE", "all").strip()
    payload_raw = os.environ.get("SYNC_PAYLOAD_JSON", "").strip()
    payload: Dict[str, Any] = {}
    if payload_raw:
        try:
            payload = json.loads(payload_raw)
        except json.JSONDecodeError as e:
            print(f"[ERROR] SYNC_PAYLOAD_JSON 파싱 실패: {e}")
            payload = {}
        if not isinstance(payload, dict):
            payload = {}  # client_payload 없이 요청하면 "null"이 들어옴

    candidate_tasks: List[Dict[str, Any]] = []
    status_changed = 0

    print(f"[INFO] 태스크 동기화 시작 (mode={event_type})")

    if event_type == "kakao_batch":
        candidate_tasks.extend(process_kakao_batch_payload(payload, state))
        sync_meta["last_kakao_sync"] = now_kst.isoformat()

    elif event_type in ("kakao_message", "kakao_export", "kakao_text"):
        candidate_tasks.extend(process_kakao_payload(payload, state))
        sync_meta["last_kakao_sync"] = now_kst.isoformat()

    elif event_type == "cybercampus_sync":
        if payload:
            candidate_tasks.extend(parse_cybercampus_structured_payload(payload, ref_dt=now_kst))
        else:
            candidate_tasks.extend(sync_cybercampus_auto())
        sync_meta["last_cybercampus_sync"] = now_kst.isoformat()

    elif event_type == "manual_task":
        # 웹 태스크보드에서 직접 추가한 할 일 또는 상태 일괄 업데이트
        if payload.get("status_updates"):
            status_changed = apply_task_status_updates(state, payload["status_updates"])
            print(f"[INFO] 태스크 상태 변경 {status_changed}건 반영")
        if payload.get("task"):
            entry = normalize_task_entry(
                payload["task"],
                source=payload["task"].get("source", "manual"),
                source_label=payload["task"].get("source_label", "직접 추가"),
                source_url=payload["task"].get("source_url", ""),
                ref_dt=now_kst,
            )
            if entry:
                candidate_tasks.append(entry)

    elif event_type == "lecture_delete":
        # 웹 강의 목록에서 [이 강의 삭제]를 누른 경우
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from lecture_delete import delete_lectures, normalize_lecture_ids

        ids = normalize_lecture_ids(payload.get("lecture_ids", []))
        deleted = delete_lectures(
            state,
            ids,
            ROOT_DIR,
            DATA_DIR / "deleted_lectures.json",
            notion_token=os.environ.get("NOTION_TOKEN", "").strip(),
        )
        status_changed += deleted or (1 if ids else 0)

    elif event_type == "cybercampus":
        candidate_tasks.extend(sync_cybercampus_auto())
        sync_meta["last_cybercampus_sync"] = now_kst.isoformat()

    elif event_type == "kakao_drive":
        for fname, content in pull_kakao_files_from_google_drive(state):
            candidate_tasks.extend(process_kakao_payload({"room": Path(fname).stem, "text": content}, state))
        sync_meta["last_kakao_sync"] = now_kst.isoformat()

    else:
        # 스케줄(30분 주기) 또는 수동 all 실행: 사이버캠퍼스 자동 수집 + Drive kakao/ 폴더 스캔
        candidate_tasks.extend(sync_cybercampus_auto())
        sync_meta["last_cybercampus_sync"] = now_kst.isoformat()
        for fname, content in pull_kakao_files_from_google_drive(state):
            candidate_tasks.extend(process_kakao_payload({"room": Path(fname).stem, "text": content}, state))
            sync_meta["last_kakao_sync"] = now_kst.isoformat()

    upcoming_tasks = filter_upcoming_tasks(candidate_tasks, now_kst.strftime("%Y-%m-%d"))
    if len(upcoming_tasks) != len(candidate_tasks):
        print(f"[INFO] 이미 지난 일정 {len(candidate_tasks) - len(upcoming_tasks)}건은 제외하고 앞으로 남은 일정만 등록합니다.")
    candidate_tasks = upcoming_tasks

    enrolled_only = [t for t in candidate_tasks if is_enrolled_course_task(t)]
    if len(enrolled_only) != len(candidate_tasks):
        print(f"[INFO] 수강하지 않는 과목의 사캠 할 일 {len(candidate_tasks) - len(enrolled_only)}건은 등록하지 않습니다.")
    candidate_tasks = enrolled_only

    purged = purge_not_enrolled_tasks(state)
    if purged:
        print(f"[INFO] 이미 등록된 수강하지 않는 과목의 사캠 할 일 {len(purged)}건을 지웠습니다.")
        remove_tasks_from_google_calendar(purged)
        remove_tasks_from_notion(purged)
    # 예전에 제목이 다르게 올라간 일정까지 지우도록 매번 과목 이름으로 전체를 훑습니다.
    sweep_not_enrolled_from_google_calendar()

    newly_added = merge_tasks_into_state(state, candidate_tasks)
    print(f"[INFO] 후보 {len(candidate_tasks)}건 중 신규 등록 {len(newly_added)}건 (중복 {len(candidate_tasks) - len(newly_added)}건 제외)")

    expired_removed = 0
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from taskboard_sync import is_date_expired, prune_expired_tasks_in_state

        today_str = now_kst.strftime("%Y-%m-%d")
        newly_added = [t for t in newly_added if not is_date_expired(t.get("due_date", ""), today_str)]
        expired_removed = len(prune_expired_tasks_in_state(state, today_str=today_str))
    except Exception as e:
        print(f"[WARN] sync_sources 만료 태스크 정리 건너뜀: {e}")

    if newly_added:
        sync_tasks_to_notion(newly_added)
        push_tasks_to_google_calendar(newly_added)

    if newly_added or status_changed or expired_removed or purged or event_type in ("all", "cybercampus", "kakao_drive"):
        update_ics_calendar(state)
        save_state(state)

    if newly_added:
        lines = [f"• [{t.get('source_label', t['source'])}] {t['title']} (~{t['due_date']})" for t in newly_added[:5]]
        extra = f"\n외 {len(newly_added) - 5}건" if len(newly_added) > 5 else ""
        send_slack_notification(f"✅ [lecturerecord] 새 태스크 {len(newly_added)}건 태스크보드 등록!\n" + "\n".join(lines) + extra)

    print("[SUCCESS] 태스크 동기화 완료!")


if __name__ == "__main__":
    main()
