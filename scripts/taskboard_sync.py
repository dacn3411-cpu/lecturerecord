#!/usr/bin/env python3
"""
태스크 보드 만료 항목 자동 정리 & 하루치 전사본 완료 자동 처리 모듈.

주요 기능:
1. 날짜가 지난 할 일(마감일 < 오늘 KST)을 자동 정리:
   - 웹 대시보드 상태(`docs/data/lectures.json`의 `tasks`) 및 캘린더 피드(`docs/calendar.ics`)
   - 노션 `TASKBOARD` 페이지(인라인 DB / 전체 DB / `to_do` 블록 / 하위 페이지)
   - 노션 각 과목 강의 페이지 안의 `'해야 할 것'` 체크리스트(`to_do` 블록)
2. GitHub `transcripts/`에 하루치 전사본이 모두 완성되었는지 자동 체크 후 처리:
   - [2] 과목·날짜별 노션 전체 전사본 통합 페이지 생성/갱신 (GitHub 원본 링크 포함)
   - [4] 해당 날짜의 핵심 아티클 및 노션 페이지 최종 정리
   - [1] 노션 `TASKBOARD`에 하루치 전사본 완료 체크 처리
   - 완료 상태 기록(`completed_transcript_days`) 및 슬랙 알림 발송
"""

import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

try:
    import requests
except ImportError:  # stdlib-only 단위 테스트 환경 지원
    requests = None  # type: ignore[assignment]

KST = timezone(timedelta(hours=9))
DEFAULT_NOTION_PARENT_PAGE_ID = "424c5c90104580a8a342d929114d2402"
DEFAULT_GITHUB_REPO = "dacn3411-cpu/lecturerecord"
NOTION_VERSION = "2022-06-28"
DEFAULT_LOOKBACK_DAYS = 2
MAX_NOTION_TRANSCRIPT_BLOCKS = 360

SUPPORTED_AUDIO_EXTENSIONS = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac", ".mp4", ".webm", ".3gp", ".amr"}


# ---------------------------------------------------------------------------
# A. 날짜 파싱 & 만료 판정 순수 함수
# ---------------------------------------------------------------------------


def get_now_kst(now: Optional[datetime] = None) -> datetime:
    if now is not None:
        if now.tzinfo is None:
            return now.replace(tzinfo=KST)
        return now.astimezone(KST)
    return datetime.now(KST)


def get_today_kst(now: Optional[datetime] = None) -> str:
    return get_now_kst(now).strftime("%Y-%m-%d")


def normalize_notion_id(raw_id: str) -> str:
    cleaned = (raw_id or "").strip()
    if not cleaned:
        return ""
    if "notion." in cleaned:
        m = re.search(r"([0-9a-fA-F]{32})", cleaned.replace("-", ""))
        if m:
            return m.group(1)
    return cleaned


def _compact_notion_id(raw_id: str) -> str:
    return normalize_notion_id(raw_id).replace("-", "").lower()


def _valid_ymd(year: int, month: int, day: int) -> Optional[str]:
    try:
        dt = datetime(year, month, day)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return None


def _resolve_year_for_mmdd(month: int, day: int, ref_now: datetime) -> Optional[str]:
    year = ref_now.year
    # 연말(12월)에 1월 일정이거나 연초(1월)에 12월 일정인 경우 연도 보정
    if ref_now.month == 12 and month <= 2:
        year += 1
    elif ref_now.month == 1 and month >= 11:
        year -= 1
    return _valid_ymd(year, month, day)


def is_date_expired(date_str: str, today_str: Optional[str] = None) -> bool:
    """`YYYY-MM-DD`(또는 ISO datetime)가 오늘(KST)보다 이전 날짜이면 True."""
    raw = (date_str or "").strip()
    if len(raw) < 10:
        return False
    candidate = raw[:10]
    try:
        parsed = datetime.strptime(candidate, "%Y-%m-%d").date()
    except ValueError:
        return False
    ref_today_str = today_str or get_today_kst()
    try:
        ref_today = datetime.strptime(ref_today_str[:10], "%Y-%m-%d").date()
    except ValueError:
        ref_today = get_now_kst().date()
    return parsed < ref_today


