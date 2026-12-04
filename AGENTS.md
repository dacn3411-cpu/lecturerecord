# AGENTS.md — lecturerecord 작업 가이드 (AI 에이전트 · 사람 공통)

이 파일은 Claude Code, 안티그래비티 등 코드를 고치는 모든 에이전트가 가장 먼저 읽어야 할 문서입니다.
설치 방법과 사용자용 안내는 `README.md`에 있고, 여기에는 **코드를 고칠 때 알아야 할 구조·규칙·주의점**만 적습니다.

> ⚠️ 이 저장소의 `main`은 GitHub Actions가 **15분마다 그대로 실행**하고, 봇이 **15분마다 `main`에 직접 커밋**합니다.
> `main`에 깨진 코드가 올라가면 매 실행이 실패하고 실패 메일이 옵니다. 아래 규칙을 반드시 지키세요.

---

## 1. 프로젝트 한 줄 설명

갤럭시 강의 녹음을 Gemini 2.5 Flash로 분석해 **강의 노트(markdown)** 를 만들고, **Notion**에 정리하고, **캘린더(.ics, Google Calendar)** 에 과제·시험 마감을 등록합니다. 과목별 질의응답 기능도 있습니다.

## 1-1. 저장소 두 개 (2026-12 부터)

- **`lecturerecord` (공개)**: 코드만. GitHub Pages·Actions 가 여기서 돕니다.
- **`lecturerecord-data` (비공개)**: `recordings/`, `notes/`, `transcripts/`, `docs/data/`, `docs/calendar.ics`, `logs/`. 봇이 여기에 커밋합니다.
- Actions 는 `scripts/ci/data_repo.sh setup` 으로 비공개 저장소를 `_data/` 에 받고, 위 폴더를 코드 저장소의 같은 경로에 **bind mount** 합니다. 그래서 스크립트는 예전 경로(`notes/…`, `docs/data/…`)를 그대로 씁니다. 스크립트의 중간 커밋은 `DATA_REPO_DIR` 에서 실행합니다.
- 공개 저장소의 Actions 로그와 워크플로 `env:` 값은 **누구나 봅니다**. 그래서
  - 스크립트 출력은 `data_repo.sh run <이름> -- …` 로 비공개 저장소 `logs/<이름>/` 에만 남기고 공개 로그엔 개수 요약만 찍습니다.
  - 입력값·카톡 payload 는 `env:` 에 넣지 말고 `scripts/ci/event_env.py NAME=inputs.x -- 명령` 으로 이벤트 파일에서 읽습니다. 비밀값(`secrets.*`)은 `env:` 에 넣어도 가려집니다.
- 사이트는 데이터를 Cloudflare 관문(`worker/drive-proxy.js`)에서 공용 비밀번호 로그인 후 받습니다. `docs/js/gateway.js` 가 `fetch` 를 감싸 `data/…`·`raw.githubusercontent.com/…/lecturerecord/main/…` 요청을 관문 `/repo/<경로>` 로 바꿉니다.

## 2. 처리 흐름

```
녹음 업로드 (PWA 업로더 / MacroDroid / Google Drive 공유 폴더)
  → recordings/<과목>/<날짜_파일명>.m4a
  → [GitHub Actions 15분 주기] scripts/process_recordings.py
      1. Drive 동기화 (서비스 계정 API → 실패 시 공개 링크 모드로 폴백)
      2. 미처리 파일 찾기 (sha256 해시 기준, processed_hashes)
      3. Gemini 오디오 분석 → 과목명·요약·상세 필기·시험 강조·할 일·마감일
      4. notes/<과목>/<날짜_강의명>.md 저장
      5. Notion 페이지 생성 + 할 일 등록
      6. Google Calendar 등록 (설정된 경우)
      7. 원본을 recordings/processed/<과목>/ 로 이동
      8. docs/data/lectures.json 상태 저장, docs/calendar.ics 재생성
      9. 3개마다 중간 커밋·push, 마지막에 최종 커밋·push
```

