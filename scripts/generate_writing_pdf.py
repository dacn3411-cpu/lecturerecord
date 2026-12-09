#!/usr/bin/env python3
"""
lecturerecord-data 의 강의 노트/전사본을 바탕으로 주차별 200자 내외 학습활동 글쓰기 초안을 생성하고,
글자 드래그·복사가 가능한 텍스트 PDF로 저장합니다. (웹사이트/사이버캠퍼스 업로드 없음)
"""

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parent.parent
LECTURES_JSON = ROOT_DIR / "docs" / "data" / "lectures.json"


def find_font_path() -> str:
    for p in (
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        if os.path.exists(p):
            return p
    return ""


def generate_200char_writing(api_key: str, lecture: Dict[str, Any], note_text: str) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    title = lecture.get("lecture_title", "")
    summary = "\n".join(f"- {s}" for s in (lecture.get("summary") or []))
    prompt = f"""다음 대학 강의 내용을 읽고, 사이버캠퍼스 '학습활동 글쓰기'에 제출할 학생 소감/요약 글을 작성하세요.

[조건]
- 분량: 공백 포함 **235자 ~ 260자** (반드시 250자 안팎으로 맞추고, 270자를 넘기지 말 것)
- 문체: 자연스러운 대학생의 학습 소감 및 핵심 요약체 ("~했습니다.", "~배웠습니다.", "~인상 깊었습니다." 등)
- 강의의 구체적인 작품명, 작가/건축가, 핵심 개념을 반드시 포함할 것
- 제목, 글자수 표기, 불릿 없이 **본문 1문단만** 출력할 것

[강의명] {title}
[요약]
{summary}

[노트]
{note_text[:2500]}
"""
    for model_name in ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.4, max_output_tokens=512),
            )
            txt = re.sub(r"\s+", " ", (resp.text or "").strip())
            if len(txt) >= 150:
                if len(txt) > 270:
                    # 270자 초과 시 265자 이내 마지막 마침표에서 자연스럽게 자르기
                    cut = txt[:265].rfind(".")
                    if cut >= 200:
                        txt = txt[: cut + 1]
                return txt
        except Exception as e:
            print(f"[WARN] {model_name} 실패: {str(e)[:150]}")
            time.sleep(3)
    # 폴백: 요약 문장 조합
    fallback = " ".join(lecture.get("summary") or [])
    return fallback[:255]


def extract_week_and_session(lec: Dict[str, Any]) -> tuple[int, int] | None:
    candidates = [
        str(lec.get("lecture_title", "")),
        str(lec.get("file_name", "")),
        str(lec.get("note_path", "")),
        str(lec.get("note_file", "")),
        str(lec.get("transcript_path", "")),
    ]
    joined = " | ".join(candidates)
    # 1) "11주차", "11 주차" 우선
    m_wk = re.search(r"(\d{1,2})\s*주차", joined)
    # 2) "11-1", "11-2", "14_1" 등 차시 표기
    m_ses = re.search(r"(?<!\d)(\d{1,2})[-_](\d{1,2})(?!\d)", joined)
    if m_wk:
        wk = int(m_wk.group(1))
        ses = int(m_ses.group(2)) if (m_ses and int(m_ses.group(1)) == wk) else 0
        return (wk, ses)
    if m_ses:
        return (int(m_ses.group(1)), int(m_ses.group(2)))
    return None


def build_selectable_text_pdf(items: List[Dict[str, str]], out_pdf: Path) -> None:
    import fitz  # PyMuPDF

    font_path = find_font_path()
    doc = fitz.open()
    page_w, page_h = 595, 842  # A4
    margin_x, margin_y = 48, 52

    page = doc.new_page(width=page_w, height=page_h)
    if font_path:
        page.insert_font(fontname="nanum", fontfile=font_path)
    font_name = "nanum" if font_path else "helv"

    y = margin_y
    page.insert_text(
        (margin_x, y),
        "명작의 탄생 11~14주차 학습활동 글쓰기 (250자 내외 · 드래그 복사 가능)",
        fontname=font_name,
        fontsize=14,
        color=(0.1, 0.2, 0.45),
    )
    y += 28

    for item in items:
        block_h = 155
        if y + block_h > page_h - margin_y:
            page = doc.new_page(width=page_w, height=page_h)
            if font_path:
                page.insert_font(fontname="nanum", fontfile=font_path)
            y = margin_y

        title_line = f"[{item['week']}주차] {item['title']}  (공백 포함 {len(item['text'])}자)"
        page.insert_text(
            (margin_x, y),
            title_line,
            fontname=font_name,
            fontsize=11,
            color=(0.08, 0.32, 0.55),
        )
        y += 14

        box = fitz.Rect(margin_x, y, page_w - margin_x, y + 118)
        page.draw_rect(box, color=(0.8, 0.85, 0.92), fill=(0.97, 0.98, 1.0), width=0.8)
        text_rect = fitz.Rect(margin_x + 10, y + 8, page_w - margin_x - 10, y + 112)
        page.insert_textbox(
            text_rect,
            item["text"],
            fontname=font_name,
            fontsize=10.5,
            color=(0.1, 0.1, 0.12),
            lineheight=1.45,
        )
        y += 136

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_pdf), deflate=True)
    doc.close()


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[ERROR] GEMINI_API_KEY 필요")
        sys.exit(1)

    course_name = os.environ.get("TARGET_COURSE_NAME", "명작의 탄생").strip()
    course_norm = re.sub(r"\s+", "", course_name)
    start_week = int(os.environ.get("START_WEEK", "11") or "11")
    end_week = int(os.environ.get("END_WEEK", "14") or "14")
    out_pdf = Path(os.environ.get("OUT_PDF", str(ROOT_DIR / "out" / "명작의탄생_11_14주차_학습활동_글쓰기.pdf")))

    data = json.loads(LECTURES_JSON.read_text(encoding="utf-8"))
    course_lecs = [
        lec for lec in data.get("lectures", [])
        if course_norm in re.sub(r"\s+", "", str(lec.get("course_name", "")))
    ]
    print(f"[INFO] '{course_name}' 전체 강의 {len(course_lecs)}개 확인")

    target_lecs = []
    for lec in course_lecs:
        parsed = extract_week_and_session(lec)
        if not parsed:
            print(f"[WARN] 주차 파싱 실패: title={lec.get('lecture_title')} file={lec.get('file_name')}")
            continue
        wk, ses = parsed
        if start_week <= wk <= end_week:
            target_lecs.append((wk, ses, lec))

    target_lecs.sort(key=lambda x: (x[0], x[1], str(x[2].get("lecture_title", ""))))
    print(f"[INFO] 대상 강의 {len(target_lecs)}개")

    results: List[Dict[str, str]] = []
    for wk, ses, lec in target_lecs:
        note_rel = lec.get("note_path") or lec.get("note_file") or ""
        note_txt = (ROOT_DIR / note_rel).read_text(encoding="utf-8") if note_rel and (ROOT_DIR / note_rel).exists() else ""
        writing = generate_200char_writing(api_key, lec, note_txt)
        print(f"[INFO] {wk}주차 ({len(writing)}자, 노트 {len(note_txt)}자): {lec.get('lecture_title')}")
        results.append({
            "week": str(wk),
            "title": str(lec.get("lecture_title", "")),
            "text": writing,
        })

    build_selectable_text_pdf(results, out_pdf)
    print(f"[SUCCESS] 텍스트 선택 가능 PDF 생성 완료: {out_pdf} ({out_pdf.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
