/**
 * LectureRecord AI — Unified Academic Taskboard & Multi-Source Sync PWA
 * - Unified Taskboard (Kanban & List) combining Lecture Recordings, KakaoTalk Group Chats, and Kosin CyberCampus (LMS)
 * - Direct KakaoTalk .txt export / notice submission via GitHub repository_dispatch (no raw chat committed to git)
 * - CyberCampus one-click browser bookmarklet generator + paste sync + GitHub Actions auto-sync trigger
 * - Existing Galaxy batch audio uploader, live voice recorder, and AI lecture notes archive
 */

const STORAGE_KEYS = {
  OWNER: 'lr_github_owner',
  REPO: 'lr_github_repo',
  TOKEN: 'lr_github_token',
  COURSES: 'lr_saved_courses',
  STATUS_OVERRIDES: 'lr_task_status_overrides',
  PENDING_SYNC: 'lr_pending_status_sync',
  LOCAL_TASKS: 'lr_local_added_tasks',
  BOARD_VIEW: 'lr_board_view',
  DELETED_LECTURES: 'lr_deleted_lectures',
  PENDING_LECTURE_DELETES: 'lr_pending_lecture_deletes',
};

const DEFAULT_COURSES = [
  '일상생활활동',
  '감각과인지재활',
  '삼킴재활',
  '아동운동재활학',
  '장애아동진단 및 평가',
  '지역사회재활',
  '사례기반 정신사회작업치료학',
  '명작의 탄생',
  '학과/학교 공지',
];

/** Lucide 선 아이콘(스프라이트 #i-이름) */
function ic(name) {
  return `<svg class="ic" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

const SOURCE_META = {
  lecture: { icon: 'mic', label: '강의 녹음', badgeClass: 'source-lecture' },
  kakao: { icon: 'message-circle', label: '카카오톡', badgeClass: 'source-kakao' },
  cybercampus: { icon: 'graduation-cap', label: '사이버캠퍼스', badgeClass: 'source-cybercampus' },
  manual: { icon: 'pencil-line', label: '직접 추가', badgeClass: 'source-manual' },
};

let uploadQueue = [];
let mediaRecorder = null;
let recordedChunks = [];
let recordStartTime = null;
let recordTimerInterval = null;

let appState = {
  lectures: [],
  tasks: [],
  sync_meta: {},
};

let currentSourceFilter = 'all';
let currentBoardView = localStorage.getItem(STORAGE_KEYS.BOARD_VIEW) || 'calendar';
let selectedCalendarDate = null;
let taskCalendarMonth = (() => {
  const t = new Date(`${getTodayStr()}T00:00:00`);
  return { year: t.getFullYear(), month: t.getMonth() };
})();

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('sw.js').catch((e) => console.warn('[WARN] 서비스 워커 등록 실패:', e));
  });
}

document.addEventListener('DOMContentLoaded', () => {
  initDateInputs();
  loadSettingsIntoUI();
  populateCourseSelects();
  renderCourseChips();
  setupDragAndDrop();
  setupLectureBrowserDelegation();
  setupTaskCalendarDelegation();
  restoreCachedTasks();
  setBoardView(currentBoardView);
  refreshIntegrationHelpers();
  loadLectureData();
});

function getTodayStr() {
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Seoul',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).formatToParts(new Date());
    const y = parts.find((p) => p.type === 'year')?.value;
    const m = parts.find((p) => p.type === 'month')?.value;
    const d = parts.find((p) => p.type === 'day')?.value;
    if (y && m && d) return `${y}-${m}-${d}`;
  } catch (e) {
    // fallback below
  }
  const today = new Date();
  const yyyy = today.getFullYear();
  const mm = String(today.getMonth() + 1).padStart(2, '0');
  const dd = String(today.getDate()).padStart(2, '0');
  return `${yyyy}-${mm}-${dd}`;
}

function initDateInputs() {
  const todayStr = getTodayStr();
  const dateInput = document.getElementById('date-input');
  if (dateInput) dateInput.value = todayStr;

  const qaDue = document.getElementById('qa-due-date');
  if (qaDue) {
    const plus3 = new Date(Date.now() + 3 * 86400000);
    qaDue.value = `${plus3.getFullYear()}-${String(plus3.getMonth() + 1).padStart(2, '0')}-${String(plus3.getDate()).padStart(2, '0')}`;
  }
}

/* ============================================================================
 * TWO-LEVEL NAVIGATION (대학강의 / 태스크보드 / 연동·설정)
 * ============================================================================ */

const PRIMARY_SECTIONS = ['lectures', 'tasks', 'settings'];
const SUB_TABS = {
  lectures: ['browse', 'upload', 'pdf'],
  tasks: ['calendar', 'practicum'],
  settings: ['integrations', 'automation', 'connect'],
};
const DEFAULT_SUB = { lectures: 'browse', tasks: 'calendar', settings: 'integrations' };
let currentSub = { ...DEFAULT_SUB };

function switchPrimary(section) {
  if (!PRIMARY_SECTIONS.includes(section)) return;
  switchSub(section, currentSub[section] || DEFAULT_SUB[section]);
}

function switchSub(section, sub) {
  if (!PRIMARY_SECTIONS.includes(section)) return;
  if (!SUB_TABS[section].includes(sub)) sub = DEFAULT_SUB[section];
  currentSub[section] = sub;

  PRIMARY_SECTIONS.forEach((name) => {
    const btn = document.getElementById(`primary-${name}-btn`);
    const panel = document.getElementById(`section-${name}`);
    const isActive = name === section;
    if (btn) btn.classList.toggle('active', isActive);
    if (panel) panel.classList.toggle('active', isActive);
  });

  SUB_TABS[section].forEach((name) => {
    const btn = document.getElementById(`subtab-${section}-${name}-btn`);
    const panel = document.getElementById(`subpanel-${section}-${name}`);
    const isActive = name === sub;
    if (btn) btn.classList.toggle('active', isActive);
    if (panel) panel.classList.toggle('active', isActive);
  });
}

// Legacy flat tab names (used by existing onclick handlers scattered across the app)
// mapped onto the new two-level nav so old call sites keep working unchanged.
const LEGACY_TAB_MAP = {
  dashboard: ['tasks', 'calendar'],
  integrations: ['settings', 'integrations'],
  notes: ['lectures', 'browse'],
  upload: ['lectures', 'upload'],
  galaxy: ['settings', 'automation'],
  settings: ['settings', 'connect'],
};

function switchTab(tabName) {
  const mapped = LEGACY_TAB_MAP[tabName];
  if (mapped) switchSub(mapped[0], mapped[1]);
}

function getSavedCourses() {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.COURSES);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) return parsed;
    }
  } catch (e) {
    console.warn(e);
  }
  return DEFAULT_COURSES;
}

function populateCourseSelects() {
  const courses = getSavedCourses();

  const filterCourse = document.getElementById('filter-course');
  if (filterCourse) {
    const prev = filterCourse.value;
    filterCourse.innerHTML = '<option value="all">모든 과목</option>' +
      courses.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
    if (prev && courses.includes(prev)) filterCourse.value = prev;
  }

  const qaCourse = document.getElementById('qa-course');
  if (qaCourse) {
    qaCourse.innerHTML = courses.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
  }

  const kakaoCourse = document.getElementById('kakao-course-select');
  if (kakaoCourse) {
    kakaoCourse.innerHTML = '<option value="">자동 추론 (추천)</option>' +
      courses.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
  }
}

function renderCourseChips() {
  const container = document.getElementById('course-chips-container');
  const courseInput = document.getElementById('course-input');
  if (!container) return;

  const courses = getSavedCourses();
  container.innerHTML = '';

  courses.forEach((course) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'course-chip';
    if (courseInput && courseInput.value === course) {
      chip.classList.add('selected');
    }
    chip.textContent = course;
    chip.onclick = () => {
      if (courseInput) {
        courseInput.value = course;
        renderCourseChips();
      }
    };
    container.appendChild(chip);
  });
}

function addSavedCourse() {
  const input = document.getElementById('new-course-add');
  const courseInput = document.getElementById('course-input');
  if (!input) return;

  const val = input.value.trim();
  if (!val) return;

  const courses = getSavedCourses();
  if (!courses.includes(val)) {
    courses.unshift(val);
    localStorage.setItem(STORAGE_KEYS.COURSES, JSON.stringify(courses));
  }
  input.value = '';
  if (courseInput) courseInput.value = val;
  renderCourseChips();
  populateCourseSelects();
}

/* ============================================================================
 * DATA LOADING & LOCAL STATUS OVERRIDES
 * ============================================================================ */

function getStatusOverrides() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.STATUS_OVERRIDES) || '{}');
  } catch {
    return {};
  }
}

function getPendingSyncMap() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.PENDING_SYNC) || '{}');
  } catch {
    return {};
  }
}

function getLocalAddedTasks() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEYS.LOCAL_TASKS) || '[]');
  } catch {
    return [];
  }
}

function normalizeClientTask(raw) {
  const overrides = getStatusOverrides();
  const source = raw.source || 'lecture';
  const defaultStatus = raw.status || (raw.completed ? 'done' : 'todo');
  // 진행 중/완료 구분은 쓰지 않고 모두 '할 일'로 보여준다 (삭제만 예외)
  const status = overrides[raw.id] === 'deleted' ? 'deleted' : 'todo';
  return {
    ...raw,
    source,
    source_label: raw.source_label || (SOURCE_META[source]?.label || '강의 녹음'),
    status,
    completed: false,
  };
}

// 로딩 화면은 최소 1.2초 보여준 뒤 부드럽게 사라짐
function hideSplash() {
  const el = document.getElementById('splash');
  if (!el || el.classList.contains('is-hidden')) return;
  const wait = Math.max(0, 1200 - (Date.now() - (window.__splashStart || 0)));
  setTimeout(() => {
    el.classList.add('is-hidden');
    setTimeout(() => el.remove(), 700);
  }, wait);
}

// 데이터 로딩 상태: 'loading' → 'cached'(이전 데이터 표시 중) → 'loaded' 또는 'failed'
let dataLoadState = 'loading';
const TASK_CACHE_KEY = 'lr_task_cache_v1';
function restoreCachedTasks() {
  try {
    const cached = JSON.parse(localStorage.getItem(TASK_CACHE_KEY) || 'null');
    if (cached && Array.isArray(cached.tasks) && cached.tasks.length) {
      appState = { lectures: (appState && appState.lectures) || [], tasks: cached.tasks, sync_meta: cached.sync_meta || {} };
      dataLoadState = 'cached';
    }
  } catch (e) { /* 캐시가 깨졌으면 무시 */ }
}

async function loadLectureData() {
  try {
    const resp = await fetch(`data/lectures.json?t=${Date.now()}`);
    if (!resp.ok) throw new Error('Not found');
    const data = await resp.json();
    const deletedIds = await getDeletedLectureIds();
    appState = {
      lectures: (data.lectures || []).filter((l) => !deletedIds.has(l.id)),
      tasks: (data.tasks || []).filter((t) => !deletedIds.has(t.lecture_id)),
      sync_meta: data.sync_meta || {},
    };
    dataLoadState = 'loaded';
    try { localStorage.setItem(TASK_CACHE_KEY, JSON.stringify({ tasks: appState.tasks, sync_meta: appState.sync_meta })); } catch (e2) { /* 저장 공간 부족 시 캐시 생략 */ }
  } catch (e) {
    console.warn('[WARN] 강의 데이터를 불러오지 못했습니다:', e);
    dataLoadState = (appState && appState.tasks && appState.tasks.length) ? 'cached' : 'failed';
    if (!appState || !appState.tasks) appState = { lectures: [], tasks: [], sync_meta: {} };
  }

  hideSplash();
  retryPendingLectureDeletes();
  renderPdfHub();
  renderSyncMeta();
  renderTaskBoard();
  renderLectureBrowser();
  updatePendingSyncBanner();
}

function getMergedTasks() {
  const todayStr = getTodayStr();
  const isNotExpired = (t) => {
    const due = String(t.due_date || '').trim().slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(due)) return true;
    return due >= todayStr;
  };
  const isNotReview = (t) => t.category !== '복습/예습';
  const isNotDeleted = (t) => t.status !== 'deleted';
  const remoteTasks = (appState.tasks || []).map(normalizeClientTask).filter(isNotDeleted).filter(isNotExpired).filter(isNotReview);
  const remoteIds = new Set(remoteTasks.map((t) => t.id));
  const localTasks = getLocalAddedTasks()
    .filter((t) => !remoteIds.has(t.id))
    .map(normalizeClientTask)
    .filter(isNotDeleted)
    .filter(isNotExpired)
    .filter(isNotReview);
  return [...localTasks, ...remoteTasks];
}

function formatSyncTime(iso) {
  if (!iso) return '기록 없음';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString('ko-KR', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  } catch {
    return iso;
  }
}

function renderSyncMeta() {
  const meta = appState.sync_meta || {};
  const kakaoEl = document.getElementById('meta-kakao-sync');
  const lmsEl = document.getElementById('meta-lms-sync');
  if (kakaoEl) kakaoEl.textContent = formatSyncTime(meta.last_kakao_sync);
  if (lmsEl) lmsEl.textContent = formatSyncTime(meta.last_cybercampus_sync);
}

/* ============================================================================
 * UNIFIED TASKBOARD RENDERING (KPI, FILTERS, KANBAN & LIST)
 * ============================================================================ */

function setSourceFilter(source) {
  currentSourceFilter = source;
  document.querySelectorAll('#source-filter-chips .filter-chip').forEach((chip) => {
    chip.classList.toggle('active', chip.dataset.source === source);
  });
  renderTaskBoard();
}

function setBoardView(view) {
  currentBoardView = ['calendar', 'list'].includes(view) ? view : 'calendar';
  localStorage.setItem(STORAGE_KEYS.BOARD_VIEW, currentBoardView);
  const cBtn = document.getElementById('view-btn-calendar');
  const kBtn = document.getElementById('view-btn-kanban');
  const lBtn = document.getElementById('view-btn-list');
  if (cBtn) cBtn.classList.toggle('active', currentBoardView === 'calendar');
  if (kBtn) kBtn.classList.toggle('active', currentBoardView === 'kanban');
  if (lBtn) lBtn.classList.toggle('active', currentBoardView === 'list');
  renderTaskBoard();
}

function computeDdayInfo(dueDateStr) {
  if (!dueDateStr) return { diff: 999, label: '기한 미정', cls: 'dday-normal' };
  const today = new Date(`${getTodayStr()}T00:00:00`);
  const target = new Date(`${dueDateStr.slice(0, 10)}T00:00:00`);
  if (Number.isNaN(target.getTime())) return { diff: 999, label: dueDateStr, cls: 'dday-normal' };
  const diff = Math.round((target - today) / 86400000);
  if (diff < 0) return { diff, label: `지남 (${Math.abs(diff)}일)`, cls: 'dday-urgent' };
  if (diff === 0) return { diff, label: 'D-DAY', cls: 'dday-urgent' };
  if (diff <= 3) return { diff, label: `D-${diff}`, cls: 'dday-soon' };
  return { diff, label: `D-${diff}`, cls: 'dday-normal' };
}

function updateKpiCards(allTasks) {
  const total = allTasks.length;
  const remaining = total;
  const urgentCount = allTasks.filter((t) => {
    const d = computeDdayInfo(t.due_date);
    return d.diff <= 3;
  }).length;

  const lectureCount = allTasks.filter((t) => t.source === 'lecture').length;
  const kakaoCount = allTasks.filter((t) => t.source === 'kakao').length;
  const lmsCount = allTasks.filter((t) => t.source === 'cybercampus').length;

  const setTxt = (id, txt) => {
    const el = document.getElementById(id);
    if (el) el.textContent = txt;
  };
  countUp('kpi-remaining', remaining);
  setTxt('kpi-total-sub', `전체 ${total}건 중`);
  countUp('kpi-urgent', urgentCount);
  const srcEl = document.getElementById('kpi-sources-count');
  if (srcEl) srcEl.innerHTML = `${ic('mic')}${lectureCount}${ic('message-circle')}${kakaoCount}${ic('graduation-cap')}${lmsCount}`;
}

function renderFocusHero(allTasks) {
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  const now = new Date();
  const days = ['일', '월', '화', '수', '목', '금', '토'];
  set('focus-date', `${now.getMonth() + 1}월 ${now.getDate()}일 ${days[now.getDay()]}요일`);
  const upcoming = allTasks
    .map((t) => ({ t, d: computeDdayInfo(t.due_date) }))
    .filter((x) => x.d.diff !== 999 && x.d.diff >= 0)
    .sort((a, b) => a.d.diff - b.d.diff);
  const overdue = allTasks.filter((t) => { const d = computeDdayInfo(t.due_date); return d.diff < 0 && d.diff !== 999; }).length;
  const hero = document.getElementById('focus-hero');
  if (!upcoming.length && dataLoadState === 'loading') {
    set('focus-count', '···');
    set('focus-label', '할 일 불러오는 중');
    set('focus-title', '잠시만요');
    set('focus-foot', '');
    if (hero) hero.dataset.tone = 'loading';
    const l = document.getElementById('focus-sheet-list'); if (l) l.innerHTML = '';
    return;
  }
  if (!upcoming.length && dataLoadState === 'failed') {
    set('focus-count', '!');
    set('focus-label', '불러오기 실패');
    set('focus-title', '새로고침을 눌러 다시 시도해 주세요');
    set('focus-foot', '');
    if (hero) hero.dataset.tone = 'loading';
    return;
  }
  if (!upcoming.length) {
    set('focus-count', '–');
    set('focus-label', '다음 마감');
    set('focus-title', '다가오는 마감이 없어요');
    set('focus-foot', '');
    if (hero) hero.dataset.tone = 'calm';
    return;
  }
  const first = upcoming[0];
  const sameDay = upcoming.filter((x) => x.d.diff === first.d.diff).length;
  set('focus-count', first.d.diff === 0 ? 'D-DAY' : `D-${first.d.diff}`);
  set('focus-label', first.d.diff === 0 ? '오늘 마감' : '다음 마감');
  set('focus-title', (first.t.title || '').replace(/^\s*\[[^\]]*\]\s*/, ''));
  const soon = upcoming.filter((x) => x.d.diff <= 3).length;
  set('focus-foot', `3일 안에 ${soon}건${sameDay > 1 ? ` · 같은 날 ${sameDay}건` : ''}${overdue ? ` · 기한 지남 ${overdue}건` : ''}`);
  if (hero) hero.dataset.tone = first.d.diff <= 1 ? 'urgent' : first.d.diff <= 3 ? 'soon' : 'calm';
  const list = document.getElementById('focus-sheet-list');
  if (list) {
    list.innerHTML = upcoming.slice(0, 4).map((x) => `<li><i></i><span>${escapeHtml((x.t.title || '').replace(/^\s*\[[^\]]*\]\s*/, ''))}</span><b>${x.d.diff === 0 ? 'D-DAY' : 'D-' + x.d.diff}</b></li>`).join('');
  }
}

function initFocusParallax() {
  const hero = document.getElementById('focus-hero');
  const sheet = document.getElementById('focus-sheet');
  if (!hero || !sheet || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const move = (x, y) => {
    hero.style.setProperty('--px', x.toFixed(3));
    hero.style.setProperty('--py', y.toFixed(3));
  };
  hero.addEventListener('pointermove', (e) => {
    const r = hero.getBoundingClientRect();
    move((e.clientX - r.left) / r.width - 0.5, (e.clientY - r.top) / r.height - 0.5);
  });
  hero.addEventListener('pointerleave', () => move(0, 0));
  window.addEventListener('scroll', () => {
    const r = hero.getBoundingClientRect();
    hero.style.setProperty('--sy', Math.max(-1, Math.min(1, r.top / window.innerHeight)).toFixed(3));
  }, { passive: true });
}
document.addEventListener('DOMContentLoaded', initFocusParallax);

// 히어로 배경: 종이 메모들이 3D로 회전하며 소용돌이치는 영상 같은 캔버스 애니메이션
function initFocusCanvas() {
  const hero = document.getElementById('focus-hero');
  const canvas = document.getElementById('focus-canvas');
  if (!hero || !canvas || !canvas.getContext) return;
  const ctx = canvas.getContext('2d');
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let w = 0, h = 0, dpr = 1, papers = [], running = false, visible = true, last = 0, t0 = performance.now();
  const PAPER = ['#fff7e8', '#fff1d6', '#fde7c2', '#ffffff'];

  const spawn = (fresh) => {
    const z = Math.random();
    return {
      x: fresh ? Math.random() * w : -60 - Math.random() * 80,
      y: Math.random() * h * 1.4 - h * 0.2,
      z,
      s: 26 + z * 58,
      rx: Math.random() * Math.PI * 2, ry: Math.random() * Math.PI * 2, rz: Math.random() * Math.PI * 2,
      vrx: (Math.random() - 0.5) * 1.2, vry: 0.4 + Math.random() * 1.4, vrz: (Math.random() - 0.5) * 0.6,
      vx: 18 + z * 46 + Math.random() * 12, ph: Math.random() * Math.PI * 2,
      c: PAPER[(Math.random() * PAPER.length) | 0], lines: 2 + ((Math.random() * 3) | 0), check: Math.random() < 0.45,
    };
  };

  const resize = () => {
    const r = hero.getBoundingClientRect();
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    w = r.width; h = r.height;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const n = Math.round(Math.min(70, Math.max(34, w / 16)));
    papers = Array.from({ length: n }, () => spawn(true)).sort((a, b) => a.z - b.z);
  };

  const drawPaper = (p, time) => {
    const sx = Math.cos(p.ry), sy = Math.cos(p.rx);
    if (Math.abs(sx) < 0.04 || Math.abs(sy) < 0.04) return;
    const ww = p.s * 0.78, hh = p.s;
    ctx.save();
    ctx.translate(p.x, p.y + Math.sin(time * 0.6 + p.ph) * 14 * (0.4 + p.z));
    ctx.rotate(p.rz);
    ctx.scale(sx, sy);
    ctx.globalAlpha = 0.28 + p.z * 0.72;
    // 그림자
    ctx.fillStyle = 'rgba(0,0,0,0.18)';
    ctx.fillRect(-ww / 2 + 4, -hh / 2 + 6, ww, hh);
    // 종이 (뒷면은 살짝 어둡게)
    ctx.fillStyle = p.c;
    ctx.fillRect(-ww / 2, -hh / 2, ww, hh);
    const shade = (1 - Math.abs(sx * sy)) * 0.35 + (sx * sy < 0 ? 0.12 : 0);
    if (shade > 0.01) { ctx.fillStyle = `rgba(60,30,10,${shade})`; ctx.fillRect(-ww / 2, -hh / 2, ww, hh); }
    // 체크리스트 줄
    if (sx * sy > 0 && p.s > 34) {
      ctx.strokeStyle = 'rgba(43,36,20,0.55)'; ctx.lineWidth = Math.max(1, p.s / 40);
      const gap = hh / (p.lines + 2);
      for (let i = 1; i <= p.lines; i++) {
        const yy = -hh / 2 + gap * (i + 0.5);
        ctx.strokeRect(-ww / 2 + ww * 0.14, yy - gap * 0.22, gap * 0.44, gap * 0.44);
        ctx.beginPath(); ctx.moveTo(-ww / 2 + ww * 0.14 + gap * 0.7, yy); ctx.lineTo(ww / 2 - ww * (0.12 + (i % 2) * 0.16), yy); ctx.stroke();
        if (p.check && i === 1) {
          ctx.beginPath(); ctx.moveTo(-ww / 2 + ww * 0.14 + gap * 0.06, yy); ctx.lineTo(-ww / 2 + ww * 0.14 + gap * 0.2, yy + gap * 0.14); ctx.lineTo(-ww / 2 + ww * 0.14 + gap * 0.42, yy - gap * 0.18); ctx.stroke();
        }
      }
    }
    ctx.restore();
  };

  const frame = (now) => {
    if (!running) return;
    const dt = Math.min(0.05, (now - (last || now)) / 1000); last = now;
    const time = (now - t0) / 1000;
    ctx.clearRect(0, 0, w, h);
    const narrow = w < 600;
    const cx = narrow ? w * 0.5 : w * 0.72, cy = narrow ? h * 0.74 : h * 0.5;
    for (const p of papers) {
      // 오른쪽 중심으로 살짝 빨려드는 소용돌이 + 왼→오 흐름
      const dx = p.x - cx, dy = p.y - cy, dist = Math.hypot(dx, dy) + 60;
      const swirl = (narrow ? 3000 : 5200) / dist;
      p.x += (p.vx + (-dy / dist) * swirl * 0.5) * dt;
      p.y += ((dx / dist) * swirl * 0.5 - 6) * dt;
      p.rx += p.vrx * dt; p.ry += p.vry * dt; p.rz += p.vrz * dt;
      if (p.x > w + 90 || p.y < -120 || p.y > h + 120) Object.assign(p, spawn(false));
      drawPaper(p, time);
    }
    requestAnimationFrame(frame);
  };

  const start = () => { if (!running && visible && !document.hidden && !reduce) { running = true; last = 0; requestAnimationFrame(frame); } };
  const stop = () => { running = false; };

  resize();
  if (reduce) { papers.forEach((p) => drawPaper(p, 0)); return; }
  new ResizeObserver(() => { resize(); }).observe(hero);
  if ('IntersectionObserver' in window) {
    new IntersectionObserver((es) => { visible = es[0].isIntersecting; visible ? start() : stop(); }).observe(hero);
  }
  document.addEventListener('visibilitychange', () => (document.hidden ? stop() : start()));
  start();
}
document.addEventListener('DOMContentLoaded', initFocusCanvas);

function getFilteredTasksForBoard() {
  const allTasks = getMergedTasks();
  updateKpiCards(allTasks);
  renderFocusHero(allTasks);

  const courseFilter = document.getElementById('filter-course')?.value || 'all';
  const catFilter = document.getElementById('filter-category')?.value || 'all';
  const sortMode = document.getElementById('filter-sort')?.value || 'due_asc';
  const query = (document.getElementById('filter-search')?.value || '').trim().toLowerCase();
  const hideDone = Boolean(document.getElementById('filter-hide-past-done')?.checked);

  let filtered = allTasks.filter((t) => {
    if (currentSourceFilter !== 'all' && t.source !== currentSourceFilter) return false;
    if (courseFilter !== 'all' && t.course !== courseFilter) return false;
    if (catFilter !== 'all' && t.category !== catFilter) return false;
    if (hideDone && t.status === 'done') return false;
    if (query) {
      const hay = `${t.title || ''} ${t.course || ''} ${t.details || ''} ${t.source_label || ''}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const priorityRank = { 높음: 0, 보통: 1, 낮음: 2 };
  if (sortMode === 'due_asc') {
    filtered.sort((a, b) => {
      if ((a.status === 'done') !== (b.status === 'done')) return a.status === 'done' ? 1 : -1;
      return String(a.due_date || '9999-99-99').localeCompare(String(b.due_date || '9999-99-99'));
    });
  } else if (sortMode === 'priority') {
    filtered.sort((a, b) => {
      const pa = priorityRank[a.priority] ?? 1;
      const pb = priorityRank[b.priority] ?? 1;
      if (pa !== pb) return pa - pb;
      return String(a.due_date || '9999-99-99').localeCompare(String(b.due_date || '9999-99-99'));
    });
  }

  return filtered;
}

