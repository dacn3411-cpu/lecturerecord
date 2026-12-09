#!/usr/bin/env python3
"""
사이버캠퍼스 강의 영상(.mp4)을 분석해 강의 캡쳐본 PDF + 교수님 음성 강조/설명 노트 + 웹 학습 데이터를 생성합니다.

- 영상에서 장면/슬라이드 전환 프레임을 추출해 PDF(`docs/data/slide_pdfs/<lecture_id>.pdf`)로 묶습니다.
- 음성 트랙을 추출해 Gemini 2.5 Flash로 전체 전사본, 요약, 핵심 용어, 시험 강조 포인트를 분석합니다.
- 교수님이 음성으로 특별히 강조한 부분(`exam: true`)은 해당 캡쳐 PDF 페이지 하단에 강조 배너로 직접 표시하고,
  `docs/data/pdfnotes/<lecture_id>.json` · `docs/data/pdfs.json` · `docs/data/lectures.json` 에도 등록해
  웹사이트(강좌별 강의보기 & 학습 화면)에서 바로 공부할 수 있게 합니다.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
LECTURES_JSON = DATA_DIR / "lectures.json"
PDFS_JSON = DATA_DIR / "pdfs.json"
PDFNOTES_DIR = DATA_DIR / "pdfnotes"
PDFNOTES_INDEX = PDFNOTES_DIR / "index.json"
SLIDE_PDFS_DIR = DATA_DIR / "slide_pdfs"
NOTES_DIR = ROOT_DIR / "notes"
TRANSCRIPTS_DIR = ROOT_DIR / "transcripts"

KST = timezone(timedelta(hours=9))
CANDIDATE_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
]


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", str(name or "")).strip() or "untitled"


def make_lecture_id(course_name: str, video_name: str) -> str:
    """웹/pdfnotes 규격(^[0-9A-Za-z_-]{6,64}$)에 맞는 결정적 강의 ID 생성."""
    digest = hashlib.sha256(f"{course_name}:{video_name}".encode("utf-8")).hexdigest()[:16]
    return f"lms_{digest}"


def parse_week_and_title(filename: str) -> Tuple[Optional[int], str]:
    """파일명(예: '09주차_9-1. 페르메이르...mp4')에서 주차와 제목 추출."""
    stem = Path(filename).stem
    m = re.match(r"^(\d{1,2})주차_(.+)$", stem)
    if m:
        return int(m.group(1)), m.group(2).strip()
    m2 = re.search(r"(\d{1,2})\s*주차", stem)
    return (int(m2.group(1)) if m2 else None), stem


def find_korean_font_path() -> Optional[str]:
    candidates = [
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansKR-Regular.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def extract_keyframes(
    video_path: Path,
    frames_dir: Path,
    sample_interval_sec: int = 10,
    max_frames: int = 36,
) -> List[Tuple[Path, int, str]]:
    """
    ffmpeg로 일정 간격 프레임을 뽑고, 직전 프레임과 화면 변화가 있는 캡쳐본만 선별합니다.
    반환: [(이미지경로, 초, "MM:SS"), ...]
    """
    from PIL import Image, ImageChops, ImageStat

    frames_dir.mkdir(parents=True, exist_ok=True)
    raw_pattern = str(frames_dir / "raw_%04d.jpg")
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-vf", f"fps=1/{sample_interval_sec},scale=1280:-2",
        "-q:v", "4",
        raw_pattern,
    ]
    subprocess.run(cmd, check=True, timeout=300)

    raw_files = sorted(frames_dir.glob("raw_*.jpg"))
    if not raw_files:
        return []

    kept: List[Tuple[Path, int, str]] = []
    prev_small = None
    last_kept_sec = -999

    for idx, img_path in enumerate(raw_files):
        sec = idx * sample_interval_sec
        with Image.open(img_path) as im:
            small = im.convert("L").resize((160, 90))
        keep = False
        if prev_small is None:
            keep = True
        else:
            diff = ImageChops.difference(prev_small, small)
            mean_diff = ImageStat.Stat(diff).mean[0]
            if mean_diff >= 4.0 or (sec - last_kept_sec) >= 90:
                keep = True
        if keep:
            mm, ss = divmod(sec, 60)
            kept.append((img_path, sec, f"{mm:02d}:{ss:02d}"))
            prev_small = small
            last_kept_sec = sec

    # 최대 장수를 넘으면 균등 간격으로 축소
    if len(kept) > max_frames:
        step = len(kept) / max_frames
        kept = [kept[int(i * step)] for i in range(max_frames)]

    return kept


def extract_audio_mp3(video_path: Path, out_mp3: Path) -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
        str(out_mp3),
    ]
    subprocess.run(cmd, check=True, timeout=300)
    return out_mp3


def analyze_lecture_audio_with_gemini(
    api_key: str,
    audio_path: Path,
    course_name: str,
    lecture_title: str,
    week: Optional[int],
    frame_timestamps: List[Tuple[int, str]],
) -> Dict[str, Any]:
    """음성 트랙과 캡쳐 프레임 시각 목록을 Gemini 2.5 Flash에 보내 전사·요약·페이지별 강조 포인트를 추출합니다."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    audio_bytes = audio_path.read_bytes()
    if len(audio_bytes) < 18 * 1024 * 1024:
        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type="audio/mpeg")
    else:
        audio_part = client.files.upload(file=str(audio_path))

    pages_desc = "\n".join(f"- {page_idx}페이지: {ts}" for page_idx, ts in frame_timestamps)
    prompt = f"""당신은 대학 강의 학습 비서입니다.
첨부된 강의 음성 파일은 '{course_name}' 과목의 '{lecture_title}'({week or ''}주차) 수업 영상에서 추출한 음성입니다.
영상에서 아래 시각에 맞춰 총 {len(frame_timestamps)}장의 화면 캡쳐본(PDF 페이지 1~{len(frame_timestamps)})을 만들었습니다:
{pages_desc}

다음을 한국어로 정확하게 작성하세요:
1. transcript: 전체 강의 내용을 시간표([MM:SS] 화자/내용)가 포함된 상세 전사본으로 작성하세요.
2. summary: 강의 핵심 요약 3~5개 항목.
3. key_terms: 주요 개념/인물/작품 용어와 설명 목록.
4. exam_highlights: 교수님이 음성으로 "시험에 나온다", "중요하다", "꼭 기억하라", "핵심이다" 등 특별히 강조한 내용 목록 (없으면 빈 배열).
5. page_notes: 위 캡쳐 PDF의 각 페이지(1~{len(frame_timestamps)})에 대해, 해당 시각 전후에 교수님이 설명한 내용:
   - page: 페이지 번호 (정수)
   - quote: 그 장면/슬라이드의 핵심 주제 한 줄
   - said: 교수님이 실제로 말한 핵심 설명 (2~3문장)
   - timestamp: 해당 발언 시각 (MM:SS)
   - explanation: 시험 대비 보충 설명
   - exam: 교수님이 음성으로 특별히 강조했으면 true, 아니면 false
"""

    schema = {
        "type": "OBJECT",
        "properties": {
            "transcript": {"type": "STRING"},
            "summary": {"type": "ARRAY", "items": {"type": "STRING"}},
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
            "exam_highlights": {"type": "ARRAY", "items": {"type": "STRING"}},
            "page_notes": {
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
        },
        "required": ["transcript", "summary", "key_terms", "exam_highlights", "page_notes"],
    }

    models_to_try = list(CANDIDATE_MODELS)
    try:
        listed = [
            m.name.replace("models/", "")
            for m in client.models.list()
            if "gemini-" in getattr(m, "name", "")
            and "generateContent" in (getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or [])
        ]
        for lm in listed:
            if lm not in models_to_try and not any(x in lm for x in ("embedding", "imagen", "veo", "tts", "audio", "live", "thinking")):
                models_to_try.append(lm)
    except Exception:
        pass

    dead_models = set()
    last_err = None
    for attempt in range(1, 4):
        for model_name in models_to_try:
            if model_name in dead_models:
                continue
            try:
                print(f"[INFO] Gemini 음성/슬라이드 분석 중: {model_name} (시도 {attempt}, {lecture_title[:28]})")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[audio_part, prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.2,
                        max_output_tokens=65536,
                    ),
                )
                data = json.loads(resp.text or "{}")
                if isinstance(data, dict) and data.get("page_notes"):
                    return data
            except Exception as e:
                last_err = e
                err_s = str(e)
                print(f"[WARN] Gemini 분석 실패 ({model_name}): {err_s[:180]}")
                if "404" in err_s or "NOT_FOUND" in err_s:
                    dead_models.add(model_name)
                    continue
                if "503" in err_s or "UNAVAILABLE" in err_s:
                    time.sleep(15)
                elif "429" in err_s or "RESOURCE_EXHAUSTED" in err_s:
                    time.sleep(8)
        time.sleep(10 * attempt)
    raise RuntimeError(f"Gemini 분석 실패: {last_err}")


