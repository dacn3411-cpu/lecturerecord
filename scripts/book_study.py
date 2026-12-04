#!/usr/bin/env python3
"""
교재(책) PDF와 강의를 연결하는 스크립트.

교수님이 수업 중에 "214페이지 보시면"처럼 책 쪽수를 말하거나, 강의 슬라이드에 "p341"처럼 책 쪽수를 적어 둔 곳을
책 PDF의 해당 쪽과 이어 줍니다. 세 가지를 서로 대조(이중 확인)합니다.

  1. 녹음: 전사본에서 교수님이 말한 책 쪽수 (+ 녹음 시각)
  2. 슬라이드: 슬라이드 본문에 적힌 쪽수(정규식) + 그림으로 들어간 쪽수(Gemini가 슬라이드를 보고 읽음)
  3. 책 본문: 그 쪽에 실제로 강의 내용(인용 문구·핵심 용어)이 있는지

- 책의 '인쇄된 쪽수'와 PDF 쪽 번호는 다릅니다 (앞쪽 차례 등). 책 PDF 각 쪽 첫·끝 줄의 쪽 번호로 차이를 계산합니다.
- 결과는 `docs/data/booknotes/<강의 id>.json`에 저장합니다. 책 본문·PDF는 GitHub에 올리지 않고,
  쪽 번호·짧은 인용 문구·교수님 설명 요약만 저장합니다.
- 학습 화면(docs/study.html)은 '책 N쪽에서 보기'를 누르면 Drive의 책 PDF에서 필요한 부분만 받아 그 쪽을 엽니다.
- 사용자가 제외한 자료(pdf_index.EXCLUDED_PDF_KEYWORDS)는 절대 쓰지 않습니다.

환경변수:
    GEMINI_API_KEY      (필수)
    BOOK_STUDY_MAX      한 번에 처리할 강의 수 (기본 2)
    BOOK_STUDY_FORCE    true 면 이미 만든 강의도 다시 생성
    BOOK_STUDY_LECTURE  특정 강의 id만 처리
"""

import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pdf_index import download_drive_file, is_book_entry, is_excluded_pdf, load_pdf_index  # noqa: E402
from pdf_study import (  # noqa: E402
    LECTURE_ID_RE,
    TIMESTAMP_RE,
    audio_drive_id_for_lecture,
    fetch_pdf_bytes,
    lecture_terms,
    squash,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
BOOKNOTES_DIR = DATA_DIR / "booknotes"
SLIDE_REFS_PATH = BOOKNOTES_DIR / "slide_refs.json"
PDFNOTES_INDEX_PATH = DATA_DIR / "pdfnotes" / "index.json"
BOOK_VERSION = 2  # 2: Gemini가 인쇄 쪽수로 답한 경우도 받아들임
SLIDE_REFS_VERSION = 1
MAX_REFS = 16
MAX_CANDIDATE_PAGES = 24

TS_LINE_RE = re.compile(r"\[((?:\d{1,2}:)?\d{1,3}:\d{2})\]")
# '214페이지', '341쪽', '215페이지부터 216페이지', '388쪽에서 389쪽'
SPOKEN_PAGE_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:페이지|쪽|page)(?![가-힣]*수)")
# 슬라이드: 'p341', 'p.120', 'P 120-125', 'pp.12~14', '341쪽', '교재 120페이지'
SLIDE_PAGE_RE = re.compile(
    r"(?i)(?:(?<![a-z])pp?\.?\s*(\d{1,3})(?:\s*[-~–]\s*(\d{1,3}))?(?!\d)|(?<![\d.])(\d{1,3})\s*(?:쪽|페이지))"
)


# ---------------------------------------------------------------------------
# 순수 함수 (테스트 대상)
# ---------------------------------------------------------------------------