function renderTaskBoard() {
  const container = document.getElementById('tasks-container');
  const calContainer = document.getElementById('task-calendar-container');
  if (!container || !calContainer) return;

  const filtered = getFilteredTasksForBoard();

  renderUndatedTasks(currentBoardView === 'calendar' ? filtered : []);

  if (currentBoardView === 'calendar') {
    container.style.display = 'none';
    calContainer.style.display = '';
    // 날짜가 확실하지 않은 일은 달력에 임시 날짜로 찍지 않고 위 '날짜 미정' 목록에만 보여준다
    renderTaskCalendar(filtered.filter((t) => !isUndatedTask(t)));
    renderPracticumBoard();
    return;
  }

  calContainer.style.display = 'none';
  container.style.display = '';

  if (filtered.length === 0) {
    container.innerHTML = `
      <div class="task-item">
        <div class="task-main">
          <div style="font-weight: 700;">조건에 맞는 할 일이 없습니다.</div>
          <div style="font-size: 0.84rem; color: var(--text-secondary);">
            필터를 변경하거나 [카톡 · 사캠 연동] 탭에서 카카오톡 공지 또는 사이버캠퍼스 과제를 불러와 보세요.
          </div>
        </div>
      </div>
    `;
    renderPracticumBoard();
    return;
  }

  if (currentBoardView === 'kanban') {
    renderKanbanBoard(container, filtered);
  } else {
    renderListBoard(container, filtered);
  }
  renderPracticumBoard();
}

/** 마감일이 언급되지 않아 임시 날짜가 들어간 할 일 (is_exact_date === false) */
function isUndatedTask(t) {
  return t && t.is_exact_date === false;
}

let undatedExpanded = false;
function toggleUndatedTasks() {
  undatedExpanded = !undatedExpanded;
  renderUndatedTasks(getFilteredTasksForBoard());
}

function renderUndatedTasks(tasks) {
  const box = document.getElementById('undated-tasks');
  if (!box) return;
  const items = tasks.filter(isUndatedTask);
  if (!items.length) {
    box.innerHTML = '';
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const LIMIT = 4;
  const shown = undatedExpanded ? items : items.slice(0, LIMIT);
  const rows = shown
    .map((t) => {
      const sm = SOURCE_META[t.source] || SOURCE_META.lecture;
      const title = String(t.title || '').replace(/^\s*\[[^\]]*\]\s*/, '') || t.title;
      return `
      <li class="undated-row source-${escapeHtml(t.source)}">
        <span class="undated-dot" aria-hidden="true"></span>
        <div class="undated-main">
          <div class="undated-title">${escapeHtml(title)}</div>
          <div class="undated-meta">${escapeHtml(t.course || '')} · ${escapeHtml(sm.label || t.source_label || '')} · ${escapeHtml(t.category || '')}</div>
          ${t.details ? `<div class="undated-details">${escapeHtml(t.details)}</div>` : ''}
        </div>
        <button type="button" class="mini-btn danger-btn" aria-label="삭제" onclick="deleteTask('${escapeHtml(t.id)}')">${ic('trash-2')}</button>
      </li>`;
    })
    .join('');
  const more = items.length > LIMIT
    ? `<button type="button" class="undated-more" onclick="toggleUndatedTasks()">${undatedExpanded ? '접기' : `${items.length - LIMIT}개 더 보기`}</button>`
    : '';
  box.innerHTML = `
    <div class="undated-head">
      <h3>날짜 미정 <span>${items.length}</span></h3>
      <p>카톡이나 강의에서 마감일이 정확히 나오지 않은 일이에요</p>
    </div>
    <ul class="undated-list">${rows}</ul>
    ${more}`;
}