## 3. 디렉터리와 역할

| 경로 | 역할 | 누가 바꾸나 |
| --- | --- | --- |
| `scripts/process_recordings.py` | 메인 파이프라인(약 2,000줄). Drive·Gemini·Notion·캘린더·상태 저장 전부 | 사람·에이전트 |
| `scripts/taskboard_sync.py` | 만료 할 일 자동 삭제(웹/캘린더/노션 TASKBOARD/강의 페이지 to_do) & 하루치 전사본 완료 자동 처리 | 사람·에이전트 |
| `scripts/sync_sources.py` | 카카오톡 단톡방·고신대 사이버캠퍼스 통합 태스크 동기화 엔진 | 사람·에이전트 |
| `scripts/generate_transcripts.py` | Google Drive 녹음 일괄 전체 전사 배치 스크립트 | 사람·에이전트 |
| `scripts/pdf_index.py` | Drive 강의자료(PDF·zip) 목록을 `docs/data/pdfs.json`에 갱신. PDF 원본은 커밋하지 않음 | 사람·에이전트 |
| `scripts/pdf_study.py` | 강의자료 PDF와 전사본을 Gemini로 대조해 쪽별 '교수님 설명·녹음 시각·부가설명'을 `docs/data/pdfnotes/<id>.json`에 저장 | 사람·에이전트 |
| `scripts/book_study.py` | 교재(책) PDF와 강의 연결. 녹음에서 말한 책 쪽수·슬라이드에 적힌 쪽수·책 본문을 대조해 `docs/data/booknotes/<id>.json`에 저장. 책 본문은 커밋하지 않음 | 사람·에이전트 |
| `scripts/query_audio.py` | 특정 Drive 녹음에 대해 질문하고 답을 받는 수동 기능 | 사람·에이전트 |
| `worker/drive-proxy.js` | Cloudflare Worker 관문. 공용 비밀번호 로그인(`POST /login`) → 30일 토큰, 비공개 저장소 읽기(`/repo/<경로>`, 데이터 폴더만), 캘린더 비밀 주소(`/calendar/<토큰>.ics`), Drive 파일 중계(`/file/<id>`, 앱 목록에 있는 id만). 비밀값 `SITE_PASSWORD`·`GITHUB_TOKEN` 은 Cloudflare 에만. `worker/` 변경이 main에 올라가면 자동 배포(`worker/README.md`) | 사람·에이전트 |
| `docs/js/gateway.js` | 사이트 로그인 화면 + 데이터 요청을 관문으로 바꾸는 `fetch` 감싸기. 다른 스크립트보다 먼저 불러야 함 | 사람·에이전트 |
| `scripts/ci/data_repo.sh` | Actions 에서 비공개 데이터 저장소 연결(setup)·로그 숨긴 실행(run)·커밋(commit) | 사람·에이전트 |
| `scripts/ci/event_env.py` | Actions 이벤트 입력을 공개 로그에 안 찍히게 환경변수로 넘김 | 사람·에이전트 |
| `scripts/setup_notion_databases.py` | Notion DB를 처음 만들 때 한 번 실행하는 스크립트 | 사람 |
| `.github/workflows/analyze_lecture.yml` | 15분 주기 + 수동 실행(업로더가 업로드 직후 실행 요청). 메인 파이프라인 | 사람 |
| `.github/workflows/sync_sources.yml` | 30분 주기 + `repository_dispatch` 즉시 실행. 카톡·사이버캠퍼스 태스크 동기화 | 사람 |
| `.github/workflows/generate_transcripts.yml` | 수동 실행(`workflow_dispatch`)으로 전체 전사본 일괄 생성 | 사람 |
| `.github/workflows/query_audio.yml` | 수동 실행(`workflow_dispatch`)으로 녹음 질의응답 | 사람 |
| `.github/workflows/test.yml` | `scripts/`나 `tests/`가 바뀌면 smoke 테스트 실행 | 사람 |
| `tests/test_smoke.py` | 정규식 컴파일, 날짜 파싱, 한글 파일명, 카톡/사이버캠퍼스 파싱, 태스크 보드·전사본 완료 테스트 | 사람·에이전트 |
| `notes/<과목>/` | (비공개 저장소) 분석된 강의 노트. 봇이 자동으로 만듦 | **봇** (직접 고치지 않기) |
| `transcripts/<과목>/` | (비공개 저장소) 강의 전체 원문 전사본. 봇이 자동으로 만듦 | **봇** (직접 고치지 않기) |
| `docs/` | GitHub Pages 통합 태스크보드·카톡/사이버캠퍼스 연동·업로더(`index.html`, `app.js`, `index.css`) | 사람 |
| `docs/data/lectures.json` | (비공개 저장소) 처리 상태(해시, 강의 목록, 통합 태스크, 완료된 전사본 날짜). **봇이 관리** | **봇** (손으로 고치지 않기) |
| `docs/calendar.ics` | (비공개 저장소) 삼성 캘린더 구독용 통합 피드(강의·카톡·사이버캠퍼스). 스크립트가 재생성 | **봇** |
| `recordings/` | (비공개 저장소) 처리 대기 녹음. **원본 음성은 git에 올리지 않음** | 사용자 업로드 |
| `recordings/processed/` | 처리 완료된 원본 | 봇 |