def extract_due_date_from_text(
    text: str,
    today: Optional[datetime] = None,
    allow_leading_mmdd: bool = False,
) -> Optional[str]:
    """
    텍스트에서 마감일/날짜(`YYYY-MM-DD`)를 추출합니다.
    - `(마감: 2026-11-30 23:59)`, `마감: 2026.11.30`, `2026년 11월 30일`, `11/30까지` 등 지원
    - 날짜가 없거나 유효하지 않은 날짜(예: 13월 45일)는 None 반환
    """
    if not text:
        return None
    ref_now = get_now_kst(today)

    # 1. 명시적 마감 키워드 + YYYY-MM-DD / YYYY.MM.DD / YYYY/MM/DD
    m_cue_full = re.search(
        r"(?:마감|기한|처리일|due|deadline)[^\d\n]{0,10}(20\d{2})[./\s-]+(\d{1,2})[./\s-]+(\d{1,2})",
        text,
        re.IGNORECASE,
    )
    if m_cue_full:
        ymd = _valid_ymd(int(m_cue_full.group(1)), int(m_cue_full.group(2)), int(m_cue_full.group(3)))
        if ymd:
            return ymd

    # 2. 한국어 연/월/일 표기 (예: 2026년 11월 30일, 26년 11월 30일)
    m_kor = re.search(r"(?:(20\d{2})|(?<!\d)(\d{2}))\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일", text)
    if m_kor:
        y = int(m_kor.group(1)) if m_kor.group(1) else 2000 + int(m_kor.group(2))
        ymd = _valid_ymd(y, int(m_kor.group(3)), int(m_kor.group(4)))
        if ymd:
            return ymd

    # 3. 일반 4자리 연도 날짜 (YYYY-MM-DD, YYYY.MM.DD, YYYY/MM/DD)
    m_iso = re.search(r"(?<!\d)(20\d{2})[./\s-]+(0?[1-9]|1[0-2])[./\s-]+(0?[1-9]|[12]\d|3[01])(?!\d)", text)
    if m_iso:
        ymd = _valid_ymd(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        if ymd:
            return ymd

    # 4. 명시적 마감 키워드 + MM/DD 또는 M월 D일
    m_cue_short = re.search(
        r"(?:마감|기한|처리일|due|deadline)[^\d\n]{0,10}(\d{1,2})\s*(?:월\s*|[./])(\d{1,2})\s*일?",
        text,
        re.IGNORECASE,
    )
    if m_cue_short:
        ymd = _resolve_year_for_mmdd(int(m_cue_short.group(1)), int(m_cue_short.group(2)), ref_now)
        if ymd:
            return ymd

    # 5. "11/30까지", "11월 30일 제출", "11/30 마감" 등 후치 마감 키워드
    m_suffix = re.search(r"(?<!\d)(\d{1,2})\s*(?:월\s*|/)(\d{1,2})\s*일?\s*(?:까지|마감|제출|시험)", text)
    if m_suffix:
        ymd = _resolve_year_for_mmdd(int(m_suffix.group(1)), int(m_suffix.group(2)), ref_now)
        if ymd:
            return ymd

    # 6. TASKBOARD 전용: 제목/블록 맨 앞의 MM/DD 태그 (예: "[11/28] 과제", "11/28 레포트")
    if allow_leading_mmdd:
        m_lead = re.match(r"^\s*[\[(]?\s*(\d{1,2})/(\d{1,2})\s*[\])]?(?:\s|$)", text)
        if m_lead:
            ymd = _resolve_year_for_mmdd(int(m_lead.group(1)), int(m_lead.group(2)), ref_now)
            if ymd:
                return ymd

    return None


def _plain_text_from_rich_text(rich_text: List[Dict[str, Any]]) -> str:
    return "".join(
        item.get("plain_text") or item.get("text", {}).get("content", "")
        for item in (rich_text or [])
        if isinstance(item, dict)
    ).strip()


def extract_title_from_notion_page(page: Dict[str, Any]) -> str:
    props = page.get("properties") or {}
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return _plain_text_from_rich_text(prop.get("title", []))
    return ""


def extract_due_date_from_notion_page(
    page: Dict[str, Any],
    today: Optional[datetime] = None,
) -> Optional[str]:
    """노션 DB 행(페이지)의 Date 속성 → 제목 → RichText 순으로 마감일을 추출합니다."""
    props = page.get("properties") or {}

    # 1. Date 타입 속성 우선 탐색 (마감/기한/due/date 키워드 우선)
    preferred_dates: List[str] = []
    other_dates: List[str] = []
    for prop_name, prop in props.items():
        if not isinstance(prop, dict) or prop.get("type") != "date":
            continue
        date_val = prop.get("date")
        if not isinstance(date_val, dict):
            continue
        raw_d = (date_val.get("end") or date_val.get("start") or "").strip()
        if len(raw_d) >= 10:
            candidate = raw_d[:10]
            try:
                datetime.strptime(candidate, "%Y-%m-%d")
            except ValueError:
                continue
            if re.search(r"마감|기한|due|deadline|일정|날짜|date", prop_name, re.IGNORECASE):
                preferred_dates.append(candidate)
            else:
                other_dates.append(candidate)

    if preferred_dates:
        return preferred_dates[0]
    if other_dates:
        return other_dates[0]

    # 2. 제목(Title) 속성에서 날짜 추출
    title = extract_title_from_notion_page(page)
    if title:
        parsed = extract_due_date_from_text(title, today=today, allow_leading_mmdd=True)
        if parsed:
            return parsed

    # 3. Rich Text 속성에서 날짜 추출
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "rich_text":
            txt = _plain_text_from_rich_text(prop.get("rich_text", []))
            parsed = extract_due_date_from_text(txt, today=today, allow_leading_mmdd=False)
            if parsed:
                return parsed

    return None


def is_taskboard_title(title: str) -> bool:
    """노션 페이지/DB 제목이 TASKBOARD(태스크보드)인지 판별합니다."""
    if not title:
        return False
    norm = re.sub(r"[\s_./:()\[\]-]+", "", title).lower()
    return "taskboard" in norm or "태스크보드" in norm


# ---------------------------------------------------------------------------
# B. 상태 파일(`docs/data/lectures.json`) 만료 할 일 정리
# ---------------------------------------------------------------------------


def prune_expired_tasks_in_state(
    state: Dict[str, Any],
    today_str: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """`state['tasks']`에서 마감일이 지난(due_date < 오늘 KST) 항목을 제거합니다."""
    ref_today = today_str or get_today_kst()
    tasks = state.get("tasks", [])
    active: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    for task in tasks:
        if is_date_expired(task.get("due_date", ""), ref_today):
            removed.append(task)
        else:
            active.append(task)
    state["tasks"] = active
    if removed:
        print(f"[INFO] 웹 대시보드/캘린더 만료 할 일 {len(removed)}건 자동 삭제 (남은 할 일 {len(active)}건)")
    return removed


# ---------------------------------------------------------------------------
# C. Notion API 헬퍼 (429 재시도 + 페이지네이션 + 스키마 조회)
# ---------------------------------------------------------------------------


def get_notion_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": NOTION_VERSION,
    }


def notion_request(
    method: str,
    url: str,
    headers: Dict[str, str],
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
    session: Any = None,
) -> Optional[Any]:
    """Notion API 호출 래퍼: 429/5xx 재시도 및 예외 격리."""
    http = session or requests
    if http is None:
        print("[WARN] requests 모듈이 없어 Notion API 호출을 건너뜁니다.")
        return None

    for attempt in range(3):
        try:
            kwargs: Dict[str, Any] = {"headers": headers, "timeout": timeout}
            if json_body is not None:
                kwargs["json"] = json_body
            resp = http.request(method, url, **kwargs)
            status = getattr(resp, "status_code", 0)
            if status in (429, 502, 503, 504) and attempt < 2:
                retry_after = 1.5 * (attempt + 1)
                hdrs = getattr(resp, "headers", None) or {}
                if "Retry-After" in hdrs:
                    try:
                        retry_after = min(float(hdrs["Retry-After"]), 5.0)
                    except ValueError:
                        pass
                time.sleep(retry_after)
                continue
            return resp
        except Exception as e:
            if attempt < 2:
                time.sleep(1.0)
                continue
            print(f"[WARN] Notion API {method} {url} 요청 실패: {e}")
            return None
    return None


def list_block_children_paginated(
    block_id: str,
    headers: Dict[str, str],
    session: Any = None,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    for _ in range(20):
        url = f"https://api.notion.com/v1/blocks/{block_id}/children?page_size=100"
        if cursor:
            url += f"&start_cursor={quote(cursor)}"
        resp = notion_request("GET", url, headers, session=session)
        if not resp or not getattr(resp, "ok", False):
            break
        data = resp.json()
        results.extend(data.get("results", []))
        if not data.get("has_more") or not data.get("next_cursor"):
            break
        cursor = data["next_cursor"]
    return results


def query_database_paginated(
    db_id: str,
    headers: Dict[str, str],
    session: Any = None,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    for _ in range(20):
        body: Dict[str, Any] = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        resp = notion_request(
            "POST",
            f"https://api.notion.com/v1/databases/{db_id}/query",
            headers,
            json_body=body,
            session=session,
        )
        if not resp or not getattr(resp, "ok", False):
            if resp is not None:
                print(f"[WARN] Notion DB 조회 실패 ({db_id}, HTTP {resp.status_code}): {getattr(resp, 'text', '')[:160]}")
            break
        data = resp.json()
        results.extend(data.get("results", []))
        if not data.get("has_more") or not data.get("next_cursor"):
            break
        cursor = data["next_cursor"]
    return results


def inspect_database_schema(
    db_id: str,
    headers: Dict[str, str],
    session: Any = None,
) -> Dict[str, Any]:
    """노션 DB의 실제 속성 이름(제목·날짜·체크박스·상태)을 동적으로 파악합니다."""
    schema: Dict[str, Any] = {
        "title_prop": "Name",
        "date_prop": None,
        "checkbox_prop": None,
        "status_prop": None,
        "status_done_option": None,
        "select_prop": None,
        "select_done_option": None,
    }
    resp = notion_request("GET", f"https://api.notion.com/v1/databases/{db_id}", headers, session=session)
    if not resp or not getattr(resp, "ok", False):
        return schema

    props = resp.json().get("properties", {}) or {}
    fallback_date = None
    fallback_checkbox = None

    for prop_name, prop_def in props.items():
        if not isinstance(prop_def, dict):
            continue
        p_type = prop_def.get("type")
        if p_type == "title":
            schema["title_prop"] = prop_name
        elif p_type == "date":
            if re.search(r"마감|기한|due|deadline|날짜|일정|date", prop_name, re.IGNORECASE):
                schema["date_prop"] = prop_name
            elif fallback_date is None:
                fallback_date = prop_name
        elif p_type == "checkbox":
            if re.search(r"완료|체크|done|check|전사", prop_name, re.IGNORECASE):
                schema["checkbox_prop"] = prop_name
            elif fallback_checkbox is None:
                fallback_checkbox = prop_name
        elif p_type == "status":
            options = (prop_def.get("status") or {}).get("options", [])
            done_opt = _pick_done_option(options)
            if done_opt:
                schema["status_prop"] = prop_name
                schema["status_done_option"] = done_opt
        elif p_type == "select":
            if re.search(r"상태|status|진행|완료|stage", prop_name, re.IGNORECASE):
                options = (prop_def.get("select") or {}).get("options", [])
                done_opt = _pick_done_option(options)
                if done_opt:
                    schema["select_prop"] = prop_name
                    schema["select_done_option"] = done_opt

    if schema["date_prop"] is None:
        schema["date_prop"] = fallback_date
    if schema["checkbox_prop"] is None:
        schema["checkbox_prop"] = fallback_checkbox
    return schema


def _pick_done_option(options: List[Dict[str, Any]]) -> Optional[str]:
    for opt in options or []:
        name = (opt.get("name") or "").strip()
        if re.search(r"완료|끝|done|complete|finished", name, re.IGNORECASE):
            return name
    return None


# ---------------------------------------------------------------------------
# D. 노션 TASKBOARD 자동 탐색, 만료 태스크 삭제, 강의 페이지 할 일 정리
# ---------------------------------------------------------------------------


def _scan_child_databases(
    block_id: str,
    headers: Dict[str, str],
    found: List[str],
    seen_compact: Set[str],
    depth: int = 0,
    session: Any = None,
) -> None:
    if depth > 3:
        return
    children = list_block_children_paginated(block_id, headers, session=session)
    for blk in children:
        b_type = blk.get("type")
        b_id = blk.get("id", "")
        if b_type == "child_database" and b_id:
            cid = _compact_notion_id(b_id)
            if cid and cid not in seen_compact:
                seen_compact.add(cid)
                found.append(b_id)
        elif blk.get("has_children") and b_type in ("column_list", "column", "toggle", "callout", "synced_block"):
            _scan_child_databases(b_id, headers, found, seen_compact, depth + 1, session=session)


def find_notion_taskboard(
    headers: Dict[str, str],
    parent_page_id: str,
    session: Any = None,
) -> Dict[str, Any]:
    """
    노션에서 TASKBOARD 페이지 및 내부/연동 데이터베이스를 자동 탐색합니다.
    1) NOTION_TASK_DB_ID / NOTION_TASKBOARD_PAGE_ID 환경변수
    2) Notion Search API(`TASKBOARD` 검색)
    3) NOTION_PARENT_PAGE_ID 하위 블록 스캔
    4) TASKBOARD 페이지 내부의 인라인 `child_database` 탐색
    """
    page_id: Optional[str] = None
    page_ids: List[str] = []
    seen_page_compact: Set[str] = set()
    database_ids: List[str] = []
    seen_db_compact: Set[str] = set()

    def add_db(raw_id: str) -> None:
        nid = normalize_notion_id(raw_id)
        cid = _compact_notion_id(nid)
        if nid and cid not in seen_db_compact:
            seen_db_compact.add(cid)
            database_ids.append(nid)

    def add_page(raw_id: str, prefer_primary: bool = False) -> None:
        nonlocal page_id
        nid = normalize_notion_id(raw_id)
        cid = _compact_notion_id(nid)
        if nid and cid not in seen_page_compact:
            seen_page_compact.add(cid)
            page_ids.append(nid)
        if nid and (page_id is None or prefer_primary):
            page_id = nid

    env_task_db = os.environ.get("NOTION_TASK_DB_ID", "").strip()
    if env_task_db:
        add_db(env_task_db)

    env_tb_page = os.environ.get("NOTION_TASKBOARD_PAGE_ID", "").strip()
    if env_tb_page:
        add_page(env_tb_page, prefer_primary=True)

    # Notion Search API로 TASKBOARD 페이지/DB 탐색
    search_resp = notion_request(
        "POST",
        "https://api.notion.com/v1/search",
        headers,
        json_body={"query": "TASKBOARD", "page_size": 50},
        session=session,
    )
    if search_resp and getattr(search_resp, "ok", False):
        for obj in search_resp.json().get("results", []):
            if obj.get("archived"):
                continue
            obj_type = obj.get("object")
            obj_id = obj.get("id", "")
            if obj_type == "database":
                title = _plain_text_from_rich_text(obj.get("title", []))
                if is_taskboard_title(title):
                    add_db(obj_id)
            elif obj_type == "page":
                title = extract_title_from_notion_page(obj)
                if is_taskboard_title(title):
                    add_page(obj_id, prefer_primary=("taskboard" in title.lower() and not env_tb_page))

    # 부모 페이지 하위에서도 보조 탐색 (검색 인덱싱 지연 및 통합 태스크보드 포함)
    if parent_page_id:
        for blk in list_block_children_paginated(parent_page_id, headers, session=session):
            b_type = blk.get("type")
            if b_type == "child_page":
                cp_title = (blk.get("child_page") or {}).get("title", "")
                if is_taskboard_title(cp_title):
                    add_page(blk["id"])
            elif b_type == "child_database":
                cd_title = (blk.get("child_database") or {}).get("title", "")
                if is_taskboard_title(cd_title):
                    add_db(blk["id"])

    # 모든 TASKBOARD 페이지 내부의 인라인 DB 탐색
    for pid in page_ids:
        _scan_child_databases(pid, headers, database_ids, seen_db_compact, depth=0, session=session)

    return {"page_id": page_id, "page_ids": page_ids, "database_ids": database_ids}


def _cleanup_expired_blocks_recursive(
    block_id: str,
    headers: Dict[str, str],
    today: datetime,
    today_str: str,
    counts: Dict[str, int],
    depth: int = 0,
    session: Any = None,
) -> None:
    if depth > 4:
        return
    for blk in list_block_children_paginated(block_id, headers, session=session):
        b_type = blk.get("type")
        b_id = blk.get("id", "")
        if not b_id:
            continue

        if b_type == "to_do":
            text = _plain_text_from_rich_text((blk.get("to_do") or {}).get("rich_text", []))
            due = extract_due_date_from_text(text, today=today, allow_leading_mmdd=True)
            if due and is_date_expired(due, today_str):
                del_resp = notion_request("DELETE", f"https://api.notion.com/v1/blocks/{b_id}", headers, session=session)
                if del_resp and getattr(del_resp, "ok", False):
                    counts["blocks_deleted"] += 1
                    print(f"[INFO] [TASKBOARD] 날짜 지난 할 일 삭제: {text[:60]} (마감: {due})")
                continue

        elif b_type == "child_page":
            cp_title = (blk.get("child_page") or {}).get("title", "")
            due = extract_due_date_from_text(cp_title, today=today, allow_leading_mmdd=True)
            if due and is_date_expired(due, today_str):
                arch_resp = notion_request(
                    "PATCH",
                    f"https://api.notion.com/v1/pages/{b_id}",
                    headers,
                    json_body={"archived": True},
                    session=session,
                )
                if arch_resp and getattr(arch_resp, "ok", False):
                    counts["pages_archived"] += 1
                    print(f"[INFO] [TASKBOARD] 날짜 지난 하위 페이지 아카이브: {cp_title} (마감: {due})")
                continue

        if blk.get("has_children") and b_type in (
            "column_list",
            "column",
            "toggle",
            "callout",
            "synced_block",
            "bulleted_list_item",
        ):
            _cleanup_expired_blocks_recursive(b_id, headers, today, today_str, counts, depth + 1, session=session)


def cleanup_expired_notion_taskboard(
    headers: Dict[str, str],
    parent_page_id: str,
    today: Optional[datetime] = None,
    session: Any = None,
) -> Dict[str, int]:
    """노션 TASKBOARD(DB 및 페이지 내 블록/하위 페이지)에서 날짜가 지난 항목을 자동 삭제/아카이브합니다."""
    counts = {"db_archived": 0, "blocks_deleted": 0, "pages_archived": 0}
    ref_now = get_now_kst(today)
    today_str = ref_now.strftime("%Y-%m-%d")

    tb = find_notion_taskboard(headers, parent_page_id, session=session)
    target_page_ids = tb.get("page_ids") or ([tb["page_id"]] if tb.get("page_id") else [])
    if not target_page_ids and not tb["database_ids"]:
        print(
            "[WARN] 노션에서 'TASKBOARD' 페이지/DB를 찾지 못했습니다. "
            "TASKBOARD 페이지 우측 상단(••• → 연결/Connections)에 노션 통합이 연결되어 있는지 확인하세요."
        )
        return counts

    # 1) TASKBOARD 데이터베이스 행 정리
    for db_id in tb["database_ids"]:
        rows = query_database_paginated(db_id, headers, session=session)
        for row in rows:
            if row.get("archived"):
                continue
            due = extract_due_date_from_notion_page(row, today=ref_now)
            if due and is_date_expired(due, today_str):
                title = extract_title_from_notion_page(row) or row.get("id", "")
                arch_resp = notion_request(
                    "PATCH",
                    f"https://api.notion.com/v1/pages/{row['id']}",
                    headers,
                    json_body={"archived": True},
                    session=session,
                )
                if arch_resp and getattr(arch_resp, "ok", False):
                    counts["db_archived"] += 1
                    print(f"[INFO] [TASKBOARD DB] 날짜 지난 태스크 삭제(아카이브): {title[:60]} (마감: {due})")

    # 2) 모든 TASKBOARD/통합 태스크보드 페이지 내 to_do 블록 및 날짜가 지난 하위 페이지 정리
    for pid in target_page_ids:
        _cleanup_expired_blocks_recursive(
            pid, headers, ref_now, today_str, counts, depth=0, session=session
        )

    total = counts["db_archived"] + counts["blocks_deleted"] + counts["pages_archived"]
    if total > 0:
        print(
            f"[INFO] 노션 TASKBOARD 만료 정리 완료: "
            f"DB {counts['db_archived']}건, 블록 {counts['blocks_deleted']}건, 페이지 {counts['pages_archived']}건"
        )
    return counts


def cleanup_expired_lecture_page_todos(
    headers: Dict[str, str],
    parent_page_id: str,
    today: Optional[datetime] = None,
    session: Any = None,
) -> int:
    """노션 각 과목 강의 페이지 안의 `'해야 할 것'` 체크리스트(`to_do`) 중 날짜가 지난 항목을 삭제합니다."""
    ref_now = get_now_kst(today)
    today_str = ref_now.strftime("%Y-%m-%d")
    deleted = 0

    course_folders = list_block_children_paginated(parent_page_id, headers, session=session)
    for folder_blk in course_folders:
        if folder_blk.get("type") != "child_page":
            continue
        folder_title = (folder_blk.get("child_page") or {}).get("title", "")
        if is_taskboard_title(folder_title):
            continue
        course_name = folder_title.strip("[]📂📁 ")
        sub_pages = list_block_children_paginated(folder_blk["id"], headers, session=session)
        for sub_blk in sub_pages:
            if sub_blk.get("type") != "child_page":
                continue
            p_title = (sub_blk.get("child_page") or {}).get("title", "")
            if any(skip in p_title for skip in ("핵심 아티클", "심화 아티클", "전체 전사본")):
                continue
            page_blocks = list_block_children_paginated(sub_blk["id"], headers, session=session)
            for blk in page_blocks:
                if blk.get("type") != "to_do":
                    continue
                text = _plain_text_from_rich_text((blk.get("to_do") or {}).get("rich_text", []))
                due = extract_due_date_from_text(text, today=ref_now, allow_leading_mmdd=False)
                if due and is_date_expired(due, today_str):
                    del_resp = notion_request(
                        "DELETE",
                        f"https://api.notion.com/v1/blocks/{blk['id']}",
                        headers,
                        session=session,
                    )
                    if del_resp and getattr(del_resp, "ok", False):
                        deleted += 1
                        print(f"[INFO] [강의노트 할 일] 날짜 지난 항목 삭제 ({course_name} / {p_title[:30]}): {text[:50]} (마감: {due})")

    if deleted > 0:
        print(f"[INFO] 노션 강의 페이지 만료 체크리스트 {deleted}건 자동 삭제 완료")
    return deleted


def sync_action_items_to_taskboard(
    headers: Dict[str, str],
    parent_page_id: str,
    course_name: str,
    action_items: List[Dict[str, Any]],
    today: Optional[datetime] = None,
    session: Any = None,
) -> int:
    """
    새 강의에서 추출된 활성(미만료) 할 일 항목을 노션 TASKBOARD(DB 또는 페이지)에 등록합니다.
    이미 마감일이 지난 항목은 등록하지 않습니다.
    """
    if not action_items:
        return 0
    ref_now = get_now_kst(today)
    today_str = ref_now.strftime("%Y-%m-%d")
    active_items = [item for item in action_items if not is_date_expired(item.get("due_date", ""), today_str)]
    if not active_items:
        return 0

    tb = find_notion_taskboard(headers, parent_page_id, session=session)
    added = 0

    if tb["database_ids"]:
        db_id = tb["database_ids"][0]
        schema = inspect_database_schema(db_id, headers, session=session)
        title_prop = schema["title_prop"]
        date_prop = schema["date_prop"]

        for item in active_items:
            due_date = (item.get("due_date") or "").strip()
            due_time = item.get("due_time", "23:59")
            title_content = f"[{course_name}] {item['title']} (마감: {due_date})" if due_date else f"[{course_name}] {item['title']}"
            props: Dict[str, Any] = {
                title_prop: {"title": [{"text": {"content": title_content[:1900]}}]},
            }
            if date_prop and len(due_date) == 10:
                props[date_prop] = {"date": {"start": due_date}}

            task_payload = {
                "parent": {"database_id": db_id},
                "icon": {"type": "emoji", "emoji": "✅"},
                "properties": props,
                "children": [
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {
                            "rich_text": [
                                {
                                    "type": "text",
                                    "text": {
                                        "content": (
                                            f"분류: {item.get('category', '과제')} | 중요도: {item.get('priority', '보통')}\n"
                                            f"마감일: {due_date} {due_time}\n"
                                            f"세부내용: {item.get('details', '')}"
                                        )[:1900]
                                    },
                                }
                            ]
                        },
                    }
                ],
            }
            resp = notion_request("POST", "https://api.notion.com/v1/pages", headers, json_body=task_payload, session=session)
            if resp and getattr(resp, "ok", False):
                added += 1
            elif resp is not None:
                print(f"[WARN] TASKBOARD DB 태스크 등록 실패: {getattr(resp, 'text', '')[:180]}")
        return added

    if tb["page_id"]:
        blocks = []
        for item in active_items:
            due_date = (item.get("due_date") or "").strip()
            due_time = item.get("due_time", "23:59")
            todo_text = f"[{course_name}] [{item.get('category', '과제')}] {item['title']} (마감: {due_date} {due_time}) — {item.get('details', '')}"
            blocks.append(
                {
                    "object": "block",
                    "type": "to_do",
                    "to_do": {
                        "rich_text": [{"type": "text", "text": {"content": todo_text[:1900]}}],
                        "checked": False,
                    },
                }
            )
        resp = notion_request(
            "PATCH",
            f"https://api.notion.com/v1/blocks/{tb['page_id']}/children",
            headers,
            json_body={"children": blocks},
            session=session,
        )
        if resp and getattr(resp, "ok", False):
            added = len(blocks)
        elif resp is not None:
            print(f"[WARN] TASKBOARD 페이지 할 일 추가 실패: {getattr(resp, 'text', '')[:180]}")

    return added


def run_daily_task_cleanup(
    state: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    parent_page_id: str = DEFAULT_NOTION_PARENT_PAGE_ID,
    today: Optional[datetime] = None,
    force_lecture_todos: bool = False,
    session: Any = None,
) -> Dict[str, Any]:
    """
    만료 할 일 통합 정리 진입점:
    1. `state['tasks']`에서 만료 항목 삭제 (웹 대시보드 & calendar.ics 반영)
    2. 노션 `TASKBOARD` 만료 항목 매 실행마다 정리
    3. 노션 각 강의 페이지 `to_do` 체크리스트는 KST 기준 하루 1회(또는 강제 시) 전체 정리
    """
    ref_now = get_now_kst(today)
    today_str = ref_now.strftime("%Y-%m-%d")

    removed_state = prune_expired_tasks_in_state(state, today_str=today_str)
    summary: Dict[str, Any] = {
        "today": today_str,
        "state_removed": len(removed_state),
        "taskboard": {"db_archived": 0, "blocks_deleted": 0, "pages_archived": 0},
        "lecture_todos_deleted": 0,
    }

    if not headers:
        return summary

    try:
        summary["taskboard"] = cleanup_expired_notion_taskboard(
            headers, parent_page_id, today=ref_now, session=session
        )
    except Exception as e:
        print(f"[WARN] 노션 TASKBOARD 만료 정리 중 오류: {e}")

    should_clean_lecture_todos = (
        force_lecture_todos
        or os.environ.get("FORCE_TASK_CLEANUP", "").strip().lower() in ("1", "true", "yes")
        or state.get("last_lecture_todo_cleanup_date") != today_str
    )
    if should_clean_lecture_todos:
        try:
            summary["lecture_todos_deleted"] = cleanup_expired_lecture_page_todos(
                headers, parent_page_id, today=ref_now, session=session
            )
            state["last_lecture_todo_cleanup_date"] = today_str
        except Exception as e:
            print(f"[WARN] 노션 강의 페이지 체크리스트 정리 중 오류: {e}")

    return summary


# ---------------------------------------------------------------------------
# E. GitHub 전사본 하루치 완성 자동 체크 & 노션/TASKBOARD/슬랙 처리
# ---------------------------------------------------------------------------


def _extract_date_from_path_or_entry(entry: Dict[str, Any]) -> Optional[str]:
    rec = (entry.get("recorded_date") or "").strip()
    if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", rec):
        return rec
    for field in ("local_path", "name"):
        val = entry.get(field) or ""
        m = re.search(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])", val)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def resolve_lecture_transcript_path(
    lecture: Dict[str, Any],
    root_dir: Path,
    transcript_path_fn: Optional[Callable[[str, str, str], Path]] = None,
) -> Optional[Path]:
    tx_rel = (lecture.get("transcript_path") or "").strip()
    if tx_rel:
        candidate = root_dir / tx_rel
        if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    if transcript_path_fn is not None:
        candidate = transcript_path_fn(
            lecture.get("course_name", "미분류"),
            lecture.get("recorded_date", ""),
            lecture.get("lecture_title", ""),
        )
        if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def find_completed_transcript_days(
    state: Dict[str, Any],
    root_dir: Path,
    recordings_dir: Optional[Path] = None,
    transcript_path_fn: Optional[Callable[[str, str, str], Path]] = None,
    today: Optional[datetime] = None,
    target_date: str = "",
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> Tuple[List[str], List[str]]:
    """
    GitHub `transcripts/`에 하루치 전사본이 모두 완성된 날짜 목록을 찾습니다.

    반환값: `(ready_dates, baseline_historical_dates)`
    - `ready_dates`: 이번에 실제 노션 정리 + TASKBOARD 체크 + 슬랙 알림을 수행할 날짜 목록
    - `baseline_historical_dates`: 최초 부트스트랩 시 lookback 이전 과거 완료 날짜 (중복 알림 방지용 기준선 기록)
    """
    ref_now = get_now_kst(today)
    cutoff_str = (ref_now.date() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    # 미완료 녹음 날짜 수집 (Drive done=False 또는 recordings/ 미처리 파일)
    pending_dates: Set[str] = set()
    for entry in (state.get("processed_drive_ids") or {}).values():
        if isinstance(entry, dict) and not entry.get("done", True):
            d = _extract_date_from_path_or_entry(entry)
            if d:
                pending_dates.add(d)

    if recordings_dir and recordings_dir.exists():
        for p in recordings_dir.rglob("*"):
            if not p.is_file():
                continue
            if "processed" in p.relative_to(recordings_dir).parts:
                continue
            if p.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS:
                m = re.search(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])", p.name)
                if m:
                    pending_dates.add(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")

    by_date: Dict[str, List[Dict[str, Any]]] = {}
    for lec in state.get("lectures", []):
        r_date = (lec.get("recorded_date") or "").strip()
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", r_date):
            continue
        by_date.setdefault(r_date, []).append(lec)

    completed_map = state.get("completed_transcript_days") or {}
    is_bootstrap = len(completed_map) == 0

    ready_dates: List[str] = []
    baseline_dates: List[str] = []

    for r_date in sorted(by_date.keys()):
        if target_date and r_date != target_date:
            continue
        if r_date in pending_dates and not target_date:
            continue

        day_lectures = by_date[r_date]
        all_have_tx = True
        tx_paths: List[str] = []
        lec_ids: List[str] = []
        for lec in day_lectures:
            tx_file = resolve_lecture_transcript_path(lec, root_dir, transcript_path_fn=transcript_path_fn)
            if tx_file is None:
                all_have_tx = False
                break
            rel_tx = str(tx_file.relative_to(root_dir))
            if not lec.get("transcript_path"):
                lec["transcript_path"] = rel_tx
            tx_paths.append(rel_tx)
            lec_ids.append(lec.get("id") or lec.get("source_file") or lec.get("lecture_title", ""))

        if not all_have_tx or not day_lectures:
            continue

        prev = completed_map.get(r_date)
        if prev and not target_date:
            if sorted(prev.get("lecture_ids", [])) == sorted(lec_ids) and sorted(
                prev.get("transcript_paths", [])
            ) == sorted(tx_paths):
                continue

        if is_bootstrap and not target_date and r_date < cutoff_str:
            baseline_dates.append(r_date)
        else:
            ready_dates.append(r_date)

    return ready_dates, baseline_dates


def _github_blob_url(repo_slug: str, rel_path: str) -> str:
    encoded = "/".join(quote(part) for part in rel_path.split("/"))
    return f"https://github.com/{repo_slug}/blob/main/{encoded}"


def _append_paragraph_chunks_local(blocks: List[Dict[str, Any]], text: str, max_blocks: int) -> bool:
    """텍스트를 1800자 단위 Notion paragraph 블록으로 분할 추가합니다. 한도 도달 시 True 반환."""
    for para in text.split("\n\n"):
        cleaned = para.strip()
        if not cleaned:
            continue
        for i in range(0, len(cleaned), 1800):
            if len(blocks) >= max_blocks:
                return True
            blocks.append(
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": cleaned[i : i + 1800]}}]
                    },
                }
            )
    return False