function renderTaskCardHtml(t) {
  const sm = SOURCE_META[t.source] || SOURCE_META.lecture;
  const dday = computeDdayInfo(t.due_date);
  const isDone = t.status === 'done';
  const safeId = escapeHtml(t.id);

  const actionBtns = [];
  actionBtns.push(`<button type="button" class="mini-btn danger-btn" onclick="deleteTask('${safeId}')">${ic('trash-2')}삭제</button>`);
  if (t.source_url) {
    actionBtns.push(`<a href="${escapeHtml(t.source_url)}" target="_blank" rel="noopener" class="mini-btn">${ic('link')}원문</a>`);
  }
  if (t.notion_url) {
    actionBtns.push(`<a href="${escapeHtml(t.notion_url)}" target="_blank" rel="noopener" class="mini-btn">${ic('notebook-text')}노션</a>`);
  }

  return `
    <article data-task-id="${safeId}" class="task-card source-${escapeHtml(t.source)} ${isDone ? 'is-done' : ''}">
      <div class="task-badges">
        <span class="badge ${sm.badgeClass}">${ic(sm.icon)}${escapeHtml(t.source_label)}</span>
        <span class="badge course">${escapeHtml(t.course)}</span>
        <span class="badge">${escapeHtml(t.category || '과제')}</span>
        ${t.priority === '높음' ? '<span class="badge urgent">높음</span>' : ''}
        ${!isDone ? `<span class="badge ${dday.cls}">${escapeHtml(dday.label)}</span>` : ''}
      </div>
      <div class="task-card-title">${escapeHtml(t.title)}</div>
      ${t.details ? `<div class="task-card-details" onclick="this.classList.toggle('expanded')">${escapeHtml(t.details)}</div>` : ''}
      <div class="task-card-footer">
        <span class="task-due-label">${ic('calendar')}${escapeHtml(t.due_date || '')} ${escapeHtml(t.due_time || '23:59')}</span>
        <div class="task-actions">${actionBtns.join('')}</div>
      </div>
    </article>
  `;
}

function buildKanbanColumnsHtml(tasks) {
  const cols = [
    { key: 'todo', title: '할 일 (To Do)', items: tasks.filter((t) => t.status === 'todo') },
    { key: 'in_progress', title: '진행 중 (In Progress)', items: tasks.filter((t) => t.status === 'in_progress') },
    { key: 'done', title: '완료 (Done)', items: tasks.filter((t) => t.status === 'done') },
  ];

  return cols
    .map(
      (col) => `
    <div class="kanban-col">
      <div class="kanban-col-header">
        <span>${col.title}</span>
        <span class="kanban-count">${col.items.length}</span>
      </div>
      <div class="kanban-cards">
        ${
          col.items.length > 0
            ? col.items.map(renderTaskCardHtml).join('')
            : '<div style="font-size: 0.8rem; color: var(--text-muted); text-align: center; padding: 20px 8px;">항목 없음</div>'
        }
      </div>
    </div>
  `
    )
    .join('');
}

function renderKanbanBoard(container, tasks) {
  container.innerHTML = `<div class="kanban-grid">${buildKanbanColumnsHtml(tasks)}</div>`;
}

function renderListBoard(container, tasks) {
  container.innerHTML = `<div class="task-list">${tasks.map(renderTaskCardHtml).join('')}</div>`;
}

/* ============================================================================
 * TASK CALENDAR (할 일 달력)
 * ============================================================================ */

function setupTaskCalendarDelegation() {
  document.getElementById('practicum-calendar')?.addEventListener('click', (e) => {
    const cell = e.target.closest('.cal-cell[data-date]');
    if (cell) togglePracticumDay(cell.dataset.date);
  });
  document.getElementById('task-calendar-container')?.addEventListener('click', (e) => {
    const cell = e.target.closest('.cal-cell[data-date]');
    if (!cell) return;
    toggleCalendarDay(cell.dataset.date);
  });
}

let calSlideDir = 0;
function shiftCalendarMonth(delta) {
  calSlideDir = delta;
  taskCalendarMonth = shiftMonth(taskCalendarMonth, delta);
  renderTaskBoard();
}

function goToCalendarToday() {
  const t = new Date(`${getTodayStr()}T00:00:00`);
  taskCalendarMonth = { year: t.getFullYear(), month: t.getMonth() };
  renderTaskBoard();
}

function shiftMonth(ym, delta) {
  let { year, month } = ym;
  month += delta;
  if (month < 0) {
    month = 11;
    year -= 1;
  } else if (month > 11) {
    month = 0;
    year += 1;
  }
  return { year, month };
}

/** 월 달력 HTML 생성 (할 일 달력·학과/실습지 달력 공용) */
function buildMonthCalendarHtml(tasks, ym, selectedDate, prevFn, nextFn, todayFn) {
  const { year, month } = ym;
  const startWeekday = new Date(year, month, 1).getDay();
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const todayStr = getTodayStr();

  const tasksByDate = {};
  tasks.forEach((t) => {
    const d = String(t.due_date || '').slice(0, 10);
    if (!d) return;
    if (!tasksByDate[d]) tasksByDate[d] = [];
    tasksByDate[d].push(t);
  });

  const cells = [];
  for (let i = 0; i < startWeekday; i += 1) {
    cells.push('<div class="cal-cell empty"></div>');
  }
  const MAX_CHIPS = 2;
  for (let day = 1; day <= daysInMonth; day += 1) {
    const dateStr = `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
    const dayTasks = (tasksByDate[dateStr] || []).slice().sort((a, b) => (a.status === 'done') - (b.status === 'done'));
    const isToday = dateStr === todayStr;
    const isSelected = dateStr === selectedDate;
    const wd = (startWeekday + day - 1) % 7;
    const wdClass = wd === 0 ? 'sun' : wd === 6 ? 'sat' : '';

    cells.push(`
      <button type="button" class="cal-cell ${isToday ? 'is-today' : ''} ${isSelected ? 'selected' : ''}" data-date="${dateStr}">
        <span class="cal-day-num ${wdClass}">${day}</span>
        <div class="cal-day-chips">
          ${dayTasks
            .slice(0, MAX_CHIPS)
            .map((t) => `<span class="cal-chip source-${escapeHtml(t.source)} ${t.status === 'done' ? 'is-done' : ''}">${escapeHtml(String(t.title || '').replace(/^\s*\[[^\]]*\]\s*/, '') || t.title)}</span>`)
            .join('')}
          ${dayTasks.length > MAX_CHIPS ? `<span class="cal-chip-more">+${dayTasks.length - MAX_CHIPS}</span>` : ''}
        </div>
      </button>
    `);
  }

  const thisYear = new Date(`${todayStr}T00:00:00`).getFullYear();
  const yearLabel = year !== thisYear ? `<small>${year}년</small>` : '';
  const weekdays = ['일', '월', '화', '수', '목', '금', '토']
    .map((w, i) => `<div class="cal-weekday ${i === 0 ? 'sun' : i === 6 ? 'sat' : ''}">${w}</div>`)
    .join('');

  const html = `
    <div class="cal-header">
      <button type="button" class="cal-nav-btn" aria-label="이전 달" onclick="${prevFn}">‹</button>
      <h3 class="cal-title">${yearLabel}${month + 1}월</h3>
      <button type="button" class="cal-nav-btn" aria-label="다음 달" onclick="${nextFn}">›</button>
      <button type="button" class="cal-today-btn" onclick="${todayFn}">오늘</button>
    </div>
    <div class="cal-weekday-row">${weekdays}</div>
    <div class="cal-grid">${cells.join('')}</div>
  `;
  return { html, tasksByDate };
}

function renderTaskCalendar(tasks) {
  const container = document.getElementById('task-calendar-container');
  if (!container) return;

  const { html, tasksByDate } = buildMonthCalendarHtml(
    tasks,
    taskCalendarMonth,
    selectedCalendarDate,
    'shiftCalendarMonth(-1)',
    'shiftCalendarMonth(1)',
    'goToCalendarToday()'
  );
  container.innerHTML = `${html}<div id="cal-day-detail" class="cal-day-detail"></div>`;
  playCalSlide(container);

  if (selectedCalendarDate) {
    renderCalendarDayDetail(selectedCalendarDate, tasksByDate[selectedCalendarDate] || []);
  }
}

function toggleCalendarDay(dateStr) {
  if (selectedCalendarDate === dateStr) {
    selectedCalendarDate = null;
    document.querySelectorAll('#task-calendar-container .cal-cell').forEach((c) => c.classList.remove('selected'));
    const box = document.getElementById('cal-day-detail');
    if (box) box.innerHTML = '';
    return;
  }
  selectedCalendarDate = dateStr;
  document.querySelectorAll('#task-calendar-container .cal-cell').forEach((c) => {
    c.classList.toggle('selected', c.dataset.date === dateStr);
  });
  const tasksForDay = getFilteredTasksForBoard().filter((t) => !isUndatedTask(t) && String(t.due_date || '').slice(0, 10) === dateStr);
  renderCalendarDayDetail(dateStr, tasksForDay);
}

function renderCalendarDayDetail(dateStr, tasksForDay) {
  const box = document.getElementById('cal-day-detail');
  if (!box) return;
  if (!tasksForDay.length) {
    box.innerHTML = `<div class="cal-day-detail-head">${escapeHtml(dateStr)}</div><div class="empty-hint">이 날짜에는 할 일이 없습니다.</div>`;
    return;
  }
  box.innerHTML = `<div class="cal-day-detail-head">${escapeHtml(dateStr)} · ${tasksForDay.length}건</div>${tasksForDay.map(renderTaskCardHtml).join('')}`;
}

/* ============================================================================
 * 학과 · 실습지 BOARD (탭 — 구분(학과/실습지) × 종류(공지/일정/준비물))
 * ============================================================================ */

const AREAS = ['학과', '동의병원', '대구산재병원', '실습지'];
const KIND_SECTIONS = [
  { kind: '공지', icon: 'megaphone', empty: '공지가 없습니다.' },
  { kind: '일정', icon: 'calendar', empty: '일정이 없습니다.' },
  { kind: '준비물', icon: 'backpack', empty: '준비물이 없습니다.' },
];
let currentPracticumArea = '학과';
let practicumCalMonth = (() => {
  const t = new Date(`${getTodayStr()}T00:00:00`);
  return { year: t.getFullYear(), month: t.getMonth() };
})();
let practicumSelectedDate = null;

function shiftPracticumMonth(delta) {
  calSlideDir = delta;
  practicumCalMonth = shiftMonth(practicumCalMonth, delta);
  renderPracticumBoard();
}

function goToPracticumToday() {
  const t = new Date(`${getTodayStr()}T00:00:00`);
  practicumCalMonth = { year: t.getFullYear(), month: t.getMonth() };
  renderPracticumBoard();
}

function togglePracticumDay(dateStr) {
  practicumSelectedDate = practicumSelectedDate === dateStr ? null : dateStr;
  renderPracticumBoard();
}

function getTaskArea(t) {
  // 실습기관은 톡방 이름(출처)을 먼저, 그다음 제목·본문에서 찾습니다
  const site = [t.source_label || '', `${t.title || ''} ${t.details || ''}`].reduce((found, text) => {
    if (found) return found;
    if (/동의\s*(병원|의료)/.test(text)) return '동의병원';
    if (/산재|근로복지공단/.test(text)) return '대구산재병원';
    return '';
  }, '');
  if (site) return site;
  if (AREAS.includes(t.area)) return t.area;
  if (t.category === '실습') return '실습지';
  return /실습지|실습\s*기관|실습\s*(병원|센터)|슈퍼바이저|임상\s*실습|현장\s*실습/.test(`${t.title || ''} ${t.details || ''}`)
    ? '실습지'
    : '학과';
}

function getTaskKind(t) {
  if (t.category === '준비물' || /준비물|지참/.test(`${t.title || ''} ${t.details || ''}`)) return '준비물';
  if (t.category === '공지/행정') return '공지';
  return '일정';
}

function setPracticumArea(area) {
  currentPracticumArea = AREAS.includes(area) ? area : '학과';
  renderPracticumBoard();
}

function renderPracticumBoard() {
  const container = document.getElementById('practicum-container');
  const summaryEl = document.getElementById('practicum-summary');
  if (!container) return;

  const query = (document.getElementById('practicum-search')?.value || '').trim().toLowerCase();
  // 수업 과제(강의 녹음 출처)는 [할 일 달력]에서 보고, 이 탭은 학과·실습지 공지용
  let all = getMergedTasks().filter((t) => t.source !== 'lecture');
  if (query) {
    all = all.filter((t) => `${t.title || ''} ${t.course || ''} ${t.details || ''}`.toLowerCase().includes(query));
  }

  AREAS.forEach((area) => {
    const countEl = document.getElementById(`area-count-${area}`);
    const n = all.filter((t) => getTaskArea(t) === area).length;
    if (countEl) countEl.textContent = String(n);
    // 기관을 알 수 없는 '실습지' 칩은 해당 항목이 있을 때만 보입니다
    const chip = document.querySelector(`#area-filter-chips .filter-chip[data-area="${area}"]`);
    if (chip && area === '실습지') chip.hidden = n === 0 && currentPracticumArea !== area;
  });
  document.querySelectorAll('#area-filter-chips .filter-chip').forEach((chip) => {
    chip.classList.toggle('active', chip.dataset.area === currentPracticumArea);
  });

  const tasks = all.filter((t) => getTaskArea(t) === currentPracticumArea);
  tasks.sort((a, b) => {
    if ((a.status === 'done') !== (b.status === 'done')) return a.status === 'done' ? 1 : -1;
    return String(a.due_date || '9999-99-99').localeCompare(String(b.due_date || '9999-99-99'));
  });

  if (summaryEl) {
    const doneCount = tasks.filter((t) => t.status === 'done').length;
    summaryEl.textContent = tasks.length
      ? `${currentPracticumArea} · 총 ${tasks.length}건 · 완료 ${doneCount}건 · 남음 ${tasks.length - doneCount}건`
      : '';
  }

  // 월 달력 (선택한 구분의 일정만 표시)
  const calBox = document.getElementById('practicum-calendar');
  if (calBox) {
    const { html, tasksByDate } = buildMonthCalendarHtml(
      tasks,
      practicumCalMonth,
      practicumSelectedDate,
      'shiftPracticumMonth(-1)',
      'shiftPracticumMonth(1)',
      'goToPracticumToday()'
    );
    const dayTasks = practicumSelectedDate ? tasksByDate[practicumSelectedDate] || [] : [];
    const detail = practicumSelectedDate
      ? `<div class="cal-day-detail"><div class="cal-day-detail-head">${escapeHtml(practicumSelectedDate)} · ${dayTasks.length}건</div>${
          dayTasks.length ? dayTasks.map(renderTaskCardHtml).join('') : '<div class="empty-hint">이 날짜에는 할 일이 없습니다.</div>'
        }</div>`
      : '';
    calBox.innerHTML = html + detail;
  }

  container.innerHTML = KIND_SECTIONS.map(({ kind, icon, empty }) => {
    const items = tasks.filter((t) => getTaskKind(t) === kind);
    return `
      <section class="area-section">
        <div class="area-section-head">
          <span>${ic(icon)}${kind}</span>
          <span class="kanban-count">${items.length}</span>
        </div>
        <div class="kanban-cards">
          ${items.length ? items.map(renderTaskCardHtml).join('') : `<div class="empty-hint">${empty}</div>`}
        </div>
      </section>`;
  }).join('');
}