## 4. 환경변수 (값은 절대 적거나 커밋하지 말 것)

| 이름 | 필수 | 사용처 | 없을 때 |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | 필수 | 분석·질의응답·카톡/사이버캠퍼스 추출 | 분석 불가. 파일별로 실패 기록 |
| `NOTION_TOKEN` | 권장 | Notion 동기화·TASKBOARD 정리 | Notion 단계 건너뜀 |
| `NOTION_PARENT_PAGE_ID` | 권장 | 노트를 쌓을 부모 페이지 | 기본값 사용 |
| `NOTION_LECTURE_DB_ID` | 선택 | 강의 DB 지정 | 부모 페이지에 생성 |
| `NOTION_TASK_DB_ID` | 선택 | 할 일 DB 지정 | 노션 `TASKBOARD`/통합 태스크보드 자동 탐색 |
| `NOTION_TASKBOARD_PAGE_ID` | 선택 | 노션 `TASKBOARD` 페이지 ID 직접 지정 | `TASKBOARD` 제목으로 자동 탐색 |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 선택 | Drive API·Calendar API | 공개 링크 모드로 Drive 동기화 |
| `GOOGLE_CALENDAR_ID` | 선택 | Google Calendar 등록 | 등록 건너뜀 |
| `GOOGLE_DRIVE_FOLDER_ID` | 권장 | Drive 공유 폴더 ID (내부 `kakao/` 폴더도 스캔). 링크만 알면 녹음을 받을 수 있어 코드에 두지 않음 | Drive 동기화 건너뜀 |
| `GOOGLE_DRIVE_PDF_FOLDER_ID` | 권장 | 강의자료 PDF·zip을 모아 둔 Drive 폴더 ID (링크 공유 필요). 코드에 두지 않음 | 강의자료 목록 갱신 건너뜀 |
| `PDF_EXCLUDE_KEYWORDS` | 선택 | 목록·분석에서 뺄 강의자료 이름 키워드(쉼표 구분). `정신작업치료사례`는 코드에 기본 제외 | 기본 제외만 적용 |
| `BOOK_STUDY_MAX` / `BOOK_STUDY_FORCE` / `BOOK_STUDY_LECTURE` | 선택 | 교재 연결: 한 번에 처리할 강의 수(기본 2)·다시 만들기·특정 강의만 | 기본값 사용 |
| `DATA_REPO_TOKEN` | 필수 | Actions 가 비공개 데이터 저장소를 받고 커밋 (`lecturerecord-data` Contents 읽기·쓰기) | 모든 워크플로 실패 |
| `SLACK_WEBHOOK_URL` | 선택 | 완료·오류·일일 전사본 처리 Slack 알림 | 알림 건너뜀 |
| `KAKAO_ALLOWED_ROOMS` | 선택 | 허용할 카톡 단톡방 키워드(쉼표 구분) | 전송된 모든 방 허용 |
| `LMS_BASE_URL` | 선택 | 사이버캠퍼스 URL | `https://lms.kosin.ac.kr` 기본 사용 |
| `LMS_ICAL_URL` | 선택 | 사이버캠퍼스 iCal(.ics) 구독 링크 | 로그인/북마클릿 모드 사용 |
| `LMS_USER_ID` / `LMS_USER_PW` | 선택 | 사이버캠퍼스 자동 로그인 학번·비밀번호 | 자동 로그인 건너뜀 (북마클릿 사용 가능) |
| `LMS_SESSION_COOKIE` | 선택 | 2차 인증 환경용 사이버캠퍼스 세션 쿠키 | 건너뜀 |
| `TARGET_FILE_PATH` | 선택 | 특정 파일 하나만 처리 | 미처리 파일 전체 처리 |
| `OVERRIDE_COURSE_NAME` | 선택 | 과목명 강제 지정 | Gemini가 자동 분류 |
| `TARGET_TRANSCRIPT_DATE` | 선택 | 특정 날짜(`YYYY-MM-DD`) 하루치 전사본 완료 처리 강제 실행 | 자동 감지 |
| `FORCE_TASK_CLEANUP` | 선택 | `true` 시 노션 강의 페이지 만료 `to_do` 전체 정리 강제 실행 | 하루 1회 자동 실행 |
| `DRIVE_TARGETS` | query 전용 | `query_audio.yml` 입력. `drive_id:label` 쉼표 구분 | — |
| `AUDIO_QUESTION` | query 전용 | `query_audio.yml` 입력. Gemini에게 물을 질문 | — |