def _strip_transcript_header(md_text: str) -> str:
    """전사본 마크다운 상단의 메타데이터 헤더(`---` 이전)를 제거하고 순수 전사 본문만 반환합니다."""
    parts = md_text.split("\n---\n", 1)
    if len(parts) == 2:
        return parts[1].strip()
    return md_text.strip()


def sync_daily_transcript_to_notion(
    headers: Dict[str, str],
    parent_page_id: str,
    course_name: str,
    recorded_date: str,
    lectures: List[Dict[str, Any]],
    root_dir: Path,
    repo_slug: str = DEFAULT_GITHUB_REPO,
    extract_num_fn: Optional[Callable[[str], str]] = None,
    strip_prefix_fn: Optional[Callable[[str, str], str]] = None,
    session: Any = None,
) -> Optional[str]:
    """
    과목·날짜별 하루치 전체 전사본을 노션 과목 폴더 아래
    `MM/DD 전체 전사본 (N주차)` 페이지로 통합 정리합니다. (동일 날짜 기존 페이지가 있으면 아카이브 후 교체)
    """
    weekday_names = ["월", "화", "수", "목", "금", "토", "일"]
    try:
        dt_obj = datetime.strptime(recorded_date, "%Y-%m-%d")
        date_with_day = f"{recorded_date} ({weekday_names[dt_obj.weekday()]}요일)"
        dt_mmdd = dt_obj.strftime("%m/%d")
    except ValueError:
        date_with_day = recorded_date
        dt_mmdd = recorded_date[-5:].replace("-", "/")

    # 과목 폴더 페이지 찾기
    course_folder_page_id = parent_page_id
    for blk in list_block_children_paginated(parent_page_id, headers, session=session):
        if blk.get("type") == "child_page":
            cp_title = (blk.get("child_page") or {}).get("title", "")
            if course_name.lower() in cp_title.lower():
                course_folder_page_id = blk["id"]
                break

    ordered_lectures = list(reversed(lectures))
    lec_nums: List[str] = []
    if extract_num_fn is not None:
        for lec in ordered_lectures:
            num = extract_num_fn(Path(lec.get("source_file", "")).stem)
            if num and num not in lec_nums:
                lec_nums.append(num)
        lec_nums.sort(key=lambda x: int(x))
    lec_nums_str = ", ".join(lec_nums)
    page_title = f"{dt_mmdd} 전체 전사본 ({lec_nums_str}주차)" if lec_nums_str else f"{dt_mmdd} 전체 전사본"

    # 기존 동일 날짜 전체 전사본 페이지가 있으면 아카이브 (중복 방지)
    for sub_blk in list_block_children_paginated(course_folder_page_id, headers, session=session):
        if sub_blk.get("type") == "child_page":
            sub_title = (sub_blk.get("child_page") or {}).get("title", "").strip()
            if sub_title.startswith(f"{dt_mmdd} 전체 전사본"):
                notion_request(
                    "PATCH",
                    f"https://api.notion.com/v1/pages/{sub_blk['id']}",
                    headers,
                    json_body={"archived": True},
                    session=session,
                )

    titles_summary = " / ".join(
        (strip_prefix_fn(lec["lecture_title"], course_name) if strip_prefix_fn else lec["lecture_title"])
        for lec in ordered_lectures
    )
    children: List[Dict[str, Any]] = [
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "icon": {"type": "emoji", "emoji": "🎙️"},
                "rich_text": [
                    {
                        "type": "text",
                        "text": {
                            "content": (
                                f"📅 강의 일자: {date_with_day} ({page_title})\n"
                                f"🎓 강좌명: {course_name} (총 {len(ordered_lectures)}개 강의 전사본 통합)\n"
                                f"📖 포함 강의: {titles_summary[:1400]}"
                            )
                        },
                    }
                ],
            },
        }
    ]

    truncated_any = False
    for lec in ordered_lectures:
        clean_title = strip_prefix_fn(lec["lecture_title"], course_name) if strip_prefix_fn else lec["lecture_title"]
        tx_rel = lec.get("transcript_path", "")
        tx_url = _github_blob_url(repo_slug, tx_rel) if tx_rel else ""

        children.append({"object": "block", "type": "divider", "divider": {}})
        children.append(
            {
                "object": "block",
                "type": "heading_1",
                "heading_1": {
                    "rich_text": [{"type": "text", "text": {"content": f"🎙️ {clean_title}"[:1900]}}]
                },
            }
        )
        if tx_url:
            children.append(
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [
                            {"type": "text", "text": {"content": "🔗 GitHub 전사본 원본: "}},
                            {"type": "text", "text": {"content": tx_rel, "link": {"url": tx_url}}},
                        ]
                    },
                }
            )
        tx_file = root_dir / tx_rel if tx_rel else None
        if tx_file and tx_file.exists():
            body = _strip_transcript_header(tx_file.read_text(encoding="utf-8"))
            if _append_paragraph_chunks_local(children, body, MAX_NOTION_TRANSCRIPT_BLOCKS - 2):
                truncated_any = True

    if truncated_any:
        children.append(
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "icon": {"type": "emoji", "emoji": "📄"},
                    "rich_text": [
                        {
                            "type": "text",
                            "text": {
                                "content": "전사본 분량이 매우 길어 일부가 생략되었습니다. 상단 GitHub 전사본 원본 링크에서 전체 내용을 확인하세요."
                            },
                        }
                    ],
                },
            }
        )

    payload = {
        "parent": {"page_id": course_folder_page_id},
        "icon": {"type": "emoji", "emoji": "🎙️"},
        "properties": {"title": {"title": [{"text": {"content": page_title}}]}},
        "children": children[:95],
    }
    resp = notion_request("POST", "https://api.notion.com/v1/pages", headers, json_body=payload, timeout=30, session=session)
    if not resp or not getattr(resp, "ok", False):
        if resp is not None:
            print(f"[WARN] 노션 일일 전사본 페이지 생성 실패 ({course_name} {recorded_date}): {getattr(resp, 'text', '')[:180]}")
        return None

    created_data = resp.json()
    created_page_id = created_data.get("id")
    created_url = created_data.get("url")
    print(f"[INFO] 노션 일일 통합 전사본 생성 완료: [{course_name}] {page_title}")

    if created_page_id and len(children) > 95:
        for offset in range(95, len(children), 90):
            batch = children[offset : offset + 90]
            app_resp = notion_request(
                "PATCH",
                f"https://api.notion.com/v1/blocks/{created_page_id}/children",
                headers,
                json_body={"children": batch},
                timeout=30,
                session=session,
            )
            if not app_resp or not getattr(app_resp, "ok", False):
                print(f"[WARN] 노션 전사본 블록 추가 실패 (offset={offset})")
                break

    return created_url