function changeTaskStatus(taskId, newStatus) {
  const overrides = getStatusOverrides();
  overrides[taskId] = newStatus;
  localStorage.setItem(STORAGE_KEYS.STATUS_OVERRIDES, JSON.stringify(overrides));

  const pending = getPendingSyncMap();
  pending[taskId] = newStatus;
  localStorage.setItem(STORAGE_KEYS.PENDING_SYNC, JSON.stringify(pending));

  updatePendingSyncBanner();
  renderTaskBoard();
}

/** 잘못 만들어진 할 일 삭제: 이 기기에서 바로 숨기고, GitHub에도 반영(토큰이 있으면 자동 전송) */
async function deleteTask(taskId) {
  if (!confirm('이 할 일을 삭제할까요?\n(같은 내용이 카톡·사이버캠퍼스에서 다시 들어와도 되살아나지 않습니다)')) return;

  // 직접 추가한 로컬 할 일은 목록에서 제거
  const locals = getLocalAddedTasks().filter((t) => t.id !== taskId);
  localStorage.setItem(STORAGE_KEYS.LOCAL_TASKS, JSON.stringify(locals));

  const overrides = getStatusOverrides();
  overrides[taskId] = 'deleted';
  localStorage.setItem(STORAGE_KEYS.STATUS_OVERRIDES, JSON.stringify(overrides));

  const pending = getPendingSyncMap();
  pending[taskId] = 'deleted';
  localStorage.setItem(STORAGE_KEYS.PENDING_SYNC, JSON.stringify(pending));

  updatePendingSyncBanner();
  await animateTaskOut(taskId);
  renderTaskBoard();

  const settings = getGitHubSettings();
  if (settings.token) {
    try {
      await triggerRepositoryDispatch(settings, 'manual_task', { status_updates: [{ id: taskId, status: 'deleted' }] });
      const rest = getPendingSyncMap();
      delete rest[taskId];
      localStorage.setItem(STORAGE_KEYS.PENDING_SYNC, JSON.stringify(rest));
      updatePendingSyncBanner();
    } catch (err) {
      console.warn('[WARN] 삭제 동기화 실패(상단 배너의 반영 버튼으로 다시 보낼 수 있습니다):', err);
    }
  }
}

function updatePendingSyncBanner() {
  const banner = document.getElementById('pending-sync-banner');
  const countEl = document.getElementById('pending-sync-count');
  if (!banner || !countEl) return;
  const count = Object.keys(getPendingSyncMap()).length;
  banner.style.display = count > 0 ? 'flex' : 'none';
  countEl.textContent = String(count);
}

async function syncStatusUpdatesToGitHub() {
  const settings = getGitHubSettings();
  if (!settings.token) {
    alert('먼저 [연결 설정] 탭에서 GitHub Personal Access Token을 입력해주세요.');
    switchTab('settings');
    return;
  }
  const pending = getPendingSyncMap();
  const updates = Object.entries(pending).map(([id, status]) => ({ id, status }));
  if (updates.length === 0) return;

  const btn = document.getElementById('btn-sync-status-github');
  if (btn) btn.disabled = true;
  try {
    await triggerRepositoryDispatch(settings, 'manual_task', { status_updates: updates });
    localStorage.setItem(STORAGE_KEYS.PENDING_SYNC, '{}');
    updatePendingSyncBanner();
    alert(`상태 변경 ${updates.length}건을 GitHub에 전송했습니다! 약 20~30초 후 모든 기기에 반영됩니다.`);
  } catch (err) {
    alert(`동기화 실패: ${err.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ============================================================================
 * QUICK ADD MANUAL TASK
 * ============================================================================ */

function toggleQuickAddForm() {
  const box = document.getElementById('quick-add-box');
  if (!box) return;
  box.style.display = box.style.display === 'none' ? 'block' : 'none';
}

async function submitQuickAddTask() {
  const title = document.getElementById('qa-title')?.value.trim() || '';
  const course = document.getElementById('qa-course')?.value || '학과/학교 공지';
  const source = document.getElementById('qa-source')?.value || 'manual';
  const category = document.getElementById('qa-category')?.value || '과제';
  const area = document.getElementById('qa-area')?.value || '';
  const priority = document.getElementById('qa-priority')?.value || '보통';
  const dueDate = document.getElementById('qa-due-date')?.value || getTodayStr();
  const dueTime = document.getElementById('qa-due-time')?.value || '23:59';
  const sourceUrl = document.getElementById('qa-url')?.value.trim() || '';
  const details = document.getElementById('qa-details')?.value.trim() || '';
  const fb = document.getElementById('qa-feedback');

  if (!title) {
    setFeedback(fb, '할 일 제목을 입력해주세요.', true);
    return;
  }

  const newTask = {
    id: `${source}_local_${Date.now()}`,
    course,
    title: title.startsWith(`[${course}]`) ? title : `[${course}] ${title}`,
    category,
    ...(area ? { area } : {}),
    priority,
    due_date: dueDate,
    due_time: dueTime,
    details,
    source,
    source_label: SOURCE_META[source]?.label || '직접 추가',
    source_url: sourceUrl,
    status: 'todo',
    completed: false,
  };

  // 즉시 로컬 태스크보드에 표시
  const localTasks = getLocalAddedTasks();
  localTasks.unshift(newTask);
  localStorage.setItem(STORAGE_KEYS.LOCAL_TASKS, JSON.stringify(localTasks));
  renderTaskBoard();

  const settings = getGitHubSettings();
  if (settings.token) {
    try {
      setFeedback(fb, '⏳ GitHub 태스크보드·노션·캘린더로 동기화 중...', false);
      await triggerRepositoryDispatch(settings, 'manual_task', { task: newTask });
      setFeedback(fb, '등록 완료! 약 20~30초 뒤 GitHub·노션·캘린더에 자동 반영됩니다.', false);
    } catch (err) {
      setFeedback(fb, `현재 기기에는 저장되었으나 GitHub 동기화 실패: ${err.message}`, true);
    }
  } else {
    setFeedback(fb, '현재 기기 태스크보드에 추가되었습니다. (GitHub 토큰 설정 시 노션·캘린더도 자동 연동됩니다)', false);
  }

  if (document.getElementById('qa-title')) document.getElementById('qa-title').value = '';
  if (document.getElementById('qa-details')) document.getElementById('qa-details').value = '';
  if (document.getElementById('qa-url')) document.getElementById('qa-url').value = '';
}

/* ============================================================================
 * KAKAOTALK & CYBERCAMPUS INTEGRATION HANDLERS
 * ============================================================================ */

async function triggerRepositoryDispatch(settings, eventType, clientPayload) {
  const url = `https://api.github.com/repos/${encodeURIComponent(settings.owner)}/${encodeURIComponent(settings.repo)}/dispatches`;
  const resp = await fetch(url, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${settings.token}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      event_type: eventType,
      client_payload: clientPayload,
    }),
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`HTTP ${resp.status}: ${errText.slice(0, 140)}`);
  }
}

function handleKakaoFileLoad(event) {
  const file = event.target.files?.[0];
  if (!file) return;

  const reader = new FileReader();
  reader.onload = () => {
    const rawText = String(reader.result || '');
    const roomInput = document.getElementById('kakao-room-input');
    const textInput = document.getElementById('kakao-text-input');

    // 파일 첫 줄이나 파일명에서 채팅방 이름 자동 추출
    const firstLine = rawText.split(/\r?\n/)[0] || '';
    const roomFromHeader = firstLine.includes('카카오톡 대화')
      ? firstLine.replace(/\s*(님과\s*)?카카오톡 대화.*$/, '').trim()
      : file.name.replace(/\.txt$/i, '');

    if (roomInput && !roomInput.value.trim()) {
      roomInput.value = roomFromHeader;
    }

    // repository_dispatch 64KB 제한에 맞게 최신 대화 40,000자 우선 보존
    const trimmed = rawText.length > 40000 ? rawText.slice(-40000) : rawText;
    if (textInput) textInput.value = trimmed;

    const fb = document.getElementById('kakao-feedback');
    setFeedback(
      fb,
      `'${file.name}' 로드 완료 (${rawText.length.toLocaleString()}자${rawText.length > 40000 ? ' 중 최신 40,000자 선택' : ''}). 아래 버튼을 눌러 분석하세요.`,
      false
    );
  };
  reader.readAsText(file, 'utf-8');
}

function clearKakaoForm() {
  const ids = ['kakao-room-input', 'kakao-text-input', 'kakao-file-input'];
  ids.forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  setFeedback(document.getElementById('kakao-feedback'), '', false);
}

