#!/usr/bin/env python3
"""
강의자료 PDF와 녹음 전사본을 대조해 '교수님이 설명한 부분'을 페이지별로 정리하는 스크립트.

- `docs/data/pdfs.json`(Drive 강의자료 목록)에서 강의마다 내용이 가장 잘 맞는 PDF를 고릅니다.
  같은 과목 PDF 중, 강의 핵심 용어가 PDF 본문에 많이 나오는 것(주차가 같으면 가산점)을 씁니다.
- Gemini에 PDF와 전사본을 함께 보내, 페이지마다
  슬라이드 문구(quote) · 교수님 설명 요약(said) · 녹음 시각(timestamp) · 부가설명(explanation) · 시험 강조(exam)
  를 받아 `docs/data/pdfnotes/<강의 id>.json`에 저장합니다.
- 학습 화면(docs/study.html)이 이 파일로 PDF 위에 형광펜을 칠하고, 녹음을 그 시각부터 재생합니다.
- 이미 만든 강의나, 같은 PDF 목록으로 맞는 자료를 못 찾은 강의는 건너뜁니다 (`pdfnotes/index.json`에 기록).
- 교수님이 시험범위를 말한 부분("여기서부터 기말 범위", "이건 시험에 안 나와")도 함께 찾아 쪽에 연결하고,
  과목 전체를 모아 PDF마다 시험범위를 계산해 `pdfnotes/exam_ranges.json`에 저장합니다.
- 한 번에 PDF_STUDY_MAX개(기본 2개)만 처리합니다. 실패해도 다음 실행에서 다시 시도합니다.
- 사용자가 제외한 자료(pdf_index.EXCLUDED_PDF_KEYWORDS)는 절대 쓰지 않습니다.

환경변수:
    GEMINI_API_KEY      (필수)
    PDF_STUDY_MAX       한 번에 처리할 강의 수 (기본 2)
    PDF_STUDY_FORCE     true 면 이미 만든 강의도 다시 생성
    PDF_STUDY_LECTURE   특정 강의 id만 처리
"""

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pdf_index import download_drive_file, is_book_entry, is_excluded_pdf, load_pdf_index, read_zip_member  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
PDFNOTES_DIR = DATA_DIR / "pdfnotes"
INDEX_PATH = PDFNOTES_DIR / "index.json"
EXAM_RANGES_PATH = PDFNOTES_DIR / "exam_ranges.json"
NOTES_VERSION = 2  # 2: 시험범위 발언(exam_markers) 포함
MARKER_KINDS = ("start", "end", "include", "exclude")
RANGE_EXAMS = ("기말고사", "중간고사", "시험")
LECTURE_ID_RE = re.compile(r"^[0-9A-Za-z_-]{6,64}$")
TIMESTAMP_RE = re.compile(r"^(?:\d{1,2}:)?\d{1,3}:\d{2}$")
MIN_MATCH_SCORE = 3
SCORER_VERSION = 2  # 짝짓기 점수 방식이 바뀌면 올려서, 못 찾았던 강의를 다시 확인합니다


# ---------------------------------------------------------------------------
# 강의 ↔ PDF 짝짓기 (순수 함수, 테스트 대상)
# ---------------------------------------------------------------------------


def squash(text: str) -> str:
    """비교용: 공백을 없애고 소문자로."""
    return re.sub(r"\s+", "", str(text or "")).lower()


def lecture_terms(lecture: Dict[str, Any]) -> List[str]:
    """강의 핵심 용어 목록. '구강기 (Oral Phase)' 는 '구강기', 'oral phase' 로 나눕니다."""
    out: List[str] = []
    for item in lecture.get("key_terms") or []:
        raw = item.get("term", "") if isinstance(item, dict) else str(item)
        pieces = [re.sub(r"\([^)]*\)", " ", raw)] + re.findall(r"\(([^)]+)\)", raw)
        for piece in pieces:
            for part in re.split(r"[,/·]", piece):
                key = squash(part)
                if len(key) >= 2 and key not in out:
                    out.append(key)
    return out


def lecture_week_of(lecture: Dict[str, Any]) -> Optional[int]:
    m = re.search(r"(?<!\d)(\d{1,2})\s*주(?:차)?", str(lecture.get("lecture_title", "")))
    if m and 1 <= int(m.group(1)) <= 20:
        return int(m.group(1))
    return None