def mark_daily_transcript_done_on_taskboard(
    headers: Dict[str, str],
    parent_page_id: str,
    recorded_date: str,
    day_lectures: List[Dict[str, Any]],
    notion_transcript_urls: Dict[str, str],
    today: Optional[datetime] = None,
    session: Any = None,
) -> bool:
    """
    노션 TASKBOARD에 하루치 전사본 완료를 체크 처리합니다.
    - 기존에 해당 날짜 전사본 관련 항목이 있으면 완료(체크/상태) 업데이트
    - 없으면 완료 체크된 항목을 추가 (오늘 날짜를 기록해 당일 확인 후 다음 날 자동 정리)
    """
    tb = find_notion_taskboard(headers, parent_page_id, session=session)
    if not tb["page_id"] and not tb["database_ids"]:
        return False

    ref_now = get_now_kst(today)
    today_str = ref_now.strftime("%Y-%m-%d")
    try:
        dt_mmdd = datetime.strptime(recorded_date, "%Y-%m-%d").strftime("%m/%d")
    except ValueError:
        dt_mmdd = recorded_date[-5:].replace("-", "/")

    course_counts: Dict[str, int] = {}
    for lec in day_lectures:
        c = lec.get("course_name", "미분류")
        course_counts[c] = course_counts.get(c, 0) + 1
    courses_summary = ", ".join(f"{c} {cnt}건" for c, cnt in sorted(course_counts.items()))
    done_title = f"✅ [전사본 완료] {dt_mmdd} 하루치 전사본 처리 완료 ({courses_summary})"

    def _matches_daily_tx(text: str) -> bool:
        has_date = recorded_date in text or dt_mmdd in text
        has_kw = any(kw in text for kw in ("전사", "녹음", "transcript"))
        return has_date and has_kw

    # Case A: TASKBOARD 데이터베이스
    if tb["database_ids"]:
        db_id = tb["database_ids"][0]
        schema = inspect_database_schema(db_id, headers, session=session)
        rows = query_database_paginated(db_id, headers, session=session)

        matched_row = None
        for row in rows:
            if row.get("archived"):
                continue
            r_title = extract_title_from_notion_page(row)
            if _matches_daily_tx(r_title):
                matched_row = row
                break

        done_props: Dict[str, Any] = {}
        if schema["checkbox_prop"]:
            done_props[schema["checkbox_prop"]] = {"checkbox": True}
        if schema["status_prop"] and schema["status_done_option"]:
            done_props[schema["status_prop"]] = {"status": {"name": schema["status_done_option"]}}
        elif schema["select_prop"] and schema["select_done_option"]:
            done_props[schema["select_prop"]] = {"select": {"name": schema["select_done_option"]}}

        if matched_row:
            update_props = dict(done_props)
            update_props[schema["title_prop"]] = {"title": [{"text": {"content": done_title[:1900]}}]}
            resp = notion_request(
                "PATCH",
                f"https://api.notion.com/v1/pages/{matched_row['id']}",
                headers,
                json_body={"properties": update_props},
                session=session,
            )
            if resp and getattr(resp, "ok", False):
                print(f"[INFO] [TASKBOARD DB] 하루치 전사본 완료 체크 업데이트: {done_title}")
                return True
            return False

        create_props = dict(done_props)
        create_props[schema["title_prop"]] = {"title": [{"text": {"content": done_title[:1900]}}]}
        if schema["date_prop"]:
            create_props[schema["date_prop"]] = {"date": {"start": today_str}}

        detail_lines = [
            f"강의 날짜: {recorded_date} | 처리 일시: {ref_now.strftime('%Y-%m-%d %H:%M KST')}",
            f"완료 강의 수: 총 {len(day_lectures)}개 ({courses_summary})",
        ]
        for c_name, url in sorted(notion_transcript_urls.items()):
            if url:
                detail_lines.append(f"- {c_name} 노션 전사본: {url}")

        payload = {
            "parent": {"database_id": db_id},
            "icon": {"type": "emoji", "emoji": "✅"},
            "properties": create_props,
            "children": [
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": "\n".join(detail_lines)[:1900]}}]
                    },
                }
            ],
        }
        resp = notion_request("POST", "https://api.notion.com/v1/pages", headers, json_body=payload, session=session)
        if resp and getattr(resp, "ok", False):
            print(f"[INFO] [TASKBOARD DB] 하루치 전사본 완료 항목 등록: {done_title}")
            return True
        return False

    # Case B: TASKBOARD 블록 기반 페이지
    if tb["page_id"]:
        blocks = list_block_children_paginated(tb["page_id"], headers, session=session)
        for blk in blocks:
            if blk.get("type") != "to_do":
                continue
            txt = _plain_text_from_rich_text((blk.get("to_do") or {}).get("rich_text", []))
            if _matches_daily_tx(txt):
                resp = notion_request(
                    "PATCH",
                    f"https://api.notion.com/v1/blocks/{blk['id']}",
                    headers,
                    json_body={"to_do": {"checked": True}},
                    session=session,
                )
                if resp and getattr(resp, "ok", False):
                    print(f"[INFO] [TASKBOARD] 기존 전사본 할 일 완료 체크: {txt[:60]}")
                    return True

        todo_line = f"[전사본 완료] {recorded_date} 하루치 전사본 정리 완료 ({courses_summary} · 총 {len(day_lectures)}개) [처리일: {today_str}]"
        resp = notion_request(
            "PATCH",
            f"https://api.notion.com/v1/blocks/{tb['page_id']}/children",
            headers,
            json_body={
                "children": [
                    {
                        "object": "block",
                        "type": "to_do",
                        "to_do": {
                            "rich_text": [{"type": "text", "text": {"content": todo_line[:1900]}}],
                            "checked": True,
                        },
                    }
                ]
            },
            session=session,
        )
        if resp and getattr(resp, "ok", False):
            print(f"[INFO] [TASKBOARD] 하루치 전사본 완료 체크 블록 추가: {todo_line}")
            return True

    return False


