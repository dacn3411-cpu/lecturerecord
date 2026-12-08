"""Quick checks that catch bugs which only show up at runtime.

Uses only the standard library (no pip install needed), so it runs in a few seconds:
    python -m unittest discover -s tests -v
"""
import ast
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS = sorted((Path(__file__).resolve().parent.parent / "scripts").glob("*.py"))
MAIN_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "process_recordings.py"
RE_FUNCS = {"compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split"}


def _regex_literals(tree):
    """Yield (lineno, pattern) for every re.<func>("literal", ...) call."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "re"
            and node.func.attr in RE_FUNCS
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            yield node.lineno, node.args[0].value


def _load_function(path, name, namespace):
    """Extract a (possibly nested) function from a script and exec it in isolation."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
            return namespace[name]
    raise AssertionError(f"{name} not found in {path.name}")


class TestScripts(unittest.TestCase):
    def test_scripts_compile(self):
        for path in SCRIPTS:
            with self.subTest(script=path.name):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def test_all_regex_literals_compile(self):
        for path in SCRIPTS:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for lineno, pattern in _regex_literals(tree):
                with self.subTest(script=path.name, line=lineno, pattern=pattern):
                    re.compile(pattern)


class TestParseDriveModDate(unittest.TestCase):
    KST = timezone(timedelta(hours=9))

    def setUp(self):
        ns = {"re": re, "datetime": datetime, "KST": self.KST}
        self.parse = _load_function(MAIN_SCRIPT, "parse_drive_mod_date", ns)
        self.year = datetime.now(self.KST).year
        self.today = datetime.now(self.KST).strftime("%Y-%m-%d")

    def _html(self, raw):
        return f'<div class="flip-entry-last-modified"><div>{raw}</div>'

    def test_formats(self):
        cases = {
            "Nov 16": f"{self.year}-11-16",
            "November 16": f"{self.year}-11-16",
            "2026. 11. 16.": "2026-11-16",
            "2026-11-16": "2026-11-16",
            "11/16/26": "2026-11-16",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.parse(self._html(raw)), expected)

    def test_unknown_falls_back_to_today(self):
        for raw in ["3:45 PM", "garbage"]:
            with self.subTest(raw=raw):
                self.assertEqual(self.parse(self._html(raw)), self.today)
        self.assertEqual(self.parse("<div>no date block</div>"), self.today)


class TestKoreanFilenames(unittest.TestCase):
    """Korean filenames once crashed the Gemini upload with UnicodeEncodeError (2026-11-26)."""

    def test_ascii_safe_name(self):
        fn = _load_function(MAIN_SCRIPT, "ascii_safe_name", {})
        for name in ["2026-11-03_아동진단 4.m4a", "2026-11-26_사례기반 11.m4a", "ADL 1.m4a"]:
            with self.subTest(name=name):
                safe = fn(name)
                safe.encode("ascii")  # must not raise
                self.assertTrue(safe.endswith(".m4a"))
        self.assertEqual(fn("ADL 1.m4a"), "ADL 1.m4a")

    def test_upload_does_not_pass_str_path(self):
        src = MAIN_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("file=str(file_path)", src)


class TestDriveState(unittest.TestCase):
    """A downloaded file must be retried until it is analyzed (audio is not committed to git)."""

    def setUp(self):
        self.root = Path("/repo")
        ns = {"Path": Path, "ROOT_DIR": self.root, "Dict": dict, "Any": object}
        self.is_done = _load_function(MAIN_SCRIPT, "drive_file_is_done", ns)
        self.mark_done = _load_function(MAIN_SCRIPT, "mark_drive_file_done", ns)

    def test_done_flag(self):
        ids = {"legacy": {"name": "a"}, "new": {"name": "b", "done": False}}
        self.assertTrue(self.is_done(ids, "legacy"))  # entries from before the flag
        self.assertFalse(self.is_done(ids, "new"))  # downloaded but not analyzed -> retry
        self.assertFalse(self.is_done(ids, "unknown"))

    def test_mark_done(self):
        state = {"processed_drive_ids": {"x": {"local_path": "recordings/a.m4a", "done": False}}}
        self.mark_done(state, self.root / "recordings" / "a.m4a")
        self.assertTrue(state["processed_drive_ids"]["x"]["done"])


class TestNotionTitleFormatting(unittest.TestCase):
    """Ensure Notion page titles strip duplicate course names, ignore 6-digit YYMMDD dates as week numbers, and format cleanly."""

    def setUp(self):
        from typing import Optional

        ns = {
            "re": re,
            "Path": Path,
            "datetime": datetime,
            "Optional": Optional,
            "OFFICIAL_COURSES": [
                "감각과인지재활",
                "명작의 탄생",
                "삼킴재활",
                "일상생활활동",
                "아동운동재활학",
                "장애아동진단 및 평가",
                "지역사회재활",
                "사례기반 정신사회작업치료학",
            ],
            "COURSE_ALIASES": {
                "adl": "일상생활활동",
                "지역사회": "지역사회재활",
                "삼킴": "삼킴재활",
                "아진": "장애아동진단 및 평가",
            },
        }
        self.extract_num = _load_function(MAIN_SCRIPT, "extract_lecture_number_from_stem", ns)
        self.strip_prefix = _load_function(MAIN_SCRIPT, "strip_redundant_course_and_week_prefix", ns)
        self.build_title = _load_function(MAIN_SCRIPT, "build_clean_lecture_page_title", ns)
        self.format_concise = _load_function(MAIN_SCRIPT, "format_concise_notion_title", ns)

    def test_extract_lecture_number_ignores_yymmdd(self):
        self.assertEqual(self.extract_num("2026-11-24_음성 261124_180737"), "")
        self.assertEqual(self.extract_num("2026-10-28_지역사회재활 1"), "1")
        self.assertEqual(self.extract_num("2026-11-11_지역사회 5"), "5")
        self.assertEqual(self.extract_num("ADL 16"), "16")

    def test_build_clean_lecture_page_title(self):
        self.assertEqual(
            self.build_title(
                "2026-10-28",
                "지역사회재활",
                "recordings/2026-10-28_지역사회재활 1.m4a",
                "지역사회재활 1주차 - 지역사회중심재활(CBR) 운영 예시",
            ),
            "10/28 1주차 지역사회중심재활(CBR) 운영 예시",
        )
        self.assertEqual(
            self.build_title(
                "2026-11-11",
                "지역사회재활",
                "recordings/2026-11-11_지역사회 5.m4a",
                "11주차 - 지역사회 기반 작업치료 중재와 프로그램 운영 전략",
            ),
            "11/11 5주차 지역사회 기반 작업치료 중재와 프로그램 운영 전략",
        )
        self.assertEqual(
            self.build_title(
                "2026-11-24",
                "지역사회재활",
                "recordings/2026-11-24_음성 261124_180737.m4a",
                "지역사회중심재활(CBR)과 사회적 처방(Social Prescribing)의 이해",
            ),
            "11/24 지역사회중심재활(CBR)과 사회적 처방(Social Prescribing)의 이해",
        )

    def test_format_concise_notion_title(self):
        self.assertEqual(
            self.format_concise("10/28 1주차 지역사회재활 1주차 - 지역사회중심재활(CBR)", "지역사회재활"),
            "10/28 1주차 지역사회중심재활(CBR)",
        )
        self.assertEqual(
            self.format_concise("11/24 261124주차 지역사회중심재활(CBR)과 사회적 처방", "지역사회재활"),
            "11/24 지역사회중심재활(CBR)과 사회적 처방",
        )
        self.assertEqual(
            self.format_concise("11/24 핵심 아티클 (261124, 261124주차)", "지역사회재활"),
            "11/24 핵심 아티클",
        )
        self.assertEqual(
            self.format_concise("11/26 핵심 아티클 (10, 9주차)", "지역사회재활"),
            "11/26 핵심 아티클 (9, 10주차)",
        )