def name_bigrams(text: str) -> set:
    """'11. 치료적 관계형성.pdf' → {'치료','료적','적관',...}. 앞 번호·확장자·영문 짧은 조각은 뺍니다."""
    stem = re.sub(r"\.pdf$", "", str(text or ""), flags=re.I)
    stem = re.sub(r"^\s*\d+\s*[.)_-]?\s*", "", stem)
    key = re.sub(r"[^0-9a-z가-힣]", "", stem.lower())
    return {key[i : i + 2] for i in range(len(key) - 1)}


def score_pdf_for_lecture(lecture: Dict[str, Any], pdf_entry: Dict[str, Any], pdf_text: str) -> int:
    """PDF 본문에 강의 핵심 용어가 몇 개 나오는지 + 강의 제목과 PDF 이름이 겹치는 글자쌍 ×2 + 주차·날짜가 같으면 3점."""
    text = squash(pdf_text)
    score = sum(1 for t in lecture_terms(lecture) if t in text)
    title_pairs = name_bigrams(re.sub(r"\d+\s*주차", "", str(lecture.get("lecture_title", ""))))
    score += 2 * len(title_pairs & name_bigrams(pdf_entry.get("name", "")))
    week = lecture_week_of(lecture)
    if week is not None and pdf_entry.get("week") == week:
        score += 3
    if lecture.get("recorded_date") and pdf_entry.get("date") == lecture.get("recorded_date"):
        score += 3
    return score