async function sendKakaoToTaskboard() {
  const settings = getGitHubSettings();
  const fb = document.getElementById('kakao-feedback');
  if (!settings.token) {
    alert('먼저 [연결 설정] 탭에서 GitHub Personal Access Token을 저장해주세요.');
    switchTab('settings');
    return;
  }

  const room = document.getElementById('kakao-room-input')?.value.trim() || '카카오톡 단톡방';
  const course = document.getElementById('kakao-course-select')?.value || '';
  const recentDays = Number(document.getElementById('kakao-recent-days')?.value || 21);
  const text = document.getElementById('kakao-text-input')?.value.trim() || '';

  if (!text) {
    setFeedback(fb, '단톡방 공지 내용을 붙여넣거나 .txt 파일을 선택해주세요.', true);
    return;
  }

  const btn = document.getElementById('btn-send-kakao');
  if (btn) btn.disabled = true;
  setFeedback(fb, '⏳ GitHub Actions로 안전 전송 중 (원문은 Git에 커밋되지 않습니다)...', false);

  try {
    const payloadText = text.length > 45000 ? text.slice(-45000) : text;
    await triggerRepositoryDispatch(settings, 'kakao_export', {
      room,
      course,
      recent_days: recentDays,
      text: payloadText,
      skip_filter: true,
      received_at: new Date().toISOString(),
    });
    setFeedback(
      fb,
      '전송 완료! AI가 단톡방에서 과제·시험·공지를 추출해 약 20~40초 뒤 태스크보드·노션·삼성 캘린더에 자동 등록합니다.',
      false
    );
  } catch (err) {
    setFeedback(fb, `전송 실패: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function sendCyberCampusTextToTaskboard() {
  const settings = getGitHubSettings();
  const fb = document.getElementById('lms-feedback');
  if (!settings.token) {
    alert('먼저 [연결 설정] 탭에서 GitHub Personal Access Token을 저장해주세요.');
    switchTab('settings');
    return;
  }

  const rawText = document.getElementById('lms-text-input')?.value.trim() || '';
  if (!rawText) {
    setFeedback(fb, '사이버캠퍼스 화면에서 복사한 과제/공지 텍스트를 붙여넣어 주세요.', true);
    return;
  }

  const btn = document.getElementById('btn-send-lms-text');
  if (btn) btn.disabled = true;
  setFeedback(fb, '⏳ 사이버캠퍼스 데이터 전송 중...', false);

  try {
    await triggerRepositoryDispatch(settings, 'cybercampus_sync', {
      page_url: 'https://lms.kosin.ac.kr',
      page_title: '고신대 사이버캠퍼스',
      raw_text: rawText.slice(0, 45000),
      items: [],
    });
    setFeedback(
      fb,
      '전송 완료! AI가 과제·강의 마감일을 정리해 약 20~40초 뒤 태스크보드·노션·삼성 캘린더에 등록합니다.',
      false
    );
    if (document.getElementById('lms-text-input')) document.getElementById('lms-text-input').value = '';
  } catch (err) {
    setFeedback(fb, `전송 실패: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function triggerCyberCampusWorkflow() {
  const settings = getGitHubSettings();
  const fb = document.getElementById('lms-feedback');
  if (!settings.token) {
    alert('먼저 [연결 설정] 탭에서 GitHub Personal Access Token을 저장해주세요.');
    switchTab('settings');
    return;
  }

  const btn = document.getElementById('btn-trigger-lms-sync');
  if (btn) btn.disabled = true;
  setFeedback(fb, '⏳ 사이버캠퍼스 자동 동기화 워크플로 실행 요청 중...', false);

  try {
    const url = `https://api.github.com/repos/${encodeURIComponent(settings.owner)}/${encodeURIComponent(settings.repo)}/actions/workflows/sync_sources.yml/dispatches`;
    const resp = await fetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${settings.token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        ref: 'main',
        inputs: { mode: 'cybercampus' },
      }),
    });
    if (!resp.ok) {
      const errText = await resp.text();
      throw new Error(`HTTP ${resp.status}: ${errText.slice(0, 140)}`);
    }
    setFeedback(fb, '자동 동기화 워크플로가 시작되었습니다! 약 30초 후 새로고침하거나 Actions 탭에서 로그를 확인하세요.', false);
  } catch (err) {
    setFeedback(fb, `실행 실패 (토큰에 Actions: Read and write 권한이 필요합니다): ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function buildCyberCampusBookmarkletCode() {
  const s = getGitHubSettings();
  const owner = JSON.stringify(s.owner);
  const repo = JSON.stringify(s.repo);
  const token = JSON.stringify(s.token || 'YOUR_GITHUB_PAT');

  // 사이버캠퍼스(lms.kosin.ac.kr) 로그인 화면에서 클릭 한 번으로 현재 페이지 과제/공지/링크를 GitHub Actions로 전송
  const fnBody = `(async()=>{const t=${token};if(!t||t==='YOUR_GITHUB_PAT'){alert('LectureRecord 웹 설정 탭에서 GitHub Token을 저장한 뒤 북마클릿을 다시 등록해주세요.');return;}const toast=(m,c)=>{let e=document.getElementById('lr-sync-toast');if(!e){e=document.createElement('div');e.id='lr-sync-toast';e.style.cssText='position:fixed;top:16px;right:16px;z-index:999999;padding:12px 16px;border-radius:10px;color:#fff;font:600 13px/1.4 sans-serif;box-shadow:0 8px 24px rgba(0,0,0,.35);max-width:340px;';document.body.appendChild(e);}e.style.background=c||'#1e293b';e.textContent=m;};toast('사이버캠퍼스 일정 추출 중...','#4f46e5');const links=Array.from(document.querySelectorAll('a[href]')).map(a=>({t:(a.innerText||'').trim(),h:a.href})).filter(x=>x.t.length>=3&&/assign|quiz|board|notice|vod|course|view|activity|과제|공지|강의|시험/i.test(x.t+' '+x.h)).slice(0,60);const linkText=links.map(x=>'- '+x.t+' ('+x.h+')').join('\\n');const bodyText=(document.body.innerText||'').replace(/\\n{3,}/g,'\\n\\n').slice(0,32000);const raw=(bodyText+'\\n\\n[주요 링크]\\n'+linkText).slice(0,42000);try{const r=await fetch('https://api.github.com/repos/'+${owner}+'/'+${repo}+'/dispatches',{method:'POST',headers:{Authorization:'Bearer '+t,Accept:'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','Content-Type':'application/json'},body:JSON.stringify({event_type:'cybercampus_sync',client_payload:{page_url:location.href,page_title:document.title||'사이버캠퍼스',raw_text:raw,items:[]}})});if(!r.ok)throw new Error('HTTP '+r.status);toast('태스크보드 동기화 전송 완료! (약 30초 뒤 반영)','#059669');setTimeout(()=>{const e=document.getElementById('lr-sync-toast');if(e)e.remove();},5000);}catch(err){toast('전송 실패: '+err.message,'#dc2626');}})();`;
  return `javascript:${fnBody}`;
}

/** 캘린더 구독 주소: 일정은 비공개라 관문 서버가 알려 주는 비밀 주소를 씁니다 (다른 사람에게 알려 주지 마세요). */
async function refreshCalendarUrl() {
  const display = document.getElementById('ics-url-display');
  const link = document.getElementById('ics-download-link');
  if (!display || !window.LRGateway) return;
  try {
    const resp = await fetch(`${window.LRGateway.GATEWAY_URL}/calendar-url`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const { url } = await resp.json();
    display.textContent = url;
    if (link) link.href = url;
  } catch (e) {
    display.textContent = '구독 주소를 불러오지 못했습니다. 로그인 후 다시 열어 주세요.';
  }
}

function refreshIntegrationHelpers() {
  refreshCalendarUrl();
  const s = getGitHubSettings();
  const dispatchUrlEl = document.getElementById('kakao-dispatch-url');
  if (dispatchUrlEl) {
    dispatchUrlEl.textContent = `https://api.github.com/repos/${s.owner}/${s.repo}/dispatches`;
  }
  const bmLink = document.getElementById('lms-bookmarklet-link');
  const bmStatus = document.getElementById('bookmarklet-status');
  if (bmLink) {
    bmLink.href = buildCyberCampusBookmarkletCode();
  }
  if (bmStatus) {
    bmStatus.textContent = s.token
      ? '현재 저장된 GitHub 토큰이 반영된 나만의 북마클릿이 준비되었습니다. 위 파란 버튼을 북마크바로 끌어다 놓으세요!'
      : '먼저 [연결 설정] 탭에서 GitHub Token을 저장하면 북마클릿에 자동 반영됩니다.';
  }
}

function handleBookmarkletPreviewClick(event) {
  event.preventDefault();
  alert('이 버튼은 클릭하지 말고 브라우저 상단 북마크바로 드래그하거나, 오른쪽 [북마클릿 코드 복사] 버튼을 눌러 북마크 URL에 붙여넣은 뒤 사이버캠퍼스(lms.kosin.ac.kr) 화면에서 실행하세요!');
}

function copyBookmarkletCode() {
  const code = buildCyberCampusBookmarkletCode();
  navigator.clipboard.writeText(code).then(() => {
    alert('북마클릿 코드가 복사되었습니다!\n브라우저 북마크 추가 → URL(주소) 칸에 붙여넣고 사이버캠퍼스 로그인 화면에서 실행하세요.');
  });
}

/* ============================================================================
 * LECTURE BROWSER (강의 보기 — 강좌 선택 → 날짜 선택 → 개요/전사본/녹음듣기)
 * ============================================================================ */

const GITHUB_RAW_BASE = 'https://raw.githubusercontent.com/dacn3411-cpu/lecturerecord/main/';
// 데이터는 비공개 저장소에 있습니다. 원본 링크는 저장소 주인만 열 수 있어요.
const GITHUB_BLOB_BASE = 'https://github.com/dacn3411-cpu/lecturerecord-data/blob/main/';
// 녹음 업로드처럼 데이터를 쓰는 곳 (읽기는 js/gateway.js 가 관문 서버로 돌려보냄)
const DATA_REPO = 'lecturerecord-data';

let lectureBrowserState = { course: null, lectureIds: [], view: 'overview' };
const transcriptCache = {};

function setupLectureBrowserDelegation() {
  document.getElementById('lecture-course-grid')?.addEventListener('click', (e) => {
    const card = e.target.closest('.lecture-course-card[data-course]');
    if (card) selectLectureCourse(card.dataset.course);
  });
  document.getElementById('lecture-course-switch')?.addEventListener('click', (e) => {
    const chip = e.target.closest('.course-chip[data-course]');
    if (chip) selectLectureCourse(chip.dataset.course);
  });
  document.getElementById('lecture-date-list')?.addEventListener('click', (e) => {
    const item = e.target.closest('.lecture-date-item[data-lecture-ids]');
    if (item) selectLectureDateGroup(item.dataset.lectureIds.split(','));
  });
}

function getLectureCourseSummaries() {
  const byCourse = {};
  (appState.lectures || []).forEach((lec) => {
    const c = lec.course_name || '미분류';
    if (!byCourse[c]) byCourse[c] = { course: c, count: 0, latest: '' };
    byCourse[c].count += 1;
    if (!byCourse[c].latest || String(lec.recorded_date) > byCourse[c].latest) {
      byCourse[c].latest = lec.recorded_date;
    }
  });
  return Object.values(byCourse).sort((a, b) => String(b.latest).localeCompare(String(a.latest)));
}

function renderLectureBrowser() {
  renderLectureCourseGrid();
  if (lectureBrowserState.course) renderLectureDateList(lectureBrowserState.course);
  if (lectureBrowserState.lectureIds && lectureBrowserState.lectureIds.length) renderLectureDetail(lectureBrowserState.lectureIds);
}

function renderLectureCourseGrid() {
  renderLectureHero();
  const grid = document.getElementById('lecture-course-grid');
  if (!grid) return;
  const courses = getLectureCourseSummaries();
  if (courses.length === 0) {
    grid.innerHTML = `<div class="empty-hint">아직 분석된 강의가 없습니다. [녹음 업로드] 탭에서 녹음을 올려보세요.</div>`;
    return;
  }
  grid.innerHTML = courses
    .map(
      (c) => `
    <button type="button" class="lecture-course-card" data-course="${escapeHtml(c.course)}">
      <div class="lecture-course-name">${escapeHtml(c.course)}</div>
      <div class="lecture-course-meta">${c.count}개 강의 · 최근 ${escapeHtml(c.latest || '-')}</div>
    </button>
  `
    )
    .join('');
}

function setBreadcrumbStep(step) {
  document.getElementById('crumb-course')?.classList.toggle('active', step === 1);
  document.getElementById('crumb-date')?.classList.toggle('active', step === 2);
  document.getElementById('crumb-detail')?.classList.toggle('active', step === 3);
}

/** 날짜·강의 화면 위 강좌 버튼 줄 (강좌 고르기 화면에서는 숨김). */
function renderLectureCourseSwitch(show) {
  const box = document.getElementById('lecture-course-switch');
  if (!box) return;
  box.style.display = show ? '' : 'none';
  if (!show) return;
  box.innerHTML = getLectureCourseSummaries()
    .map((c) => {
      const on = c.course === lectureBrowserState.course;
      return `<button type="button" class="course-chip${on ? ' selected' : ''}" aria-pressed="${on}" data-course="${escapeHtml(c.course)}">${escapeHtml(c.course)}</button>`;
    })
    .join('');
}

function showLectureCourseStep() {
  renderLectureCourseSwitch(false);
  document.getElementById('lecture-course-step').style.display = '';
  document.getElementById('lecture-date-step').style.display = 'none';
  document.getElementById('lecture-detail-step').style.display = 'none';
  setBreadcrumbStep(1);
}

function showLectureDateStep() {
  renderLectureCourseSwitch(true);
  document.getElementById('lecture-course-step').style.display = 'none';
  document.getElementById('lecture-date-step').style.display = '';
  document.getElementById('lecture-detail-step').style.display = 'none';
  setBreadcrumbStep(2);
}

function showLectureDetailStep() {
  renderLectureCourseSwitch(true);
  document.getElementById('lecture-course-step').style.display = 'none';
  document.getElementById('lecture-date-step').style.display = 'none';
  document.getElementById('lecture-detail-step').style.display = '';
  setBreadcrumbStep(3);
}

function resetLectureBrowser() {
  lectureBrowserState = { course: null, lectureIds: [], view: 'overview' };
  showLectureCourseStep();
}

function selectLectureCourse(course) {
  lectureBrowserState.course = course;
  lectureBrowserState.lectureIds = [];
  renderExamAudio(course);
  renderCoursePdfs(course);
  renderLectureDateList(course);
  showLectureDateStep();
}

/* ---------------- 강좌별 강의 보기: 시험 대비 음성 ---------------- */
const EXAM_AUDIO_PROXY = 'https://lr-drive.dacn3411.workers.dev';
let pdfIndexPromise = null;

/** data/pdfs.json 을 한 번만 받아 { files, audio } 로 돌려줍니다. */
function loadPdfIndexOnce() {
  if (!pdfIndexPromise) {
    pdfIndexPromise = fetch(`data/pdfs.json?t=${Date.now()}`)
      .then((resp) => (resp.ok ? resp.json() : {}))
      .then((d) => ({ files: d.files || [], audio: d.audio || [] }))
      .catch(() => {
        pdfIndexPromise = null;
        return { files: [], audio: [] };
      });
  }
  return pdfIndexPromise;
}

async function loadExamAudioList() {
  return (await loadPdfIndexOnce()).audio;
}

/* ---------------- 강좌별 강의 보기: 강의자료 PDF ---------------- */
async function renderCoursePdfs(course) {
  const box = document.getElementById('course-pdf-box');
  const viewer = document.getElementById('course-pdf-viewer');
  if (!box) return;
  box.hidden = true;
  box.innerHTML = '';
  if (viewer && window.LRCoursePdf) window.LRCoursePdf.close();
  const files = (await loadPdfIndexOnce()).files.filter((f) => sameCourseName(f.course, course));
  if (lectureBrowserState.course !== course || !files.length) return;
  const slides = files.filter((f) => f.kind !== 'book');
  const books = files.filter((f) => f.kind === 'book');
  const item = (f) => {
    const name = f.name.replace(/\.pdf$/i, '');
    return `<div class="course-pdf-row" data-pdf-id="${escapeHtml(f.id)}">
      <button type="button" class="course-pdf-item" data-open="main">
        <span class="course-pdf-icon" aria-hidden="true">${f.kind === 'book' ? '📕' : '📄'}</span>
        <span class="course-pdf-name">${escapeHtml(name)}</span>
        ${f.kind === 'book' ? '<span class="course-pdf-tag">교재</span>' : ''}
      </button>
      <button type="button" class="course-pdf-side" data-open="side" title="다른 칸에 나란히 열기" aria-label="${escapeHtml(name)} 옆 칸에 열기">옆에</button>
    </div>`;
  };
  box.innerHTML = `
    <div class="course-pdf-head">
      <h4 class="exam-audio-title">📄 강의자료 PDF</h4>
      <span class="exam-audio-sub">${files.length}개 · 누르면 아래에서 열려요. 「옆에」로 두 개를 나란히 볼 수 있어요</span>
    </div>
    <div class="course-pdf-list">${slides.map(item).join('')}${books.map(item).join('')}</div>`;
  box.hidden = false;
  const list = box.querySelector('.course-pdf-list');
  window.onCoursePdfChange = (ids) => {
    list.querySelectorAll('.course-pdf-row').forEach((row) => row.classList.toggle('active', ids.includes(row.dataset.pdfId)));
  };
  list.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-open]');
    const row = e.target.closest('.course-pdf-row');
    if (!btn || !row || !viewer) return;
    const file = files.find((f) => f.id === row.dataset.pdfId);
    if (!file) return;
    const home = file.kind === 'book' ? 1 : 0;
    const slot = btn.dataset.open === 'side' ? 1 - home : home;
    if (window.LRCoursePdf) {
      window.LRCoursePdf.open(file, viewer, slot);
    } else {
      viewer.hidden = false;
      viewer.textContent = 'PDF 보기를 불러오는 중이에요. 잠시 뒤 다시 눌러 주세요.';
    }
  });
}

function sameCourseName(a, b) {
  const flat = (v) => String(v || '').replace(/\s+/g, '');
  return flat(a) === flat(b);
}

function examAudioUrl(id) {
  const url = `${EXAM_AUDIO_PROXY}/file/${encodeURIComponent(id)}`;
  return window.LRGateway ? window.LRGateway.withToken(url, window.LRGateway.token()) : url;
}

function examAudioPosKey(course) {
  return `lr.examAudio.${String(course).replace(/\s+/g, '')}`;
}

function readExamAudioPos(course) {
  try {
    const v = JSON.parse(localStorage.getItem(examAudioPosKey(course)) || 'null');
    return v && Number.isInteger(v.part) ? v : null;
  } catch (e) {
    return null;
  }
}

function saveExamAudioPos(course, part, time) {
  try {
    localStorage.setItem(examAudioPosKey(course), JSON.stringify({ part, time: Math.floor(time || 0) }));
  } catch (e) {
    /* 저장 못 해도 재생은 계속 */
  }
}

async function renderExamAudio(course) {
  const box = document.getElementById('exam-audio-box');
  if (!box) return;
  box.hidden = true;
  box.innerHTML = '';
  const parts = (await loadExamAudioList())
    .filter((a) => sameCourseName(a.course, course))
    .sort((a, b) => (a.part || 0) - (b.part || 0));
  if (lectureBrowserState.course !== course || !parts.length) return;

  const saved = readExamAudioPos(course);
  const startIdx = saved ? Math.max(0, parts.findIndex((p) => p.part === saved.part)) : 0;
  const hours = Math.floor((parts.length * 30) / 60);
  const mins = (parts.length * 30) % 60;
  box.innerHTML = `
    <div class="exam-audio-head">
      <div>
        <h4 class="exam-audio-title">🎧 시험 대비 음성</h4>
        <p class="exam-audio-sub">강의자료 PDF를 보면서 듣는 과목 정리 · ${parts.length}부 (약 ${hours ? `${hours}시간 ` : ''}${mins ? `${mins}분` : ''})</p>
      </div>
      <span class="exam-audio-now" id="exam-audio-now"></span>
    </div>
    <audio controls preload="none" id="exam-audio-player" style="width: 100%;"></audio>
    <div class="exam-audio-parts" role="group" aria-label="몇 부부터 들을지 고르기">
      ${parts.map((p, i) => `<button type="button" class="exam-audio-part" data-idx="${i}">${p.part}부</button>`).join('')}
    </div>
    ${saved && (saved.part > 1 || saved.time > 0) ? `<p class="exam-audio-hint">지난번에 ${saved.part}부 ${Math.floor(saved.time / 60)}분까지 들었어요. ▶ 누르면 거기서 이어져요.</p>` : ''}
  `;
  box.hidden = false;

  const player = box.querySelector('#exam-audio-player');
  const nowEl = box.querySelector('#exam-audio-now');
  let current = -1;
  let lastSave = 0;

  const load = (idx, resumeAt = 0, autoplay = false) => {
    current = idx;
    player.src = examAudioUrl(parts[idx].id);
    box.querySelectorAll('.exam-audio-part').forEach((b, i) => b.classList.toggle('active', i === idx));
    nowEl.textContent = `${parts[idx].part}부 / ${parts.length}부`;
    if (resumeAt > 0) {
      player.addEventListener('loadedmetadata', () => { player.currentTime = resumeAt; }, { once: true });
    }
    if (autoplay) player.play().catch(() => {});
  };

  load(startIdx, saved && parts[startIdx]?.part === saved.part ? saved.time : 0);

  box.querySelector('.exam-audio-parts').addEventListener('click', (e) => {
    const btn = e.target.closest('.exam-audio-part[data-idx]');
    if (btn) load(Number(btn.dataset.idx), 0, true);
  });
  player.addEventListener('timeupdate', () => {
    if (Date.now() - lastSave < 5000) return;
    lastSave = Date.now();
    saveExamAudioPos(course, parts[current].part, player.currentTime);
  });
  player.addEventListener('ended', () => {
    if (current + 1 < parts.length) {
      saveExamAudioPos(course, parts[current + 1].part, 0);
      load(current + 1, 0, true);
    } else {
      saveExamAudioPos(course, parts[0].part, 0);
      nowEl.textContent = '끝까지 다 들었어요';
    }
  });
}

