#!/usr/bin/env python3
"""
lecturerecord-data 의 전사본(transcripts)·강의노트(notes)·lectures.json 에서
특정 과목의 기말고사/시험 관련 안내 부분을 추출해 마크다운 보고서로 저장합니다.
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

EXAM_KEYWORDS = (
    "기말",
    "시험",
    "출제",
    "문제",
    "범위",
    "객관식",
    "주관식",
    "서술",
    "단답",
    "논술",
    "오픈북",
    "대면",
    "비대면",
    "온라인",
    "레포트",
    "과제",
    "평가",
    "배점",
    "강의실",
)


def extract_matching_windows(text: str, radius: int = 350) -> List[str]:
    if not text:
        return []
    lines = text.splitlines()
    hit_indices: List[int] = []
    for idx, line in enumerate(lines):
        if any(k in line for k in ("기말", "시험", "출제", "범위", "객관식", "주관식", "서술", "단답", "오픈북", "강의실", "배점")):
            hit_indices.append(idx)
    if not hit_indices:
        return []

    # 인접한 라인 범위를 묶어 문맥과 함께 추출
    windows: List[str] = []
    cur_start = max(0, hit_indices[0] - 4)
    cur_end = min(len(lines), hit_indices[0] + 6)
    for idx in hit_indices[1:]:
        s = max(0, idx - 4)
        e = min(len(lines), idx + 6)
        if s <= cur_end + 2:
            cur_end = max(cur_end, e)
        else:
            windows.append("\n".join(lines[cur_start:cur_end]))
            cur_start, cur_end = s, e
    windows.append("\n".join(lines[cur_start:cur_end]))

    joined = "\n---\n".join(windows)
    return [joined[:6000]] if len(joined) > 6000 else [joined]


def summarize_with_gemini(api_key: str, course_name: str, evidence_blocks: List[Dict[str, str]]) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    combined = ""
    for blk in evidence_blocks:
        combined += f"\n\n### [{blk['source']}] {blk['title']}\n{blk['excerpt']}\n"

    prompt = f"""다음은 '{course_name}' 강의의 전사본과 강의노트에서 시험·기말고사 관련 키워드가 등장한 원문 발췌입니다.
원문에 실제로 나온 내용만 근거로 삼아, 학생이 시험 준비에 바로 참고할 수 있도록 기말고사 안내 사항을 빠짐없이 정리해 주세요.

[규칙]
- 원문에 없는 날짜, 시간, 장소, 출제 형식 등을 절대 추측하거나 지어내지 마세요.
- 원문에 나온 표현, 타임스탬프(있는 경우), 출제 범위, 문제 유형, 강조 포인트, 주의사항을 항목별로 정리하세요.
- 특히 14주차(수업정리 및 기말고사 안내)와 다른 주차에서 시험 언급이 있었다면 주차별로 구분해 주세요.
- 마지막에 근거가 된 핵심 원문 발췌도 짧게 인용해 주세요.

[원문 발췌 자료]
{combined[:24000]}
"""
    for model_name in ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=2048),
            )
            txt = (resp.text or "").strip()
            if txt:
                return txt
        except Exception as e:
            print(f"[WARN] {model_name} 실패: {str(e)[:150]}")
            time.sleep(3)
    return "## 원문 발췌 (AI 요약 실패)\n" + combined


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[ERROR] GEMINI_API_KEY 필요")
        sys.exit(1)

    course_name = os.environ.get("TARGET_COURSE_NAME", "명작의 탄생").strip()
    course_norm = re.sub(r"\s+", "", course_name)
    out_md = Path(os.environ.get("OUT_MD", str(ROOT_DIR / "out" / "exam_info.md")))

    data = json.loads(LECTURES_JSON.read_text(encoding="utf-8"))
    course_lecs = [
        lec for lec in data.get("lectures", [])
        if course_norm in re.sub(r"\s+", "", str(lec.get("course_name", "")))
    ]
    print(f"[INFO] '{course_name}' 강의 {len(course_lecs)}개 확인")

    evidence_blocks: List[Dict[str, str]] = []
    for lec in course_lecs:
        title = str(lec.get("lecture_title", ""))
        # 1) lecture_title / summary / exam_points 확인
        meta_parts: List[str] = []
        for ep in lec.get("exam_points") or []:
            meta_parts.append(f"- [강조] {ep}")
        for sm in lec.get("summary") or []:
            if any(k in sm for k in ("기말", "시험", "출제", "범위")):
                meta_parts.append(f"- [요약] {sm}")
        if meta_parts:
            evidence_blocks.append({
                "source": "lectures.json",
                "title": title,
                "excerpt": "\n".join(meta_parts),
            })

        # 2) 전사본 확인 (가장 정확한 교수님 육성 안내)
        tr_rel = lec.get("transcript_path") or ""
        if tr_rel and (ROOT_DIR / tr_rel).exists():
            tr_txt = (ROOT_DIR / tr_rel).read_text(encoding="utf-8")
            # 14-2 등 기말고사 안내 강의는 뒷부분 전체 + 키워드 매칭 모두 포함
            if "기말" in title or "수업정리" in title:
                tail = tr_txt[-6000:] if len(tr_txt) > 6000 else tr_txt
                evidence_blocks.append({
                    "source": f"transcript({tr_rel})",
                    "title": f"{title} [뒷부분 전문]",
                    "excerpt": tail,
                })
            else:
                wins = extract_matching_windows(tr_txt)
                if wins:
                    evidence_blocks.append({
                        "source": f"transcript({tr_rel})",
                        "title": title,
                        "excerpt": wins[0],
                    })

        # 3) 강의노트 확인
        note_rel = lec.get("note_path") or lec.get("note_file") or ""
        if note_rel and (ROOT_DIR / note_rel).exists():
            note_txt = (ROOT_DIR / note_rel).read_text(encoding="utf-8")
            if "기말" in title or "수업정리" in title:
                evidence_blocks.append({
                    "source": f"note({note_rel})",
                    "title": f"{title} [노트 전문]",
                    "excerpt": note_txt[:5000],
                })
            else:
                wins = extract_matching_windows(note_txt)
                if wins:
                    evidence_blocks.append({
                        "source": f"note({note_rel})",
                        "title": title,
                        "excerpt": wins[0],
                    })

    print(f"[INFO] 시험 관련 근거 블록 {len(evidence_blocks)}개 추출")
    report = summarize_with_gemini(api_key, course_name, evidence_blocks)

    out_md.parent.mkdir(parents=True, exist_ok=True)
    full_out = f"# {course_name} 기말고사 안내 정리\n\n{report}\n"
    out_md.write_text(full_out, encoding="utf-8")
    print(f"[SUCCESS] 기말고사 안내 보고서 저장 완료: {out_md} ({out_md.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