def find_spoken_citations(transcript: str) -> List[Dict[str, Any]]:
    """전사본에서 교수님이 말한 책 쪽수. [{printed_page, timestamp, text}] (같은 쪽·같은 시각은 하나만)."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for line in str(transcript or "").splitlines():
        ts_m = TS_LINE_RE.search(line)
        ts = ts_m.group(1) if ts_m else ""
        body = TS_LINE_RE.sub("", line).strip()
        for m in SPOKEN_PAGE_RE.finditer(body):
            page = int(m.group(1))
            if page < 1:
                continue
            key = (page, ts)
            if key in seen:
                continue
            seen.add(key)
            out.append({"printed_page": page, "timestamp": ts, "text": body[:120]})
    return out


def find_slide_page_refs(page_texts: List[str]) -> List[Dict[str, int]]:
    """슬라이드 본문에 적힌 책 쪽수. [{slide_page, printed_page}]. 'p120-123'은 각 쪽으로 펼칩니다(최대 6쪽)."""
    out: List[Dict[str, int]] = []
    seen = set()
    for idx, text in enumerate(page_texts, 1):
        for m in SLIDE_PAGE_RE.finditer(str(text or "")):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else start
            else:
                start = end = int(m.group(3))
            if start < 1 or end < start or end - start > 5:
                end = start
            for page in range(start, end + 1):
                if (idx, page) not in seen:
                    seen.add((idx, page))
                    out.append({"slide_page": idx, "printed_page": page})
    return out


def _page_number_lines(text: str) -> List[int]:
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()]
    nums = []
    for line in lines[:1] + lines[-2:]:
        if re.fullmatch(r"\d{1,4}", line):
            nums.append(int(line))
    return nums


def detect_page_offset(book_pages: List[str], min_votes: int = 8) -> Optional[int]:
    """책 PDF 쪽 번호 - 인쇄된 쪽수. 각 쪽 첫 줄·끝 줄의 숫자로 투표합니다. 근거가 부족하면 None."""
    votes: Counter = Counter()
    for idx, text in enumerate(book_pages, 1):
        for n in set(_page_number_lines(text)):
            if 0 < n <= idx + 50:
                votes[idx - n] += 1
    if not votes:
        return None
    offset, count = votes.most_common(1)[0]
    return offset if count >= min_votes else None


def printed_to_pdf_page(printed: int, offset: int, num_pages: int) -> Optional[int]:
    page = int(printed) + int(offset)
    return page if 1 <= page <= num_pages else None


def term_pages(book_pages: List[str], terms: List[str], limit: int = 4, min_hits: int = 2) -> List[int]:
    """강의 핵심 용어가 많이 나오는 책 쪽 (녹음·슬라이드에서 쪽수를 못 찾았을 때 보조 후보)."""
    keys = [t for t in terms if len(t) >= 2]
    if not keys:
        return []
    scored = []
    for idx, text in enumerate(book_pages, 1):
        s = squash(text)
        hits = sum(1 for t in keys if t in s)
        if hits >= min_hits:
            scored.append((hits, -idx, idx))
    scored.sort(reverse=True)
    return sorted(idx for _h, _i, idx in scored[:limit])


def build_candidates(
    spoken: List[Dict[str, Any]],
    slide_refs: List[Dict[str, Any]],
    extra_pages: List[int],
    offset: int,
    num_pages: int,
) -> Dict[int, Dict[str, Any]]:
    """책 PDF 쪽 → {printed_page, spoken:[timestamp], slides:[{pdf_id,pdf_name,page}], term:bool}."""
    cands: Dict[int, Dict[str, Any]] = {}

    def slot(pdf_page: int) -> Dict[str, Any]:
        printed = pdf_page - offset
        return cands.setdefault(
            pdf_page, {"printed_page": printed if printed >= 1 else None, "spoken": [], "slides": [], "term": False}
        )

    for c in spoken:
        page = printed_to_pdf_page(c["printed_page"], offset, num_pages)
        if page:
            s = slot(page)
            if c.get("timestamp") and c["timestamp"] not in s["spoken"]:
                s["spoken"].append(c["timestamp"])
            elif not c.get("timestamp") and "" not in s["spoken"]:
                s["spoken"].append("")
    for r in slide_refs:
        page = printed_to_pdf_page(r["printed_page"], offset, num_pages)
        if page:
            ref = {"pdf_id": r["pdf_id"], "pdf_name": r.get("pdf_name", ""), "page": r["slide_page"]}
            if ref not in slot(page)["slides"]:
                slot(page)["slides"].append(ref)
    for page in extra_pages:
        if 1 <= page <= num_pages:
            slot(page)["term"] = True
    if len(cands) > MAX_CANDIDATE_PAGES:
        ranked = sorted(cands, key=lambda p: (len(cands[p]["spoken"]) > 0, len(cands[p]["slides"]) > 0, -p), reverse=True)
        keep = set(ranked[:MAX_CANDIDATE_PAGES])
        cands = {p: v for p, v in cands.items() if p in keep}
    return dict(sorted(cands.items()))


def resolve_candidate_page(page: int, cands: Dict[int, Dict[str, Any]]) -> Optional[int]:
    """Gemini가 PDF 쪽 대신 책에 인쇄된 쪽수로 답한 경우도 후보로 맞춥니다."""
    if page in cands:
        return page
    by_printed = [p for p, c in cands.items() if c.get("printed_page") == page]
    return by_printed[0] if len(by_printed) == 1 else None


def clean_slide_refs(refs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """슬라이드 번호를 책 쪽수로 잘못 읽은 것(슬라이드 12쪽 → 책 12쪽)은 뺍니다."""
    return [r for r in refs if r.get("printed_page") != r.get("slide_page")]


def normalize_book_refs(raw: Any, cands: Dict[int, Dict[str, Any]], book_pages: List[str]) -> List[Dict[str, Any]]:
    """Gemini 결과를 후보 쪽 안에서만 받아들이고, 녹음·슬라이드·책 본문 세 가지 확인 결과를 붙입니다."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError):
            continue
        page = resolve_candidate_page(page, cands)
        cand = cands.get(page) if page else None
        if not cand:
            continue
        quote = str(item.get("quote", "")).strip()[:80]
        page_text = squash(book_pages[page - 1] if 0 < page <= len(book_pages) else "")
        quote_found = bool(quote) and squash(quote) in page_text
        said = str(item.get("said", "")).strip()
        if not said and not quote:
            continue
        key = (page, squash(quote)[:30])
        if key in seen:
            continue
        seen.add(key)
        ts = str(item.get("timestamp", "")).strip().strip("[]")
        if not TIMESTAMP_RE.match(ts):
            ts = next((t for t in cand["spoken"] if t), "")
        slide = None
        try:
            slide_page = int(item.get("slide_page") or 0)
        except (TypeError, ValueError):
            slide_page = 0
        for s in cand["slides"]:
            if s["page"] == slide_page or slide is None:
                slide = s
                if s["page"] == slide_page:
                    break
        checks = {
            "spoken": bool(cand["spoken"]),
            "slide": bool(cand["slides"]),
            "text": quote_found,
        }
        out.append(
            {
                "page": page,
                "printed_page": cand["printed_page"],
                "quote": quote if quote_found else "",
                "said": said,
                "timestamp": ts,
                "explanation": str(item.get("explanation", "")).strip(),
                "exam": bool(item.get("exam")),
                "slide": slide,
                "checks": checks,
            }
        )
    # 시험 강조 → 여러 근거로 확인된 것 → 쪽 순서
    out.sort(key=lambda r: (not r["exam"], -sum(r["checks"].values()), r["page"]))
    return out[:MAX_REFS]


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------