환경변수는 로컬에서는 셸에 설정하고, GitHub에서는 **Settings → Secrets and variables → Actions**에 등록합니다.

## 5. 실행 방법

- **설치**: `pip install -r requirements.txt`
- **테스트**: `python -m unittest discover -s tests -v`
- **로컬 전체 실행**: 필요한 환경변수를 설정한 뒤 `python scripts/process_recordings.py`
- **특정 파일만 처리**: `TARGET_FILE_PATH=recordings/과목/파일.m4a python scripts/process_recordings.py`
- **과목 강제 지정**: `OVERRIDE_COURSE_NAME=과목명`
- **GitHub에서 수동 실행**: Actions → `Analyze Lecture Recording` → Run workflow (파일 경로와 과목명을 입력할 수 있음)
- **녹음 질의응답**: Actions → `Query Specific Lecture Audio` → Run workflow (`drive_targets`, `question` 입력)
- 봇 실행 결과는 비공개 저장소 `main` 의 `Auto-save progress` 커밋과 `logs/` 로 확인합니다. 공개 Actions 로그에는 요약만 있습니다.
- 로컬에서 스크립트를 돌리려면 `lecturerecord-data` 를 받아 데이터 폴더를 코드 저장소 같은 경로에 두거나(심볼릭 링크) `DATA_REPO_DIR` 을 지정합니다.

## 6. 자동 실행 규칙

- 스케줄: `*/15 * * * *` (15분마다). `workflow_dispatch`로 수동 실행도 가능.
- `concurrency: lecture-analyzer`, `cancel-in-progress: false`: 두 실행이 동시에 돌지 않고 **앞 실행이 끝날 때까지 대기**합니다. 수동 실행을 해도 겹치지 않습니다.
- 봇 커밋 메시지에는 `[skip ci]`가 붙어 있어 테스트 워크플로가 돌지 않습니다.
- 1시간 넘게 걸리는 대량 처리는 정상입니다(예: 60개 강의 약 4시간). 중간 커밋이 쌓이는지 확인하면 진행 상황을 알 수 있습니다.

