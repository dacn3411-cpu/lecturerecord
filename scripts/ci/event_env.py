"""GitHub Actions 이벤트 값(입력·client_payload)을 환경변수로 넘겨 명령을 실행합니다.

공개 저장소의 Actions 로그는 누구나 볼 수 있고, 워크플로 `env:` 에 넣은 값은 로그 머리에 그대로 찍힙니다.
그래서 카톡 대화·파일 이름 같은 입력은 `env:` 대신 실행기 안의 이벤트 파일($GITHUB_EVENT_PATH)에서 읽어 넘깁니다.

사용법:
  python scripts/ci/event_env.py NAME=inputs.file_path OTHER=client_payload -- python scripts/x.py
  - 값이 dict/list 면 JSON 문자열로, 없으면 빈 문자열로 넘깁니다.
  - 특수 이름: SYNC_EVENT=1 → sync_sources.py 가 쓰는 SYNC_EVENT_TYPE·SYNC_PAYLOAD_JSON 을 만듭니다.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys


def lookup(event: dict, dotted: str):
    cur = event
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def as_env(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def sync_event_env(event_name: str, event: dict) -> dict:
    """sync_sources.py 실행 방식 (예전 워크플로 안의 파이썬 코드를 옮김)."""
    if event_name == "repository_dispatch":
        return {
            "SYNC_EVENT_TYPE": as_env(event.get("action")) or "all",
            "SYNC_PAYLOAD_JSON": as_env(event.get("client_payload") or {}),
        }
    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        mode = as_env(inputs.get("mode")) or "all"
        env = {"SYNC_EVENT_TYPE": mode}
        if mode == "kakao_text":
            env["SYNC_PAYLOAD_JSON"] = json.dumps(
                {"room": as_env(inputs.get("room_name")), "text": as_env(inputs.get("text_content")), "skip_filter": True},
                ensure_ascii=False,
            )
        return env
    return {"SYNC_EVENT_TYPE": "all"}


def build_env(pairs: list[str], event_name: str, event: dict) -> dict:
    env: dict[str, str] = {}
    for pair in pairs:
        name, _, path = pair.partition("=")
        if name == "SYNC_EVENT":
            env.update(sync_event_env(event_name, event))
        elif name and path:
            env[name] = as_env(lookup(event, path))
    return env


def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("사용법: event_env.py NAME=path ... -- 명령")
        return 2
    sep = argv.index("--")
    pairs, command = argv[:sep], argv[sep + 1 :]
    event = {}
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            event = json.load(f)
    env = os.environ.copy()
    env.update(build_env(pairs, os.environ.get("GITHUB_EVENT_NAME", ""), event))
    return subprocess.run(command, env=env).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