_gone_models: set = set()


def _generate_json(client: Any, contents: List[Any], schema: Dict[str, Any], models: List[str], key: str) -> Any:
    from google.genai import types

    preferred = [m for m in models if "flash" in m and "lite" not in m]
    ordered = [m for m in preferred + [m for m in models if m not in preferred] if m not in _gone_models]
    last_err = None
    for attempt in range(1, 3):
        for model_name in ordered:
            try:
                print(f"[INFO] 교재 연결 분석 중: {model_name} (시도 {attempt})")
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.1,
                        max_output_tokens=32768,
                    ),
                )
                data = json.loads(response.text or "{}")
                if isinstance(data, dict) and key in data:
                    return data
            except Exception as err:
                last_err = err
                if "404" in str(err)[:40] or "NOT_FOUND" in str(err)[:80]:
                    _gone_models.add(model_name)  # 더 이상 없는 모델은 이번 실행에서 다시 부르지 않음
                print(f"[WARN] 교재 연결 모델 {model_name} 실패: {str(err)[:200]}")
                time.sleep(2)
        time.sleep(15 * attempt)
    raise RuntimeError(f"교재 연결 분석 실패. 마지막 오류: {last_err}")


def read_slide_page_refs_with_gemini(client: Any, pdf_bytes: bytes, num_pages: int, models: List[str]) -> List[Dict[str, int]]:
    """슬라이드 그림 속에 적힌 책 쪽수까지 Gemini가 읽습니다."""
    from google.genai import types

    schema = {
        "type": "OBJECT",
        "properties": {
            "refs": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {"slide_page": {"type": "INTEGER"}, "printed_page": {"type": "INTEGER"}},
                    "required": ["slide_page", "printed_page"],
                },
            }
        },
        "required": ["refs"],
    }
    prompt = f"""첨부한 PDF는 강의 슬라이드({num_pages}쪽)입니다.
슬라이드에 **교재(책) 쪽수**가 적힌 곳을 모두 찾으세요. 예: "p341", "p.120", "pp.12-14", "교재 120쪽", 손글씨·그림 속 쪽수 포함.
- slide_page: 그 표기가 있는 슬라이드 번호 (1부터 {num_pages})
- printed_page: 적힌 책 쪽수. 범위(120-123)면 쪽마다 하나씩.
- 슬라이드 번호·연도·통계 숫자·참고문헌 쪽수는 넣지 마세요. 없으면 빈 배열."""
    part = types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
    data = _generate_json(client, [part, prompt], schema, models, "refs")
    out = []
    for r in data.get("refs") or []:
        try:
            sp, pp = int(r.get("slide_page")), int(r.get("printed_page"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 1 <= sp <= num_pages and 1 <= pp <= 2000:
            out.append({"slide_page": sp, "printed_page": pp})
    return out


def build_book_prompt(
    lecture: Dict[str, Any],
    transcript: str,
    cands: Dict[int, Dict[str, Any]],
    book_pages: List[str],
    slide_points: List[str],
) -> str:
    blocks = []
    for page, c in cands.items():
        printed_label = f"책에 인쇄된 쪽수 {c['printed_page']}" if c["printed_page"] else "책 앞부분(인쇄 쪽수 없음)"
        why = []
        if c["spoken"]:
            why.append("교수님이 녹음에서 이 쪽을 말함 " + ", ".join(t for t in c["spoken"] if t)[:60])
        for s in c["slides"]:
            why.append(f"슬라이드 '{s['pdf_name']}' {s['page']}쪽에 이 쪽수가 적혀 있음")
        if c["term"] and not why:
            why.append("강의 핵심 용어가 많이 나옴")
        text = re.sub(r"\s+", " ", book_pages[page - 1])[:1500]
        blocks.append(f"### 책 PDF {page}쪽 ({printed_label})\n근거: {' / '.join(why)}\n{text}")
    emphasis = "\n".join(f"- {e}" for e in (lecture.get("exam_and_emphasis") or [])[:12])
    slides = "\n".join(slide_points[:40]) or "(없음)"
    return f"""당신은 작업치료학과 학생의 시험공부를 돕는 조교입니다.
[{lecture.get('course_name')}] 강의 녹음 전사본과, 교재(책) PDF 중 이 강의와 관련된 후보 쪽들의 본문을 드립니다.
학생이 책에서 꼭 봐야 할 곳을 쪽별로 골라 주세요. 특히 교수님이 시험에 나온다/중요하다고 한 내용을 책 어디서 보는지가 중요합니다.

규칙:
- page: 아래 후보 제목에 적힌 '책 PDF N쪽'의 N (인쇄된 쪽수가 아님). 후보에 없는 쪽은 쓰지 마세요.
- quote: 그 쪽 본문에 **글자 그대로 있는** 짧은 문구(40자 이내). 교수님이 짚은 용어·제목·표 이름. 본문에 없는 말은 절대 쓰지 마세요.
- said: 교수님이 그 쪽 내용을 어떻게 설명했는지 1~2문장. 녹음에서 직접 다루지 않았으면 왜 봐야 하는지 1문장.
- timestamp: 관련 설명이 시작되는 전사본 시각을 전사본 형식 그대로. 없으면 빈 문자열.
- explanation: 시험 대비용 부가설명 1~3문장 (확실한 사실만).
- exam: 교수님이 시험·국시·중요하다고 했거나 아래 '시험 강조' 목록과 관련 있으면 true.
- slide_page: 근거에 적힌 슬라이드 쪽이 있으면 그 번호, 없으면 0.
- 녹음 쪽수와 슬라이드 쪽수가 서로 다르면 본문 내용이 강의와 실제로 맞는 쪽만 고르세요 (이중 확인).
- 본문이 강의 내용과 맞지 않는 후보는 빼세요. 최대 {MAX_REFS}개.

강의: {lecture.get('recorded_date')} {lecture.get('lecture_title')}

[시험 강조]
{emphasis or '(없음)'}

[슬라이드에서 교수님이 설명한 내용]
{slides}

[책 후보 쪽]
{chr(10).join(blocks)}

[전사본]
{transcript}
"""


def generate_book_refs(client: Any, prompt: str, models: List[str]) -> List[Any]:
    schema = {
        "type": "OBJECT",
        "properties": {
            "refs": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "page": {"type": "INTEGER"},
                        "quote": {"type": "STRING"},
                        "said": {"type": "STRING"},
                        "timestamp": {"type": "STRING"},
                        "explanation": {"type": "STRING"},
                        "exam": {"type": "BOOLEAN"},
                        "slide_page": {"type": "INTEGER"},
                    },
                    "required": ["page", "quote", "said", "timestamp", "explanation", "exam", "slide_page"],
                },
            }
        },
        "required": ["refs"],
    }
    return _generate_json(client, [prompt], schema, models, "refs").get("refs") or []


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------