def _wrap_text(draw: Any, text: str, font: Any, max_width: int) -> List[str]:
    lines: List[str] = []
    cur = ""
    for ch in str(text or ""):
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        test = cur + ch
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] > max_width and cur:
            lines.append(cur)
            cur = ch
        else:
            cur = test
    if cur:
        lines.append(cur)
    return lines


def build_annotated_slide_pdf(
    kept_frames: List[Tuple[Path, int, str]],
    page_notes: List[Dict[str, Any]],
    out_pdf_path: Path,
    lecture_title: str,
) -> None:
    """캡쳐 프레임 + 하단 설명 + 교수님 음성 강조 배너를 각 PDF 페이지에 직접 렌더링해 저장합니다."""
    from PIL import Image, ImageDraw, ImageFont

    font_path = find_korean_font_path()
    if font_path:
        font_title = ImageFont.truetype(font_path, 22)
        font_body = ImageFont.truetype(font_path, 19)
        font_badge = ImageFont.truetype(font_path, 20)
    else:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()
        font_badge = ImageFont.load_default()

    notes_by_page: Dict[int, Dict[str, Any]] = {}
    for pt in page_notes:
        try:
            notes_by_page[int(pt.get("page", 0))] = pt
        except Exception:
            pass

    pages: List[Image.Image] = []
    total = len(kept_frames)
    for idx, (img_path, _sec, ts) in enumerate(kept_frames, 1):
        pt = notes_by_page.get(idx, {})
        is_exam = bool(pt.get("exam"))
        quote = str(pt.get("quote") or lecture_title).strip()
        said = str(pt.get("said") or "").strip()
        expl = str(pt.get("explanation") or "").strip()

        with Image.open(img_path) as raw_im:
            slide = raw_im.convert("RGB")
        sw, sh = slide.size
        footer_h = 200 if is_exam else 140
        canvas = Image.new("RGB", (sw, sh + footer_h), (24, 30, 44))
        canvas.paste(slide, (0, 0))
        draw = ImageDraw.Draw(canvas)

        y = sh + 12
        header_txt = f"[{idx}/{total}] ⏱ {ts}  |  {quote[:70]}"
        draw.text((24, y), header_txt, fill=(147, 197, 253), font=font_title)
        y += 32

        if is_exam:
            banner_txt = f"★ 교수님 강조: {said or expl}"
            wrapped_banner = _wrap_text(draw, banner_txt, font_badge, sw - 64)[:2]
            box_h = 16 + len(wrapped_banner) * 26
            draw.rounded_rectangle([(20, y), (sw - 20, y + box_h)], radius=8, fill=(180, 83, 9), outline=(251, 191, 36), width=2)
            by = y + 8
            for line in wrapped_banner:
                draw.text((32, by), line, fill=(255, 251, 235), font=font_badge)
                by += 26
            y += box_h + 8
        elif said:
            for line in _wrap_text(draw, said, font_body, sw - 48)[:2]:
                draw.text((24, y), line, fill=(226, 232, 240), font=font_body)
                y += 24

        if expl and y + 24 < sh + footer_h:
            for line in _wrap_text(draw, f"💡 {expl}", font_body, sw - 48)[:2]:
                if y + 24 > sh + footer_h:
                    break
                draw.text((24, y), line, fill=(203, 213, 225), font=font_body)
                y += 24

        pages.append(canvas)

    out_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if pages:
        pages[0].save(
            str(out_pdf_path),
            "PDF",
            resolution=100.0,
            save_all=True,
            append_images=pages[1:],
        )


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def process_video_to_study(
    video_path: Path,
    course_name: str,
    api_key: str,
    force: bool = False,
) -> Optional[str]:
    week, clean_title = parse_week_and_title(video_path.name)
    lecture_id = make_lecture_id(course_name, video_path.name)
    pdf_rel_path = f"data/slide_pdfs/{lecture_id}.pdf"
    pdf_abs_path = SLIDE_PDFS_DIR / f"{lecture_id}.pdf"

    lectures_data = load_json(LECTURES_JSON, {"lectures": [], "tasks": [], "processed_hashes": {}, "processed_drive_ids": {}})
    existing = next((l for l in lectures_data.get("lectures", []) if l.get("id") == lecture_id), None)
    if existing and pdf_abs_path.exists() and not force:
        print(f"[INFO] 이미 처리된 강의 건너뜀: {clean_title} ({lecture_id})")
        return lecture_id

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        kept_frames = extract_keyframes(video_path, tmp_dir / "frames")
        if not kept_frames:
            print(f"[WARN] 프레임 추출 실패: {video_path.name}")
            return None
        audio_mp3 = extract_audio_mp3(video_path, tmp_dir / "audio.mp3")
        frame_ts = [(i + 1, ts) for i, (_, _, ts) in enumerate(kept_frames)]
        try:
            analysis = analyze_lecture_audio_with_gemini(
                api_key=api_key,
                audio_path=audio_mp3,
                course_name=course_name,
                lecture_title=clean_title,
                week=week,
                frame_timestamps=frame_ts,
            )
        except Exception as gem_err:
            print(f"[WARN] Gemini 분석 건너뜀(기본 캡쳐 PDF만 생성): {gem_err}")
            analysis = {
                "transcript": "",
                "summary": [f"{clean_title} (강의 영상 캡쳐본 PDF)"],
                "key_terms": [],
                "exam_highlights": [],
                "page_notes": [
                    {
                        "page": p_idx,
                        "quote": f"{clean_title} ({ts})",
                        "said": "",
                        "timestamp": ts,
                        "explanation": "",
                        "exam": False,
                    }
                    for p_idx, ts in frame_ts
                ],
            }

        page_notes = analysis.get("page_notes") or []
        build_annotated_slide_pdf(kept_frames, page_notes, pdf_abs_path, clean_title)
        pdf_size = pdf_abs_path.stat().st_size

    recorded_date = datetime.now(KST).strftime("%Y-%m-%d")
    base_slug = safe_filename(f"{recorded_date}_{f'{week}주차_' if week else ''}{clean_title}")[:80]
    note_rel = f"notes/{safe_filename(course_name)}/{base_slug}.md"
    transcript_rel = f"transcripts/{safe_filename(course_name)}/{base_slug}.md"

    # Markdown 노트 & 전사본 저장
    note_path = ROOT_DIR / note_rel
    note_path.parent.mkdir(parents=True, exist_ok=True)
    summary_md = "\n".join(f"- {s}" for s in (analysis.get("summary") or []))
    terms_md = "\n".join(f"- **{t.get('term', '')}**: {t.get('definition', '')}" for t in (analysis.get("key_terms") or []))
    exam_md = "\n".join(f"- ★ {e}" for e in (analysis.get("exam_highlights") or []))
    note_path.write_text(
        f"# {clean_title}\n\n- 과목: {course_name}\n- 주차: {week or '-'}주차\n\n## 요약\n{summary_md}\n\n## 교수님 강조 / 시험 포인트\n{exam_md or '- 없음'}\n\n## 핵심 용어\n{terms_md}\n",
        encoding="utf-8",
    )

    trans_path = ROOT_DIR / transcript_rel
    trans_path.parent.mkdir(parents=True, exist_ok=True)
    trans_path.write_text(
        f"# {clean_title} 전체 전사본\n\n{analysis.get('transcript', '')}\n",
        encoding="utf-8",
    )

    # lectures.json 갱신
    lectures_list = [l for l in lectures_data.get("lectures", []) if l.get("id") != lecture_id]
    lectures_list.append({
        "id": lecture_id,
        "course_name": course_name,
        "lecture_title": f"{week}주차 - {clean_title}" if week and not clean_title.startswith(f"{week}") else clean_title,
        "recorded_date": recorded_date,
        "summary": analysis.get("summary") or [],
        "key_terms": analysis.get("key_terms") or [],
        "exam_highlights": analysis.get("exam_highlights") or [],
        "note_path": note_rel,
        "transcript_path": transcript_rel,
        "has_transcript": True,
        "source_file": f"lms/{safe_filename(course_name)}/{video_path.name}",
    })
    lectures_data["lectures"] = lectures_list
    save_json(LECTURES_JSON, lectures_data)

    # pdfs.json 갱신
    pdfs_data = load_json(PDFS_JSON, {"files": []})
    pdf_name = f"{f'{week:02d}주차_' if week else ''}{clean_title}.pdf"
    pdf_files = [f for f in pdfs_data.get("files", []) if f.get("id") != lecture_id]
    pdf_files.append({
        "id": lecture_id,
        "name": pdf_name,
        "course": course_name,
        "week": week,
        "date": recorded_date,
        "size": pdf_size,
        "repo_path": pdf_rel_path,
    })
    pdfs_data["files"] = pdf_files
    save_json(PDFS_JSON, pdfs_data)

    # pdfnotes/<lecture_id>.json & index.json 갱신
    pdfnotes_payload = {
        "version": 2,
        "lecture_id": lecture_id,
        "pdf_id": lecture_id,
        "pdf_name": pdf_name,
        "course_name": course_name,
        "recorded_date": recorded_date,
        "pages": [
            {
                "page": int(pt.get("page", 1)),
                "points": [{
                    "quote": str(pt.get("quote") or ""),
                    "said": str(pt.get("said") or ""),
                    "timestamp": str(pt.get("timestamp") or "00:00"),
                    "explanation": str(pt.get("explanation") or ""),
                    "exam": bool(pt.get("exam")),
                }],
            }
            for pt in page_notes
        ],
        "exam_markers": [
            {
                "page": int(pt.get("page", 1)),
                "kind": "include",
                "exam_name": "시험",
                "said": str(pt.get("said") or ""),
                "timestamp": str(pt.get("timestamp") or "00:00"),
            }
            for pt in page_notes
            if pt.get("exam")
        ],
    }
    save_json(PDFNOTES_DIR / f"{lecture_id}.json", pdfnotes_payload)

    idx_data = load_json(PDFNOTES_INDEX, {})
    idx_data[lecture_id] = {
        "pdf_id": lecture_id,
        "pdf_name": pdf_name,
        "updated_at": datetime.now(KST).isoformat(),
    }
    save_json(PDFNOTES_INDEX, idx_data)

    print(f"[SUCCESS] PDF·노트·웹 등록 완료: {pdf_name} ({pdf_size / (1024*1024):.1f} MB, 강조 {sum(1 for p in page_notes if p.get('exam'))}건)")
    return lecture_id


