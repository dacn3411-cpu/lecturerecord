#!/usr/bin/env python3
"""
Targeted Audio Q&A Helper:
Downloads specific Google Drive audio file(s) by ID and asks Gemini 3 to transcribe
every verbatim mention matching a user query (with timestamps).
"""

import os
import tempfile
import time
from pathlib import Path

import requests
from google import genai
from google.genai import types


def query_drive_file(client: genai.Client, drive_id: str, label: str, question: str) -> None:
    dl_url = f"https://drive.usercontent.google.com/download?id={drive_id}&export=download&confirm=t"
    with tempfile.NamedTemporaryFile(suffix=".m4a", delete=True) as tmp:
        print(f"[INFO] Downloading {label} ({drive_id})...")
        with requests.get(dl_url, stream=True, timeout=120) as r:
            r.raise_for_status()
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    tmp.write(chunk)
        tmp.flush()

        print(f"[INFO] Uploading {label} to Gemini File API...")
        with open(tmp.name, "rb") as f:
            uploaded = client.files.upload(
                file=f,
                config=types.UploadFileConfig(mime_type="audio/mp4", display_name="query_audio.m4a"),
            )

        while uploaded.state.name == "PROCESSING":
            time.sleep(3)
            uploaded = client.files.get(name=uploaded.name)

        if uploaded.state.name != "ACTIVE":
            raise RuntimeError(f"Upload failed: {uploaded.state.name}")

        prompt = f"""
이 강의 녹음 오디오 전체를 처음부터 끝까지 주의 깊게 듣고 아래 질문에 답하세요.
[질문]
{question}

[요구사항]
1. 관련 내용이 언급된 정확한 시간(분:초)을 함께 적어주세요.
2. 교수님이 실제로 하신 말씀을 요약하지 말고 **최대한 말투 그대로 받아적어(Verbatim)** 인용해 주세요.
3. 만약 해당 내용이 이 녹음 파일에 전혀 없다면 "이 파일에는 관련 언급 없음"이라고 명확히 답하세요.
"""
        try:
            for model in ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite"]:
                try:
                    resp = client.models.generate_content(
                        model=model,
                        contents=[uploaded, prompt],
                        config=types.GenerateContentConfig(temperature=0.1),
                    )
                    print(f"\n================ RESULT FOR {label} ({model}) ================")
                    print(resp.text)
                    print("==============================================================\n")
                    break
                except Exception as e:
                    print(f"[WARN] {model} failed: {e}")
        finally:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY missing")

    client = genai.Client(api_key=api_key)
    targets = os.environ.get("DRIVE_TARGETS", "").strip()
    question = os.environ.get("AUDIO_QUESTION", "").strip()

    for entry in targets.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" in entry:
            drive_id, label = entry.split(":", 1)
        else:
            drive_id, label = entry, entry
        query_drive_file(client, drive_id.strip(), label.strip(), question)


if __name__ == "__main__":
    main()