## 7. 작업 규칙

### 작업 시작 전
- 항상 `git pull --rebase origin main` 먼저. 봇이 자주 커밋하므로 로컬 코드는 금방 낡습니다.
  옛 코드 위에서 작업해 push하면 봇이나 다른 사람의 변경을 되돌릴 수 있습니다.

### push 전 필수 확인
```bash
python -m unittest discover -s tests -v
```
- 실패하면 push 금지. 테스트를 지우거나 건너뛰게 고쳐서 통과시키는 것도 금지.
- 새 함수(특히 파싱·날짜·파일명·상태 처리)를 추가하면 `tests/test_smoke.py`에 **실제 입력 예시**로 테스트를 추가.
- `py_compile`만으로는 부족합니다. 정규식 오류처럼 **실행해야만 터지는 버그**가 있습니다 (2026-11-26 장애 원인).

### 정규식
- 문자 클래스 `[...]` 안의 `-`는 **맨 끝**에 두거나 `\-`로 이스케이프.
  - ❌ `[./-\s]` → `/-\s`를 범위로 해석해 `re.error: bad character range`
  - ✅ `[./\s-]`
- 정규식을 추가·수정하면 실제 예시 문자열로 한 번 실행해 보고, 테스트에 그 예시를 넣기.

### 실패를 격리
- Drive 동기화, Notion, 캘린더, Gemini 호출처럼 외부 서비스를 다루는 부분은 **파일 하나가 실패해도** `try/except`로 경고(`[WARN]`/`[ERROR]`)만 남기고 다음 파일로 넘어갑니다. 한 파일 때문에 전체 실행이 죽으면 안 됩니다.
- 단, 예외를 조용히 삼키지 말고 **무엇이 왜 실패했는지** 로그에 남깁니다.
- 모든 파일이 실패한 경우에만 실행을 실패(`exit 1`)로 끝냅니다.

### 상태 파일과 녹음 파일
- `docs/data/lectures.json`은 봇이 관리합니다. 구조(`lectures`, `tasks`, `processed_hashes`, `processed_drive_ids`)를 바꿀 때는 기존 데이터와 호환되는지 확인하고, 손으로 수정하지 않습니다.
- `processed_drive_ids` 항목의 `done` 플래그는 **분석이 끝난 뒤에만 True**가 됩니다. 실패한 파일은 다음 실행에서 다시 시도해야 하므로 이 흐름을 깨면 안 됩니다.
- `recordings/`의 음성 원본과 `graphify-out/`은 커밋하지 않습니다. `.gitignore`에 `graphify-out/`이 있습니다.
- GitHub는 100MB를 넘는 파일의 push를 거부합니다. 큰 녹음이 git에 들어가면 push가 실패하고 상태 저장도 함께 실패합니다.

### 비밀값
- API 키, 토큰, 서비스 계정 JSON은 코드·문서·커밋·로그 어디에도 넣지 않습니다. GitHub Secrets에만 둡니다.
- 로그에 환경변수 값을 출력하지 않습니다.

### 외부 서비스 설정 위치
- **Notion**: 통합(Integration)을 만들고 부모 페이지의 `연결(Connections)`에 추가해야 합니다. 권한이 없으면 404나 403이 납니다.
- **GitHub Pages**: Settings → Pages → `main` 브랜치, `/docs` 폴더.
- **삼성 캘린더**: 사이트 설정 탭에 나오는 관문 비밀 주소(`/calendar/<토큰>.ics`)를 구독합니다. `SITE_PASSWORD` 를 바꾸면 주소도 바뀝니다. 구글 캘린더 API를 쓰면 즉시 알림이 됩니다.
- **Drive 파일 브라우저에서 열기**: Drive는 다른 사이트(GitHub Pages)에서 `drive.usercontent.google.com`으로 받는 요청을 403으로 막습니다(`Sec-Fetch-Site: cross-site`). 학습 화면은 Google Cloud의 **Drive API 키**(HTTP 리퍼러 제한)로 `www.googleapis.com/drive/v3/files/<id>?alt=media`를 씁니다. 키는 사용자가 화면의 「🔑 Drive 키」로 넣고 그 기기 브라우저(localStorage)에만 저장하며, 저장소에는 넣지 않습니다. 서버(Actions)는 영향 없음. 중계 서버(`worker/drive-proxy.js`, Cloudflare Worker)를 배포하고 `docs/js/drive-pdfs.js` 의 `DRIVE_PROXY_URL` 에 주소를 넣으면 키 없이 모든 기기·사용자가 열 수 있습니다(중계 주소가 우선).
- **MacroDroid**: 녹음 종료 시 업로드를 트리거하는 자동화. 설정은 저장소 밖(휴대폰)에 있습니다.