function renderLectureDateList(course) {
  const list = document.getElementById('lecture-date-list');
  const titleEl = document.getElementById('lecture-date-course-title');
  if (titleEl) titleEl.textContent = `${course}`;
  if (!list) return;

  const lectures = (appState.lectures || []).filter((l) => (l.course_name || '미분류') === course);

  if (lectures.length === 0) {
    list.innerHTML = `<div class="empty-hint">이 강좌에는 아직 분석된 강의가 없습니다.</div>`;
    return;
  }

  // 같은 날짜에 녹음된 여러 강의는 날짜 목록에서 한 줄로 합쳐서 보여준다.
  const byDate = {};
  lectures.forEach((l) => {
    const key = l.recorded_date || '';
    if (!byDate[key]) byDate[key] = [];
    byDate[key].push(l);
  });
  const groups = Object.keys(byDate)
    .sort((a, b) => b.localeCompare(a))
    .map((date) => ({ date, items: byDate[date] }));

  list.innerHTML = groups
    .map((g) => {
      const titleText =
        g.items.length === 1
          ? lectureOverview(g.items[0].lecture_title, g.items[0].course_name)
          : `${lectureOverview(g.items[0].lecture_title, g.items[0].course_name)} 외 ${g.items.length - 1}건`;
      return `
    <button type="button" class="lecture-date-item" data-lecture-ids="${escapeHtml(g.items.map((l) => l.id).join(','))}">
      <span class="lecture-date-pill">${escapeHtml(g.date)}</span>
      <span class="lecture-date-title">${escapeHtml(titleText)}</span>
      ${g.items.length > 1 ? `<span class="lecture-date-count">${g.items.length}건</span>` : ''}
    </button>
  `;
    })
    .join('');
}

function findLectureById(id) {
  return (appState.lectures || []).find((l) => l.id === id);
}

function selectLectureDateGroup(lectureIds) {
  lectureBrowserState.lectureIds = lectureIds;
  lectureBrowserState.view = 'overview';
  renderLectureDetail(lectureIds);
  showLectureDetailStep();
}

function renderLectureDetail(lectureIds) {
  const lecs = lectureIds.map(findLectureById).filter(Boolean);
  const header = document.getElementById('lecture-detail-header');
  if (!lecs.length || !header) return;

  const titleHtml =
    lecs.length === 1
      ? `<h3 class="lecture-detail-title">${escapeHtml(lectureOverview(lecs[0].lecture_title, lecs[0].course_name))}</h3>`
      : `<h3 class="lecture-detail-title">이 날짜의 강의 ${lecs.length}건</h3>`;

  header.innerHTML = `
    <div class="lecture-detail-head">
      <span class="badge course">${escapeHtml(lecs[0].course_name)}</span>
      <span class="lecture-detail-date">${escapeHtml(lecs[0].recorded_date)}</span>
    </div>
    ${titleHtml}
  `;

  ['overview', 'articles', 'transcript', 'audio'].forEach((v) => {
    document.getElementById(`lecture-view-btn-${v}`)?.classList.toggle('active', v === lectureBrowserState.view);
  });
  renderLectureDetailContent(lecs);
}

function setLectureDetailView(view) {
  lectureBrowserState.view = view;
  const lecs = (lectureBrowserState.lectureIds || []).map(findLectureById).filter(Boolean);
  if (!lecs.length) return;
  ['overview', 'articles', 'transcript', 'audio'].forEach((v) => {
    document.getElementById(`lecture-view-btn-${v}`)?.classList.toggle('active', v === view);
  });
  renderLectureDetailContent(lecs);
}

/* ---------------- 잘못 올라간 강의 삭제 ---------------- */
function readJsonList(key) {
  try {
    const v = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(v) ? v : [];
  } catch (e) {
    return [];
  }
}

async function getDeletedLectureIds() {
  const ids = new Set(readJsonList(STORAGE_KEYS.DELETED_LECTURES));
  try {
    const resp = await fetch(`data/deleted_lectures.json?t=${Date.now()}`);
    if (resp.ok) {
      const data = await resp.json();
      (data.lecture_ids || []).forEach((id) => ids.add(id));
    }
  } catch (e) {
    /* 삭제 목록이 아직 없으면 무시 */
  }
  return ids;
}

async function sendLectureDeletes(ids) {
  const settings = getGitHubSettings();
  if (!settings.token || !ids.length) return false;
  await triggerRepositoryDispatch(settings, 'lecture_delete', { lecture_ids: ids });
  const rest = readJsonList(STORAGE_KEYS.PENDING_LECTURE_DELETES).filter((id) => !ids.includes(id));
  localStorage.setItem(STORAGE_KEYS.PENDING_LECTURE_DELETES, JSON.stringify(rest));
  return true;
}

async function retryPendingLectureDeletes() {
  const pending = readJsonList(STORAGE_KEYS.PENDING_LECTURE_DELETES);
  if (!pending.length) return;
  try {
    await sendLectureDeletes(pending);
  } catch (e) {
    console.warn('[WARN] 강의 삭제 재전송 실패:', e);
  }
}

async function deleteLecture(lecId) {
  const lec = findLectureById(lecId);
  if (!lec) return;
  const ok = confirm(
    `이 강의를 삭제할까요?\n\n${lec.recorded_date} · ${lec.course_name}\n${lec.lecture_title}\n\n강의 노트, 전사본, 전체 정리, 이 강의에서 나온 할 일, 노션 페이지가 함께 지워집니다.`
  );
  if (!ok) return;

  const deleted = readJsonList(STORAGE_KEYS.DELETED_LECTURES);
  if (!deleted.includes(lecId)) deleted.push(lecId);
  localStorage.setItem(STORAGE_KEYS.DELETED_LECTURES, JSON.stringify(deleted));
  const pending = readJsonList(STORAGE_KEYS.PENDING_LECTURE_DELETES);
  if (!pending.includes(lecId)) pending.push(lecId);
  localStorage.setItem(STORAGE_KEYS.PENDING_LECTURE_DELETES, JSON.stringify(pending));

  appState.lectures = (appState.lectures || []).filter((l) => l.id !== lecId);
  appState.tasks = (appState.tasks || []).filter((t) => t.lecture_id !== lecId);

  const remaining = (lectureBrowserState.lectureIds || []).filter((id) => id !== lecId);
  lectureBrowserState.lectureIds = remaining;
  const course = lectureBrowserState.course;
  if (remaining.length) {
    renderLectureDetail(remaining);
  } else if (course && appState.lectures.some((l) => (l.course_name || '미분류') === course)) {
    renderLectureDateList(course);
    showLectureDateStep();
  } else {
    resetLectureBrowser();
  }
  renderLectureCourseGrid();
  renderTaskBoard();
  if (typeof renderLectureHero === 'function') renderLectureHero();

  try {
    const sent = await sendLectureDeletes(pending);
    showLectureToast(sent ? '강의를 삭제했어요. 1분쯤 뒤 모든 기기에 반영돼요.' : '이 기기에서 숨겼어요. GitHub 토큰이 없어 저장소에서는 아직 지워지지 않았어요.');
  } catch (err) {
    console.warn('[WARN] 강의 삭제 전송 실패:', err);
    showLectureToast('이 기기에서 숨겼어요. 저장소 반영은 다음에 앱을 열 때 다시 시도해요.');
  }
}

function showLectureToast(message) {
  let el = document.getElementById('lecture-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'lecture-toast';
    el.className = 'lecture-toast';
    el.setAttribute('role', 'status');
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.classList.add('is-visible');
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove('is-visible'), 4200);
}

document.addEventListener('click', (ev) => {
  const btn = ev.target.closest('[data-delete-lecture]');
  if (btn) deleteLecture(btn.dataset.deleteLecture);
});

/** 같은 날짜에 강의가 여러 개면 강의마다 묶음(머리말 + 본문)으로 감싸 경계를 분명히 합니다. */
function wrapLectureBlock(lec, index, total, innerHtml) {
  if (total < 2) return innerHtml;
  const headId = `lecture-block-head-${index}`;
  return `
    <section class="lecture-block" aria-labelledby="${headId}">
      <header class="lecture-block-head">
        <span class="lecture-block-num" aria-hidden="true">${index + 1}</span>
        <h3 class="lecture-block-title" id="${headId}">${escapeHtml(lectureOverview(lec.lecture_title, lec.course_name))}</h3>
        <span class="lecture-block-count">${index + 1} / ${total}</span>
      </header>
      <div class="lecture-block-body">${innerHtml}</div>
    </section>`;
}

function renderLectureDetailContent(lecs) {
  const box = document.getElementById('lecture-detail-content');
  if (!box) return;
  const total = lecs.length;
  box.classList.toggle('is-multi', total > 1);
  if (lectureBrowserState.view === 'overview') {
    box.innerHTML = lecs.map((lec, i) => wrapLectureBlock(lec, i, total, renderLectureOverviewHtml(lec, false))).join('');
    lecs.forEach((lec) => loadLectureFullNotes(lec, box));
  } else if (lectureBrowserState.view === 'articles') {
    box.innerHTML = lecs
      .map((lec, i) => {
        const arts = lec.concept_articles || [];
        const inner = arts.length
          ? `<div class="concept-articles-box" data-articles-for="${escapeHtml(lec.id || '')}">${renderConceptArticlesInner(arts)}</div>`
          : '<div class="empty-hint">이 강의는 아직 심화 아티클이 없습니다.</div>';
        return wrapLectureBlock(lec, i, total, `<div class="lecture-sub-block">${inner}</div>`);
      })
      .join('');
    lecs.forEach((lec) => loadLectureDeepArticles(lec, box));
  } else if (lectureBrowserState.view === 'transcript') {
    box.innerHTML = lecs
      .map((lec, i) => wrapLectureBlock(lec, i, total, `<div class="lecture-sub-block" id="lecture-transcript-block-${i}"></div>`))
      .join('');
    lecs.forEach((lec, i) => {
      const subBox = document.getElementById(`lecture-transcript-block-${i}`);
      if (subBox) renderLectureTranscriptView(lec, subBox, false);
    });
  } else if (lectureBrowserState.view === 'audio') {
    box.innerHTML = lecs.map((lec, i) => wrapLectureBlock(lec, i, total, renderLectureAudioHtml(lec, i, false))).join('');
    lecs.forEach((lec, i) => setupLectureAudioPlayer(lec, i));
  }
}

function renderLectureOverviewHtml(lec, showTitle) {
  return `
    ${showTitle ? `<h4 class="lecture-sub-title">${escapeHtml(lectureOverview(lec.lecture_title, lec.course_name))}</h4>` : ''}
    <div class="lecture-summary">${escapeHtml(lec.summary_3lines || '')}</div>
    <section class="full-notes-box is-loading" data-full-notes-id="${escapeHtml(lec.id || '')}">
      <div class="full-notes-head"><strong>강의 전체 정리</strong><span class="full-notes-meta">불러오는 중…</span></div>
    </section>
    ${
      lec.exam_and_emphasis && lec.exam_and_emphasis.length
        ? `<div class="emphasis-box">
            <strong>교수님 강조 포인트</strong>
            <ul>${lec.exam_and_emphasis.map((e) => `<li>${escapeHtml(e)}</li>`).join('')}</ul>
          </div>`
        : ''
    }
    ${
      lec.key_terms && lec.key_terms.length
        ? `<div class="term-box">
            <strong>핵심 용어</strong>
            <dl>${lec.key_terms.map((t) => `<dt>${escapeHtml(t.term)}</dt><dd>${escapeHtml(t.definition)}</dd>`).join('')}</dl>
          </div>`
        : ''
    }
    ${
      lec.detailed_notes && lec.detailed_notes.length
        ? `<div class="detail-notes-box" data-detail-notes-for="${escapeHtml(lec.id || '')}">
            <strong>구간별 요약 필기</strong>
            ${lec.detailed_notes
              .map(
                (n) => `
              <div class="detail-note-section">
                <div class="detail-note-head">${escapeHtml(n.section_title)} <span class="ts-hint">${escapeHtml(n.timestamp_hint || '')}</span></div>
                <p>${escapeHtml(n.content)}</p>
              </div>`
              )
              .join('')}
          </div>`
        : ''
    }
    ${renderNextArticlesButton(lec)}
    <div class="lecture-detail-links">
      <a href="study.html?lecture=${encodeURIComponent(lec.id || '')}" class="btn btn-secondary">PDF와 함께 공부</a>
      <button type="button" class="btn btn-danger lecture-delete-btn" data-delete-lecture="${escapeHtml(lec.id || '')}">이 강의 삭제</button>
      ${lec.notion_url ? `<a href="${escapeHtml(lec.notion_url)}" target="_blank" rel="noopener" class="btn btn-secondary">노션에서 열기</a>` : ''}
      <a href="${GITHUB_BLOB_BASE}${encodeURI(lec.note_path || '')}" target="_blank" rel="noopener" class="btn btn-secondary">마크다운 원본</a>
    </div>
  `;
}

const fullNotesCache = {};

async function fetchLectureFullNotes(lecId) {
  if (!lecId) return null;
  if (lecId in fullNotesCache) return fullNotesCache[lecId];
  const urls = [`data/fullnotes/${encodeURIComponent(lecId)}.md`, `${GITHUB_RAW_BASE}docs/data/fullnotes/${encodeURIComponent(lecId)}.md`];
  for (const url of urls) {
    try {
      const resp = await fetch(url, { cache: 'no-cache' });
      if (resp.ok) {
        const text = (await resp.text()).trim();
        if (text) {
          fullNotesCache[lecId] = text;
          return text;
        }
      }
    } catch (e) {
      /* 다음 주소로 시도 */
    }
  }
  fullNotesCache[lecId] = null;
  return null;
}

async function loadLectureFullNotes(lec, container) {
  const slot = container.querySelector(`[data-full-notes-id="${CSS.escape(lec.id || '')}"]`);
  if (!slot) return;
  const md = await fetchLectureFullNotes(lec.id);
  if (!slot.isConnected) return;
  slot.classList.remove('is-loading');
  if (!md) {
    slot.remove();
    return;
  }
  const html = renderSimpleMarkdown(md, `fn-${lec.id}`);
  const tmp = document.createElement('div');
  tmp.innerHTML = html;
  const heads = [...tmp.querySelectorAll('h2')];
  const chars = md.replace(/\s+/g, '').length;
  const minutes = Math.max(1, Math.round(chars / 600));
  slot.innerHTML = `
    <div class="full-notes-head">
      <strong>강의 전체 정리</strong>
      <span class="full-notes-meta">${heads.length ? `${heads.length}개 주제 · ` : ''}약 ${minutes}분 분량</span>
    </div>
    ${
      heads.length > 1
        ? `<nav class="full-notes-toc" aria-label="강의 목차">${heads
            .map((h) => `<a href="#${h.id}">${escapeHtml(h.textContent)}</a>`)
            .join('')}</nav>`
        : ''
    }
    <div class="md-body full-notes-body">${html}</div>
  `;
  slot.querySelectorAll('.full-notes-toc a').forEach((a) => {
    a.addEventListener('click', (ev) => {
      ev.preventDefault();
      const target = document.getElementById(a.getAttribute('href').slice(1));
      target?.scrollIntoView({ behavior: REDUCED_MOTION ? 'auto' : 'smooth', block: 'start' });
    });
  });
  // 전체 정리가 있으면 구간별 요약 필기는 접어 둡니다 (내용이 겹치므로)
  const detail = container.querySelector(`[data-detail-notes-for="${CSS.escape(lec.id || '')}"]`);
  if (detail && !detail.closest('details')) {
    const wrap = document.createElement('details');
    wrap.className = 'detail-notes-fold';
    wrap.innerHTML = '<summary>구간별 요약 필기 보기</summary>';
    detail.replaceWith(wrap);
    wrap.appendChild(detail);
  }
}