def _load_json(path: Path, default: Any) -> Any:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def book_pages_text(data: bytes) -> List[str]:
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    out = []
    for page in reader.pages:
        try:
            out.append(page.extract_text() or "")
        except Exception:
            out.append("")
    return out


def main() -> int:
    from process_recordings import discover_candidate_models, load_state, strip_transcript_header

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[WARN] GEMINI_API_KEY 가 없어 교재 연결을 건너뜁니다.")
        return 0
    max_count = int(os.environ.get("BOOK_STUDY_MAX", "2") or 2)
    force = os.environ.get("BOOK_STUDY_FORCE", "").strip().lower() == "true"
    only = os.environ.get("BOOK_STUDY_LECTURE", "").strip()

    pdfs = [p for p in load_pdf_index(DATA_DIR / "pdfs.json") if not is_excluded_pdf(p.get("name", ""))]
    books = {}
    for p in pdfs:
        if is_book_entry(p):
            books.setdefault(squash(p.get("course")), p)
    if not books:
        print("[INFO] 교재(책) PDF가 없어 교재 연결을 건너뜁니다.")
        return 0

    state = load_state()
    lectures = sorted(state.get("lectures", []), key=lambda l: l.get("recorded_date", ""), reverse=True)
    slide_index = _load_json(PDFNOTES_INDEX_PATH, {})
    slide_refs_cache = _load_json(SLIDE_REFS_PATH, {})

    from google import genai

    client = None
    models: List[str] = []
    book_cache: Dict[str, Tuple[List[str], Optional[int]]] = {}
    done = 0
    for lec in lectures:
        if done >= max_count:
            break
        lec_id = str(lec.get("id", ""))
        if not LECTURE_ID_RE.match(lec_id) or (only and lec_id != only):
            continue
        course_key = squash(lec.get("course_name"))
        book = books.get(course_key)
        if not book:
            continue
        out_path = BOOKNOTES_DIR / f"{lec_id}.json"
        prev = _load_json(out_path, {})
        if not force and prev.get("version") == BOOK_VERSION and prev.get("book_id") == book["id"]:
            continue
        transcript_path = ROOT_DIR / str(lec.get("transcript_path", ""))
        if not lec.get("transcript_path") or not transcript_path.exists():
            continue
        label = f"[{lec.get('course_name')}] {lec.get('recorded_date')}"
        try:
            if client is None:
                client = genai.Client(api_key=api_key)
                models = discover_candidate_models(client)
            if book["id"] not in book_cache:
                print(f"[INFO] 교재 '{book['name']}'을(를) 받는 중 (GitHub에는 올리지 않습니다)")
                pages = book_pages_text(download_drive_file(book["id"]))
                book_cache[book["id"]] = (pages, detect_page_offset(pages))
                print(f"[INFO] 교재 {len(pages)}쪽, 인쇄 쪽수와 PDF 쪽 차이: {book_cache[book['id']][1]}")
            book_pages, offset = book_cache[book["id"]]
            if offset is None:
                print(f"[WARN] 교재 '{book['name']}'의 쪽 번호를 읽지 못해 쪽수 연결을 건너뜁니다.")
                offset = 0

            # 같은 과목 슬라이드에 적힌 책 쪽수 (본문 정규식 + 그림 속 표기는 Gemini, 한 번 읽으면 캐시)
            slide_refs: List[Dict[str, Any]] = []
            for p in pdfs:
                if squash(p.get("course")) != course_key or is_book_entry(p):
                    continue
                cached = slide_refs_cache.get(p["id"])
                if not cached or cached.get("v") != SLIDE_REFS_VERSION:
                    data = fetch_pdf_bytes(p)
                    texts = book_pages_text(data)
                    found = find_slide_page_refs(texts)
                    try:
                        seen = {(r["slide_page"], r["printed_page"]) for r in found}
                        for r in read_slide_page_refs_with_gemini(client, data, len(texts), models):
                            if (r["slide_page"], r["printed_page"]) not in seen:
                                found.append(r)
                    except Exception as e:
                        print(f"[WARN] 슬라이드 '{p['name']}' 그림 속 쪽수 읽기 실패 (본문 표기만 씁니다): {e}")
                    cached = {"v": SLIDE_REFS_VERSION, "name": p["name"], "refs": found}
                    slide_refs_cache[p["id"]] = cached
                    _write_json(SLIDE_REFS_PATH, slide_refs_cache)
                for r in clean_slide_refs(cached.get("refs", [])):
                    slide_refs.append({**r, "pdf_id": p["id"], "pdf_name": p["name"]})

            body = strip_transcript_header(transcript_path.read_text(encoding="utf-8"))
            spoken = find_spoken_citations(body)
            spoken_printed = {c["printed_page"] for c in spoken}
            lec_slide = (slide_index.get(lec_id) or {}).get("pdf_id")
            # 이 강의 슬라이드의 표기 + 다른 슬라이드라도 교수님이 말한 쪽과 겹치는 표기만 (이중 확인)
            related = [r for r in slide_refs if r["pdf_id"] == lec_slide or r["printed_page"] in spoken_printed]
            extra = term_pages(book_pages, lecture_terms(lec)) if not spoken and not related else []
            cands = build_candidates(spoken, related, extra, offset, len(book_pages))
            refs: List[Dict[str, Any]] = []
            if cands:
                notes = _load_json(DATA_DIR / "pdfnotes" / f"{lec_id}.json", {})
                slide_points = [
                    f"- 슬라이드 {pg['page']}쪽: {pt.get('quote', '')} — {pt.get('said', '')[:80]}"
                    for pg in notes.get("pages", [])
                    for pt in pg.get("points", [])
                ]
                prompt = build_book_prompt(lec, body[:120000], cands, book_pages, slide_points)
                refs = normalize_book_refs(generate_book_refs(client, prompt, models), cands, book_pages)
            payload = {
                "lecture_id": lec_id,
                "book_id": book["id"],
                "book_name": book["name"],
                "book_size": book.get("size"),
                "num_pages": len(book_pages),
                "page_offset": offset,
                "audio_drive_id": audio_drive_id_for_lecture(lec, state.get("processed_drive_ids")),
                "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "version": BOOK_VERSION,
                "spoken_pages": sorted(spoken_printed),
                "refs": refs,
            }
            _write_json(out_path, payload)
            both = sum(1 for r in refs if r["checks"]["spoken"] and r["checks"]["slide"])
            print(f"[SUCCESS] {label}: 교재 연결 {len(refs)}곳 (녹음·슬라이드 모두 확인 {both}곳)")
            done += 1
        except Exception as e:
            print(f"[ERROR] {label}: 교재 연결 실패 (다음 실행에서 다시 시도): {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