## 8. 자주 나온 실패와 해결

| 증상 | 원인 | 해결 |
| --- | --- | --- |
| `re.error: bad character range` | 문자 클래스 안의 `-` 위치 | 정규식의 `-`를 맨 끝으로 (§7 정규식) |
| `'ascii' codec can't encode characters` | 한글 파일명을 HTTP 헤더에 넣음 | 파일 객체로 업로드하고 표시 이름은 ASCII로 변환 (`ascii_safe_name`) |
| `RPC failed; HTTP 500` 또는 `remote end hung up` | 큰 파일을 git push | 녹음 원본은 커밋하지 않기 (`git add notes/ docs/`만) |
| 모든 파일이 실패하는데 성공으로 표시 | 종료 코드 처리 누락 | 전부 실패하면 `exit 1` (현재 적용됨) |
| 같은 파일을 매번 다시 받음 | 중간 push가 실패해 상태가 저장되지 않음 | 상태 저장과 push 실패를 먼저 해결 |
| Gemini 429·한도 초과 | 무료 한도 초과 | 실패 파일은 다음 실행에서 자동 재시도. 몇 시간 뒤 다시 확인 |
| 날짜가 오늘로 잡힘 | Drive 페이지의 날짜 형식이 예상과 다름 | `parse_drive_mod_date`에 형식 추가 + 테스트 예시 추가 |
| Notion 404·403 | 통합이 부모 페이지에 연결되지 않음 | Notion에서 페이지 연결 확인 |

## 9. 코드 스타일과 언어

- 주석, 로그 메시지, 노트 내용은 **한국어**로 씁니다. 로그 접두어는 `[INFO]`, `[WARN]`, `[ERROR]`, `[SUCCESS]`를 씁니다.
- 파일명과 강의 날짜 형식은 `YYYY-MM-DD_원래이름` 입니다. 날짜가 앞에 있어야 정렬과 중복 판단이 맞습니다.
- 커밋 메시지는 한 줄로 **무엇을 왜 바꿨는지**, 접두어는 `fix:`, `feat:`, `chore:`, `docs:` 중 하나.
- 테스트 이름은 `test_<무엇을>` 형식으로, 실제 입력 예시를 `subTest`로 나열합니다.

## 10. 바꾸면 안 되는 것

- `main`에 테스트 없이 push하지 않습니다.
- 봇이 쓰는 파일(`notes/`, `docs/data/`, `docs/calendar.ics`)을 사람이 직접 고쳐서 커밋하지 않습니다. 필요하면 스크립트를 고쳐서 다시 생성합니다.
- 실패한 파일을 "완료"로 표시하지 않습니다(`done`은 분석 성공 뒤에만).
- 상태 구조를 바꿀 때 기존 `lectures.json`을 지우지 않습니다.
- 수동 실행을 여러 개 동시에 시작하지 않습니다. 대기열이 쌓여 있으면 기다립니다.
- 검증되지 않은 기능을 "완료"라고 보고하지 않습니다. 실제 실행 로그나 테스트 결과로 확인합니다.

---

*이 문서는 2026-11-27 기준입니다. 워크플로나 환경변수가 바뀌면 함께 고치세요.*