def repair_lecture_paths() -> int:
    """note_file/transcript_file 로 저장된 기존 lms_ 항목을 웹 로더가 읽는 note_path/transcript_path 로 보정합니다."""
    lectures_data = load_json(LECTURES_JSON, {"lectures": []})
    fixed = 0
    for lec in lectures_data.get("lectures", []):
        if not isinstance(lec, dict):
            continue
        changed = False
        if not lec.get("note_path") and lec.get("note_file"):
            lec["note_path"] = lec.pop("note_file")
            changed = True
        if not lec.get("transcript_path") and lec.get("transcript_file"):
            lec["transcript_path"] = lec.pop("transcript_file")
            changed = True
        if lec.get("transcript_path") and not lec.get("has_transcript"):
            lec["has_transcript"] = True
            changed = True
        if changed:
            fixed += 1
    if fixed:
        save_json(LECTURES_JSON, lectures_data)

    # pdfs.json 에서 누락된 slide_pdfs (repo_path) 항목 복구
    pdfs_data = load_json(PDFS_JSON, {"files": []})
    pdf_files = list(pdfs_data.get("files") or [])
    existing_ids = {f.get("id") for f in pdf_files if isinstance(f, dict)}
    restored_pdfs = 0
    if SLIDE_PDFS_DIR.exists():
        for pdf_file in sorted(SLIDE_PDFS_DIR.glob("lms_*.pdf")):
            lid = pdf_file.stem
            if lid in existing_ids:
                continue
            note_meta = load_json(PDFNOTES_DIR / f"{lid}.json", {})
            pdf_name = str(note_meta.get("pdf_name") or pdf_file.name)
            course = str(note_meta.get("course_name") or "명작의 탄생")
            rec_date = str(note_meta.get("recorded_date") or "")
            wk, _ = parse_week_and_title(pdf_name)
            pdf_files.append({
                "id": lid,
                "name": pdf_name,
                "course": course,
                "week": wk,
                "date": rec_date,
                "size": pdf_file.stat().st_size,
                "repo_path": f"data/slide_pdfs/{pdf_file.name}",
            })
            existing_ids.add(lid)
            restored_pdfs += 1
    if restored_pdfs:
        pdfs_data["files"] = pdf_files
        save_json(PDFS_JSON, pdfs_data)

    print(f"[INFO] lectures.json 경로 보정 {fixed}건, pdfs.json 슬라이드 PDF 복구 {restored_pdfs}건")
    return fixed + restored_pdfs


def main() -> None:
    if "--repair" in sys.argv:
        repair_lecture_paths()
        return

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[ERROR] GEMINI_API_KEY 환경변수가 필요합니다.")
        sys.exit(1)

    course_name = os.environ.get("TARGET_COURSE_NAME", "명작의 탄생").strip()
    video_dir = Path(os.environ.get("VIDEO_DIR", str(ROOT_DIR / "downloads")))
    force = os.environ.get("LMS_STUDY_FORCE", "").lower() == "true"

    mp4_files = sorted(video_dir.rglob("*.mp4"))
    if not mp4_files:
        print(f"[WARN] {video_dir} 에서 분석할 .mp4 파일을 찾지 못했습니다.")
        return

    print(f"[INFO] 총 {len(mp4_files)}개 영상 분석 시작 (과목: {course_name})")
    ok_count = 0
    for mp4 in mp4_files:
        try:
            if process_video_to_study(mp4, course_name, api_key, force=force):
                ok_count += 1
        except Exception as e:
            print(f"[ERROR] '{mp4.name}' 처리 실패: {e}")

    print(f"[RESULT] {ok_count}/{len(mp4_files)}개 강의 PDF·노트 생성 완료")
    if ok_count == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
