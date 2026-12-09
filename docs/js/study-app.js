/**
 * @fileoverview Top-level Study Workspace coordinator: loads `lectures.json`, manages course
 * filtering and search across 81+ lectures, URL `?lecture=` selection, split-pane resizing,
 * mobile pane switching, theme persistence, and keyboard shortcuts.
 */

import './lecture-title.js';
import { loadLecturesIndex } from './data-loader.js';
import { loadDrivePdfIndex, pickLectureForPdf, pickStartLecture } from './drive-pdfs.js';
import { createStudyStore } from './study-store.js';
import { extractSearchTerms, matchPdfPagesToSegments } from './matcher.js';
import { createPdfPaneController } from './ui-pdf-pane.js';
import { createStudyPaneController } from './ui-study-pane.js';
import { createFlashcardController } from './ui-flashcard.js';
import { audioDriveIdForLecture } from './pdf-notes.js';
import { deleteConfirmText, deleteLecture, deleteResultMessage, sendPendingDeletes } from './lecture-delete.js';

const THEME_KEY = 'lr_study_theme';
const LAST_LECTURE_KEY = 'lr.lastLecture';
const SIDEBAR_COLLAPSED_KEY = 'lr_study_sidebar_collapsed';
const MOBILE_QUERY = '(max-width: 768px)';

/**
 * Escape HTML special characters for safe sidebar rendering.
 *
 * @param {unknown} value - Untrusted text value.
 * @returns {string} Escaped HTML string.
 */
function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Build resolver settings for the current browser environment.
 *
 * @returns {{ owner: string, repo: string, branch: string, token: string, isLocal: boolean }}
 */
function getResolverSettings() {
  let token = '';
  try {
    token = localStorage.getItem('lr_github_token') || '';
  } catch {
    token = '';
  }
  const host = window.location.hostname;
  const isLocal = host === 'localhost' || host === '127.0.0.1';
  return {
    owner: 'dacn3411-cpu',
    repo: 'lecturerecord',
    branch: 'main',
    token,
    isLocal,
  };
}

/**
 * Initialize and wire the Study Workspace application.
 *
 * @returns {Promise<void>}
 */