/* ---------------- PDF 대조 학습 탭: Drive 강의자료 현황 ---------------- */
async function renderPdfHub() {
  const status = document.getElementById('pdf-hub-status');
  const coursesEl = document.getElementById('pdf-hub-courses');
  if (!status || !coursesEl) return;
  let files = [];
  try {
    const resp = await fetch(`data/pdfs.json?t=${Date.now()}`);
    if (resp.ok) files = (await resp.json()).files || [];
  } catch (e) {
    /* 목록이 아직 없으면 안내만 표시 */
  }
  if (!files.length) {
    status.textContent = '강의자료 PDF가 아직 없어요. 기기에 있는 PDF는 워크스페이스에서 바로 열 수 있어요.';
    coursesEl.innerHTML = '';
    return;
  }
  const byCourse = {};
  files.forEach((f) => {
    byCourse[f.course || '미분류'] = (byCourse[f.course || '미분류'] || 0) + 1;
  });
  status.textContent = `강의자료 ${files.length}개`;
  coursesEl.innerHTML = Object.entries(byCourse)
    .sort((a, b) => b[1] - a[1])
    .map(([course, n]) => `<span class="pdf-hub-chip">${escapeHtml(course)} <b>${n}</b></span>`)
    .join('');
}

function renderNextArticlesButton(lec) {
  const arts = lec.concept_articles || [];
  if (!arts.length) return '';
  const titles = arts
    .slice(0, 3)
    .map((a) => `<li>${escapeHtml(String(a.article_title || '').replace(/^📖\s*/, '').replace(/^\[심화 아티클 \d+\]\s*/, ''))}</li>`)
    .join('');
  return `
    <button type="button" class="next-articles-btn" data-open-articles="${escapeHtml(lec.id || '')}">
      <span class="next-articles-text">
        <span class="next-articles-label">이어서 공부하기</span>
        <strong>심화 아티클 ${arts.length}편</strong>
        <ul>${titles}${arts.length > 3 ? `<li>외 ${arts.length - 3}편</li>` : ''}</ul>
      </span>
      <svg class="next-articles-arrow" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </button>`;
}

function openLectureArticles(lecId) {
  setLectureDetailView('articles');
  const toggle = document.querySelector('.lecture-view-toggle');
  const box = document.querySelector(`#lecture-detail-content [data-articles-for="${CSS.escape(lecId)}"]`);
  const first = box?.querySelector('details.concept-article');
  if (first) first.open = true;
  const target = (lectureBrowserState.lectureIds || []).length > 1 ? box?.closest('.lecture-block') || toggle : toggle;
  target?.scrollIntoView({ behavior: REDUCED_MOTION ? 'auto' : 'smooth', block: 'start' });
}

document.addEventListener('click', (ev) => {
  const btn = ev.target.closest('[data-open-articles]');
  if (btn) openLectureArticles(btn.dataset.openArticles);
});

function renderConceptArticlesInner(articles) {
  const list = articles || [];
  return `
    <div class="full-notes-head"><strong>심화 아티클</strong><span class="full-notes-meta">${list.length}편</span></div>
    ${list
      .map((a) => {
        const minutes = Math.max(1, Math.round(String(a.article_body || '').replace(/\s+/g, '').length / 600));
        return `
      <details class="concept-article">
        <summary><span>${escapeHtml(String(a.article_title || '').replace(/^📖\s*/, ''))}</span><span class="concept-len">${minutes}분</span></summary>
        ${a.why_important ? `<p class="concept-why">${escapeHtml(a.why_important)}</p>` : ''}
        <div class="md-body">${renderSimpleMarkdown(a.article_body || '', 'art')}</div>
      </details>`;
      })
      .join('')}
  `;
}

const deepArticlesCache = {};

async function loadLectureDeepArticles(lec, container) {
  const box = container.querySelector(`[data-articles-for="${CSS.escape(lec.id || '')}"]`);
  if (!box || !lec.id) return;
  if (!(lec.id in deepArticlesCache)) {
    deepArticlesCache[lec.id] = null;
    try {
      const resp = await fetch(`data/articles/${encodeURIComponent(lec.id)}.json`, { cache: 'no-cache' });
      if (resp.ok) {
        const data = await resp.json();
        if (Array.isArray(data.concept_articles) && data.concept_articles.length) deepArticlesCache[lec.id] = data.concept_articles;
      }
    } catch (e) {
      /* 심화 아티클이 아직 없으면 기존 짧은 아티클 유지 */
    }
  }
  const deep = deepArticlesCache[lec.id];
  if (deep && box.isConnected) {
    const openIdx = [...box.querySelectorAll('details.concept-article')].findIndex((d) => d.open);
    box.innerHTML = renderConceptArticlesInner(deep);
    if (openIdx >= 0) box.querySelectorAll('details.concept-article')[openIdx]?.setAttribute('open', '');
  }
}

function renderInlineMarkdown(text) {
  let s = escapeHtml(text);
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/\[중요\]/g, '<span class="md-important">중요</span>');
  return s;
}

function renderSimpleMarkdown(md, idPrefix = 'md') {
  const lines = String(md || '').replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let para = [];
  const listStack = []; // [{type, indent}]
  let headCount = 0;
  let table = null;

  const flushPara = () => {
    if (para.length) {
      out.push(`<p>${para.map(renderInlineMarkdown).join('<br/>')}</p>`);
      para = [];
    }
  };
  const closeLists = (toIndent = -1) => {
    while (listStack.length && listStack[listStack.length - 1].indent > toIndent) {
      out.push(`</li></${listStack.pop().type}>`);
    }
  };
  const flushTable = () => {
    if (!table) return;
    const [head, ...rows] = table;
    out.push(
      `<div class="md-table-wrap"><table><thead><tr>${head.map((c) => `<th>${renderInlineMarkdown(c)}</th>`).join('')}</tr></thead><tbody>${rows
        .map((r) => `<tr>${r.map((c) => `<td>${renderInlineMarkdown(c)}</td>`).join('')}</tr>`)
        .join('')}</tbody></table></div>`
    );
    table = null;
  };
  const splitRow = (line) =>
    line
      .trim()
      .replace(/^\||\|$/g, '')
      .split('|')
      .map((c) => c.trim());

  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '');
    if (/^\s*\|.*\|\s*$/.test(line)) {
      flushPara();
      closeLists();
      if (/^\s*\|?\s*:?-{2,}/.test(line)) continue; // 구분선
      table = table || [];
      table.push(splitRow(line));
      continue;
    }
    flushTable();
    if (!line.trim()) {
      flushPara();
      continue;
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      flushPara();
      closeLists();
      const level = Math.max(2, h[1].length);
      headCount += 1;
      out.push(`<h${level} id="${idPrefix}-h${headCount}">${renderInlineMarkdown(h[2])}</h${level}>`);
      continue;
    }
    if (/^\s*(---|\*\*\*)\s*$/.test(line)) {
      flushPara();
      closeLists();
      out.push('<hr/>');
      continue;
    }
    const li = line.match(/^(\s*)([-*•]|\d+[.)])\s+(.*)$/);
    if (li) {
      flushPara();
      const indent = li[1].replace(/\t/g, '  ').length;
      const type = /\d/.test(li[2]) ? 'ol' : 'ul';
      const top = listStack[listStack.length - 1];
      if (!top || indent > top.indent) {
        out.push(`<${type}><li>`);
        listStack.push({ type, indent });
      } else {
        closeLists(indent);
        const cur = listStack[listStack.length - 1];
        if (cur && cur.indent === indent && cur.type === type) {
          out.push('</li><li>');
        } else {
          if (cur && cur.indent === indent) out.push(`</li></${listStack.pop().type}>`);
          out.push(`<${type}><li>`);
          listStack.push({ type, indent });
        }
      }
      out.push(renderInlineMarkdown(li[3]));
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      flushPara();
      closeLists();
      out.push(`<blockquote>${renderInlineMarkdown(line.replace(/^\s*>\s?/, ''))}</blockquote>`);
      continue;
    }
    if (listStack.length && /^\s{2,}\S/.test(raw)) {
      out.push(`<br/>${renderInlineMarkdown(line.trim())}`);
      continue;
    }
    closeLists();
    para.push(line.trim());
  }
  flushTable();
  flushPara();
  closeLists();
  return out.join('');
}

async function renderLectureTranscriptView(lec, box, showTitle) {
  const titleHtml = showTitle ? `<h4 class="lecture-sub-title">${escapeHtml(lectureOverview(lec.lecture_title, lec.course_name))}</h4>` : '';
  const isStillRelevant = () =>
    (lectureBrowserState.lectureIds || []).includes(lec.id) && lectureBrowserState.view === 'transcript';

  if (!lec.transcript_path) {
    box.innerHTML = `${titleHtml}<div class="empty-hint">이 강의는 아직 전사본이 없습니다.</div>`;
    return;
  }
  box.innerHTML = `${titleHtml}<div class="empty-hint">전사본을 불러오는 중...</div>`;
  try {
    let text = transcriptCache[lec.transcript_path];
    if (!text) {
      const resp = await fetch(`${GITHUB_RAW_BASE}${encodeURI(lec.transcript_path)}`);
      if (!resp.ok) throw new Error('not found');
      text = await resp.text();
      transcriptCache[lec.transcript_path] = text;
    }
    if (isStillRelevant()) {
      box.innerHTML = `
        ${titleHtml}
        <div class="transcript-actions">
          <a href="${GITHUB_BLOB_BASE}${encodeURI(lec.transcript_path)}" target="_blank" rel="noopener" class="btn btn-secondary">GitHub에서 원본 보기</a>
        </div>
        <div class="transcript-view">${escapeHtml(text)}</div>
      `;
    }
  } catch (e) {
    if (isStillRelevant()) {
      box.innerHTML = `
        ${titleHtml}
        <div class="empty-hint">
          전사본을 불러오지 못했습니다. GitHub에서 직접 확인해주세요.<br/>
          <a href="${GITHUB_BLOB_BASE}${encodeURI(lec.transcript_path)}" target="_blank" rel="noopener" class="btn btn-secondary" style="margin-top: 8px;">GitHub에서 보기</a>
        </div>
      `;
    }
  }
}

function guessAudioPaths(lec) {
  const filename = (lec.source_file || '').split('/').pop();
  if (!filename) return [];
  const course = lec.course_name || '';
  return [`recordings/processed/${course}/${filename}`, lec.source_file || ''].filter(Boolean);
}

function renderLectureAudioHtml(lec, index, showTitle) {
  const titleHtml = showTitle ? `<h4 class="lecture-sub-title">${escapeHtml(lectureOverview(lec.lecture_title, lec.course_name))}</h4>` : '';
  if (guessAudioPaths(lec).length === 0) {
    return `${titleHtml}<div class="empty-hint">연결된 녹음 파일 정보가 없습니다.</div>`;
  }
  return `
    ${titleHtml}
    <div class="audio-player-box">
      <audio controls preload="none" id="lecture-audio-player-${index}" style="width: 100%;"></audio>
      <p class="audio-fallback-hint" id="lecture-audio-fallback-hint-${index}">녹음을 불러오는 중...</p>
    </div>
  `;
}

async function setupLectureAudioPlayer(lec, index) {
  const player = document.getElementById(`lecture-audio-player-${index}`);
  const hint = document.getElementById(`lecture-audio-fallback-hint-${index}`);
  if (!player) return;

  // preload="none" means the <audio> element never actually requests the URL until
  // playback starts, so its native error event can't be used to detect a missing file.
  // Probe each candidate with a HEAD request instead, and only then assign a working src.
  const candidates = guessAudioPaths(lec).map((p) => `${GITHUB_RAW_BASE}${encodeURI(p)}`);
  const isStillRelevant = () =>
    (lectureBrowserState.lectureIds || []).includes(lec.id) && lectureBrowserState.view === 'audio';

  for (const url of candidates) {
    try {
      const resp = await fetch(url, { method: 'HEAD' });
      if (!isStillRelevant()) return;
      if (resp.ok) {
        // <audio> 는 헤더를 못 붙여서 주소에 로그인 토큰을 붙입니다
        player.src = window.LRGateway ? window.LRGateway.authUrl(url) : url;
        if (hint) hint.textContent = '아래 컨트롤로 재생하세요.';
        return;
      }
    } catch (e) {
      // network error on this candidate — try the next one
    }
  }
  if (isStillRelevant() && hint) {
    hint.textContent = '녹음 파일을 찾을 수 없습니다. 아직 처리 중이거나 이동되었을 수 있습니다.';
  }
}

/* ============================================================================
 * EXISTING AUDIO UPLOAD & LIVE RECORDER
 * ============================================================================ */

function setupDragAndDrop() {
  const dropzone = document.getElementById('file-dropzone');
  if (!dropzone) return;

  dropzone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropzone.classList.add('dragover');
  });

  dropzone.addEventListener('dragleave', () => {
    dropzone.classList.remove('dragover');
  });

  dropzone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    if (e.dataTransfer && e.dataTransfer.files) {
      enqueueFiles(Array.from(e.dataTransfer.files));
    }
  });
}

function handleFileSelect(event) {
  const files = Array.from(event.target.files || []);
  enqueueFiles(files);
  event.target.value = '';
}

