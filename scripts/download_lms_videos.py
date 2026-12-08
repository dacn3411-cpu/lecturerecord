#!/usr/bin/env python3
"""
고신대학교 사이버캠퍼스(lms.kosin.ac.kr) 강의 영상 다운로더
- 지정한 과목(예: '명작의 탄생')의 특정 주차(예: 9주차) 이상 온라인 강의 영상을 찾아 다운로드합니다.
- MP4 직접 링크, HLS(.m3u8), YouTube/Vimeo 임베드를 모두 지원합니다(yt-dlp/ffmpeg 활용).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from sync_sources import (  # noqa: E402
    DEFAULT_LMS_BASE_URL,
    html_to_clean_text_and_links,
    normalize_course_name,
)


def login_kosin_lms(base_url: str, user_id: str, user_pw: str) -> Tuple[requests.Session, str]:
    """고신대 사이버캠퍼스에 로그인하고 (인증된 Session, active_csrf)를 반환합니다."""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
    })

    login_url = f"{base_url}/home/mainHome/Form/main"
    r = session.get(login_url, timeout=20, allow_redirects=True)
    r.raise_for_status()
    login_html = r.text

    csrf_m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', login_html, re.IGNORECASE)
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
        raise RuntimeError(f"로그인 암호화 생성 실패: {enc_res.stderr[:200]}")

    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Referer": login_url,
    }
    if csrf_token:
        headers["X-CSRF-TOKEN"] = csrf_token

    post_resp = session.post(
        urljoin(base_url, "/user/userHome/login"),
        data={"encryptData": enc_res.stdout.strip(), "csrfToken": csrf_token},
        headers=headers,
        timeout=25,
    )
    post_resp.raise_for_status()
    login_json = post_resp.json()
    if not login_json.get("redirectUrl"):
        raise RuntimeError(f"사이버캠퍼스 로그인 실패: {login_json.get('message', '알 수 없는 오류')}")

    dash_resp = session.get(urljoin(base_url, login_json["redirectUrl"]), timeout=20, allow_redirects=True)
    m_csrf2 = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', dash_resp.text, re.IGNORECASE)
    if m_csrf2:
        csrf_token = m_csrf2.group(1)

    print(f"[INFO] 사이버캠퍼스 로그인 성공: {dash_resp.url}")
    return session, csrf_token


def find_course_code(session: requests.Session, base_url: str, csrf: str, target_course: str) -> Optional[str]:
    """수강 과목 목록에서 target_course(예: '명작의 탄생')에 해당하는 crsCreCd를 찾습니다."""
    target_norm = normalize_course_name(target_course)
    target_compact = re.sub(r"\s+", "", target_course).lower()

    for endpoint in ("/crs/creCrsHome/creMypageList", "/crs/creCrsHome/userCreCrsList", "/crs/creCrsHome/classRoomCrsCreList"):
        try:
            r = session.post(
                urljoin(base_url, endpoint),
                data={"csrfToken": csrf},
                headers={"X-CSRF-TOKEN": csrf, "X-Requested-With": "XMLHttpRequest"},
                timeout=20,
            )
            if not r.ok:
                continue
            body = r.text.strip()

            # 1) JSON 형태인 경우
            if body.startswith(("{", "[")):
                jdata = json.loads(body)
                found: List[str] = []

                def _walk(obj: Any) -> None:
                    if isinstance(obj, dict):
                        cd = obj.get("crsCreCd")
                        if cd and isinstance(cd, str):
                            for k, v in obj.items():
                                if isinstance(v, str) and k != "crsCreCd":
                                    if normalize_course_name(v) == target_norm or target_compact in re.sub(r"\s+", "", v).lower():
                                        if cd not in found:
                                            found.append(cd)
                        for v in obj.values():
                            _walk(v)
                    elif isinstance(obj, list):
                        for it in obj:
                            _walk(it)

                _walk(jdata)
                if found:
                    return found[0]

            # 2) HTML 형태인 경우: 과목명 위치에서 가장 가까운 강의코드(crsCreCd) 매칭
            candidates: List[Tuple[int, str, str]] = []
            for m_name in re.finditer(re.escape(target_course), body):
                win_start = max(0, m_name.start() - 400)
                win_end = min(len(body), m_name.end() + 400)
                win = body[win_start:win_end]
                name_pos = m_name.start() - win_start
                for m_cd in re.finditer(
                    r'(?:crsCreCd=|crsCreCd["\']?\s*[:=]\s*["\']|moveCreCrs\w*\(\s*["\']|classRoomMain\(\s*["\']|moveClassRoomMain\([^,]+,\s*["\'])([A-Za-z0-9_-]{8,35})',
                    win,
                    re.IGNORECASE,
                ):
                    cd = m_cd.group(1)
                    if cd.lower() in ("undefined", "null", "crscrecd", "cremypagelist", "lecactmypage"):
                        continue
                    dist = abs(m_cd.start() - name_pos)
                    ctx_clean = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", win[max(0, name_pos - 40) : min(len(win), name_pos + 60)])).strip()
                    candidates.append((dist, cd, ctx_clean))
            if candidates:
                candidates.sort(key=lambda x: x[0])
                best_dist, best_cd, best_ctx = candidates[0]
                print(f"[INFO] '{target_course}' 강의코드 발견 ({endpoint}, 거리={best_dist}, 문맥='{best_ctx}'): {best_cd}")
                return best_cd
            elif target_course in body:
                idx = body.find(target_course)
                snip = re.sub(r"\s+", " ", body[max(0, idx - 500) : min(len(body), idx + 500)])
                print(f"[DEBUG] '{target_course}' 주변 HTML ({endpoint}): {snip}")
        except Exception as e:
            print(f"[WARN] {endpoint} 조회 실패: {e}")

    return None


def parse_week_number(text: str) -> Optional[int]:
    """문자열에서 주차 숫자(예: '9주차', '10주', 'Week 11')를 추출합니다."""
    if not text:
        return None
    m = re.search(r"(\d{1,2})\s*(?:주차|주|차시|강)\b", text)
    if m:
        return int(m.group(1))
    m2 = re.search(r"week\s*(\d{1,2})", text, re.IGNORECASE)
    if m2:
        return int(m2.group(1))
    return None


def extract_media_urls_from_text(raw_text: str, base_url: str) -> List[str]:
    """HTML/JS/JSON 텍스트에서 영상 URL(mp4, m3u8, YouTube, Vimeo, iframe/video 등)을 추출합니다."""
    urls: List[str] = []
    patterns = [
        r'https?://[^\s"\'<>\\]+\.(?:mp4|m3u8|webm|mov)(?:\?[^\s"\'<>\\]*)?',
        r'["\'](/[^\s"\'<>\\]+\.(?:mp4|m3u8|webm|mov)(?:\?[^\s"\'<>\\]*)?)["\']',
        r'https?://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/|player\.vimeo\.com/video/)[^\s"\'<>\\]+',
        r'<(?:iframe|video|source)[^>]+src=["\']([^"\']+)["\']',
    ]
    for pat in patterns:
        for m in re.finditer(pat, raw_text, re.IGNORECASE):
            val = m.group(1) if m.lastindex else m.group(0)
            if val.endswith((".js", ".css", ".html", ".jsp", ".png", ".jpg", ".svg")):
                continue
            full = urljoin(base_url, val)
            if full not in urls:
                urls.append(full)
    return urls


def collect_course_lesson_videos(
    session: requests.Session,
    base_url: str,
    csrf: str,
    crs_cre_cd: str,
    start_week: int = 9,
) -> List[Dict[str, str]]:
    """해당 강의실의 학습목차/강의 페이지에서 start_week 주차 이상 영상 URL을 수집합니다."""
    headers = {"X-CSRF-TOKEN": csrf, "X-Requested-With": "XMLHttpRequest"}
    seed_urls = [
        f"{base_url}/lesson/lessonLect/Form/lessonListForm?crsCreCd={crs_cre_cd}",
        f"{base_url}/lesson/lessonLect/Form/mainLesson?crsCreCd={crs_cre_cd}",
        f"{base_url}/crs/creCrsLect/Form/classRoomMainForm?crsCreCd={crs_cre_cd}",
    ]

    exclude_kw = ("openlist", "enrlaplc", "scorelect", "classRoomCrsCreList".lower())
    discovered_api_urls: List[str] = []
    lesson_pages: List[Tuple[str, str]] = []
    visited = set()

    for u in seed_urls:
        try:
            r = session.get(u, headers={"X-CSRF-TOKEN": csrf}, timeout=20)
            if not r.ok:
                continue
            visited.add(u)
            lesson_pages.append((u, r.text))
            for m in re.finditer(r'["\'](/(?:lesson|cnts|vod|media)[A-Za-z0-9_./?=&-]+)["\']', r.text):
                p = m.group(1)
                if p.endswith((".js", ".css", ".png", ".jpg", ".svg")) or any(ex in p.lower() for ex in exclude_kw):
                    continue
                full = urljoin(base_url, p)
                if full not in visited and full not in discovered_api_urls:
                    discovered_api_urls.append(full)
        except Exception as e:
            print(f"[WARN] 강의실 페이지({u}) 조회 실패: {e}")

    print(f"[INFO] 발견된 강의/콘텐츠 API {len(discovered_api_urls)}개 조회 중...")
    api_summary = []
    api_queue = list(discovered_api_urls)
    while api_queue and len(api_summary) < 55:
        api_u = api_queue.pop(0)
        if api_u in visited or any(ex in api_u.lower() for ex in exclude_kw):
            continue
        visited.add(api_u)
        try:
            r = session.post(api_u, data={"crsCreCd": crs_cre_cd, "csrfToken": csrf}, headers=headers, timeout=20)
            if not r.ok or not r.text.strip():
                r = session.get(api_u, headers={"X-CSRF-TOKEN": csrf}, timeout=20)
            if r.ok and r.text.strip():
                lesson_pages.append((r.url, r.text))
                api_summary.append(f"{api_u.replace(base_url, '')}({len(r.text)}자)")
                if not r.text.strip().startswith(("{", "[")):
                    for m2 in re.finditer(r'["\'](/(?:lesson|cnts|vod|media)[A-Za-z0-9_./?=&-]+)["\']', r.text):
                        p2 = m2.group(1)
                        if p2.endswith((".js", ".css", ".png", ".jpg", ".svg")) or any(ex in p2.lower() for ex in exclude_kw):
                            continue
                        u2 = urljoin(base_url, p2)
                        if u2 not in visited and u2 not in api_queue:
                            api_queue.append(u2)
        except Exception:
            pass
    if api_summary:
        print("[INFO] 응답 API 요약: " + ", ".join(api_summary[:20]))

    # 진단: lessonList 및 플레이어 호출 패턴 확인
    for p_url, p_body in lesson_pages:
        if "lessonList" in p_url and not p_url.endswith("Form"):
            s_body = p_body.strip()
            if s_body.startswith(("{", "[")):
                try:
                    jd = json.loads(s_body)
                    if isinstance(jd, dict):
                        print(f"[DEBUG] {p_url.replace(base_url, '')} JSON keys: {list(jd.keys())[:15]}")
                        for k, v in jd.items():
                            if isinstance(v, list) and v and isinstance(v[0], dict):
                                print(f"[DEBUG]   {k}[0] keys: {list(v[0].keys())[:20]}")
                    elif isinstance(jd, list) and jd and isinstance(jd[0], dict):
                        print(f"[DEBUG] {p_url.replace(base_url, '')} list[0] keys: {list(jd[0].keys())[:20]}")
                except Exception:
                    pass
            else:
                print(f"[DEBUG] {p_url.replace(base_url, '')} HTML head: {re.sub(r'\\s+', ' ', s_body[:300])}")

    js_hints = []
    for p_url, p_body in lesson_pages:
        for m_js in re.finditer(
            r'([^\n]{0,40}(?:lessonCnts|viewLesson|playVod|openCnts|kollus|xinics|vodUrl|mediaUrl|cntsUrl|lessonView|lessonPop|videoPlay)[^\n]{0,80})',
            p_body,
            re.IGNORECASE,
        ):
            snip = re.sub(r'\s+', ' ', m_js.group(1)).strip()
            if snip not in js_hints:
                js_hints.append(snip)
            if len(js_hints) >= 15:
                break
        if len(js_hints) >= 15:
            break
    if js_hints:
        print("[DEBUG] 플레이어/콘텐츠 단서:\n  " + "\n  ".join(js_hints))

    # 주차별 항목 및 플레이어/뷰어 URL 탐색
    video_items: List[Dict[str, str]] = []
    seen_media = set()

    # 1) JSON/HTML 내에서 직접 미디어 URL + 주차 매칭
    for page_url, body in lesson_pages:
        direct_media = extract_media_urls_from_text(body, base_url)
        for m_url in direct_media:
            if m_url in seen_media:
                continue
            seen_media.add(m_url)
            idx = body.find(m_url.split("?")[0].split("/")[-1])
            ctx_snip = body[max(0, idx - 300) : min(len(body), idx + 300)] if idx >= 0 else ""
            wk = parse_week_number(ctx_snip)
            if wk is not None and wk < start_week:
                continue
            label = f"{wk}주차_강의" if wk else f"강의영상_{len(video_items) + 1}"
            video_items.append({"week": str(wk or ""), "title": label, "url": m_url})

        # 2) 동영상 플레이어 팝업/열기 엔드포인트(lessonCnts, viewLesson, play 등) 탐색
        for m_play in re.finditer(
            r'["\'](/(?:lesson|cnts|vod|media)[A-Za-z0-9_./?=&-]*(?:view|play|pop|cnts|study|form)[A-Za-z0-9_./?=&-]*)["\']',
            body,
            re.IGNORECASE,
        ):
            play_path = m_play.group(1)
            play_u = urljoin(base_url, play_path)
            if play_u in visited:
                continue
            visited.add(play_u)
            try:
                pr = session.post(play_u, data={"crsCreCd": crs_cre_cd, "csrfToken": csrf}, headers=headers, timeout=15)
                if pr.ok and pr.text:
                    for m_url in extract_media_urls_from_text(pr.text, base_url):
                        if m_url not in seen_media:
                            seen_media.add(m_url)
                            wk = parse_week_number(pr.text)
                            if wk is not None and wk < start_week:
                                continue
                            video_items.append({
                                "week": str(wk or ""),
                                "title": f"{wk}주차_강의" if wk else f"강의영상_{len(video_items) + 1}",
                                "url": m_url,
                            })
            except Exception:
                pass

    # 3) JSON 응답에서 lessonScheduleOrder / lessonCntsId 기반 플레이어 호출 (Kosin LMS 표준)
    for _, body in lesson_pages:
        if not body.strip().startswith(("{", "[")):
            continue
        try:
            jdata = json.loads(body)
        except Exception:
            continue

        def _walk_lessons(obj: Any) -> None:
            if isinstance(obj, dict):
                wk_raw = obj.get("lessonScheduleOrder") or obj.get("week") or obj.get("lessonScheduleNm") or ""
                wk = None
                if isinstance(wk_raw, int):
                    wk = wk_raw
                elif isinstance(wk_raw, str):
                    wk = int(wk_raw) if wk_raw.isdigit() else parse_week_number(wk_raw)

                title = str(obj.get("lessonCntsNm") or obj.get("lessonScheduleNm") or obj.get("title") or "").strip()
                cnts_id = obj.get("lessonCntsId") or obj.get("cntsId") or ""
                if (wk is None or wk >= start_week) and (cnts_id or obj.get("prgrVideoCnt") or obj.get("lessonCntsUrl")):
                    # 직접 URL 필드가 있으면 우선 사용
                    for k, v in obj.items():
                        if isinstance(v, str) and ("http" in v or ".mp4" in v or ".m3u8" in v):
                            for m_url in extract_media_urls_from_text(v, base_url):
                                if m_url not in seen_media:
                                    seen_media.add(m_url)
                                    video_items.append({"week": str(wk or ""), "title": title or f"{wk}주차", "url": m_url})
                    if cnts_id:
                        for p_ep in (
                            f"/lesson/lessonLect/Form/lessonView?crsCreCd={crs_cre_cd}&lessonCntsId={cnts_id}",
                            f"/lesson/lessonCnts/viewLessonCnts?crsCreCd={crs_cre_cd}&lessonCntsId={cnts_id}",
                        ):
                            try:
                                pr = session.get(urljoin(base_url, p_ep), timeout=15)
                                if pr.ok:
                                    for m_url in extract_media_urls_from_text(pr.text, base_url):
                                        if m_url not in seen_media:
                                            seen_media.add(m_url)
                                            video_items.append({"week": str(wk or ""), "title": title or f"{wk}주차", "url": m_url})
                            except Exception:
                                pass
                for v in obj.values():
                    _walk_lessons(v)
            elif isinstance(obj, list):
                for it in obj:
                    _walk_lessons(it)

        _walk_lessons(jdata)

    # 4) HTML lessonList에서 moveLessonCntsView(lessonScheduleId, lessonCntsId) / LESN_ ID 추출 후 creLessonCntsView 호출
    seen_cnts_pairs = set()
    cnts_targets: List[Tuple[str, str, Optional[int], str]] = []
    for p_url, p_body in lesson_pages:
        for m in re.finditer(
            r"moveLessonCntsView\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]",
            p_body,
        ):
            sched_id, cnts_id = m.group(1).strip(), m.group(2).strip()
            if (sched_id, cnts_id) in seen_cnts_pairs or not cnts_id:
                continue
            seen_cnts_pairs.add((sched_id, cnts_id))
            wk_matches = re.findall(r"(\d{1,2})\s*주차", p_body[:m.start()])
            wk = int(wk_matches[-1]) if wk_matches else parse_week_number(p_body[max(0, m.start() - 1500) : min(len(p_body), m.end() + 400)])
            title_m = re.search(r'>\s*([^<]{3,60})\s*</a>', p_body[max(0, m.start() - 200) : m.end() + 200])
            title = re.sub(r'\s+', ' ', title_m.group(1)).strip() if title_m else ""
            cnts_targets.append((sched_id, cnts_id, wk, title))

    wk9_targets = [t for t in cnts_targets if t[2] is None or t[2] >= start_week]
    print(f"[INFO] HTML 내 moveLessonCntsView 대상 전체 {len(cnts_targets)}건 중 {start_week}주차~ 대상 {len(wk9_targets)}건")
    if not cnts_targets:
        for p_url, p_body in lesson_pages:
            if p_url.endswith("/lesson/lessonLect/lessonList"):
                m9 = re.search(r"9\s*주차", p_body)
                if m9:
                    snip9 = re.sub(r"\s+", " ", p_body[max(0, m9.start() - 100) : min(len(p_body), m9.start() + 1200)])
                    print(f"[DEBUG] lessonList 9주차 HTML: {snip9}")
                else:
                    secs = re.findall(r"<section[^>]*>(.*?)</section>", p_body, re.DOTALL)
                    print(f"[DEBUG] lessonList sections({len(secs)}): {[re.sub(r'\\s+', ' ', s).strip() for s in secs[:15]]}")
                break

    import uuid
    player_debug_logged = False
    for sched_id, cnts_id, wk, title in wk9_targets:
        for ep in ("/lesson/lessonLect/Form/mainLesson", "/lesson/lessonOpen/Form/mainLesson"):
            full_ep = urljoin(base_url, ep)
            payload = {
                "crsCreCd": crs_cre_cd,
                "lessonScheduleId": sched_id,
                "lessonCntsId": cnts_id,
                "watchingSessionId": str(uuid.uuid4()),
                "csrfToken": csrf,
            }
            try:
                pr = session.post(full_ep, data=payload, headers=headers, timeout=20)
                if not pr.ok or not pr.text.strip():
                    continue
                found = extract_media_urls_from_text(pr.text, base_url)
                if not found:
                    # DocZoomShareHub / CMS 뷰어 URL (예: const cntsUrl = "https://cms.kosin.ac.kr/DocZoomShareHub/ContentViewer/...")
                    cms_urls = re.findall(
                        r'https?://cms\.kosin\.ac\.kr/[^\s"\'<>\\]+',
                        pr.text,
                    )
                    for cu in cms_urls:
                        try:
                            vr = session.get(cu, headers={"Referer": base_url + "/"}, timeout=20)
                            if vr.ok and vr.text:
                                v_found = extract_media_urls_from_text(vr.text, cu)
                                if v_found:
                                    found.extend(v_found)
                                elif not player_debug_logged:
                                    player_debug_logged = True
                                    v_snips = []
                                    for m_v in re.finditer(
                                        r'([^\n]{0,60}(?:mp4|m3u8|youtube|youtu\.be|vimeo|<video|<source|stream|media|manifest|contentUrl|fileUrl|videoUrl|hls|dash|drm|widevine)[^\n]{0,140})',
                                        vr.text,
                                        re.IGNORECASE,
                                    ):
                                        s = re.sub(r"\s+", " ", m_v.group(1)).strip()
                                        if s not in v_snips:
                                            v_snips.append(s)
                                        if len(v_snips) >= 15:
                                            break
                                    print(f"[DEBUG] DocZoomViewer({cu}, status={vr.status_code}, len={len(vr.text)}) 단서:\n  " + "\n  ".join(v_snips))
                                    if not v_snips:
                                        print("[DEBUG] DocZoomViewer head: " + re.sub(r"\s+", " ", vr.text[:800]))
                            elif not player_debug_logged:
                                player_debug_logged = True
                                print(f"[DEBUG] DocZoomViewer({cu}) status={vr.status_code} len={len(vr.text)}")
                        except Exception as e:
                            if not player_debug_logged:
                                player_debug_logged = True
                                print(f"[DEBUG] DocZoomViewer({cu}) err={e}")
                if found:
                    for m_url in found:
                        if m_url not in seen_media:
                            seen_media.add(m_url)
                            lbl = title or (f"{wk}주차_강의" if wk else f"강의영상_{len(video_items) + 1}")
                            video_items.append({"week": str(wk or ""), "title": lbl, "url": m_url})
                    break
                elif not player_debug_logged:
                    player_debug_logged = True
                    print(f"[DEBUG] mainLesson(wk={wk}, cnts={cnts_id}, ep={ep}, status={pr.status_code}, url={pr.url}, len={len(pr.text)}) cms_urls={cms_urls}")
                    try:
                        test_cu = "https://cms.kosin.ac.kr/DocZoomShareHub/ContentViewer/102001_mc7vlfl6oz5ekbd7?playeronly=true"
                        vr = session.get(test_cu, headers={"Referer": base_url + "/"}, timeout=20)
                        v_snips = [
                            re.sub(r"\s+", " ", m_v.group(1)).strip()
                            for m_v in re.finditer(
                                r'([^\n]{0,60}(?:mp4|m3u8|youtube|youtu\.be|vimeo|<video|<source|stream|media|manifest|contentUrl|fileUrl|videoUrl|hls|dash|drm|widevine)[^\n]{0,140})',
                                vr.text,
                                re.IGNORECASE,
                            )
                        ][:15]
                        print(f"[DEBUG] DocZoomTest(status={vr.status_code}, len={len(vr.text)}) 단서:\n  " + "\n  ".join(v_snips))
                        if not v_snips:
                            print("[DEBUG] DocZoomTest head: " + re.sub(r"\s+", " ", vr.text[:800]))
                    except Exception as e:
                        print(f"[DEBUG] DocZoomTest err={e}")
            except Exception:
                pass

    return video_items


def download_video_file(session: requests.Session, item: Dict[str, str], out_dir: Path, idx: int) -> Optional[Path]:
    """영상 URL을 로컬 파일로 다운로드합니다 (직접 MP4 또는 yt-dlp/ffmpeg 폴백)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_title = re.sub(r'[\\/*?:"<>|]', "_", item["title"]).strip() or f"video_{idx}"
    prefix = f"{int(item['week']):02d}주차_" if str(item.get("week", "")).isdigit() else f"{idx:02d}_"
    if safe_title.startswith(prefix[:3]):
        base_name = safe_title
    else:
        base_name = f"{prefix}{safe_title}"

    url = item["url"]
    if ".mp4" in url.lower() and "youtube" not in url.lower():
        out_path = out_dir / f"{base_name}.mp4"
        print(f"[INFO] MP4 직접 다운로드: {out_path.name}")
        with session.get(url, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
        return out_path

    # HLS(.m3u8) / YouTube / Vimeo 등은 yt-dlp로 다운로드 (쿠키 전달)
    out_tmpl = str(out_dir / f"{base_name}.%(ext)s")
    cookie_header = "; ".join(f"{k}={v}" for k, v in session.cookies.get_dict().items())
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--add-header", f"Cookie: {cookie_header}",
        "--add-header", f"Referer: {DEFAULT_LMS_BASE_URL}/",
        "-o", out_tmpl,
        url,
    ]
    print(f"[INFO] yt-dlp 다운로드 시도: {base_name} ({url[:60]}...)")
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode == 0:
        matches = list(out_dir.glob(f"{base_name}.*"))
        if matches:
            return matches[0]
    print(f"[WARN] 다운로드 실패 ({base_name}): {res.stderr[:250]}")
    return None