def process_completed_transcript_days(
    state: Dict[str, Any],
    root_dir: Path,
    recordings_dir: Optional[Path] = None,
    headers: Optional[Dict[str, str]] = None,
    parent_page_id: str = DEFAULT_NOTION_PARENT_PAGE_ID,
    transcript_path_fn: Optional[Callable[[str, str, str], Path]] = None,
    sync_daily_article_fn: Optional[Callable[[str, str, List[Dict[str, Any]]], None]] = None,
    cleanup_notion_fn: Optional[Callable[[], None]] = None,
    send_slack_fn: Optional[Callable[[str], None]] = None,
    extract_num_fn: Optional[Callable[[str], str]] = None,
    strip_prefix_fn: Optional[Callable[[str, str], str]] = None,
    already_synced_articles: Optional[Set[Tuple[str, str]]] = None,
    today: Optional[datetime] = None,
    target_date: str = "",
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    repo_slug: str = DEFAULT_GITHUB_REPO,
    session: Any = None,
) -> List[str]:
    """
    GitHub `transcripts/`에 하루치 전사본이 완성된 날짜를 자동 체크하고 후속 처리를 수행합니다:
    - [2] 과목·날짜별 노션 전체 전사본 통합 페이지 정리 (GitHub 링크 포함)
    - [4] 해당 날짜의 핵심 아티클 및 노션 페이지 최종 정리
    - [1] 노션 TASKBOARD에 완료 체크 처리
    - 상태 기록(`completed_transcript_days`) 후 슬랙 완료 알림 발송
    """
    ref_now = get_now_kst(today)
    ready_dates, baseline_dates = find_completed_transcript_days(
        state=state,
        root_dir=root_dir,
        recordings_dir=recordings_dir,
        transcript_path_fn=transcript_path_fn,
        today=ref_now,
        target_date=target_date,
        lookback_days=lookback_days,
    )

    completed_map = state.setdefault("completed_transcript_days", {})

    # 최초 실행 시 과거 완료 날짜들은 기준선으로만 기록(스팸 방지)
    for b_date in baseline_dates:
        b_lecs = [l for l in state.get("lectures", []) if l.get("recorded_date") == b_date]
        completed_map[b_date] = {
            "processed_at": ref_now.isoformat(),
            "lecture_ids": sorted(l.get("id") or l.get("source_file") or l.get("lecture_title", "") for l in b_lecs),
            "transcript_paths": sorted(l.get("transcript_path", "") for l in b_lecs if l.get("transcript_path")),
            "courses": sorted({l.get("course_name", "미분류") for l in b_lecs}),
            "historical_baseline": True,
        }
    if baseline_dates:
        print(f"[INFO] 과거 전사본 완료 날짜 {len(baseline_dates)}일을 기준선으로 기록했습니다.")

    if not ready_dates:
        return []

    synced_articles = set(already_synced_articles or set())
    processed_dates: List[str] = []

    for r_date in ready_dates:
        day_lectures = [l for l in state.get("lectures", []) if l.get("recorded_date") == r_date]
        if not day_lectures:
            continue

        by_course: Dict[str, List[Dict[str, Any]]] = {}
        for lec in day_lectures:
            by_course.setdefault(lec.get("course_name", "미분류"), []).append(lec)

        print(f"\n[INFO] === 하루치 전사본 완성 처리 시작: {r_date} (총 {len(day_lectures)}개 강의 / {len(by_course)}개 과목) ===")

        notion_tx_urls: Dict[str, str] = {}
        article_synced_count = 0
        taskboard_checked = False

        # [2] 과목별 노션 전체 전사본 통합 정리 + [4] 핵심 아티클 최종 정리
        for c_name, c_lecs in sorted(by_course.items()):
            if headers:
                try:
                    tx_url = sync_daily_transcript_to_notion(
                        headers=headers,
                        parent_page_id=parent_page_id,
                        course_name=c_name,
                        recorded_date=r_date,
                        lectures=c_lecs,
                        root_dir=root_dir,
                        repo_slug=repo_slug,
                        extract_num_fn=extract_num_fn,
                        strip_prefix_fn=strip_prefix_fn,
                        session=session,
                    )
                    if tx_url:
                        notion_tx_urls[c_name] = tx_url
                except Exception as e:
                    print(f"[WARN] 노션 일일 전사본 정리 실패 ({c_name} {r_date}): {e}")

            if sync_daily_article_fn is not None and (c_name, r_date) not in synced_articles:
                try:
                    sync_daily_article_fn(c_name, r_date, c_lecs)
                    synced_articles.add((c_name, r_date))
                    article_synced_count += 1
                except Exception as e:
                    print(f"[WARN] 노션 일일 핵심 아티클 정리 실패 ({c_name} {r_date}): {e}")

        # [1] 노션 TASKBOARD 완료 체크 처리
        if headers:
            try:
                taskboard_checked = mark_daily_transcript_done_on_taskboard(
                    headers=headers,
                    parent_page_id=parent_page_id,
                    recorded_date=r_date,
                    day_lectures=day_lectures,
                    notion_transcript_urls=notion_tx_urls,
                    today=ref_now,
                    session=session,
                )
            except Exception as e:
                print(f"[WARN] 노션 TASKBOARD 전사본 완료 체크 실패 ({r_date}): {e}")

        # 상태 파일 내 해당 날짜 전사본 관련 할 일도 완료 표시
        for task in state.get("tasks", []):
            title_t = task.get("title", "")
            if r_date in title_t and any(kw in title_t for kw in ("전사", "transcript")):
                task["completed"] = True

        # 완료 상태 기록
        completed_map[r_date] = {
            "processed_at": ref_now.isoformat(),
            "lecture_ids": sorted(l.get("id") or l.get("source_file") or l.get("lecture_title", "") for l in day_lectures),
            "transcript_paths": sorted(l.get("transcript_path", "") for l in day_lectures if l.get("transcript_path")),
            "courses": sorted(by_course.keys()),
            "notion_transcript_pages": notion_tx_urls,
            "articles_finalized": article_synced_count,
            "taskboard_checked": taskboard_checked,
            "slack_notified": True,
        }
        processed_dates.append(r_date)

        # 슬랙 완료 알림 발송
        if send_slack_fn is not None:
            courses_detail = ", ".join(f"{c}({len(lecs)}개)" for c, lecs in sorted(by_course.items()))
            notion_status = f"완료 ({len(notion_tx_urls)}과목 통합)" if notion_tx_urls else "연동 생략/실패"
            tb_status = "완료 체크 반영 ✅" if taskboard_checked else "미연동/대상 없음"
            slack_msg = (
                f"✅ [lecturerecord] {r_date} 하루치 전사본 처리 완료!\n"
                f"• 완성 강의: 총 {len(day_lectures)}개 ({courses_detail})\n"
                f"• 노션 통합 전사본 & 아티클 정리: {notion_status}\n"
                f"• 노션 TASKBOARD: {tb_status}\n"
                f"• GitHub 전사본: https://github.com/{repo_slug}/tree/main/transcripts"
            )
            try:
                send_slack_fn(slack_msg)
            except Exception as e:
                print(f"[WARN] 일일 전사본 슬랙 알림 실패 ({r_date}): {e}")

        print(f"[SUCCESS] 하루치 전사본 처리 완료: {r_date}")

    if processed_dates and cleanup_notion_fn is not None:
        try:
            cleanup_notion_fn()
        except Exception as e:
            print(f"[WARN] 일일 전사본 처리 후 노션 정리 실패: {e}")

    return processed_dates