function enqueueFiles(files) {
  const course = (document.getElementById('course-input')?.value || '').trim() || '자동분류';
  const dateStr = document.getElementById('date-input')?.value || getTodayStr();

  files.forEach((file) => {
    uploadQueue.push({
      id: `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
      file,
      course,
      date: dateStr,
      status: 'pending',
      statusText: '대기 중',
    });
  });

  renderQueue();
}

function clearQueue() {
  uploadQueue = [];
  renderQueue();
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function renderQueue() {
  const section = document.getElementById('upload-queue-section');
  const list = document.getElementById('queue-list');
  const countSpan = document.getElementById('queue-count');

  if (!section || !list || !countSpan) return;

  if (uploadQueue.length === 0) {
    section.style.display = 'none';
    return;
  }

  section.style.display = 'block';
  countSpan.textContent = String(uploadQueue.length);
  list.innerHTML = '';

  uploadQueue.forEach((item) => {
    const row = document.createElement('div');
    row.className = 'queue-item';

    const targetPath = item.course && item.course !== '자동분류'
      ? `recordings/${item.course}/${item.date}_${item.file.name}`
      : `recordings/${item.date}_${item.file.name}`;

    row.innerHTML = `
      <div class="queue-item-info">
        <div class="queue-item-name">${escapeHtml(item.file.name)} (${formatBytes(item.file.size)})</div>
        <div class="queue-item-meta">저장 경로: <code>${escapeHtml(targetPath)}</code></div>
      </div>
      <span class="queue-badge ${item.status}">${escapeHtml(item.statusText)}</span>
    `;
    list.appendChild(row);
  });
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || '');
      const base64 = result.includes(',') ? result.split(',')[1] : result;
      resolve(base64);
    };
    reader.onerror = (err) => reject(err);
    reader.readAsDataURL(file);
  });
}

async function uploadSingleItem(item, settings) {
  item.status = 'uploading';
  item.statusText = 'GitHub 업로드 중...';
  renderQueue();

  const safeCourse = item.course && item.course !== '자동분류'
    ? item.course.replace(/[\\/*?:"<>|]/g, '_').trim()
    : '';

  const safeFileName = item.file.name.replace(/[\\/*?:"<>|]/g, '_');
  const relativePath = safeCourse
    ? `recordings/${safeCourse}/${item.date}_${safeFileName}`
    : `recordings/${item.date}_${safeFileName}`;

  // 녹음은 비공개 데이터 저장소에 올리고, 분석 워크플로(공개 코드 저장소)는 따로 실행합니다
  const apiUrl = `https://api.github.com/repos/${encodeURIComponent(settings.owner)}/${DATA_REPO}/contents/${relativePath.split('/').map(encodeURIComponent).join('/')}`;

  const base64Content = await fileToBase64(item.file);

  let existingSha = undefined;
  try {
    const checkResp = await fetch(apiUrl, {
      headers: {
        Authorization: `Bearer ${settings.token}`,
        Accept: 'application/vnd.github+json',
      },
    });
    if (checkResp.ok) {
      const existingData = await checkResp.json();
      existingSha = existingData.sha;
    }
  } catch (e) {
    // ignore
  }

  const body = {
    message: `🎙️ Upload lecture recording: [${item.course}] ${item.file.name}`,
    content: base64Content,
  };
  if (existingSha) body.sha = existingSha;

  const putResp = await fetch(apiUrl, {
    method: 'PUT',
    headers: {
      Authorization: `Bearer ${settings.token}`,
      Accept: 'application/vnd.github+json',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  });

  if (!putResp.ok) {
    const errText = await putResp.text();
    throw new Error(`HTTP ${putResp.status}: ${errText}`);
  }

  const started = await startAnalyzeWorkflow(settings);
  item.status = 'done';
  item.statusText = started ? '업로드 완료 (AI 분석 시작됨)' : '업로드 완료 (분석은 다음 자동 실행 때 시작)';
  renderQueue();
}

/** 업로드한 녹음 분석 워크플로를 바로 실행합니다. 실패해도 15분 주기 실행이 처리합니다. */
async function startAnalyzeWorkflow(settings) {
  try {
    const url = `https://api.github.com/repos/${encodeURIComponent(settings.owner)}/${encodeURIComponent(settings.repo)}/actions/workflows/analyze_lecture.yml/dispatches`;
    const resp = await fetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${settings.token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'Content-Type': 'application/json',
      },
      // 파일 이름은 공개 실행 기록에 남지 않게 넘기지 않습니다 (미처리 파일 전체를 분석)
      body: JSON.stringify({ ref: 'main' }),
    });
    return resp.ok;
  } catch (e) {
    return false;
  }
}

async function uploadAllQueued() {
  const settings = getGitHubSettings();
  if (!settings.token) {
    alert('먼저 [연결 설정] 탭에서 GitHub Personal Access Token을 입력하고 저장해주세요.');
    switchTab('settings');
    return;
  }

  const pendingItems = uploadQueue.filter((i) => i.status !== 'done');
  if (pendingItems.length === 0) {
    alert('업로드할 대기 파일이 없습니다.');
    return;
  }

  const uploadBtn = document.getElementById('btn-start-upload');
  if (uploadBtn) uploadBtn.disabled = true;

  for (const item of pendingItems) {
    try {
      await uploadSingleItem(item, settings);
    } catch (err) {
      console.error(err);
      item.status = 'error';
      item.statusText = `실패: ${err.message.slice(0, 60)}`;
      renderQueue();
    }
  }

  if (uploadBtn) uploadBtn.disabled = false;
}

async function toggleRecording() {
  const btn = document.getElementById('btn-start-record');
  const statusEl = document.getElementById('record-status');

  if (mediaRecorder && mediaRecorder.state === 'recording') {
    mediaRecorder.stop();
    clearInterval(recordTimerInterval);
    if (btn) {
      btn.textContent = '실시간 녹음 시작';
      btn.className = 'btn btn-primary';
    }
    if (statusEl) statusEl.textContent = '녹음 완료! 대기열에 추가되었습니다.';
    return;
  }

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    recordedChunks = [];
    const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : 'audio/mp4';

    mediaRecorder = new MediaRecorder(stream);
    mediaRecorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) recordedChunks.push(e.data);
    };

    mediaRecorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      const ext = mimeType.includes('webm') ? 'webm' : 'm4a';
      const blob = new Blob(recordedChunks, { type: mimeType });
      const now = new Date();
      const timeTag = `${String(now.getHours()).padStart(2, '0')}${String(now.getMinutes()).padStart(2, '0')}`;
      const course = (document.getElementById('course-input')?.value || '').trim() || '실시간강의';
      const fileName = `${course}_강의녹음_${timeTag}.${ext}`;
      const file = new File([blob], fileName, { type: mimeType });

      enqueueFiles([file]);

      const settings = getGitHubSettings();
      if (settings.token) {
        await uploadAllQueued();
      }
    };

    mediaRecorder.start(1000);
    recordStartTime = Date.now();
    updateRecordTimer();
    recordTimerInterval = setInterval(updateRecordTimer, 1000);

    if (btn) {
      btn.textContent = '⏹️ 녹음 종료 & 즉시 업로드';
      btn.className = 'btn btn-danger';
    }
    if (statusEl) statusEl.textContent = '강의 녹음 중... 종료 시 자동 업로드됩니다.';
  } catch (err) {
    alert(`마이크 권한을 허용해주세요: ${err.message}`);
  }
}

function updateRecordTimer() {
  const timerEl = document.getElementById('record-timer');
  if (!timerEl || !recordStartTime) return;
  const elapsedSec = Math.floor((Date.now() - recordStartTime) / 1000);
  const hrs = String(Math.floor(elapsedSec / 3600)).padStart(2, '0');
  const mins = String(Math.floor((elapsedSec % 3600) / 60)).padStart(2, '0');
  const secs = String(elapsedSec % 60).padStart(2, '0');
  timerEl.textContent = `${hrs}:${mins}:${secs}`;
}

/* ============================================================================
 * GITHUB SETTINGS & UTILITIES
 * ============================================================================ */

function getGitHubSettings() {
  return {
    owner: localStorage.getItem(STORAGE_KEYS.OWNER) || 'dacn3411-cpu',
    repo: localStorage.getItem(STORAGE_KEYS.REPO) || 'lecturerecord',
    token: localStorage.getItem(STORAGE_KEYS.TOKEN) || '',
  };
}

function loadSettingsIntoUI() {
  const s = getGitHubSettings();
  const ownerEl = document.getElementById('setting-owner');
  const repoEl = document.getElementById('setting-repo');
  const tokenEl = document.getElementById('setting-token');

  if (ownerEl) ownerEl.value = s.owner;
  if (repoEl) repoEl.value = s.repo;
  if (tokenEl) tokenEl.value = s.token;
}

function saveSettings() {
  const owner = document.getElementById('setting-owner')?.value.trim() || 'dacn3411-cpu';
  const repo = document.getElementById('setting-repo')?.value.trim() || 'lecturerecord';
  const token = document.getElementById('setting-token')?.value.trim() || '';

  localStorage.setItem(STORAGE_KEYS.OWNER, owner);
  localStorage.setItem(STORAGE_KEYS.REPO, repo);
  localStorage.setItem(STORAGE_KEYS.TOKEN, token);

  refreshIntegrationHelpers();
  setFeedback(document.getElementById('settings-feedback'), '설정이 현재 기기 브라우저에 안전하게 저장되었습니다. 북마클릿도 갱신되었습니다.', false);
}

async function testGitHubConnection() {
  saveSettings();
  const s = getGitHubSettings();
  const fb = document.getElementById('settings-feedback');
  if (!s.token) {
    setFeedback(fb, 'GitHub Personal Access Token을 입력해주세요.', true);
    return;
  }

  try {
    const resp = await fetch(`https://api.github.com/repos/${encodeURIComponent(s.owner)}/${encodeURIComponent(s.repo)}`, {
      headers: {
        Authorization: `Bearer ${s.token}`,
        Accept: 'application/vnd.github+json',
      },
    });
    if (resp.ok) {
      const data = await resp.json();
      setFeedback(fb, `연결 성공! 저장소: ${data.full_name} (쓰기 권한: ${data.permissions?.push ? '있음' : '확인 필요'})`, false);
    } else {
      throw new Error(`HTTP ${resp.status}`);
    }
  } catch (err) {
    setFeedback(fb, `연결 실패 (${err.message}). 토큰과 저장소 이름을 확인해주세요.`, true);
  }
}

function copyTextById(elementId) {
  const text = document.getElementById(elementId)?.textContent || '';
  navigator.clipboard.writeText(text).then(() => {
    alert('클립보드에 복사되었습니다!');
  });
}

function setFeedback(el, msg, isError) {
  if (!el) return;
  el.style.color = isError ? 'var(--accent-danger)' : 'var(--accent-secondary)';
  el.textContent = msg;
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}


/* ============================================================================
 * 모션 유틸: 숫자 카운트업, 달력 슬라이드, 삭제 퇴장, 스크롤 등장, 강의 파형 히어로
 * ============================================================================ */
const REDUCED_MOTION = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

function countUp(id, target) {
  const el = document.getElementById(id);
  if (!el) return;
  const from = Number(el.dataset.val || 0);
  el.dataset.val = String(target);
  if (REDUCED_MOTION || from === target) { el.textContent = String(target); return; }
  const start = performance.now(), dur = 700;
  const step = (now) => {
    const k = Math.min(1, (now - start) / dur);
    const e = 1 - Math.pow(1 - k, 3);
    el.textContent = String(Math.round(from + (target - from) * e));
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function playCalSlide(container) {
  const grid = container?.querySelector('.cal-grid');
  if (!grid || REDUCED_MOTION) { calSlideDir = 0; return; }
  grid.classList.remove('slide-next', 'slide-prev', 'cal-enter');
  void grid.offsetWidth;
  grid.classList.add(calSlideDir > 0 ? 'slide-next' : calSlideDir < 0 ? 'slide-prev' : 'cal-enter');
  calSlideDir = 0;
}
// 실습지 달력도 같은 슬라이드 적용
(function patchPracticum() {
  const orig = window.renderPracticumBoard;
  if (typeof orig !== 'function') return;
  window.renderPracticumBoard = function () {
    const dir = calSlideDir;
    orig.apply(this, arguments);
    if (dir) { calSlideDir = dir; playCalSlide(document.getElementById('subpanel-tasks-practicum')); }
  };
})();

function animateTaskOut(taskId) {
  return new Promise((resolve) => {
    const cards = [...document.querySelectorAll('[data-task-id]')].filter((el) => el.dataset.taskId === taskId);
    if (!cards.length || REDUCED_MOTION) return resolve();
    cards.forEach((el) => {
      el.style.height = `${el.offsetHeight}px`;
      el.classList.add('is-leaving');
    });
    setTimeout(resolve, 360);
  });
}

function initScrollReveal() {
  if (REDUCED_MOTION || !('IntersectionObserver' in window)) return;
  const io = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (en.isIntersecting) { en.target.classList.add('in-view'); io.unobserve(en.target); }
    });
  }, { rootMargin: '0px 0px -8% 0px' });
  const watch = () => document.querySelectorAll('.surface-card:not(.reveal), .lecture-course-card:not(.reveal)').forEach((el, i) => {
    el.classList.add('reveal');
    el.style.setProperty('--ri', String(i % 6));
    io.observe(el);
  });
  watch();
  new MutationObserver(watch).observe(document.body, { childList: true, subtree: true });
}
document.addEventListener('DOMContentLoaded', initScrollReveal);

function renderLectureHero() {
  const list = (appState && appState.lectures) || [];
  countUp('lec-hero-count', list.length);
  const latest = [...list].sort((x, y) => String(y.date || y.lecture_date || '').localeCompare(String(x.date || x.lecture_date || '')))[0];
  const el = document.getElementById('lec-hero-latest');
  if (el) {
    el.textContent = latest
      ? `최근 · ${latest.course || latest.course_name || ''} ${lectureOverview(latest.title || latest.lecture_title, latest.course || latest.course_name)}`.trim()
      : '녹음을 올리면 여기에 쌓여요';
  }
}

// 강의 히어로 배경: 녹음 파형이 흐르는 영상형 캔버스
function initLectureCanvas() {
  const hero = document.getElementById('lec-hero');
  const canvas = document.getElementById('lec-canvas');
  if (!hero || !canvas || !canvas.getContext) return;
  const ctx = canvas.getContext('2d');
  let w = 0, h = 0, running = false, visible = false, t0 = performance.now();
  const resize = () => {
    const r = hero.getBoundingClientRect();
    if (!r.width) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    w = r.width; h = r.height;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  };
  const draw = (time) => {
    ctx.clearRect(0, 0, w, h);
    const narrow = w < 600;
    const mid = narrow ? h * 0.8 : h * 0.56;
    const amp = narrow ? 0.5 : 1;
    // 겹치는 사인 리본
    for (let k = 0; k < 5; k++) {
      ctx.beginPath();
      for (let x = 0; x <= w; x += 6) {
        const y = mid + Math.sin(x * (0.006 + k * 0.0016) + time * (0.7 + k * 0.22) + k) * (h * (0.12 + k * 0.035)) * amp * Math.sin(x / w * Math.PI);
        x ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      }
      ctx.strokeStyle = `rgba(255,244,226,${0.08 + k * 0.05})`;
      ctx.lineWidth = 1 + k * 0.6;
      ctx.stroke();
    }
    // 파형 막대
    const bars = Math.round(w / 9);
    for (let i = 0; i < bars; i++) {
      const x = i * 9 + 3;
      const env = Math.sin(i / bars * Math.PI);
      const v = (Math.sin(i * 0.37 + time * 3.1) * 0.5 + Math.sin(i * 0.11 - time * 1.7) * 0.35 + Math.sin(i * 1.3 + time * 5.3) * 0.15);
      const bh = Math.max(3, Math.abs(v) * h * 0.42 * amp * env + 3);
      ctx.fillStyle = `rgba(255,244,226,${0.22 + env * 0.5})`;
      ctx.fillRect(x, mid - bh / 2, 4, bh);
    }
    // 재생 헤드
    const px = ((time * 60) % (w + 200)) - 100;
    const g = ctx.createLinearGradient(px - 80, 0, px + 4, 0);
    g.addColorStop(0, 'rgba(255,214,120,0)'); g.addColorStop(1, 'rgba(255,214,120,0.35)');
    ctx.fillStyle = g; ctx.fillRect(px - 80, 0, 84, h);
    ctx.fillStyle = 'rgba(255,214,120,0.9)'; ctx.fillRect(px, 0, 2, h);
  };
  const loop = (now) => { if (!running) return; draw((now - t0) / 1000); requestAnimationFrame(loop); };
  const start = () => { if (!running && visible && !document.hidden && w) { running = true; requestAnimationFrame(loop); } };
  const stop = () => { running = false; };
  new ResizeObserver(() => { resize(); if (REDUCED_MOTION && w) draw(1.2); else start(); }).observe(hero);
  if (REDUCED_MOTION) return;
  new IntersectionObserver((es) => { visible = es[0].isIntersecting; visible ? start() : stop(); }).observe(hero);
  document.addEventListener('visibilitychange', () => (document.hidden ? stop() : start()));
}
document.addEventListener('DOMContentLoaded', initLectureCanvas);