async function bootstrap() {
  const store = createStudyStore();
  const settings = getResolverSettings();

  const sidebar = document.getElementById('lecture-sidebar');
  const sidebarToggleBtn = document.getElementById('sidebar-toggle-btn');
  const sidebarBackdrop = document.getElementById('sidebar-backdrop');
  const courseFilter = document.getElementById('course-filter');
  const lectureSearch = document.getElementById('lecture-search');
  const lectureListEl = document.getElementById('lecture-list');
  const countBadge = document.getElementById('lecture-count-badge');
  const activeTitleEl = document.getElementById('active-lecture-title');
  const activeCourseEl = document.getElementById('active-course-badge');
  const openFlashcardBtn = document.getElementById('open-flashcard-btn');
  const deleteLectureBtn = document.getElementById('delete-lecture-btn');
  const toastEl = document.getElementById('study-toast');
  const themeToggleBtn = document.getElementById('theme-toggle-btn');
  const splitContainer = document.querySelector('.workspace-split');
  const splitResizer = document.getElementById('split-resizer');
  const mobileTabBtns = Array.from(document.querySelectorAll('.mobile-tab-btn[data-pane]'));
  const pdfPaneEl = document.getElementById('pdf-pane');
  const studyPaneEl = document.getElementById('study-pane');
  const workspaceShell = document.querySelector('.workspace-shell');
  const lectureAudioBtn = document.getElementById('lecture-audio-btn');
  const mobileQuery = window.matchMedia(MOBILE_QUERY);

  let allLectures = [];
  let recordingNames = {};
  let pdfNotesIndex = {};
  let activeLecture = null;
  let currentPagesText = [];
  let currentSegments = [];

  const flashcard = createFlashcardController({ store });

  const studyPane = createStudyPaneController({
    store,
    getCurrentPage: () => pdfPane.getCurrentPage(),
    onJumpToPage: (pageNum) => {
      pdfPane.goToPage(pageNum);
      switchMobilePane('pdf');
    },
    onPlaySegment: (timestamp) => {
      const driveId = activeLecture ? audioDriveIdForLecture(activeLecture, recordingNames) : '';
      if (!pdfPane.playAt(timestamp, driveId)) showToast('이 강의 녹음을 찾지 못했어요.');
    },
    onTranscriptLoaded: (segments) => {
      currentSegments = Array.isArray(segments) ? segments : [];
      recomputeMatches();
    },
  });

  const pdfPane = createPdfPaneController({
    store,
    getActiveLectureId: () => activeLecture?.id || null,
    onDriveFileChosen: (file) => {
      const lecture = pickLectureForPdf(file, allLectures, pdfNotesIndex);
      if (lecture && lecture.id !== activeLecture?.id) {
        selectLectureById(lecture.id, { autoOpenPdf: false });
      }
    },
    onPdfLoaded: (pagesText) => {
      currentPagesText = Array.isArray(pagesText) ? pagesText : [];
      recomputeMatches();
    },
    onJumpToSegment: (segmentId) => {
      studyPane.jumpToSegment(segmentId);
      switchMobilePane('study');
    },
  });

  function recomputeMatches() {
    if (!activeLecture || !currentPagesText.length || !currentSegments.length) {
      const empty = { pageToSegments: new Map(), segmentToPages: new Map() };
      pdfPane.setMatchMaps(empty);
      studyPane.setMatchMaps(empty);
      return;
    }
    const terms = extractSearchTerms(activeLecture);
    const maps = matchPdfPagesToSegments(currentPagesText, currentSegments, terms);
    pdfPane.setMatchMaps(maps);
    studyPane.setMatchMaps(maps);
  }

  function applyTheme(theme) {
    const resolved = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', resolved);
    themeToggleBtn.textContent = resolved === 'light' ? '🌙 다크' : '☀️ 라이트';
    try {
      localStorage.setItem(THEME_KEY, resolved);
    } catch {
      // Ignore storage errors
    }
  }

  function switchMobilePane(paneName) {
    const isPdf = paneName === 'pdf';
    pdfPaneEl.classList.toggle('active-mobile-pane', isPdf);
    studyPaneEl.classList.toggle('active-mobile-pane', !isPdf);
    mobileTabBtns.forEach((btn) => {
      const active = btn.dataset.pane === paneName;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', String(active));
    });
  }

  /** 모바일: 강의 목록을 화면 위에 띄웁니다. */
  function setSidebarOpen(open) {
    sidebar.classList.toggle('open', open);
    sidebarBackdrop.hidden = !open;
    syncSidebarToggle();
  }

  /** 데스크톱: 강의 목록을 접어 PDF·학습 칸을 넓게 씁니다. */
  function setSidebarCollapsed(collapsed) {
    workspaceShell?.classList.toggle('sidebar-collapsed', collapsed);
    try {
      localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? '1' : '0');
    } catch {
      // 저장 실패는 무시
    }
    syncSidebarToggle();
  }

  function syncSidebarToggle() {
    const shown = mobileQuery.matches
      ? sidebar.classList.contains('open')
      : !workspaceShell?.classList.contains('sidebar-collapsed');
    sidebarToggleBtn.setAttribute('aria-expanded', String(shown));
    sidebarToggleBtn.setAttribute('aria-label', shown ? '강의 목록 접기' : '강의 목록 펼치기');
  }

  /** 오른쪽 탭 줄의 [녹음 듣기]: 이 강의 원본 녹음이 있을 때만 보입니다. */
  function updateLectureAudioBtn() {
    if (!lectureAudioBtn) return;
    const driveId = activeLecture ? audioDriveIdForLecture(activeLecture, recordingNames) : '';
    lectureAudioBtn.hidden = !driveId;
    lectureAudioBtn.dataset.driveId = driveId;
  }

  function populateCourses(lectures) {
    const previous = courseFilter.value;
    const courses = Array.from(
      new Set(lectures.map((l) => (l.course_name || '').trim()).filter(Boolean))
    ).sort((a, b) => a.localeCompare(b, 'ko'));
    courseFilter.innerHTML = ['<option value="">전체</option>']
      .concat(courses.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`))
      .join('');
    // 강의를 지운 뒤 다시 채울 때 고르던 과목은 그대로 둡니다 (그 과목 강의가 남아 있으면)
    if (previous && courses.includes(previous)) courseFilter.value = previous;
  }

  function getFilteredLectures() {
    const selectedCourse = courseFilter.value;
    const query = (lectureSearch.value || '').trim().toLowerCase();
    return allLectures.filter((lec) => {
      if (selectedCourse && lec.course_name !== selectedCourse) return false;
      if (!query) return true;
      const haystack = [
        lec.lecture_title,
        lec.course_name,
        lec.recorded_date,
        ...(Array.isArray(lec.summary_3lines) ? lec.summary_3lines : []),
        ...(Array.isArray(lec.exam_and_emphasis) ? lec.exam_and_emphasis : []),
        ...(Array.isArray(lec.key_terms)
          ? lec.key_terms.map((t) => (typeof t === 'string' ? t : `${t?.term || ''} ${t?.definition || ''}`))
          : []),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(query);
    });
  }

  function renderLectureList() {
    const filtered = getFilteredLectures();
    countBadge.textContent = `${filtered.length}개`;

    if (!filtered.length) {
      lectureListEl.innerHTML = '<div class="empty-state">조건에 맞는 강의가 없습니다.</div>';
      return;
    }

    lectureListEl.innerHTML = filtered
      .map((lec) => {
        const isActive = activeLecture?.id === lec.id ? ' active' : '';
        const hasTr = Boolean(lec.transcript_path);
        const badge = hasTr ? '<span class="transcript-badge">전사본</span>' : '';
        return `
          <button type="button" class="lecture-item${isActive}" data-lecture-id="${escapeHtml(lec.id)}" role="listitem">
            <div class="lecture-item-top">
              <span class="lecture-item-course">${escapeHtml(lec.course_name || '기타')}</span>
              ${badge}
            </div>
            <div class="lecture-item-title">${escapeHtml(lectureOverview(lec.lecture_title, lec.course_name) || lec.id)}</div>
            <div class="lecture-item-date">${escapeHtml(lec.recorded_date || '')}</div>
          </button>
        `;
      })
      .join('');
  }

  async function selectLectureById(lectureId, { autoOpenPdf = true } = {}) {
    const found = allLectures.find((l) => l.id === lectureId);
    if (!found) return;
    activeLecture = found;
    activeCourseEl.textContent = found.course_name || '기타';
    activeTitleEl.textContent = lectureOverview(found.lecture_title, found.course_name) || found.id;
    activeTitleEl.title = found.lecture_title || '';
    try {
      localStorage.setItem(LAST_LECTURE_KEY, found.id);
    } catch {
      // 저장 실패는 무시 (다음에 최신 강의로 시작)
    }
    if (deleteLectureBtn) deleteLectureBtn.disabled = false;
    renderLectureList();
    setSidebarOpen(false);
    updateLectureAudioBtn();
    pdfPane.setLecture(found, { autoOpen: autoOpenPdf });
    await studyPane.setLecture(found, settings);
  }

  let toastTimer = null;
  function showToast(message) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, 6000);
  }

  /** 지금 보고 있는 강의를 삭제하고 다음 강의로 넘어갑니다 (태스크보드의 강의 삭제와 같음). */
  async function deleteActiveLecture() {
    const lec = activeLecture;
    if (!lec || !window.confirm(deleteConfirmText(lec))) return;
    const index = getFilteredLectures().findIndex((l) => l.id === lec.id);
    allLectures = allLectures.filter((l) => l.id !== lec.id);
    activeLecture = null;
    populateCourses(allLectures);
    const remaining = getFilteredLectures();
    const next = remaining[Math.min(Math.max(index, 0), remaining.length - 1)] || pickStartLecture(allLectures, '');
    if (next) {
      await selectLectureById(next.id, { autoOpenPdf: false });
    } else {
      activeTitleEl.textContent = '강의를 선택하세요';
      activeCourseEl.textContent = '전체';
      if (deleteLectureBtn) deleteLectureBtn.disabled = true;
      updateLectureAudioBtn();
      renderLectureList();
    }
    const result = await deleteLecture(lec.id, { storage: window.localStorage });
    if (result.error) console.warn('[WARN] 강의 삭제 전송 실패:', result.error);
    showToast(deleteResultMessage(result.status));
  }

  function initResizer() {
    let dragging = false;
    splitResizer.addEventListener('pointerdown', (e) => {
      dragging = true;
      splitResizer.classList.add('dragging');
      splitResizer.setPointerCapture(e.pointerId);
    });
    window.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const rect = splitContainer.getBoundingClientRect();
      if (rect.width <= 0) return;
      const pct = Math.max(25, Math.min(75, ((e.clientX - rect.left) / rect.width) * 100));
      splitContainer.style.setProperty('--split-left', `${pct.toFixed(1)}%`);
    });
    window.addEventListener('pointerup', () => {
      if (!dragging) return;
      dragging = false;
      splitResizer.classList.remove('dragging');
    });
  }

  // Initialize theme and controllers
  let savedTheme = 'dark';
  try {
    savedTheme = localStorage.getItem(THEME_KEY) || 'light';
  } catch {
    savedTheme = 'dark';
  }
  applyTheme(savedTheme);

  pdfPane.init();
  studyPane.init();
  flashcard.init();
  initResizer();

  themeToggleBtn.addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme');
    applyTheme(cur === 'light' ? 'dark' : 'light');
  });

  sidebarToggleBtn.addEventListener('click', () => {
    if (mobileQuery.matches) {
      setSidebarOpen(!sidebar.classList.contains('open'));
    } else {
      setSidebarCollapsed(!workspaceShell?.classList.contains('sidebar-collapsed'));
    }
  });
  try {
    workspaceShell?.classList.toggle('sidebar-collapsed', localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1');
  } catch {
    // 저장소를 못 읽으면 펼친 채로 시작
  }
  syncSidebarToggle();
  mobileQuery.addEventListener?.('change', syncSidebarToggle);

  // 녹음이 재생되는 동안 전사본이 지금 나오는 문단을 따라갑니다 (이 강의 녹음일 때만)
  const profAudioEl = document.getElementById('prof-audio');
  const profAudioLabel = document.getElementById('prof-audio-label');
  profAudioEl?.addEventListener('timeupdate', () => {
    const driveId = activeLecture ? audioDriveIdForLecture(activeLecture, recordingNames) : '';
    if (!driveId || (profAudioLabel?.dataset.driveId || '') !== driveId) return;
    studyPane.followTime(profAudioEl.currentTime);
  });

  lectureAudioBtn?.addEventListener('click', () => {
    const ok = pdfPane.playLectureAudio(lectureAudioBtn.dataset.driveId || '');
    if (!ok) showToast('이 강의 녹음을 찾지 못했어요.');
  });
  sidebarBackdrop.addEventListener('click', () => setSidebarOpen(false));
  studyPaneEl.addEventListener('click', (e) => {
    if (e.target.closest('[data-open-lectures]')) setSidebarOpen(true);
  });

  mobileTabBtns.forEach((btn) => {
    btn.addEventListener('click', () => switchMobilePane(btn.dataset.pane));
  });

  courseFilter.addEventListener('change', renderLectureList);
  lectureSearch.addEventListener('input', renderLectureList);

  lectureListEl.addEventListener('click', (e) => {
    const item = e.target.closest('[data-lecture-id]');
    if (item) {
      selectLectureById(item.getAttribute('data-lecture-id'));
    }
  });

  deleteLectureBtn?.addEventListener('click', () => {
    deleteActiveLecture();
  });

  openFlashcardBtn.addEventListener('click', () => {
    flashcard.open(activeLecture);
  });

  document.addEventListener('keydown', (e) => {
    const tag = document.activeElement?.tagName;
    const isEditing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      lectureSearch.focus();
      return;
    }
    if (e.key === 'Escape') {
      if (flashcard.isOpen()) flashcard.close();
      if (sidebar.classList.contains('open')) setSidebarOpen(false);
      return;
    }
    if (flashcard.isOpen() && e.key === ' ') {
      const target = e.target;
      const targetTag = target?.tagName;
      const isInteractive =
        targetTag === 'BUTTON' ||
        targetTag === 'A' ||
        targetTag === 'INPUT' ||
        targetTag === 'TEXTAREA' ||
        targetTag === 'SELECT' ||
        target?.id === 'flashcard-card' ||
        Boolean(target?.closest?.('button, a, input, textarea, select, #flashcard-card'));
      if (!isInteractive) {
        e.preventDefault();
        flashcard.flip();
      }
      return;
    }
    if (isEditing || flashcard.isOpen()) return;

    if (e.key === 'ArrowLeft') {
      pdfPane.goToPage(pdfPane.getCurrentPage() - 1);
    } else if (e.key === 'ArrowRight') {
      pdfPane.goToPage(pdfPane.getCurrentPage() + 1);
    } else if (e.key.toLowerCase() === 'b') {
      studyPane.addQuickBookmark();
    }
  });

  try {
    const data = await loadLecturesIndex({ url: 'data/lectures.json', store });
    allLectures = await filterDeletedLectures(data.lectures);
    recordingNames = data.processed_drive_ids || {};
    pdfPane.setDriveFiles(await loadDrivePdfIndex());
    populateCourses(allLectures);
    renderLectureList();

    pdfNotesIndex = await loadPdfNotesIndex();

    // 예전에 보내지 못한 강의 삭제 요청이 있으면 다시 보냅니다
    sendPendingDeletes({ storage: window.localStorage }).catch((e) => console.warn('[WARN] 강의 삭제 재전송 실패:', e));

    // 주소에 강의가 있으면 그 강의, 없으면 마지막으로 본 강의(또는 최신 강의)로 시작합니다.
    // 모바일에서는 강의 목록이 ☰ 안에 있어 아무것도 안 고르면 학습 패널이 비어 보이기 때문입니다.
    const params = new URLSearchParams(window.location.search);
    let lastId = '';
    try {
      lastId = localStorage.getItem(LAST_LECTURE_KEY) || '';
    } catch {
      lastId = '';
    }
    const requested = allLectures.find((l) => l.id === params.get('lecture'));
    const initial = requested || pickStartLecture(allLectures, lastId);
    if (initial) {
      await selectLectureById(initial.id);
    }
  } catch (err) {
    lectureListEl.innerHTML = `<div class="empty-state">강의 데이터를 불러오지 못했습니다: ${escapeHtml(err?.message || err)}</div>`;
  }
}

/** 봇이 만든 '강의 → 교수님 설명 PDF' 목록. 없으면 빈 객체. */
async function loadPdfNotesIndex() {
  try {
    const resp = await fetch(`data/pdfnotes/index.json?t=${Date.now()}`);
    return resp.ok ? (await resp.json()) || {} : {};
  } catch {
    return {};
  }
}

/** 웹 앱에서 삭제한 강의는 학습 워크스페이스에도 보이지 않게 합니다. */
async function filterDeletedLectures(lectures) {
  const ids = new Set();
  try {
    JSON.parse(localStorage.getItem('lr_deleted_lectures') || '[]').forEach((id) => ids.add(id));
  } catch {
    /* 무시 */
  }
  try {
    const resp = await fetch(`data/deleted_lectures.json?t=${Date.now()}`);
    if (resp.ok) ((await resp.json()).lecture_ids || []).forEach((id) => ids.add(id));
  } catch {
    /* 삭제 목록이 없으면 무시 */
  }
  return (lectures || []).filter((l) => !ids.has(l.id));
}

bootstrap();