def main() -> None:
    base_url = (os.environ.get("LMS_BASE_URL", "").strip() or DEFAULT_LMS_BASE_URL).rstrip("/")
    user_id = os.environ.get("LMS_USER_ID", "").strip()
    user_pw = os.environ.get("LMS_USER_PW", "").strip()
    target_course = os.environ.get("TARGET_COURSE_NAME", "명작의 탄생").strip()
    start_week = int(os.environ.get("START_WEEK", "9") or "9")
    out_dir = Path(os.environ.get("DOWNLOAD_DIR", str(ROOT_DIR / "downloads" / target_course)))

    if not user_id or not user_pw:
        print("[ERROR] LMS_USER_ID 및 LMS_USER_PW 환경변수가 필요합니다.")
        sys.exit(1)

    session, csrf = login_kosin_lms(base_url, user_id, user_pw)
    crs_cre_cd = find_course_code(session, base_url, csrf, target_course)
    if not crs_cre_cd:
        print(f"[ERROR] '{target_course}' 과목의 강의실 코드(crsCreCd)를 찾지 못했습니다.")
        sys.exit(1)

    videos = collect_course_lesson_videos(session, base_url, csrf, crs_cre_cd, start_week=start_week)
    print(f"[INFO] '{target_course}' ({start_week}주차~) 영상 후보 {len(videos)}개 발견")

    if not videos:
        print("[WARN] 다운로드 가능한 직접 영상 URL을 찾지 못했습니다 (전용 보안 플레이어/DRM 여부 확인 필요).")
        return

    downloaded: List[Path] = []
    for idx, item in enumerate(videos, 1):
        try:
            p = download_video_file(session, item, out_dir, idx)
            if p and p.exists():
                downloaded.append(p)
                print(f"[SUCCESS] 저장 완료: {p.name} ({p.stat().st_size / (1024*1024):.1f} MB)")
        except Exception as e:
            print(f"[WARN] 영상 다운로드 오류 ({item['title']}): {e}")

    print(f"\n[RESULT] 총 {len(downloaded)}/{len(videos)}개 영상 다운로드 완료 → {out_dir}")


if __name__ == "__main__":
    main()