class TestTranscriptFiles(unittest.TestCase):
    def test_transcript_path_and_write(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            tx_dir = tmp_root / "transcripts"
            ns = {"re": re, "Path": Path, "TRANSCRIPTS_DIR": tx_dir, "ROOT_DIR": tmp_root}
            path_fn = _load_function(MAIN_SCRIPT, "transcript_path_for_lecture", ns)
            ns["transcript_path_for_lecture"] = path_fn
            write_fn = _load_function(MAIN_SCRIPT, "write_transcript_file", ns)

            out = write_fn(
                "장애아동진단 및 평가",
                "2026-11-24",
                "14주차 - 아동 발달: 평가/실습",
                "recordings/2026-11-24_아진 14.m4a",
                "[00:00] 안녕하세요.",
            )
            self.assertEqual(out.parent.name, "장애아동진단 및 평가")
            self.assertTrue(out.name.startswith("2026-11-24_"))
            self.assertTrue(out.exists())
            content = out.read_text(encoding="utf-8")
            self.assertIn("2026-11-24", content)
            self.assertIn("[00:00] 안녕하세요.", content)

    def test_model_failover_switches_on_error(self):
        import time
        from types import SimpleNamespace

        calls = []

        class FakeModels:
            def generate_content(self, model, contents, config):
                calls.append(model)
                if model == "dead-404-model":
                    raise RuntimeError("404 NOT_FOUND")
                if model == "busy-429-model":
                    raise RuntimeError("429 RESOURCE_EXHAUSTED")
                return SimpleNamespace(text="[00:00] 성공 전사본")

        fake_client = SimpleNamespace(models=FakeModels())
        ns = {
            "time": SimpleNamespace(sleep=lambda s: None),
            "types": SimpleNamespace(GenerateContentConfig=lambda **kw: kw),
            "List": list,
            "Any": object,
        }
        fn = _load_function(MAIN_SCRIPT, "generate_full_transcript_with_client", ns)
        out = fn(
            fake_client,
            object(),
            ["dead-404-model", "busy-429-model", "good-model"],
            "삼킴재활",
            "2026-12-02",
        )
        self.assertEqual(out, "[00:00] 성공 전사본")
        self.assertEqual(calls, ["dead-404-model", "busy-429-model", "good-model"])


class _FakeResponse:
    def __init__(self, status_code=200, data=None, text=""):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._data = data if data is not None else {}
        self.text = text
        self.headers = {}

    def json(self):
        return self._data


class _FakeNotionSession:
    """간단한 Notion API 목(Mock) 세션."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def request(self, method, url, headers=None, json=None, timeout=20):
        self.calls.append((method, url, json))
        return self.handler(method, url, json)


class TestTaskboardAndDateCleanup(unittest.TestCase):
    KST = timezone(timedelta(hours=9))

    @classmethod
    def setUpClass(cls):
        import sys

        scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import taskboard_sync

        cls.ts = taskboard_sync

    def test_is_date_expired(self):
        cases = [
            ("2026-12-02", "2026-12-03", True),
            ("2026-12-03", "2026-12-03", False),
            ("2026-12-04", "2026-12-03", False),
            ("2026-11-30T23:59:00+09:00", "2026-12-03", True),
            ("invalid-date", "2026-12-03", False),
            ("", "2026-12-03", False),
        ]
        for date_str, today_str, expected in cases:
            with self.subTest(date_str=date_str, today=today_str):
                self.assertEqual(self.ts.is_date_expired(date_str, today_str), expected)

    def test_extract_due_date_from_text(self):
        ref_now = datetime(2026, 12, 3, 10, 0, tzinfo=self.KST)
        cases = [
            ("[과제] [일상생활활동] 10주차 과제 (마감: 2026-11-20 23:59) — 제출", False, "2026-11-20"),
            ("[삼킴재활] 과제 (마감: 2026. 11. 25.)", False, "2026-11-25"),
            ("26년 11월 29일 기말 레포트", False, "2026-11-29"),
            ("11/28까지 실습 보고서 제출", False, "2026-11-28"),
            ("마감: 1월 5일 기말과제", False, "2027-01-05"),
            ("[11/30] 과제 제출", True, "2026-11-30"),
            ("[11/30] 과제 제출", False, None),
            ("ROM 측정 10/20도 확인", False, None),
            ("2026-13-45 잘못된 날짜", False, None),
            ("날짜 없는 일반 할 일", True, None),
        ]
        for text, allow_lead, expected in cases:
            with self.subTest(text=text, allow_lead=allow_lead):
                self.assertEqual(
                    self.ts.extract_due_date_from_text(text, today=ref_now, allow_leading_mmdd=allow_lead),
                    expected,
                )

    def test_is_taskboard_title(self):
        for title in ["TASKBOARD", "📋 TASKBOARD", "Task Board", "태스크보드", "[TASKBOARD]"]:
            with self.subTest(title=title):
                self.assertTrue(self.ts.is_taskboard_title(title))
        for title in ["[삼킴재활]", "강의 노트 아카이브", "12/02 핵심 아티클"]:
            with self.subTest(title=title):
                self.assertFalse(self.ts.is_taskboard_title(title))

    def test_prune_expired_tasks_in_state(self):
        state = {
            "tasks": [
                {"id": "1", "title": "지난 과제", "due_date": "2026-11-30"},
                {"id": "2", "title": "오늘 마감", "due_date": "2026-12-03"},
                {"id": "3", "title": "다음주 시험", "due_date": "2026-12-10"},
                {"id": "4", "title": "날짜 미정", "due_date": ""},
            ]
        }
        removed = self.ts.prune_expired_tasks_in_state(state, today_str="2026-12-03")
        self.assertEqual([t["id"] for t in removed], ["1"])
        self.assertEqual([t["id"] for t in state["tasks"]], ["2", "3", "4"])

    def test_extract_due_date_from_notion_page(self):
        ref_now = datetime(2026, 12, 3, 10, 0, tzinfo=self.KST)
        page_with_date = {
            "properties": {
                "할 일": {"type": "title", "title": [{"plain_text": "과제"}]},
                "마감일": {"type": "date", "date": {"start": "2026-11-28", "end": "2026-11-30"}},
            }
        }
        self.assertEqual(self.ts.extract_due_date_from_notion_page(page_with_date, today=ref_now), "2026-11-30")

        page_with_title_date = {
            "properties": {
                "Name": {"type": "title", "title": [{"plain_text": "[삼킴재활] 복습 (마감: 2026-12-01)"}]},
            }
        }
        self.assertEqual(self.ts.extract_due_date_from_notion_page(page_with_title_date, today=ref_now), "2026-12-01")

        page_undated = {
            "properties": {
                "Name": {"type": "title", "title": [{"plain_text": "상시 복습 메모"}]},
            }
        }
        self.assertIsNone(self.ts.extract_due_date_from_notion_page(page_undated, today=ref_now))

    def test_cleanup_expired_notion_taskboard_and_lecture_todos(self):
        ref_now = datetime(2026, 12, 3, 10, 0, tzinfo=self.KST)
        archived_pages = []
        deleted_blocks = []

        def handler(method, url, body):
            if method == "POST" and url.endswith("/v1/search"):
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "object": "page",
                                "id": "tb_page_1",
                                "archived": False,
                                "properties": {
                                    "title": {"type": "title", "title": [{"plain_text": "TASKBOARD"}]}
                                },
                            }
                        ]
                    },
                )
            if method == "GET" and "/blocks/parent_1/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {"id": "tb_page_1", "type": "child_page", "child_page": {"title": "TASKBOARD"}},
                            {"id": "folder_swallow", "type": "child_page", "child_page": {"title": "[삼킴재활]"}},
                        ],
                        "has_more": False,
                    },
                )
            if method == "GET" and "/blocks/tb_page_1/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {"id": "tb_db_1", "type": "child_database", "child_database": {"title": "Tasks"}},
                            {"id": "col_list_1", "type": "column_list", "has_children": True},
                            {
                                "id": "tb_sub_old",
                                "type": "child_page",
                                "child_page": {"title": "[11/25] 지난 태스크 페이지"},
                            },
                        ],
                        "has_more": False,
                    },
                )
            if method == "GET" and "/blocks/col_list_1/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "id": "tb_todo_old",
                                "type": "to_do",
                                "to_do": {"rich_text": [{"plain_text": "과제 제출 (마감: 2026-12-01)"}]},
                            },
                            {
                                "id": "tb_todo_today",
                                "type": "to_do",
                                "to_do": {"rich_text": [{"plain_text": "오늘 발표 (마감: 2026-12-03)"}]},
                            },
                        ],
                        "has_more": False,
                    },
                )
            if method == "POST" and "/databases/tb_db_1/query" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "id": "row_expired",
                                "archived": False,
                                "properties": {
                                    "할 일": {"type": "title", "title": [{"plain_text": "지난 과제"}]},
                                    "마감일": {"type": "date", "date": {"start": "2026-12-02"}},
                                },
                            },
                            {
                                "id": "row_active",
                                "archived": False,
                                "properties": {
                                    "할 일": {"type": "title", "title": [{"plain_text": "미래 과제"}]},
                                    "마감일": {"type": "date", "date": {"start": "2026-12-05"}},
                                },
                            },
                            {
                                "id": "row_undated",
                                "archived": False,
                                "properties": {
                                    "할 일": {"type": "title", "title": [{"plain_text": "날짜 없는 백로그"}]},
                                },
                            },
                        ],
                        "has_more": False,
                    },
                )
            if method == "GET" and "/blocks/folder_swallow/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {"id": "lec_page_1", "type": "child_page", "child_page": {"title": "11/23 12주차 삼킴"}},
                            {"id": "art_page_1", "type": "child_page", "child_page": {"title": "11/23 핵심 아티클"}},
                            {"id": "tx_page_1", "type": "child_page", "child_page": {"title": "11/23 전체 전사본"}},
                        ],
                        "has_more": False,
                    },
                )
            if method == "GET" and "/blocks/lec_page_1/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "id": "lec_todo_old",
                                "type": "to_do",
                                "to_do": {
                                    "rich_text": [{"plain_text": "[과제] 복습 (마감: 2026-11-26 23:59) — 내용"}]
                                },
                            },
                            {
                                "id": "lec_todo_future",
                                "type": "to_do",
                                "to_do": {
                                    "rich_text": [{"plain_text": "[시험] 기말 (마감: 2026-12-10 09:00) — 내용"}]
                                },
                            },
                        ],
                        "has_more": False,
                    },
                )
            if method == "PATCH" and "/v1/pages/" in url and body == {"archived": True}:
                archived_pages.append(url.split("/")[-1])
                return _FakeResponse(200, {"archived": True})
            if method == "DELETE" and "/v1/blocks/" in url:
                deleted_blocks.append(url.split("/")[-1])
                return _FakeResponse(200, {"archived": True})
            return _FakeResponse(200, {"results": [], "has_more": False})

        session = _FakeNotionSession(handler)
        headers = self.ts.get_notion_headers("fake_token")
        state = {
            "tasks": [
                {"id": "expired_t", "title": "지난 과제", "due_date": "2026-11-29"},
                {"id": "active_t", "title": "오늘 과제", "due_date": "2026-12-03"},
            ]
        }

        summary = self.ts.run_daily_task_cleanup(
            state=state,
            headers=headers,
            parent_page_id="parent_1",
            today=ref_now,
            session=session,
        )
        self.assertEqual(summary["state_removed"], 1)
        self.assertEqual([t["id"] for t in state["tasks"]], ["active_t"])
        self.assertEqual(summary["taskboard"], {"db_archived": 1, "blocks_deleted": 1, "pages_archived": 1})
        self.assertEqual(summary["lecture_todos_deleted"], 1)
        self.assertEqual(set(archived_pages), {"row_expired", "tb_sub_old"})
        self.assertEqual(set(deleted_blocks), {"tb_todo_old", "lec_todo_old"})
        self.assertEqual(state["last_lecture_todo_cleanup_date"], "2026-12-03")


class TestDailyTranscriptCompletion(unittest.TestCase):
    KST = timezone(timedelta(hours=9))

    @classmethod
    def setUpClass(cls):
        import sys

        scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import taskboard_sync

        cls.ts = taskboard_sync

    def test_find_completed_transcript_days_rules(self):
        import tempfile

        ref_now = datetime(2026, 12, 3, 18, 0, tzinfo=self.KST)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for rel in [
                "transcripts/삼킴재활/2026-11-10_과거강의.md",
                "transcripts/삼킴재활/2026-12-02_삼킴11주차.md",
                "transcripts/감각과인지재활/2026-12-03_인지1.md",
            ]:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# 전사본\n\n---\n\n[00:00] 강의 내용입니다.", encoding="utf-8")

            state = {
                "lectures": [
                    {
                        "id": "old1",
                        "course_name": "삼킴재활",
                        "recorded_date": "2026-11-10",
                        "lecture_title": "과거강의",
                        "transcript_path": "transcripts/삼킴재활/2026-11-10_과거강의.md",
                    },
                    {
                        "id": "yest1",
                        "course_name": "삼킴재활",
                        "recorded_date": "2026-12-02",
                        "lecture_title": "삼킴 11주차",
                        "transcript_path": "transcripts/삼킴재활/2026-12-02_삼킴11주차.md",
                    },
                    {
                        "id": "today1",
                        "course_name": "감각과인지재활",
                        "recorded_date": "2026-12-03",
                        "lecture_title": "인지 1",
                        "transcript_path": "transcripts/감각과인지재활/2026-12-03_인지1.md",
                    },
                    {
                        "id": "today2",
                        "course_name": "감각과인지재활",
                        "recorded_date": "2026-12-03",
                        "lecture_title": "인지 2 (전사 미완료)",
                        "transcript_path": "",
                    },
                ],
                "processed_drive_ids": {},
            }

            ready, baseline = self.ts.find_completed_transcript_days(state, root, today=ref_now, lookback_days=2)
            # 2026-11-10은 부트스트랩 lookback 이전 -> baseline, 2026-12-02는 완성 -> ready, 2026-12-03은 1개 누락 -> 보류
            self.assertEqual(baseline, ["2026-11-10"])
            self.assertEqual(ready, ["2026-12-02"])

            # Drive에 done=False인 파일이 있으면 해당 날짜 보류
            state["processed_drive_ids"]["d1"] = {"recorded_date": "2026-12-02", "done": False}
            ready_blocked, _ = self.ts.find_completed_transcript_days(state, root, today=ref_now, lookback_days=2)
            self.assertEqual(ready_blocked, [])

    def test_process_completed_transcript_days_end_to_end(self):
        import tempfile

        ref_now = datetime(2026, 12, 3, 18, 0, tzinfo=self.KST)
        created_pages = []
        archived_pages = []
        synced_articles = []
        slack_messages = []

        def handler(method, url, body):
            if method == "POST" and url.endswith("/v1/search"):
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {
                                "object": "database",
                                "id": "tb_db_main",
                                "archived": False,
                                "title": [{"plain_text": "TASKBOARD"}],
                            }
                        ]
                    },
                )
            if method == "GET" and "/blocks/parent_1/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {"id": "folder_swallow", "type": "child_page", "child_page": {"title": "[삼킴재활]"}},
                        ],
                        "has_more": False,
                    },
                )
            if method == "GET" and "/blocks/folder_swallow/children" in url:
                return _FakeResponse(
                    200,
                    {
                        "results": [
                            {"id": "old_tx_page", "type": "child_page", "child_page": {"title": "12/02 전체 전사본 (11주차)"}},
                        ],
                        "has_more": False,
                    },
                )
            if method == "GET" and url.endswith("/v1/databases/tb_db_main"):
                return _FakeResponse(
                    200,
                    {
                        "properties": {
                            "할 일": {"type": "title"},
                            "완료": {"type": "checkbox"},
                            "상태": {"type": "status", "status": {"options": [{"name": "진행중"}, {"name": "완료"}]}},
                            "마감일": {"type": "date"},
                        }
                    },
                )
            if method == "POST" and "/databases/tb_db_main/query" in url:
                return _FakeResponse(200, {"results": [], "has_more": False})
            if method == "POST" and url.endswith("/v1/pages"):
                created_pages.append(body)
                return _FakeResponse(200, {"id": f"new_page_{len(created_pages)}", "url": f"https://notion.so/p{len(created_pages)}"})
            if method == "PATCH" and "/v1/pages/" in url and body == {"archived": True}:
                archived_pages.append(url.split("/")[-1])
                return _FakeResponse(200, {"archived": True})
            return _FakeResponse(200, {"results": [], "has_more": False})

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tx_file = root / "transcripts/삼킴재활/2026-12-02_삼킴11주차.md"
            tx_file.parent.mkdir(parents=True, exist_ok=True)
            tx_file.write_text("# 🎙️ 전사본\n\n---\n\n[00:00] 오늘 삼킴재활 11주차 수업 시작합니다.", encoding="utf-8")

            state = {
                "lectures": [
                    {
                        "id": "lec_1202",
                        "course_name": "삼킴재활",
                        "recorded_date": "2026-12-02",
                        "lecture_title": "삼킴재활 11주차 - 구강기 조절",
                        "source_file": "recordings/삼킴재활/2026-12-02_삼킴 11.m4a",
                        "transcript_path": "transcripts/삼킴재활/2026-12-02_삼킴11주차.md",
                    }
                ],
                "tasks": [],
                "processed_drive_ids": {},
            }

            session = _FakeNotionSession(handler)
            headers = self.ts.get_notion_headers("fake_token")

            processed = self.ts.process_completed_transcript_days(
                state=state,
                root_dir=root,
                headers=headers,
                parent_page_id="parent_1",
                sync_daily_article_fn=lambda c, d, lecs: synced_articles.append((c, d, len(lecs))),
                send_slack_fn=lambda msg: slack_messages.append(msg),
                extract_num_fn=lambda stem: "11",
                today=ref_now,
                session=session,
            )

            self.assertEqual(processed, ["2026-12-02"])
            self.assertEqual(archived_pages, ["old_tx_page"])
            self.assertEqual(synced_articles, [("삼킴재활", "2026-12-02", 1)])
            self.assertEqual(len(created_pages), 2)  # 1) 노션 통합 전사본 페이지, 2) TASKBOARD 완료 행
            self.assertEqual(created_pages[0]["properties"]["title"]["title"][0]["text"]["content"], "12/02 전체 전사본 (11주차)")
            tb_props = created_pages[1]["properties"]
            self.assertTrue(tb_props["완료"]["checkbox"])
            self.assertEqual(tb_props["상태"]["status"]["name"], "완료")
            self.assertEqual(tb_props["마감일"]["date"]["start"], "2026-12-03")
            self.assertEqual(len(slack_messages), 1)
            self.assertIn("2026-12-02 하루치 전사본 처리 완료", slack_messages[0])
            self.assertIn("완료 체크 반영", slack_messages[0])
            self.assertTrue(state["completed_transcript_days"]["2026-12-02"]["taskboard_checked"])

            # 동일 상태로 재실행하면 중복 처리/알림 없이 건너뛰어야 함
            processed_again = self.ts.process_completed_transcript_days(
                state=state,
                root_dir=root,
                headers=headers,
                parent_page_id="parent_1",
                sync_daily_article_fn=lambda c, d, lecs: synced_articles.append((c, d, len(lecs))),
                send_slack_fn=lambda msg: slack_messages.append(msg),
                today=ref_now,
                session=session,
            )
            self.assertEqual(processed_again, [])
            self.assertEqual(len(slack_messages), 1)


SYNC_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync_sources.py"


class TestKakaoParsingAndFiltering(unittest.TestCase):
    """카카오톡 단톡방 내보내기 파싱, 잡담 필터, 개인정보 마스킹, 방 필터링 검증."""

    KST = timezone(timedelta(hours=9))

    def setUp(self):
        from typing import Any, Dict, List, Optional, Tuple

        ns = {
            "re": re,
            "datetime": datetime,
            "timedelta": timedelta,
            "KST": self.KST,
            "Optional": Optional,
            "Tuple": Tuple,
            "List": List,
            "Dict": Dict,
            "Any": Any,
            "ACTIONABLE_KEYWORDS": [
                "과제", "제출", "마감", "까지", "시험", "공지", "사이버캠퍼스", "발표", "실습",
            ],
            "TRIVIAL_MESSAGES": {"네", "감사합니다", "사진을 보냈습니다.", "이모티콘"},
        }
        self.parse_export = _load_function(SYNC_SCRIPT, "parse_kakao_export_text", ns)
        self.is_actionable = _load_function(SYNC_SCRIPT, "is_actionable_kakao_message", ns)
        self.sanitize = _load_function(SYNC_SCRIPT, "sanitize_kakao_text", ns)
        self.room_allowed = _load_function(SYNC_SCRIPT, "room_is_allowed", ns)

    def test_parse_kakao_export_mobile_and_pc(self):
        ref = datetime(2026, 12, 3, 12, 0, tzinfo=self.KST)

        mobile_raw = (
            "작업치료 3학년 공지방 님과 카카오톡 대화\n"
            "저장한 날짜 : 2026-12-03 10:00:00\n\n"
            "2026년 10월 1일 오전 9:00, 과대표 : 오래된 공지입니다.\n"
            "2026년 12월 2일 오후 3:15, 과대표 : [공지] 삼킴재활 실습 보고서\n"
            "12월 5일 오후 6시까지 사이버캠퍼스 제출 바랍니다.\n"
            "2026. 12. 3. 오전 9:10, 학생A : 네 감사합니다!\n"
        )
        room, msgs = self.parse_export(mobile_raw, recent_days=14, ref_dt=ref)
        self.assertEqual(room, "작업치료 3학년 공지방")
        self.assertEqual(len(msgs), 2)
        self.assertIn("12월 5일 오후 6시까지", msgs[0]["text"])

        pc_raw = (
            "삼킴재활 2조 카카오톡 대화\n"
            "--------------- 2026년 12월 2일 수요일 ---------------\n"
            "[홍길동] [오후 4:20] 발표 PPT 내일까지 공유해주세요\n"
            "참고문헌 포함 부탁드립니다\n"
        )
        room_pc, msgs_pc = self.parse_export(pc_raw, recent_days=14, ref_dt=ref)
        self.assertEqual(room_pc, "삼킴재활 2조")
        self.assertEqual(len(msgs_pc), 1)
        self.assertIn("참고문헌 포함", msgs_pc[0]["text"])

    def test_is_actionable_kakao_message(self):
        skip_cases = ["네", "ㅋㅋㅋ", "ㅎㅎㅎ", "감사합니다", "사진을 보냈습니다.", "ㅇㅋ"]
        for msg in skip_cases:
            with self.subTest(skip=msg):
                self.assertFalse(self.is_actionable(msg))

        keep_cases = [
            "내일 오후 6시까지 삼킴재활 보고서 제출입니다",
            "12/10 14:00에 실습실 변경되었습니다",
            "[공지] 이번 주 기말고사 범위 안내드립니다",
        ]
        for msg in keep_cases:
            with self.subTest(keep=msg):
                self.assertTrue(self.is_actionable(msg))

    def test_sanitize_kakao_text(self):
        raw = "문의는 010-1234-5678 또는 test.user@kosin.ac.kr 로 주세요."
        cleaned = self.sanitize(raw)
        self.assertNotIn("010-1234-5678", cleaned)
        self.assertNotIn("test.user@kosin.ac.kr", cleaned)
        self.assertIn("[연락처]", cleaned)
        self.assertIn("[이메일]", cleaned)

    def test_room_is_allowed(self):
        self.assertTrue(self.room_allowed("작업치료 3학년 공지방", ""))
        self.assertTrue(self.room_allowed("작업치료 3학년 공지방", "3학년, 조별"))
        self.assertFalse(self.room_allowed("가족 단톡방", "3학년, 공지"))

    def _batch_ns(self, fake_extract):
        import hashlib, os
        from typing import Optional

        ns = {
            "os": os,
            "hashlib": hashlib,
            "datetime": datetime,
            "KST": self.KST,
            "Dict": dict,
            "List": list,
            "Any": object,
            "Optional": Optional,
            "INBOX_ANALYSIS_VERSION": 2,
            "room_is_allowed": self.room_allowed,
            "is_actionable_kakao_message": self.is_actionable,
            "compute_text_sha256": lambda t: hashlib.sha256(t.encode("utf-8")).hexdigest(),
            "extract_tasks_with_gemini": fake_extract,
        }
        ns["is_inbox_entry_done"] = _load_function(SYNC_SCRIPT, "is_inbox_entry_done", ns)
        return ns

    def test_ai_failure_is_not_recorded_as_processed(self):
        calls = []

        def failing_extract(**kwargs):
            calls.append(1)
            return None

        batch_fn = _load_function(SYNC_SCRIPT, "process_kakao_batch_payload", self._batch_ns(failing_extract))
        payload = {
            "rooms": [
                {
                    "room": "작업치료 3학년 공지방",
                    "messages": [{"time": "2026-12-03 14:01", "text": "금요일 18시까지 보고서 제출입니다"}],
                }
            ]
        }
        state = {}
        self.assertEqual(batch_fn(payload, state), [])
        self.assertEqual(state.get("processed_inbox_hashes", {}), {})
        # AI가 복구된 뒤에는 같은 내용도 다시 분석된다
        batch_fn(payload, state)
        self.assertEqual(len(calls), 2)

    def test_is_inbox_entry_done(self):
        done = _load_function(SYNC_SCRIPT, "is_inbox_entry_done", self._batch_ns(lambda **k: []))
        self.assertFalse(done(None))
        self.assertFalse(done({"tasks_added": 0}))  # 과거 AI 실패로 0건 기록된 항목은 재시도
        self.assertFalse(done({"tasks_added": 0, "ai_ok": True}))  # 이전 규칙(v1)으로 0건 → 새 규칙으로 재분석
        self.assertTrue(done({"tasks_added": 0, "ai_ok": True, "v": 2}))
        self.assertTrue(done({"tasks_added": 3}))

    def test_process_kakao_batch_payload(self):
        captured = []

        def fake_extract(source, source_label, content_text, reference_date, default_course=""):
            captured.append((source, source_label, content_text))
            return [{"id": "kakao_1", "title": "[삼킴재활] 보고서 제출", "course": "삼킴재활"}]

        ns = self._batch_ns(fake_extract)
        batch_fn = _load_function(SYNC_SCRIPT, "process_kakao_batch_payload", ns)
        state = {}
        payload = {
            "rooms": [
                {
                    "room": "작업치료 3학년 공지방",
                    "messages": [
                        {"time": "2026-12-03 14:00", "text": "안녕하세요 다들 점심 드셨나요"},
                        {"time": "2026-12-03 14:01", "text": "이번 주 금요일 18시까지 삼킴재활 보고서 제출입니다"},
                        {"time": "2026-12-03 14:02", "text": "PDF로 올려주세요"},
                    ],
                },
                {
                    "room": "잡담방",
                    "messages": [{"time": "2026-12-03 14:05", "text": "ㅋㅋㅋ"}],
                },
            ]
        }
        res = batch_fn(payload, state)
        self.assertEqual(len(res), 1)
        self.assertEqual(len(captured), 1)
        self.assertIn("점심 드셨나요", captured[0][2])  # 앞 줄 문맥 보존 확인
        self.assertIn("PDF로 올려주세요", captured[0][2])  # 뒤 줄 문맥 보존 확인
        # 동일 배치 재전송 시 중복 차단
        res_dup = batch_fn(payload, state)
        self.assertEqual(res_dup, [])


class TestCyberCampusAndDateParsing(unittest.TestCase):
    """한국어 날짜/시간 파싱 및 사이버캠퍼스 HTML/CAPTCHA 탐지 검증."""

    KST = timezone(timedelta(hours=9))

    def setUp(self):
        import html as html_lib
        from html.parser import HTMLParser
        from typing import Dict, List, Optional, Tuple
        from urllib.parse import urljoin

        ns = {
            "re": re,
            "html_lib": html_lib,
            "HTMLParser": HTMLParser,
            "BeautifulSoup": None,  # stdlib 폴백 경로 검증
            "DEFAULT_LMS_BASE_URL": "https://lms.kosin.ac.kr",
            "urljoin": urljoin,
            "datetime": datetime,
            "KST": self.KST,
            "Optional": Optional,
            "Tuple": Tuple,
            "List": List,
            "Dict": Dict,
        }
        # _PlainTextHTMLParser 클래스 로드
        tree = ast.parse(SYNC_SCRIPT.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "_PlainTextHTMLParser":
                exec(compile(ast.Module(body=[node], type_ignores=[]), str(SYNC_SCRIPT), "exec"), ns)
        self.parse_date = _load_function(SYNC_SCRIPT, "parse_korean_date_str", ns)
        self.parse_time = _load_function(SYNC_SCRIPT, "parse_korean_time_str", ns)
        self.html_clean = _load_function(SYNC_SCRIPT, "html_to_clean_text_and_links", ns)
        self.detect_login = _load_function(SYNC_SCRIPT, "_detect_login_form_and_captcha", ns)

    def test_parse_korean_date_and_time(self):
        ref = datetime(2026, 12, 3, 10, 0, tzinfo=self.KST)
        date_cases = {
            "2026-12-10": "2026-12-10",
            "2026. 12. 5. 23:59까지": "2026-12-05",
            "26/12/08": "2026-12-08",
            "12월 15일까지 제출": "2026-12-15",
            "1월 5일": "2027-01-05",
        }
        for raw, expected in date_cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.parse_date(raw, ref), expected)

        time_cases = {
            "오후 6:00": "18:00",
            "오전 9시 30분": "09:30",
            "23:59": "23:59",
            "마감시간 없음": "23:59",
        }
        for raw, expected in time_cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.parse_time(raw), expected)

    def test_html_to_clean_text_and_links(self):
        sample_html = (
            "<html><head><style>.a{color:red}</style><script>alert(1)</script></head>"
            "<body><h1>예정된 활동</h1>"
            "<a href='/mod/assign/view.php?id=101'>삼킴재활 11주차 과제 제출</a>"
            "</body></html>"
        )
        text, links = self.html_clean(sample_html, "https://lms.kosin.ac.kr")
        self.assertIn("삼킴재활 11주차 과제 제출", text)
        self.assertNotIn("alert(1)", text)
        self.assertEqual(links, [("삼킴재활 11주차 과제 제출", "https://lms.kosin.ac.kr/mod/assign/view.php?id=101")])

    def test_detect_login_form_and_captcha(self):
        normal_html = (
            '<form action="/login/index.php" method="post">'
            '<input type="hidden" name="logintoken" value="abc123" />'
            '<input type="text" name="username" /><input type="password" name="password" />'
            "</form>"
        )
        action, hidden, id_f, pw_f, has_captcha = self.detect_login(normal_html, "https://lms.kosin.ac.kr")
        self.assertEqual(action, "https://lms.kosin.ac.kr/login/index.php")
        self.assertEqual(hidden.get("logintoken"), "abc123")
        self.assertFalse(has_captcha)

        captcha_html = '<form><div class="g-recaptcha"></div><input type="password" name="pw"></form>'
        _, _, _, _, has_captcha2 = self.detect_login(captcha_html, "https://lms.kosin.ac.kr")
        self.assertTrue(has_captcha2)


class TestUnifiedTaskMerge(unittest.TestCase):
    """강의 녹음·카톡·사이버캠퍼스 태스크의 중복 제거, 병합, 상태 변경 검증."""

    KST = timezone(timedelta(hours=9))

    def setUp(self):
        import hashlib
        from typing import Any, Dict, List, Optional

        ns = {
            "re": re,
            "hashlib": hashlib,
            "datetime": datetime,
            "timedelta": timedelta,
            "KST": self.KST,
            "Optional": Optional,
            "List": List,
            "Dict": Dict,
            "Any": Any,
            "COURSE_ALIASES": {
                "삼킴": "삼킴재활",
                "adl": "일상생활활동",
                "지사재": "지역사회재활",
            },
            "VALID_CATEGORIES": {
                "과제", "시험", "퀴즈", "발표", "온라인강의", "공지/행정", "조별활동",
                "복습/예습", "실습", "준비물", "일정", "기타",
            },
            "VALID_AREAS": {"학과", "실습지"},
            "VALID_PRIORITIES": {"높음", "보통", "낮음"},
            "VALID_STATUSES": {"todo", "in_progress", "done"},
        }
        ns["infer_task_area"] = _load_function(SYNC_SCRIPT, "infer_task_area", ns)
        ns["normalize_course_name"] = _load_function(SYNC_SCRIPT, "normalize_course_name", ns)
        ns["compute_task_fingerprint"] = _load_function(SYNC_SCRIPT, "compute_task_fingerprint", ns)
        ns["parse_korean_date_str"] = _load_function(SYNC_SCRIPT, "parse_korean_date_str", ns)
        ns["parse_korean_time_str"] = _load_function(SYNC_SCRIPT, "parse_korean_time_str", ns)
        ns["sanitize_kakao_text"] = _load_function(SYNC_SCRIPT, "sanitize_kakao_text", ns)
        self.normalize_task = _load_function(SYNC_SCRIPT, "normalize_task_entry", ns)
        self.merge_tasks = _load_function(SYNC_SCRIPT, "merge_tasks_into_state", ns)
        self.apply_status = _load_function(SYNC_SCRIPT, "apply_task_status_updates", ns)
        self.filter_upcoming = _load_function(SYNC_SCRIPT, "filter_upcoming_tasks", ns)

    def test_area_from_kakao_room_name(self):
        ref = datetime(2026, 12, 3, 12, 0, tzinfo=self.KST)
        cases = [
            ("카톡: 부산의료원/동의병원 실습 12", "동의병원"),
            ("카톡: 근로복지공단, 영남대병원 실습지 10", "대구산재병원"),
            ("카톡: 대구산재병원 실습 3", "대구산재병원"),
            ("카톡: 임상실습 단톡", "실습지"),
            ("카톡: 작치 2학년 54", "학과"),
            ("사이버캠퍼스", "학과"),
        ]
        for label, want in cases:
            with self.subTest(label=label):
                entry = self.normalize_task(
                    {"course": "학과/학교 공지", "title": "서류 제출", "category": "준비물", "due_date": "2026-12-15"},
                    source="kakao",
                    source_label=label,
                    ref_dt=ref,
                )
                self.assertEqual(entry["area"], want)

    def test_filter_upcoming_tasks(self):
        tasks = [
            {"title": "어제 마감", "due_date": "2026-12-02"},
            {"title": "오늘 마감", "due_date": "2026-12-03"},
            {"title": "다음 주", "due_date": "2026-12-10 23:59"},
            {"title": "날짜 형식 이상", "due_date": "추후 공지"},
            {"title": "날짜 없음"},
        ]
        kept = [t["title"] for t in self.filter_upcoming(tasks, "2026-12-03")]
        self.assertEqual(kept, ["오늘 마감", "다음 주", "날짜 형식 이상", "날짜 없음"])

    def test_area_and_new_categories(self):
        ref = datetime(2026, 12, 3, 12, 0, tzinfo=self.KST)
        cases = [
            ({"title": "실습지 오리엔테이션 참석", "category": "일정", "due_date": "2026-12-15"}, "실습지", "일정"),
            ({"title": "실습복 및 명찰 지참", "category": "준비물", "details": "실습 기관 안내문 참고", "due_date": "2026-12-15"}, "실습지", "준비물"),
            ({"title": "코트라스 조별 실습 준비", "category": "과제", "due_date": "2026-12-15"}, "학과", "과제"),
            ({"title": "학과 MT 참가 신청", "category": "공지/행정", "due_date": "2026-12-12"}, "학과", "공지/행정"),
            ({"title": "졸업 서류 제출", "category": "준비물", "area": "학과", "due_date": "2026-12-12"}, "학과", "준비물"),
            ({"title": "기관 안내", "category": "일정", "area": "엉뚱한값", "details": "실습 기관 방문", "due_date": "2026-12-12"}, "실습지", "일정"),
            ({"title": "실습 일지 작성", "category": "실습", "due_date": "2026-12-12"}, "실습지", "실습"),
        ]
        for raw, want_area, want_cat in cases:
            with self.subTest(title=raw["title"]):
                entry = self.normalize_task(
                    {"course": "학과/학교 공지", **raw},
                    source="kakao",
                    source_label="카톡: 3학년 공지방",
                    ref_dt=ref,
                )
                self.assertEqual(entry["area"], want_area)
                self.assertEqual(entry["category"], want_cat)

    def test_fingerprint_and_merge_dedup(self):
        ref = datetime(2026, 12, 3, 12, 0, tzinfo=self.KST)
        # 기존 강의 녹음에서 생성된 레거시 태스크 (fingerprint 없음)
        state = {
            "tasks": [
                {
                    "id": "lec_1",
                    "course": "삼킴재활",
                    "title": "[삼킴재활] 실습 보고서 제출",
                    "due_date": "2026-12-10",
                    "details": "",
                    "completed": False,
                }
            ]
        }
        dup_from_lms = self.normalize_task(
            {
                "course": "삼킴",
                "title": "실습 보고서 제출",
                "category": "과제",
                "priority": "높음",
                "due_date": "2026-12-10",
                "details": "사이버캠퍼스 과제함에 PDF 업로드",
            },
            source="cybercampus",
            source_label="사이버캠퍼스",
            source_url="https://lms.kosin.ac.kr/mod/assign/view.php?id=55",
            ref_dt=ref,
        )
        new_from_kakao = self.normalize_task(
            {
                "course": "지사재",
                "title": "조별 사업계획서 초안 공유",
                "category": "조별활동",
                "priority": "보통",
                "due_date": "2026-12-08",
                "details": "단톡방에 워드 파일 올리기",
            },
            source="kakao",
            source_label="카톡: 3학년 공지방",
            ref_dt=ref,
        )

        added = self.merge_tasks(state, [dup_from_lms, new_from_kakao])
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["source"], "kakao")
        self.assertEqual(added[0]["course"], "지역사회재활")
        self.assertEqual(len(state["tasks"]), 2)
        # 기존 중복 항목에 원문 URL과 세부설명이 보강되었는지 확인
        legacy = [t for t in state["tasks"] if t["id"] == "lec_1"][0]
        self.assertEqual(legacy["source_url"], "https://lms.kosin.ac.kr/mod/assign/view.php?id=55")

        # 상태 변경 반영 확인
        changed = self.apply_status(state, [{"id": added[0]["id"], "status": "done"}])
        self.assertEqual(changed, 1)
        self.assertTrue(added[0]["completed"])
        self.assertEqual(added[0]["status"], "done")

    def test_deleted_task_is_removed_and_not_readded(self):
        ref = datetime(2026, 12, 3, 12, 0, tzinfo=self.KST)
        raw = {"course": "지역사회재활", "title": "잘못 인식된 할 일", "category": "과제", "due_date": "2026-12-10"}
        state = {"tasks": []}
        first = self.normalize_task(dict(raw), source="kakao", source_label="카톡: 테스트방", ref_dt=ref)
        added = self.merge_tasks(state, [first])
        self.assertEqual(len(added), 1)

        changed = self.apply_status(state, [{"id": added[0]["id"], "status": "deleted"}])
        self.assertEqual(changed, 1)
        self.assertEqual(state["tasks"], [])
        self.assertEqual(len(state["deleted_task_fingerprints"]), 1)

        # 같은 내용이 다시 추출돼도 되살아나지 않아야 함
        again = self.normalize_task(dict(raw), source="kakao", source_label="카톡: 테스트방", ref_dt=ref)
        self.assertEqual(self.merge_tasks(state, [again]), [])
        self.assertEqual(state["tasks"], [])

        # 없는 id 삭제는 무시
        self.assertEqual(self.apply_status(state, [{"id": "nope", "status": "deleted"}]), 0)


class TestEnrolledCourseFilter(unittest.TestCase):
    """사이버캠퍼스에서 듣지 않는 과목 태스크를 걸러내는지 실제 예시로 검증."""

    def setUp(self):
        import ast
        from typing import Any, Dict, List
        tree = ast.parse(SYNC_SCRIPT.read_text(encoding="utf-8"))
        ns = {"re": re, "Any": Any, "Dict": Dict, "List": List}
        for node in tree.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in (
                "OFFICIAL_COURSES", "COURSE_ALIASES", "NOT_ENROLLED_COURSE_KEYWORDS", "CYBERCAMPUS_EXCLUDED_COURSES",
            ):
                exec(compile(ast.Module([node], []), str(SYNC_SCRIPT), "exec"), ns)
        ns["normalize_course_name"] = _load_function(SYNC_SCRIPT, "normalize_course_name", ns)
        ns["is_enrolled_course_task"] = _load_function(SYNC_SCRIPT, "is_enrolled_course_task", ns)
        self.normalize = ns["normalize_course_name"]
        self.is_enrolled = ns["is_enrolled_course_task"]
        self.purge = _load_function(SYNC_SCRIPT, "purge_not_enrolled_tasks", ns)
        self.mentions = _load_function(SYNC_SCRIPT, "mentions_not_enrolled_course", ns)

    def test_mentions_not_enrolled_course(self):
        cases = [
            ("🏫 [현대문화의 이해] 기말 레포트", True),
            ("🏫 [현대 세계와 세계 선교] 14주차 온라인 강의", True),
            ("🏫 [푸드리터러시] 과제 제출", True),
            ("🏫 [지역사회재활] 14주차 온라인 강의 시청", False),
            ("📚 [삼킴재활] 시험 범위", False),
            ("", False),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.mentions(text), expected)

    def test_normalize_course_name_prefix_alias(self):
        cases = [
            ("지역사회서번트십", "지역사회서번트십"),
            ("지역사회재활", "지역사회재활"),
            ("정신사회작업치료학", "사례기반 정신사회작업치료학"),
            ("명작의탄생", "명작의 탄생"),
            ("연하", "삼킴재활"),
            ("헬라어문법Ⅱ", "헬라어문법Ⅱ"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(self.normalize(raw), expected)

    def test_is_enrolled_course_task(self):
        cases = [
            ({"source": "cybercampus", "course": "헬라어문법Ⅱ", "title": "[헬라어문법Ⅱ] 14주차 과제", "category": "과제"}, False),
            ({"source": "cybercampus", "course": "지역사회재활", "title": "14주차 온라인 강의", "details": "지역사회서번트십 14-1차시", "category": "온라인강의"}, False),
            ({"source": "cybercampus", "course": "푸드리터러시", "title": "기말 과제", "category": "과제"}, False),
            ({"source": "cybercampus", "course": "지역사회재활", "title": "[지역사회재활] 14주차 온라인 강의 시청", "category": "온라인강의"}, False),
            ({"source": "lecture", "course": "지역사회재활", "title": "기말 범위 복습", "category": "복습/예습"}, True),
            ({"source": "cybercampus", "course": "일상생활활동", "title": "최종보고서 제출", "category": "과제"}, True),
            ({"source": "cybercampus", "course": "학과/학교 공지", "title": "기말고사 시간표 안내", "category": "공지/행정"}, True),
            ({"source": "cybercampus", "course": "학과/학교 공지", "title": "14주차 온라인 강의", "category": "온라인강의"}, False),
            ({"source": "kakao", "course": "헬라어문법Ⅱ", "title": "카톡 공지", "category": "기타"}, True),
        ]
        for task, expected in cases:
            with self.subTest(title=task["title"], course=task["course"]):
                self.assertEqual(self.is_enrolled(task), expected)

    def test_purge_not_enrolled_tasks(self):
        state = {"tasks": [
            {"source": "cybercampus", "course": "세계음악여행", "title": "감상문", "category": "과제"},
            {"source": "cybercampus", "course": "삼킴재활", "title": "과제 제출", "category": "과제"},
            {"source": "lecture", "course": "삼킴재활", "title": "복습", "category": "복습/예습"},
        ]}
        removed = self.purge(state)
        self.assertEqual([t["course"] for t in removed], ["세계음악여행"])
        self.assertEqual(len(state["tasks"]), 2)


class TestRecordingDateFromFile(unittest.TestCase):
    """늦게 Drive에 올린 녹음도 파일에 적힌 녹음 날짜(mvhd)로 강의 날짜를 잡는지."""

    def setUp(self):
        import ast
        import types
        from typing import Optional

        # 테스트 환경엔 pytz 가 없어서(test.yml 은 의존성을 설치하지 않음) 표준 시간대로 대신합니다
        fake_pytz = types.SimpleNamespace(utc=timezone.utc)
        tree = ast.parse(MAIN_SCRIPT.read_text(encoding="utf-8"))
        ns = {"re": re, "pytz": fake_pytz, "datetime": datetime, "timedelta": timedelta, "Path": Path,
              "Optional": Optional, "KST": timezone(timedelta(hours=9))}
        for node in tree.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "MP4_EPOCH":
                exec(compile(ast.Module([node], []), str(MAIN_SCRIPT), "exec"), ns)
        for name in ("read_mp4_creation_date", "has_explicit_recording_date", "dated_recording_path"):
            ns[name] = _load_function(MAIN_SCRIPT, name, ns)
        self.ns = ns

    def _m4a(self, when_utc, version=0):
        secs = int((when_utc - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds())
        width = 8 if version == 1 else 4
        mvhd = b"mvhd" + bytes([version, 0, 0, 0]) + secs.to_bytes(width, "big") * 2 + b"\x00" * 80
        return b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 5000 + b"moov" + mvhd

    def test_read_mp4_creation_date(self):
        import tempfile

        cases = [
            (datetime(2026, 12, 7, 6, 56, 2, tzinfo=timezone.utc), 0, "2026-12-07"),
            (datetime(2026, 12, 7, 16, 30, tzinfo=timezone.utc), 0, "2026-12-08"),  # 한국 시각으로 다음 날
            (datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc), 1, "2026-11-30"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for when, version, expected in cases:
                with self.subTest(when=when, version=version):
                    f = Path(tmp) / "정신 1.m4a"
                    f.write_bytes(self._m4a(when, version))
                    self.assertEqual(self.ns["read_mp4_creation_date"](f), expected)
            empty = Path(tmp) / "x.m4a"
            empty.write_bytes(b"no atoms here")
            self.assertIsNone(self.ns["read_mp4_creation_date"](empty))

    def test_dated_recording_path(self):
        base = Path("recordings")
        cases = [
            ("정신 1.m4a", "2026-12-07", "2026-12-07_정신 1.m4a"),
            ("정신2.m4a", "2026-12-07", "2026-12-07_정신2.m4a"),
            ("음성 261207_163832.m4a", "2026-12-07", "음성 261207_163832.m4a"),
            ("2026-12-01_삼킴재활 11주차.m4a", "2026-12-07", "2026-12-01_삼킴재활 11주차.m4a"),
            ("ADL 12.m4a", None, "ADL 12.m4a"),
        ]
        for name, real, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.ns["dated_recording_path"](base / name, name, real).name, expected)


class TestFullLectureNotes(unittest.TestCase):
    """강의 전체 정리 노트: 전사본 헤더 제거, 저장 경로, 제목 단계 내리기, 프롬프트."""

    def setUp(self):
        from typing import Any, Dict, List

        self.ns = {"re": re, "Path": Path, "List": List, "Dict": Dict, "Any": Any, "FULL_NOTES_DIR": Path("/x/docs/data/fullnotes")}

    def test_strip_transcript_header(self):
        fn = _load_function(MAIN_SCRIPT, "strip_transcript_header", self.ns)
        sample = (
            "# 🎙️ 2026-11-01 | [감각과인지재활] 10주차 - 시지각 재활 (전체 전사본)\n\n"
            "- **녹음 일자**: 2026-11-01\n- **과목명**: 감각과인지재활\n"
            "- **원본 파일**: `recordings/2026-11-01_감인 1.m4a`\n\n---\n\n[00:00]\n오늘은 편측 무시를 봅니다.\n"
        )
        for raw, expected in [
            (sample, "[00:00]\n오늘은 편측 무시를 봅니다."),
            ("[00:00]\n헤더 없는 전사본", "[00:00]\n헤더 없는 전사본"),
            ("", ""),
        ]:
            with self.subTest(raw=raw[:20]):
                self.assertEqual(fn(raw), expected)

    def test_full_notes_path_for_lecture(self):
        fn = _load_function(MAIN_SCRIPT, "full_notes_path_for_lecture", self.ns)
        for lec_id, expected in [
            ("1f0feafd1972", "1f0feafd1972.md"),
            ("../../etc/passwd", "etcpasswd.md"),
        ]:
            with self.subTest(lec_id=lec_id):
                self.assertEqual(fn(lec_id).name, expected)
                self.assertEqual(fn(lec_id).parent, Path("/x/docs/data/fullnotes"))
        with self.assertRaises(ValueError):
            fn("")

    def test_demote_markdown_headings(self):
        fn = _load_function(MAIN_SCRIPT, "demote_markdown_headings", self.ns)
        for raw, expected in [
            ("## 편측 무시\n- 정의", "### 편측 무시\n- 정의"),
            ("### 평가도구\n#해시태그 아님", "#### 평가도구\n#해시태그 아님"),
            ("```\n## 코드 안\n```", "```\n## 코드 안\n```"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(fn(raw), expected)

    def test_split_transcript_chunks(self):
        fn = _load_function(MAIN_SCRIPT, "split_transcript_chunks", self.ns)
        body = "\n".join(f"[{m:02d}:00]\n" + "가" * 300 for m in range(40))
        for text, max_chars, expect_min in [
            (body, 2000, 6),
            ("[00:00]\n짧은 강의", 9000, 1),
            ("나" * 5000, 2000, 3),
        ]:
            with self.subTest(max_chars=max_chars, length=len(text)):
                chunks = fn(text, max_chars)
                self.assertGreaterEqual(len(chunks), expect_min)
                self.assertTrue(all(len(c) <= max_chars for c in chunks))
                self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))
        self.assertEqual(fn(""), [])

    def test_merge_deep_articles(self):
        fn = _load_function(MAIN_SCRIPT, "merge_deep_articles", self.ns)
        original = [
            {"article_title": "편측 무시", "why_important": "자주 출제", "article_body": "짧은 본문"},
            {"article_title": "VFSS", "why_important": "삼킴 평가", "article_body": "원래 본문이 꽤 깁니다"},
        ]
        for generated, expected_bodies in [
            (
                [{"article_title": "x", "why_important": "새 이유", "article_body": "### 개념 정의\n아주 긴 새 본문"}, {"article_body": "짧음"}],
                ["### 개념 정의\n아주 긴 새 본문", "원래 본문이 꽤 깁니다"],
            ),
            ([], ["짧은 본문", "원래 본문이 꽤 깁니다"]),
            ("잘못된 응답", ["짧은 본문", "원래 본문이 꽤 깁니다"]),
        ]:
            with self.subTest(generated=str(generated)[:30]):
                merged = fn(original, generated)
                self.assertEqual([m["article_body"] for m in merged], expected_bodies)
                self.assertEqual([m["article_title"] for m in merged], ["편측 무시", "VFSS"])

    def test_articles_path_for_lecture(self):
        ns = dict(self.ns, ARTICLES_DIR=Path("/x/docs/data/articles"))
        fn = _load_function(MAIN_SCRIPT, "articles_path_for_lecture", ns)
        self.assertEqual(fn("1f0feafd1972"), Path("/x/docs/data/articles/1f0feafd1972.json"))
        with self.assertRaises(ValueError):
            fn("../")

    def test_build_full_notes_prompt(self):
        fn = _load_function(MAIN_SCRIPT, "build_full_notes_prompt", self.ns)
        prompt = fn("삼킴재활", "2026-11-20", "VFSS 해석", "[00:00]\n오늘은 VFSS를 봅니다.", 2, 3)
        for part in ["삼킴재활", "2026-11-20", "VFSS 해석", "오늘은 VFSS를 봅니다.", "모든 주제", "3개 부분 중 2번째"]:
            with self.subTest(part=part):
                self.assertIn(part, prompt)


class TestLectureDelete(unittest.TestCase):
    """잘못 올라간 강의 삭제: id 정리, 상태에서 빼기, 지울 파일 경로 제한, 노션 id 추출, 삭제 목록 유지."""

    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(MAIN_SCRIPT.parent))
        self.mod = importlib.import_module("lecture_delete")

    def test_normalize_lecture_ids(self):
        for raw, expected in [
            (["1f0feafd1972", " 020a6e832ab3 "], ["1f0feafd1972", "020a6e832ab3"]),
            ("1f0feafd1972,1f0feafd1972", ["1f0feafd1972"]),
            (["../../etc", "", None, "a b"], []),
            (None, []),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(self.mod.normalize_lecture_ids(raw), expected)

    def test_apply_lecture_deletions(self):
        state = {
            "lectures": [{"id": "aaaaaa111111"}, {"id": "bbbbbb222222"}],
            "tasks": [
                {"id": "aaaaaa111111_task_0", "lecture_id": "aaaaaa111111"},
                {"id": "aaaaaa111111_task_1"},
                {"id": "kakao_x", "lecture_id": ""},
                {"id": "bbbbbb222222_task_0", "lecture_id": "bbbbbb222222"},
            ],
            "processed_hashes": {"h": "aaaaaa111111"},
        }
        removed, task_count = self.mod.apply_lecture_deletions(state, ["aaaaaa111111"])
        self.assertEqual([l["id"] for l in removed], ["aaaaaa111111"])
        self.assertEqual(task_count, 2)
        self.assertEqual([l["id"] for l in state["lectures"]], ["bbbbbb222222"])
        self.assertEqual([t["id"] for t in state["tasks"]], ["kakao_x", "bbbbbb222222_task_0"])
        self.assertIn("h", state["processed_hashes"])  # 다시 분석되지 않도록 해시는 유지

    def test_lecture_file_paths_stay_inside_allowed_folders(self):
        root = Path("/repo")
        lec = {
            "id": "1f0feafd1972",
            "note_path": "notes/삼킴재활/2026-11-20_VFSS.md",
            "transcript_path": "transcripts/삼킴재활/2026-11-20_VFSS.md",
        }
        names = [p.as_posix() for p in self.mod.lecture_file_paths(root, lec)]
        self.assertEqual(
            names,
            [
                "/repo/notes/삼킴재활/2026-11-20_VFSS.md",
                "/repo/transcripts/삼킴재활/2026-11-20_VFSS.md",
                "/repo/docs/data/fullnotes/1f0feafd1972.md",
                "/repo/docs/data/articles/1f0feafd1972.json",
                "/repo/docs/data/pdfnotes/1f0feafd1972.json",
                "/repo/docs/data/booknotes/1f0feafd1972.json",
            ],
        )
        for bad in ["docs/data/lectures.json", "notes/../docs/data/lectures.json", "/etc/passwd", "scripts/x.py"]:
            with self.subTest(bad=bad):
                paths = self.mod.lecture_file_paths(root, {"id": "x", "note_path": bad})
                self.assertEqual(paths, [])

    def test_notion_page_id_from_url(self):
        for url, expected in [
            ("https://www.notion.so/16-abcdef0123456789abcdef0123456789", "abcdef0123456789abcdef0123456789"),
            ("https://notion.so/abcdef01-2345-6789-abcd-ef0123456789?pvs=4", "abcdef0123456789abcdef0123456789"),
            ("", ""),
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.mod.notion_page_id_from_url(url), expected)

    def test_delete_lectures_records_ids_and_removes_files(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            note = root / "notes" / "삼킴재활" / "2026-11-20_x.md"
            note.parent.mkdir(parents=True)
            note.write_text("x", encoding="utf-8")
            deleted_file = root / "docs" / "data" / "deleted_lectures.json"
            state = {"lectures": [{"id": "aaaaaa111111", "note_path": "notes/삼킴재활/2026-11-20_x.md"}], "tasks": []}
            count = self.mod.delete_lectures(state, ["aaaaaa111111"], root, deleted_file)
            self.assertEqual(count, 1)
            self.assertFalse(note.exists())
            self.assertEqual(self.mod.load_deleted_ids(deleted_file), {"aaaaaa111111"})
            self.assertEqual(state["lectures"], [])


class TestDrivePdfIndex(unittest.TestCase):
    """Drive 강의자료 PDF 목록: 날짜·주차 추정, 과목 폴더, 정렬·중복 제거, 공개 폴더 파싱, 변경 시에만 쓰기."""

    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(MAIN_SCRIPT.parent))
        self.mod = importlib.import_module("pdf_index")

    def test_guess_date_from_name(self):
        for name, expected in [
            ("2026-11-20_삼킴재활 12주차.pdf", "2026-11-20"),
            ("20261120 교안.pdf", "2026-11-20"),
            ("261120 자료.pdf", "2026-11-20"),
            ("11.20 교안.pdf", "2026-11-20"),
            ("11월 20일 강의.pdf", "2026-11-20"),
            ("13.45 잘못된 날짜.pdf", ""),
            ("강의자료.pdf", ""),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.mod.guess_date_from_name(name, 2026), expected)

    def test_guess_week_from_name(self):
        for name, expected in [
            ("삼킴재활 12주차.pdf", 12),
            ("ADL 3주 교안.pdf", 3),
            ("Week3_slides.pdf", 3),
            ("W05.pdf", 5),
            ("2026.pdf", None),
            ("Review.pdf", None),
            ("123주차.pdf", None),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.mod.guess_week_from_name(name), expected)

    def test_course_from_folders(self):
        for folders, expected in [
            (["pdf", "삼킴재활"], "삼킴재활"),
            (["삼킴재활"], "삼킴재활"),
            (["삼킴재활", "강의자료"], "삼킴재활"),
            (["PDF"], "미분류"),
            ([], "미분류"),
        ]:
            with self.subTest(folders=folders):
                self.assertEqual(self.mod.course_from_folders(folders), expected)

    def test_sort_and_dedupe(self):
        entries = [
            {"id": "a", "name": "1주차.pdf", "course": "삼킴재활", "date": "2026-09-01"},
            {"id": "b", "name": "12주차.pdf", "course": "삼킴재활", "date": "2026-11-20"},
            {"id": "c", "name": "x.pdf", "course": "ADL", "date": ""},
            {"id": "b", "name": "중복.pdf", "course": "삼킴재활", "date": "2026-11-20"},
        ]
        self.assertEqual([e["id"] for e in self.mod.sort_pdf_entries(entries)], ["c", "b", "a"])

    def test_parse_public_folder_entries(self):
        html = (
            '<div class="flip-entry" id="entry-F1"><a href="https://drive.google.com/drive/folders/F1"></a>'
            '<div class="flip-entry-title">pdf</div></div>'
            '<div class="flip-entry" id="entry-P1"><div class="flip-entry-title">12주차 교안.pdf</div></div>'
            '<div class="flip-entry" id="entry-A1"><div class="flip-entry-title">녹음.m4a</div></div>'
        )
        items = self.mod.parse_public_folder_entries(html)
        self.assertEqual(
            [(i["id"], i["is_folder"]) for i in items], [("F1", True), ("P1", False), ("A1", False)]
        )

    def test_write_pdf_index_only_when_changed(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "docs" / "data" / "pdfs.json"
            entry = self.mod.build_pdf_entry("P1", "12주차 교안.pdf", ["pdf", "삼킴재활"], ref_year=2026)
            self.assertEqual(entry["course"], "삼킴재활")
            self.assertEqual(entry["week"], 12)
            self.assertTrue(self.mod.write_pdf_index(path, [entry]))
            self.assertFalse(self.mod.write_pdf_index(path, [entry]))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["files"][0]["id"], "P1")


class TestZipPdfIndex(unittest.TestCase):
    """zip으로 올린 강의자료: 한글 파일명 복원, PDF만 골라내기, 과목은 zip 이름으로."""

    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(MAIN_SCRIPT.parent))
        self.mod = importlib.import_module("pdf_index")

    def _zip(self, names):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name in names:
                zf.writestr(name, b"%PDF-1.4 test")
        return buf.getvalue()

    def test_update_pdf_index_keeps_list_without_folder_ids(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pdfs.json"
            old = [
                {"id": "1PdfAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "name": "01 지역사회작업치료의 이해.pdf", "course": "지역사회재활", "root": "rootA"},
                {"id": "1PdfBBBBBBBBBBBBBBBBBBBBBBBBBBBBB", "name": "5. 지각.pdf", "course": "감각과인지재활", "root": "rootB"},
            ]
            path.write_text(json.dumps({"updated_at": "x", "files": old}, ensure_ascii=False), encoding="utf-8")
            for folder_ids in ([], [""], None):
                with self.subTest(folder_ids=folder_ids):
                    self.assertEqual(self.mod.update_pdf_index(folder_ids, path), 2)
                    self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["files"]), 2)

            # 폴더 하나만 읽으면(rootB 를 읽다 실패) 읽지 않은 rootA 항목도 남아 있어야 함
            orig = self.mod.scan_folder
            self.mod.scan_folder = lambda root, sa, norm: (_ for _ in ()).throw(RuntimeError("drive down"))
            try:
                self.assertEqual(self.mod.update_pdf_index(["rootB"], path), 2)
            finally:
                self.mod.scan_folder = orig
            names = sorted(f["name"] for f in json.loads(path.read_text(encoding="utf-8"))["files"])
            self.assertEqual(names, ["01 지역사회작업치료의 이해.pdf", "5. 지각.pdf"])

    def _main_normalize(self):
        import ast

        tree = ast.parse(MAIN_SCRIPT.read_text(encoding="utf-8"))
        aliases = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "COURSE_ALIASES"
        )
        ns = {"re": re, "COURSE_ALIASES": aliases}
        return _load_function(MAIN_SCRIPT, "normalize_course_name", ns)

    def test_build_audio_entry(self):
        norm = self._main_normalize()
        cases = [
            ("삼킴재활_시험대비_03.mp3", [], "삼킴재활", 3),
            ("사례기반정신사회작업치료학_시험대비_07.mp3", ["시험 대비 음성"], "사례기반 정신사회작업치료학", 7),
            ("지역사회재활_시험대비.mp3", [], "지역사회재활", 1),
            ("1부.m4a", ["시험 대비 음성", "일상생활활동"], "일상생활활동", 1),
        ]
        for name, folders, course, part in cases:
            with self.subTest(name=name):
                self.assertTrue(self.mod.is_exam_audio(name, folders))
                e = self.mod.build_audio_entry("1AudioAAAAAAAAAAAAAAAAAAAAAAAAAA", name, folders, normalize_course=norm)
                self.assertEqual((e["course"], e["part"], e["kind"]), (course, part, "audio"))
        self.assertFalse(self.mod.is_exam_audio("12주차.pdf", ["시험 대비 음성"]))
        self.assertFalse(self.mod.is_exam_audio("2026-12-01_삼킴재활 14주차.m4a", ["삼킴재활"]))

    def test_update_pdf_index_splits_audio(self):
        import json
        import tempfile

        pdf = self.mod.build_pdf_entry("1PdfAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "12주차.pdf", ["삼킴재활"], ref_year=2026)
        aud2 = self.mod.build_audio_entry("1AudBBBBBBBBBBBBBBBBBBBBBBBBBBBBB", "삼킴재활_시험대비_02.mp3", [])
        aud1 = self.mod.build_audio_entry("1AudAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "삼킴재활_시험대비_01.mp3", [])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pdfs.json"
            orig_scan, orig_fill = self.mod.scan_folder, self.mod.fill_sizes
            self.mod.scan_folder = lambda root, sa, norm: ([dict(pdf), dict(aud2), dict(aud1)], [])
            self.mod.fill_sizes = lambda entries, old: None
            try:
                self.assertEqual(self.mod.update_pdf_index(["rootA"], path), 1)
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual([f["name"] for f in data["files"]], ["12주차.pdf"])
                self.assertEqual([a["part"] for a in data["audio"]], [1, 2])
                # 폴더를 못 읽어도 음성 목록은 남아 있어야 함
                self.mod.scan_folder = lambda root, sa, norm: (_ for _ in ()).throw(RuntimeError("drive down"))
                self.mod.update_pdf_index(["rootA"], path)
                self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["audio"]), 2)
            finally:
                self.mod.scan_folder, self.mod.fill_sizes = orig_scan, orig_fill

    def test_decode_zip_member_name(self):
        import zipfile

        for raw, expected in [
            ("12주차 삼킴.pdf".encode("cp949").decode("cp437"), "12주차 삼킴.pdf"),
            ("slides.pdf", "slides.pdf"),
        ]:
            with self.subTest(expected=expected):
                info = zipfile.ZipInfo(raw)
                info.flag_bits = 0
                self.assertEqual(self.mod.decode_zip_member_name(info), expected)

    def test_list_zip_pdf_members(self):
        data = self._zip(["삼킴재활/12주차 VFSS.pdf", "__MACOSX/._a.pdf", "메모.txt", "Week3_slides.pdf"])
        members = self.mod.list_zip_pdf_members(data)
        self.assertEqual([m["name"] for m in members], ["12주차 VFSS.pdf", "Week3_slides.pdf"])
        self.assertEqual([m["index"] for m in members], [0, 3])
        self.assertEqual(self.mod.read_zip_member(data, 3), b"%PDF-1.4 test")

    def test_build_zip_entries_course_from_zip_name(self):
        data = self._zip(["자료/12주차 VFSS.pdf"])
        for zip_name, expected in [("삼킴재활.zip", "삼킴재활"), ("사례기반.zip", "사례기반 정신사회작업치료학"), ("ADL.zip", "일상생활활동")]:
            with self.subTest(zip_name=zip_name):
                import ast
                import re

                tree = ast.parse(MAIN_SCRIPT.read_text(encoding="utf-8"))
                aliases = next(
                    ast.literal_eval(node.value)
                    for node in tree.body
                    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "COURSE_ALIASES"
                )
                ns = {"re": re, "COURSE_ALIASES": aliases}
                ns["normalize_course_name"] = _load_function(MAIN_SCRIPT, "normalize_course_name", ns)
                entries = self.mod.build_zip_entries("ZIPID", zip_name, [], data, normalize_course=ns["normalize_course_name"], ref_year=2026)
                self.assertEqual(len(entries), 1)
                e = entries[0]
                self.assertEqual(e["id"], "ZIPID~0")
                self.assertEqual(e["course"], expected)
                self.assertEqual(e["week"], 12)
                self.assertEqual((e["zip_id"], e["zip_index"]), ("ZIPID", 0))

    def test_expand_zips_reuses_cached_entries(self):
        old = [{"id": "Z~0", "zip_id": "Z", "name": "a.pdf", "course": "삼킴재활", "modified": ""}]
        calls = []
        orig = self.mod.download_drive_file
        self.mod.download_drive_file = lambda fid, timeout=120: calls.append(fid) or b""
        try:
            out = self.mod.expand_zips([("Z", "삼킴재활.zip", [], "")], old)
        finally:
            self.mod.download_drive_file = orig
        self.assertEqual(out, old)
        self.assertEqual(calls, [])


class TestPdfStudy(unittest.TestCase):
    """강의 ↔ PDF 짝짓기, 녹음 Drive id 찾기, Gemini 결과 정리."""

    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(MAIN_SCRIPT.parent))
        self.mod = importlib.import_module("pdf_study")

    def test_lecture_terms(self):
        lec = {"key_terms": [{"term": "구강기 (Oral Phase)"}, {"term": "VFSS/FEES"}, {"term": "a"}]}
        self.assertEqual(self.mod.lecture_terms(lec), ["구강기", "oralphase", "vfss", "fees"])

    def test_score_and_pick_best_pdf(self):
        lec = {"lecture_title": "12주차 - 삼킴 평가", "recorded_date": "2026-11-20",
               "key_terms": [{"term": "VFSS"}, {"term": "구강기"}, {"term": "인두기"}]}
        a = {"id": "a", "week": 12}
        b = {"id": "b", "week": 3}
        sa = self.mod.score_pdf_for_lecture(lec, a, "12주차 VFSS 검사와 구강 기 단계")
        sb = self.mod.score_pdf_for_lecture(lec, b, "인두기 설명")
        self.assertEqual((sa, sb), (5, 1))
        self.assertEqual(self.mod.pick_best_pdf([(sb, b), (sa, a)]), a)
        self.assertIsNone(self.mod.pick_best_pdf([(1, b)]))
        self.assertIsNone(self.mod.pick_best_pdf([]))

    def test_audio_drive_id_for_lecture(self):
        ids = {"D1": {"name": "사례기반 16.m4a"}, "D2": {"name": "ADL 1.m4a"}}
        for src, expected in [
            ("recordings/2026-12-03_사례기반 16.m4a", "D1"),
            ("recordings/ADL 1.m4a", "D2"),
            ("recordings/2026-12-03_없음.m4a", ""),
            ("", ""),
        ]:
            with self.subTest(src=src):
                self.assertEqual(self.mod.audio_drive_id_for_lecture({"source_file": src}, ids), expected)

    def test_normalize_points(self):
        raw = [
            {"page": 2, "quote": "구강기", "said": "혀가 중요", "timestamp": "[12:34]", "explanation": "x", "exam": True},
            {"page": 2, "quote": "b", "said": "s", "timestamp": "1:02:10", "explanation": "", "exam": False},
            {"page": 9, "quote": "범위 밖", "said": "s", "timestamp": "00:10"},
            {"page": "1", "quote": "", "said": "", "timestamp": "00:10"},
            {"page": 1, "quote": "q", "said": "s", "timestamp": "약 10분"},
            "garbage",
        ]
        pages = self.mod.normalize_points(raw, 5)
        self.assertEqual([p["page"] for p in pages], [1, 2])
        self.assertEqual(pages[0]["points"][0]["timestamp"], "")
        self.assertEqual([pt["timestamp"] for pt in pages[1]["points"]], ["12:34", "1:02:10"])
        self.assertTrue(pages[1]["points"][0]["exam"])


class TestExamRangeAndExclusion(unittest.TestCase):
    """시험범위 발언 → PDF 쪽 범위 계산, 사용자가 제외한 자료 막기."""

    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(MAIN_SCRIPT.parent))
        self.study = importlib.import_module("pdf_study")
        self.index = importlib.import_module("pdf_index")

    def test_is_excluded_pdf(self):
        for name, expected in [
            ("12. 정신작업치료사례.pdf", True),
            ("정신 작업치료 사례 모음.pdf", True),
            ("11. 치료적 관계형성.pdf", False),
            ("", False),
        ]:
            with self.subTest(name=name):
                self.assertEqual(self.index.is_excluded_pdf(name), expected)

    def test_zip_skips_excluded_pdf(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("11. 치료적 관계형성.pdf", b"%PDF")
            zf.writestr("12. 정신작업치료사례.pdf", b"%PDF")
        names = [m["name"] for m in self.index.list_zip_pdf_members(buf.getvalue())]
        self.assertEqual(names, ["11. 치료적 관계형성.pdf"])

    def test_normalize_markers(self):
        raw = [
            {"page": 4, "kind": "start", "exam_name": "기말고사 범위", "said": "여기부터 기말", "timestamp": "12:34"},
            {"page": 9, "kind": "END", "exam_name": "", "said": "여기까지", "timestamp": "[40:00]"},
            {"page": 99, "kind": "start", "exam_name": "기말고사", "said": "", "timestamp": "1:00"},
            {"page": 2, "kind": "maybe", "exam_name": "기말고사", "said": "", "timestamp": "1:00"},
        ]
        out = self.study.normalize_markers(raw, 20)
        self.assertEqual([(m["page"], m["kind"], m["exam_name"]) for m in out], [(4, "start", "기말고사"), (9, "end", "시험")])
        self.assertEqual(out[1]["timestamp"], "40:00")

    def test_compute_exam_range(self):
        def mk(page, kind, date="2026-12-01", exam="기말고사", ts="10:00"):
            return {"page": page, "kind": kind, "exam_name": exam, "recorded_date": date, "timestamp": ts}

        cases = [
            ("start only → PDF 끝까지", [mk(5, "start")], 30, (5, 30, [])),
            ("start + end", [mk(5, "start"), mk(18, "end")], 30, (5, 18, [])),
            ("include only", [mk(7, "include"), mk(3, "include")], 30, (3, 7, [])),
            ("exclude inside", [mk(5, "start"), mk(9, "exclude"), mk(40, "exclude")], 30, (5, 30, [9])),
            ("latest exam wins", [mk(2, "start", "2026-10-01", "중간고사"), mk(12, "start", "2026-12-01")], 30, (12, 30, [])),
        ]
        for label, markers, n, expected in cases:
            with self.subTest(label=label):
                rng = self.study.compute_exam_range(markers, n)
                self.assertEqual((rng["start_page"], rng["end_page"], rng["excluded_pages"]), expected)
        self.assertIsNone(self.study.compute_exam_range([], 30))
        self.assertIsNone(self.study.compute_exam_range([mk(3, "exclude")], 30))

    def test_build_exam_ranges(self):
        notes = [
            {"lecture_id": "L1", "pdf_id": "P1", "num_pages": 20, "audio_drive_id": "A1",
             "exam_markers": [{"page": 6, "kind": "start", "exam_name": "기말고사", "said": "여기부터", "timestamp": "05:00"}]},
            {"lecture_id": "L2", "pdf_id": "P1", "num_pages": 20, "audio_drive_id": "A2",
             "exam_markers": [{"page": 15, "kind": "end", "exam_name": "기말고사", "said": "여기까지", "timestamp": "30:00"}]},
            {"lecture_id": "L3", "pdf_id": "P2", "num_pages": 10, "exam_markers": []},
        ]
        lectures = {"L1": {"recorded_date": "2026-11-20"}, "L2": {"recorded_date": "2026-11-27"}}
        out = self.study.build_exam_ranges(notes, lectures)
        self.assertEqual(list(out), ["P1"])
        self.assertEqual((out["P1"]["start_page"], out["P1"]["end_page"]), (6, 15))
        self.assertEqual({m["audio_drive_id"] for m in out["P1"]["markers"]}, {"A1", "A2"})


class TestTextbookLinking(unittest.TestCase):
    """교재(책) 연결: 책 표시·크기, 녹음/슬라이드 쪽수 찾기, 인쇄 쪽수↔PDF 쪽 차이, 세 가지 근거 대조."""

    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(MAIN_SCRIPT.parent))
        self.index = importlib.import_module("pdf_index")
        self.study = importlib.import_module("pdf_study")
        self.book = importlib.import_module("book_study")

    def test_parse_content_range_total(self):
        for header, expected in [
            ("bytes 0-0/176748502", 176748502),
            ("bytes */1234", 1234),
            ("", None),
            ("bytes 0-0/*", None),
        ]:
            with self.subTest(header=header):
                self.assertEqual(self.index.parse_content_range_total(header), expected)

    def test_fill_sizes_marks_book_and_reuses_known_size(self):
        calls = []

        def probe(file_id):
            calls.append(file_id)
            return 176748502

        entries = [
            {"id": "BOOK", "name": "정신사회작업치료학_인식됨 3.pdf"},
            {"id": "OLD", "name": "small.pdf"},
            {"id": "z~1", "name": "slide.pdf", "zip_id": "z", "size": 90 * 1024 * 1024},
        ]
        self.index.fill_sizes(entries, [{"id": "OLD", "size": 5000}], probe=probe)
        self.assertEqual(calls, ["BOOK"])
        self.assertEqual(entries[0]["kind"], "book")
        self.assertEqual(entries[1]["size"], 5000)
        self.assertNotIn("kind", entries[1])
        self.assertNotIn("kind", entries[2])  # zip 안 PDF는 슬라이드

    def test_root_pdf_course_from_file_name(self):
        def normalize(raw):
            return "사례기반 정신사회작업치료학" if "정신사회" in raw else raw

        entry = self.index.build_pdf_entry("B", "정신사회작업치료학_인식됨 3.pdf", [], normalize_course=normalize)
        self.assertEqual(entry["course"], "사례기반 정신사회작업치료학")
        other = self.index.build_pdf_entry("C", "무제.pdf", [], normalize_course=normalize)
        self.assertEqual(other["course"], "미분류")

    def test_slide_scoring_uses_pdf_name(self):
        lec = {"lecture_title": "15주차 - 치료적 관계 형성과 라포(Rapport) 구축", "key_terms": [{"term": "라포 (Rapport)"}]}
        good = self.study.score_pdf_for_lecture(lec, {"name": "11. 치료적 관계형성.pdf"}, "라포")
        bad = self.study.score_pdf_for_lecture(lec, {"name": "8. 행동치료기법.pdf"}, "라포")
        self.assertGreater(good, bad)
        self.assertGreaterEqual(good, self.study.MIN_MATCH_SCORE)

    def test_find_spoken_citations(self):
        text = (
            "[12:58] 214페이지에 보시면 전체적으로는\n"
            "[31:20] 215페이지부터 216페이지\n"
            "[2:53] 388쪽에서 389쪽에 있고요\n"
            "[1:02:10] 페이지 밑에 341쪽에 쓰인 게\n"
            "[12:58] 214페이지에 보시면 또\n"
            "그냥 이야기 12월 10일\n"
        )
        got = [(c["printed_page"], c["timestamp"]) for c in self.book.find_spoken_citations(text)]
        self.assertEqual(got, [(214, "12:58"), (215, "31:20"), (216, "31:20"), (388, "2:53"), (389, "2:53"), (341, "1:02:10")])

    def test_find_slide_page_refs(self):
        pages = ["약물치료\n- 진정성\np341", "교재 p.120-122 참고", "슬라이드 3 / 12, 2024년 통계 45%", "pp 12~40", "평가 99쪽"]
        got = [(r["slide_page"], r["printed_page"]) for r in self.book.find_slide_page_refs(pages)]
        self.assertEqual(got, [(1, 341), (2, 120), (2, 121), (2, 122), (4, 12), (5, 99)])

    def test_detect_page_offset(self):
        pages = ["차례"] * 18 + [f"본문 내용\n문장\n{n}" for n in range(1, 30)]
        pages[25] = "그림만 있는 쪽"
        self.assertEqual(self.book.detect_page_offset(pages), 18)
        self.assertIsNone(self.book.detect_page_offset(["글만", "있음"]))
        self.assertEqual(self.book.printed_to_pdf_page(341, 18, 544), 359)
        self.assertIsNone(self.book.printed_to_pdf_page(600, 18, 544))

    def test_candidates_and_triple_check(self):
        spoken = self.book.find_spoken_citations("[03:44] 341쪽에 쓰인 게\n[46:28] 300페이지가 어디냐면")
        slides = [{"slide_page": 3, "printed_page": 341, "pdf_id": "z~5", "pdf_name": "10. 조현병.pdf"}]
        cands = self.book.build_candidates(spoken, slides, [], 18, 544)
        self.assertEqual(sorted(cands), [318, 359])
        self.assertEqual(cands[359]["spoken"], ["03:44"])
        self.assertEqual(cands[359]["slides"][0]["page"], 3)
        book_pages = [""] * 544
        book_pages[358] = "번스타인에 의하면 항정신병 약물은 세 가지 종류로 나뉜다.\n341"
        raw = [
            {"page": 359, "quote": "항정신병 약물은 세 가지 종류", "said": "약물 세 종류", "timestamp": "", "exam": True, "slide_page": 3},
            {"page": 318, "quote": "책에 없는 문장", "said": "알코올", "timestamp": "46:28", "exam": False, "slide_page": 0},
            {"page": 100, "quote": "후보 아님", "said": "x", "timestamp": "", "exam": True, "slide_page": 0},
        ]
        refs = self.book.normalize_book_refs(raw, cands, book_pages)
        self.assertEqual([r["page"] for r in refs], [359, 318])
        first = refs[0]
        self.assertEqual(first["printed_page"], 341)
        self.assertEqual(first["checks"], {"spoken": True, "slide": True, "text": True})
        self.assertEqual(first["timestamp"], "03:44")  # 비어 있으면 녹음에서 말한 시각
        self.assertEqual(first["slide"]["pdf_id"], "z~5")
        self.assertEqual(refs[1]["quote"], "")  # 책 본문에 없는 인용은 버림
        self.assertFalse(refs[1]["checks"]["text"])

    def test_printed_page_answers_and_front_matter(self):
        cands = self.book.build_candidates(
            [{"printed_page": 246, "timestamp": "02:04", "text": ""}], [], [6], 18, 544
        )
        self.assertIsNone(cands[6]["printed_page"])  # 책 앞부분(차례 등)은 인쇄 쪽수 없음
        book_pages = [""] * 544
        book_pages[263] = "치료적 관계 형성의 원리"
        raw = [{"page": 246, "quote": "치료적 관계 형성", "said": "라포", "timestamp": "02:04", "exam": True, "slide_page": 0}]
        refs = self.book.normalize_book_refs(raw, cands, book_pages)
        self.assertEqual([(r["page"], r["printed_page"]) for r in refs], [(264, 246)])
        self.assertTrue(refs[0]["checks"]["text"])

    def test_clean_slide_refs(self):
        refs = [{"slide_page": 12, "printed_page": 12}, {"slide_page": 3, "printed_page": 341}]
        self.assertEqual(self.book.clean_slide_refs(refs), [{"slide_page": 3, "printed_page": 341}])

    def test_book_is_not_slide_candidate(self):
        self.assertTrue(self.index.is_book_entry({"id": "b", "size": 176748502}))
        self.assertTrue(self.index.is_book_entry({"id": "b", "kind": "book"}))
        self.assertFalse(self.index.is_book_entry({"id": "s", "size": 900000}))

class TestEventEnv(unittest.TestCase):
    """공개 로그에 안 찍히게 이벤트 파일에서 입력을 읽어 환경변수로 넘기는 도우미."""

    @classmethod
    def setUpClass(cls):
        import importlib.util

        path = Path(__file__).resolve().parent.parent / "scripts" / "ci" / "event_env.py"
        spec = importlib.util.spec_from_file_location("event_env", path)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_build_env_inputs(self):
        event = {"inputs": {"file_path": "recordings/삼킴재활/2026-12-01_녹음.m4a", "course_name": "", "max_files": 3}}
        for pair, name, expected in [
            ("TARGET_FILE_PATH=inputs.file_path", "TARGET_FILE_PATH", "recordings/삼킴재활/2026-12-01_녹음.m4a"),
            ("OVERRIDE_COURSE_NAME=inputs.course_name", "OVERRIDE_COURSE_NAME", ""),
            ("MAX_FILES=inputs.max_files", "MAX_FILES", "3"),
            ("MISSING=inputs.none", "MISSING", ""),
            ("DEEP=inputs.file_path.x", "DEEP", ""),
        ]:
            with self.subTest(pair=pair):
                self.assertEqual(self.mod.build_env([pair], "workflow_dispatch", event)[name], expected)

    def test_sync_event_env(self):
        import json

        cases = [
            ("repository_dispatch", {"action": "kakao", "client_payload": {"room": "작업치료 3학년", "text": "과제 12/5까지"}},
             "kakao", {"room": "작업치료 3학년", "text": "과제 12/5까지"}),
            ("repository_dispatch", {"action": None}, "all", {}),
            ("workflow_dispatch", {"inputs": {"mode": "kakao_text", "room_name": "공지방", "text_content": "시험 범위"}},
             "kakao_text", {"room": "공지방", "text": "시험 범위", "skip_filter": True}),
            ("workflow_dispatch", {"inputs": {"mode": ""}}, "all", None),
            ("schedule", {}, "all", None),
        ]
        for event_name, event, mode, payload in cases:
            with self.subTest(event_name=event_name, mode=mode):
                env = self.mod.build_env(["SYNC_EVENT=1"], event_name, event)
                self.assertEqual(env["SYNC_EVENT_TYPE"], mode)
                if payload is None:
                    self.assertNotIn("SYNC_PAYLOAD_JSON", env)
                else:
                    self.assertEqual(json.loads(env["SYNC_PAYLOAD_JSON"]), payload)


class TestLmsVideoToStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import lms_video_to_study
        cls.mod = lms_video_to_study

    def test_parse_week_and_title(self):
        cases = [
            ("09주차_9-1. 페르메이르.mp4", (9, "9-1. 페르메이르")),
            ("14주차_로댕-칼레의 시민.mp4", (14, "로댕-칼레의 시민")),
            ("특강_명작.mp4", (None, "특강_명작")),
        ]
        for fname, expected in cases:
            with self.subTest(fname=fname):
                self.assertEqual(self.mod.parse_week_and_title(fname), expected)

    def test_make_lecture_id_format(self):
        lid = self.mod.make_lecture_id("명작의 탄생", "09주차_9-1. 페르메이르.mp4")
        self.assertRegex(lid, r"^[0-9A-Za-z_-]{6,64}$")
        self.assertEqual(lid, self.mod.make_lecture_id("명작의 탄생", "09주차_9-1. 페르메이르.mp4"))


if __name__ == "__main__":
    unittest.main()