def pick_best_pdf(scored: List[Tuple[int, Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """점수가 가장 높은 PDF. 기준 점수 미만이면 None."""
    if not scored:
        return None
    best_score, best = max(scored, key=lambda x: x[0])
    return best if best_score >= MIN_MATCH_SCORE else None


def audio_drive_id_for_lecture(lecture: Dict[str, Any], processed_drive_ids: Any) -> str:
    """강의 원본 녹음의 Drive 파일 id. 'recordings/2026-12-03_사례기반 16.m4a' → Drive 의 '사례기반 16.m4a'."""
    base = Path(str(lecture.get("source_file", ""))).name
    base = re.sub(r"^\d{4}-\d{2}-\d{2}_", "", base)
    if not base or not isinstance(processed_drive_ids, dict):
        return ""
    for drive_id, meta in processed_drive_ids.items():
        name = meta.get("name", "") if isinstance(meta, dict) else ""
        if name and squash(name) == squash(base):
            return drive_id
    return ""


def normalize_points(raw: Any, num_pages: int) -> List[Dict[str, Any]]:
    """Gemini 결과를 페이지별로 정리합니다. 페이지 범위 밖·빈 항목은 버리고, 페이지당 최대 6개."""
    pages: Dict[int, List[Dict[str, Any]]] = {}
    items = raw if isinstance(raw, list) else []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError):
            continue
        if page < 1 or (num_pages and page > num_pages):
            continue
        said = str(item.get("said", "")).strip()
        quote = str(item.get("quote", "")).strip()
        if not said and not quote:
            continue
        ts = str(item.get("timestamp", "")).strip().strip("[]")
        bucket = pages.setdefault(page, [])
        if len(bucket) >= 6:
            continue
        bucket.append(
            {
                "quote": quote[:80],
                "said": said,
                "timestamp": ts if TIMESTAMP_RE.match(ts) else "",
                "explanation": str(item.get("explanation", "")).strip(),
                "exam": bool(item.get("exam")),
            }
        )
    return [{"page": p, "points": pages[p]} for p in sorted(pages)]


def normalize_markers(raw: Any, num_pages: int) -> List[Dict[str, Any]]:
    """시험범위 발언 정리. kind 는 start(여기서부터)·end(여기까지)·include(이 부분 나옴)·exclude(안 나옴)."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError):
            continue
        kind = str(item.get("kind", "")).strip().lower()
        if kind not in MARKER_KINDS or page < 1 or (num_pages and page > num_pages):
            continue
        exam = str(item.get("exam_name", "")).strip()
        exam = next((e for e in RANGE_EXAMS if e in exam), "시험")
        ts = str(item.get("timestamp", "")).strip().strip("[]")
        out.append(
            {
                "page": page,
                "kind": kind,
                "exam_name": exam,
                "said": str(item.get("said", "")).strip(),
                "timestamp": ts if TIMESTAMP_RE.match(ts) else "",
            }
        )
    return out


def compute_exam_range(markers: List[Dict[str, Any]], num_pages: int) -> Optional[Dict[str, Any]]:
    """한 PDF의 시험범위 발언들로 범위를 계산합니다.

    - 가장 최근 강의에서 언급된 시험(기말/중간)의 발언만 씁니다.
    - 시작 = 'start' 발언 중 가장 앞 쪽 (없으면 'include' 중 가장 앞 쪽)
    - 끝 = 'end' 발언 중 가장 뒤 쪽 (없으면 'start'가 있을 때 PDF 끝, 아니면 'include' 중 가장 뒤 쪽)
    - 'exclude' 쪽은 범위에서 뺍니다.
    """
    if not markers:
        return None
    latest = max(markers, key=lambda m: (m.get("recorded_date", ""), m.get("timestamp", "")))
    exam = latest.get("exam_name", "시험")
    group = [m for m in markers if m.get("exam_name", "시험") == exam]
    starts = [m["page"] for m in group if m["kind"] == "start"]
    ends = [m["page"] for m in group if m["kind"] == "end"]
    includes = [m["page"] for m in group if m["kind"] == "include"]
    if starts:
        start = min(starts)
    elif includes:
        start = min(includes)
    else:
        return None
    if ends and max(ends) >= start:
        end = max(ends)
    elif starts:
        end = num_pages or max(includes + starts)
    else:
        end = max(includes)
    excluded = sorted({m["page"] for m in group if m["kind"] == "exclude" and start <= m["page"] <= end})
    return {"exam_name": exam, "start_page": start, "end_page": end, "excluded_pages": excluded, "markers": group}


def build_exam_ranges(notes_list: List[Dict[str, Any]], lectures_by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """모든 pdfnotes 의 시험범위 발언을 PDF별로 모아 범위를 계산합니다."""
    by_pdf: Dict[str, Dict[str, Any]] = {}
    for notes in notes_list:
        pdf_id = notes.get("pdf_id")
        if not pdf_id:
            continue
        lec = lectures_by_id.get(notes.get("lecture_id"), {})
        slot = by_pdf.setdefault(pdf_id, {"num_pages": notes.get("num_pages", 0), "markers": []})
        for m in notes.get("exam_markers") or []:
            slot["markers"].append(
                {
                    **m,
                    "lecture_id": notes.get("lecture_id"),
                    "recorded_date": lec.get("recorded_date", ""),
                    "audio_drive_id": notes.get("audio_drive_id", ""),
                }
            )
    out = {}
    for pdf_id, slot in by_pdf.items():
        rng = compute_exam_range(slot["markers"], slot["num_pages"])
        if rng:
            out[pdf_id] = rng
    return out


def write_exam_ranges(lectures: List[Dict[str, Any]]) -> None:
    notes_list = []
    for path in sorted(PDFNOTES_DIR.glob("*.json")):
        if path.name in (INDEX_PATH.name, EXAM_RANGES_PATH.name):
            continue
        try:
            notes_list.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception as e:
            print(f"[WARN] {path.name} 을(를) 읽지 못해 시험범위 계산에서 뺍니다: {e}")
    ranges = build_exam_ranges(notes_list, {l.get("id"): l for l in lectures})
    try:
        old = json.loads(EXAM_RANGES_PATH.read_text(encoding="utf-8")).get("ranges")
    except Exception:
        old = None
    if old == ranges:
        return
    PDFNOTES_DIR.mkdir(parents=True, exist_ok=True)
    EXAM_RANGES_PATH.write_text(
        json.dumps({"ranges": ranges}, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"[INFO] 시험범위 갱신: PDF {len(ranges)}개")


# ---------------------------------------------------------------------------
# PDF 받기·본문 추출
# ---------------------------------------------------------------------------

_zip_cache: Dict[str, bytes] = {}


def fetch_pdf_bytes(entry: Dict[str, Any]) -> bytes:
    if entry.get("zip_id"):
        zip_id = entry["zip_id"]
        if zip_id not in _zip_cache:
            _zip_cache[zip_id] = download_drive_file(zip_id)
        return read_zip_member(_zip_cache[zip_id], int(entry["zip_index"]))
    return download_drive_file(entry["id"])


def pdf_text_and_pages(data: bytes) -> Tuple[str, int]:
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    texts = []
    for page in reader.pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    return "\n".join(texts), len(reader.pages)


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------


def build_pdf_study_prompt(lecture: Dict[str, Any], transcript: str, num_pages: int) -> str:
    return f"""당신은 작업치료학과 학생의 시험공부를 돕는 조교입니다.
첨부한 PDF는 [{lecture.get('course_name')}] 강의 슬라이드({num_pages}쪽)이고, 아래는 같은 강의 녹음의 전사본입니다.
전사본 각 줄 앞의 [MM:SS] 또는 [H:MM:SS]는 녹음 시각입니다.

교수님이 실제로 설명한 슬라이드 내용을 PDF 페이지별로 찾아 정리하세요.

규칙:
- page: PDF 페이지 번호 (1부터 {num_pages}까지).
- quote: 그 페이지에 **실제로 적혀 있는 문구를 글자 그대로** 짧게 (40자 이내). 교수님이 짚은 용어나 문장 일부. 슬라이드에 없는 말은 쓰지 마세요.
- said: 교수님이 그 부분을 어떻게 설명했는지 1~3문장. 교수님이 든 예시, 강조한 표현을 살리세요.
- timestamp: 그 설명이 시작되는 전사본 시각을 전사본에 적힌 형식 그대로 (예: 12:34, 1:02:10).
- explanation: 학생이 이해하도록 돕는 부가설명 2~4문장. 전사본에 없는 배경 지식, 쉬운 비유, 임상 적용 예, 헷갈리기 쉬운 개념과의 차이를 덧붙이세요. 사실이 확실한 내용만 쓰세요.
- exam: 교수님이 시험·국시·중요하다고 말했으면 true, 아니면 false.
- 교수님이 언급하지 않은 페이지는 넣지 마세요. 한 페이지에 최대 5개, 시간 순서대로.
- 전사본은 음성 인식이라 오타가 많습니다. 슬라이드의 올바른 용어로 고쳐서 쓰세요.

위 내용은 points 에 넣고, 따로 exam_markers 에는 교수님이 **시험 범위**를 말한 순간만 넣으세요:
- page: 그 말을 할 때 보고 있던(가리킨) PDF 페이지.
- kind: "start"(여기서부터 시험 범위), "end"(여기까지 시험 범위), "include"(이 부분/이 표는 시험에 나온다), "exclude"(이건 시험에 안 나온다/빼겠다).
- exam_name: "기말고사", "중간고사" 중 하나. 분명하지 않으면 "시험". 국가고시 이야기는 넣지 마세요.
- said: 교수님이 한 말을 짧게 그대로 (예: "자, 여기부터 기말고사 범위예요").
- timestamp: 그 말을 한 전사본 시각.
- 시험 범위를 말하지 않았으면 exam_markers 는 빈 배열로 두세요. 추측하지 마세요.

강의: {lecture.get('recorded_date')} {lecture.get('lecture_title')}

[전사본]
{transcript}
"""


def generate_pdf_points(client: Any, pdf_bytes: bytes, prompt: str, candidate_models: List[str]) -> Any:
    from google.genai import types

    schema = {
        "type": "OBJECT",
        "properties": {
            "points": {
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
                    },
                    "required": ["page", "quote", "said", "timestamp", "explanation", "exam"],
                },
            },
            "exam_markers": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "page": {"type": "INTEGER"},
                        "kind": {"type": "STRING", "enum": list(MARKER_KINDS)},
                        "exam_name": {"type": "STRING"},
                        "said": {"type": "STRING"},
                        "timestamp": {"type": "STRING"},
                    },
                    "required": ["page", "kind", "exam_name", "said", "timestamp"],
                },
            },
        },
        "required": ["points", "exam_markers"],
    }
    if len(pdf_bytes) < 18 * 1024 * 1024:
        pdf_part = types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
    else:
        import io

        pdf_part = client.files.upload(file=io.BytesIO(pdf_bytes), config={"mime_type": "application/pdf"})
    preferred = [m for m in candidate_models if "flash" in m and "lite" not in m]
    models = preferred + [m for m in candidate_models if m not in preferred]
    last_err = None
    for attempt in range(1, 3):
        for model_name in models:
            try:
                print(f"[INFO] PDF 대조 분석 중: {model_name} (시도 {attempt})")
                response = client.models.generate_content(
                    model=model_name,
                    contents=[pdf_part, prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.2,
                        max_output_tokens=65536,
                    ),
                )
                data = json.loads(response.text or "{}")
                if isinstance(data, dict) and data.get("points"):
                    return data
                print(f"[WARN] {model_name}: 결과가 비어 있습니다.")
            except Exception as err:
                last_err = err
                print(f"[WARN] PDF 대조 모델 {model_name} 실패: {str(err)[:220]}")
                time.sleep(2)
        time.sleep(15 * attempt)
    raise RuntimeError(f"PDF 대조 분석 실패. 마지막 오류: {last_err}")


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------


def load_index() -> Dict[str, Any]:
    try:
        data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_index(index: Dict[str, Any]) -> None:
    PDFNOTES_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def notes_version(path: Path) -> int:
    """이미 만든 pdfnotes 의 형식 버전 (없으면 0). 옛 형식은 시험범위 발언을 넣기 위해 다시 만듭니다."""
    try:
        return int(json.loads(path.read_text(encoding="utf-8")).get("version", 1))
    except Exception:
        return 0


def main() -> int:
    from process_recordings import discover_candidate_models, load_state, strip_transcript_header

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[WARN] GEMINI_API_KEY 가 없어 PDF 대조 분석을 건너뜁니다.")
        return 0
    max_count = int(os.environ.get("PDF_STUDY_MAX", "2") or 2)
    force = os.environ.get("PDF_STUDY_FORCE", "").strip().lower() == "true"
    only = os.environ.get("PDF_STUDY_LECTURE", "").strip()

    pdfs = load_pdf_index(DATA_DIR / "pdfs.json")
    if not pdfs:
        print("[INFO] Drive 강의자료 PDF가 없어 PDF 대조 분석을 건너뜁니다.")
        return 0
    state = load_state()
    index = load_index()
    lectures = sorted(state.get("lectures", []), key=lambda l: l.get("recorded_date", ""), reverse=True)

    from google import genai

    client = None
    models: List[str] = []
    text_cache: Dict[str, Tuple[str, int, bytes]] = {}
    done = 0
    for lec in lectures:
        if done >= max_count:
            break
        lec_id = str(lec.get("id", ""))
        if not LECTURE_ID_RE.match(lec_id) or (only and lec_id != only):
            continue
        course_key = squash(lec.get("course_name"))
        candidates = [
            p
            for p in pdfs
            if squash(p.get("course")) == course_key and not is_excluded_pdf(p.get("name", "")) and not is_book_entry(p)
        ]
        if not candidates:
            continue
        cand_ids = sorted(p["id"] for p in candidates)
        prev = index.get(lec_id, {})
        out_path = PDFNOTES_DIR / f"{lec_id}.json"
        if not force and (notes_version(out_path) >= NOTES_VERSION or (
            not out_path.exists() and prev.get("checked") == cand_ids and prev.get("scorer") == SCORER_VERSION
        )):
            continue
        transcript_path = ROOT_DIR / str(lec.get("transcript_path", ""))
        if not lec.get("transcript_path") or not transcript_path.exists():
            continue
        label = f"[{lec.get('course_name')}] {lec.get('recorded_date')}"
        try:
            scored = []
            for p in candidates:
                if p["id"] not in text_cache:
                    data = fetch_pdf_bytes(p)
                    text, n = pdf_text_and_pages(data)
                    text_cache[p["id"]] = (text, n, data)
                scored.append((score_pdf_for_lecture(lec, p, text_cache[p["id"]][0]), p))
            best = pick_best_pdf(scored)
            if not best:
                print(f"[INFO] {label}: 맞는 강의자료 PDF를 찾지 못했습니다 (후보 {len(candidates)}개).")
                index[lec_id] = {"pdf_id": None, "checked": cand_ids, "scorer": SCORER_VERSION}
                save_index(index)
                continue
            _text, num_pages, pdf_bytes = text_cache[best["id"]]
            print(f"[INFO] {label}: 강의자료 '{best['name']}' ({num_pages}쪽)와 대조합니다.")
            if client is None:
                client = genai.Client(api_key=api_key)
                models = discover_candidate_models(client)
            body = strip_transcript_header(transcript_path.read_text(encoding="utf-8"))[:150000]
            raw = generate_pdf_points(client, pdf_bytes, build_pdf_study_prompt(lec, body, num_pages), models)
            pages = normalize_points(raw.get("points"), num_pages)
            markers = normalize_markers(raw.get("exam_markers"), num_pages)
            payload = {
                "lecture_id": lec_id,
                "pdf_id": best["id"],
                "pdf_name": best["name"],
                "num_pages": num_pages,
                "audio_drive_id": audio_drive_id_for_lecture(lec, state.get("processed_drive_ids")),
                "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "version": NOTES_VERSION,
                "pages": pages,
                "exam_markers": markers,
            }
            PDFNOTES_DIR.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            index[lec_id] = {"pdf_id": best["id"], "checked": cand_ids, "scorer": SCORER_VERSION}
            save_index(index)
            total = sum(len(p["points"]) for p in pages)
            print(f"[SUCCESS] {label}: 교수님 설명 {total}개 ({len(pages)}쪽), 시험범위 발언 {len(markers)}개 저장")
            done += 1
        except Exception as e:
            print(f"[ERROR] {label}: PDF 대조 분석 실패 (다음 실행에서 다시 시도): {e}")
    try:
        write_exam_ranges(lectures)
    except Exception as e:
        print(f"[WARN] 시험범위 계산 실패: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
