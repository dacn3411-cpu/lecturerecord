/**
 * @fileoverview Study Pane UI controller managing Transcript, Notes/Exam, and My Study
 * (notes, bookmarks, and Markdown export) tabs with strict XSS escaping.
 */

import { loadTranscript } from './data-loader.js';
import { exportStudyMarkdown } from './study-store.js';
import { extractSearchTerms } from './matcher.js';
import { timestampToSeconds } from './pdf-notes.js';

/**
 * Escape HTML special characters for safe DOM rendering.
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
 * Highlight search query or key terms inside plain text safely.
 *
 * @param {string} text - Raw segment text.
 * @param {string[]} terms - Highlight terms.
 * @returns {string} Escaped HTML with `<mark class="term-hit">` spans.
 */
export function highlightTextSafely(text, terms) {
  const raw = String(text ?? '');
  const unique = Array.from(
    new Set(
      (Array.isArray(terms) ? terms : []).filter((t) => typeof t === 'string' && t.trim().length >= 2)
    )
  )
    .sort((a, b) => b.length - a.length)
    .slice(0, 12);
  if (!unique.length) return escapeHtml(raw);

  const pattern = unique
    .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    .join('|');
  if (!pattern) return escapeHtml(raw);

  const re = new RegExp(pattern, 'gi');
  let out = '';
  let lastIdx = 0;
  for (const match of raw.matchAll(re)) {
    const start = match.index ?? 0;
    const hit = match[0];
    if (!hit) continue;
    if (start > lastIdx) {
      out += escapeHtml(raw.slice(lastIdx, start));
    }
    out += `<mark class="term-hit">${escapeHtml(hit)}</mark>`;
    lastIdx = start + hit.length;
  }
  if (lastIdx < raw.length) {
    out += escapeHtml(raw.slice(lastIdx));
  }
  return out;
}

/**
 * Create the Study Pane controller.
 *
 * @param {object} deps - Dependencies and callbacks.
 * @param {object} deps.store - Study store instance.
 * @param {() => number} deps.getCurrentPage - Returns current PDF page number.
 * @param {(pageNum: number) => void} deps.onJumpToPage - Navigates PDF viewer to page.
 * @param {(segments: Array<object>) => void} [deps.onTranscriptLoaded] - Notifies coordinator of parsed segments.
 * @returns {object} Study pane controller API.
 */
export function createStudyPaneController({ store, getCurrentPage, onJumpToPage, onTranscriptLoaded, onPlaySegment }) {
  const tabBtns = Array.from(document.querySelectorAll('.subtab-btn[data-tab]'));
  const panels = {
    transcript: document.getElementById('panel-transcript'),
    notes: document.getElementById('panel-notes'),
    mystudy: document.getElementById('panel-mystudy'),
  };
  const transcriptSearch = document.getElementById('transcript-search-input');
  const transcriptMeta = document.getElementById('transcript-meta-info');
  const transcriptContent = document.getElementById('transcript-content');
  const notesContent = document.getElementById('notes-content');
  const noteInput = document.getElementById('study-note-input');
  const saveNoteBtn = document.getElementById('save-note-btn');
  const addBookmarkBtn = document.getElementById('add-bookmark-btn');
  const exportMdBtn = document.getElementById('export-md-btn');
  const bookmarksList = document.getElementById('bookmarks-list');
  const notesList = document.getElementById('study-notes-list');

  let activeLecture = null;
  let activeSegments = [];
  let activeTimestamp = '';
  let activeSegmentId = '';
  let segmentToPages = new Map();
  let currentNotes = [];
  let currentBookmarks = [];
  let currentLoadSeq = 0;
  // 사용자가 전사본을 직접 스크롤하면 잠깐(6초) 자동 따라가기를 멈춥니다
  let followPausedUntil = 0;

  /**
   * 녹음 재생 위치(초)에 맞춰 전사본의 그 문단을 표시하고 화면 가운데로 옮깁니다.
   * 문단을 눌러 재생하면 2초 앞부터 나오므로 2.5초 여유를 둬 누른 문단이 바로 표시되게 합니다.
   */
  function followTime(sec) {
    if (!Number.isFinite(sec) || !activeSegments.length) return;
    let cur = null;
    let curSec = -1;
    for (const seg of activeSegments) {
      const t = timestampToSeconds(seg.timestamp);
      if (t == null || t > sec + 2.5 || t < curSec) continue;
      cur = seg;
      curSec = t;
    }
    if (!cur || cur.id === activeSegmentId) return;
    activeSegmentId = cur.id;
    activeTimestamp = cur.timestamp;
    transcriptContent.querySelectorAll('.active-segment').forEach((el) => el.classList.remove('active-segment'));
    const el = transcriptContent.querySelector(`[data-segment-id="${CSS.escape(cur.id)}"]`);
    if (!el) return;
    el.classList.add('active-segment');
    if (!panels.transcript.hidden && Date.now() > followPausedUntil) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }

  function switchSubTab(tabName) {
    tabBtns.forEach((btn) => {
      const isTarget = btn.dataset.tab === tabName;
      btn.classList.toggle('active', isTarget);
      btn.setAttribute('aria-selected', String(isTarget));
    });
    Object.entries(panels).forEach(([key, panel]) => {
      const isTarget = key === tabName;
      panel.classList.toggle('active', isTarget);
      panel.hidden = !isTarget;
    });
  }

  function renderTranscript() {
    if (!activeLecture) {
      transcriptContent.innerHTML = '<div class="empty-state">강의를 고르면 전사본이 표시됩니다.<br /><button type="button" class="btn btn-primary btn-sm empty-action" data-open-lectures>☰ 강의 목록 열기</button></div>';
      return;
    }
    if (!activeLecture.transcript_path) {
      transcriptMeta.textContent = '';
      transcriptContent.innerHTML = '<div class="empty-state">전사본 생성 대기 중입니다. (아직 전사본이 등록되지 않은 강의입니다.)</div>';
      return;
    }
    if (!activeSegments.length) {
      transcriptContent.innerHTML = '<div class="empty-state">전사본을 불러올 수 없거나 내용이 비어 있습니다.</div>';
      return;
    }

    const query = (transcriptSearch.value || '').trim().toLowerCase();
    const extracted = extractSearchTerms(activeLecture)
      .filter((t) => t.source === 'key_term' || t.weight >= 2)
      .map((t) => t.term);
    const highlightTerms = query ? [query, ...extracted] : extracted;

    const filtered = query
      ? activeSegments.filter((s) => s.text.toLowerCase().includes(query) || s.timestamp.includes(query))
      : activeSegments;

    transcriptMeta.textContent = `${filtered.length} / ${activeSegments.length} 구간`;

    if (!filtered.length) {
      transcriptContent.innerHTML = '<div class="empty-state">검색어와 일치하는 전사 구간이 없습니다.</div>';
      return;
    }

    transcriptContent.innerHTML = filtered
      .map((seg) => {
        const pageHits = segmentToPages.get(seg.id) || [];
        const badgesHtml = pageHits
          .slice(0, 3)
          .map(
            (hit) =>
              `<button type="button" class="match-badge" data-jump-page="${Number(hit.pageNumber) || 1}">p.${Number(hit.pageNumber) || 1}</button>`
          )
          .join('');
        const isCurrent = seg.id === activeSegmentId ? ' active-segment' : '';
        return `
          <article class="transcript-segment${isCurrent}" data-segment-id="${escapeHtml(seg.id)}" data-timestamp="${escapeHtml(seg.timestamp)}">
            <div class="segment-header">
              <span class="segment-timestamp" title="눌러서 이 부분부터 녹음 듣기">▶ ${escapeHtml(seg.timestamp)}</span>
              <div class="segment-badges">
                ${badgesHtml}
                <button type="button" class="btn btn-secondary btn-sm" data-bookmark-ts="${escapeHtml(seg.timestamp)}">🔖</button>
              </div>
            </div>
            <p class="segment-text">${highlightTextSafely(seg.text, highlightTerms)}</p>
          </article>
        `;
      })
      .join('');
  }

  function renderNotesAndExam() {
    if (!activeLecture) {
      notesContent.innerHTML = '<div class="empty-state">강의를 고르면 요약·시험 강조가 표시됩니다.<br /><button type="button" class="btn btn-primary btn-sm empty-action" data-open-lectures>☰ 강의 목록 열기</button></div>';
      return;
    }
    const summary = Array.isArray(activeLecture.summary_3lines) ? activeLecture.summary_3lines : [];
    const exam = Array.isArray(activeLecture.exam_and_emphasis) ? activeLecture.exam_and_emphasis : [];
    const terms = Array.isArray(activeLecture.key_terms) ? activeLecture.key_terms : [];
    const details = Array.isArray(activeLecture.detailed_notes) ? activeLecture.detailed_notes : [];
    const articles = Array.isArray(activeLecture.concept_articles) ? activeLecture.concept_articles : [];

    const summaryHtml = summary.length
      ? `<ul class="study-list">${summary.map((s) => `<li>${escapeHtml(s)}</li>`).join('')}</ul>`
      : '<p class="empty-inline">요약 정보 없음</p>';

    const examHtml = exam.length
      ? `<ul class="study-list">${exam.map((e) => `<li>${escapeHtml(e)}</li>`).join('')}</ul>`
      : '<p class="empty-inline">시험 강조 항목 없음</p>';

    const termsHtml = terms.length
      ? `<div class="term-grid">${terms
          .map((t) => {
            const name = typeof t === 'string' ? t : t?.term || '';
            const def = typeof t === 'string' ? '' : t?.definition || '';
            return `<div class="term-item"><div class="term-name">${escapeHtml(name)}</div><div class="term-def">${escapeHtml(def)}</div></div>`;
          })
          .join('')}</div>`
      : '<p class="empty-inline">핵심 용어 없음</p>';

    const detailsHtml = details.length
      ? details
          .map(
            (d) => `<div class="detail-block">
              <div class="detail-title">${escapeHtml(d.section_title || '')}</div>
              ${d.timestamp_hint ? `<div class="detail-time">⏱ ${escapeHtml(d.timestamp_hint)}</div>` : ''}
              <div class="detail-body">${escapeHtml(d.content || '')}</div>
            </div>`
          )
          .join('')
      : '<p class="empty-inline">상세 필기 없음</p>';

    const articlesHtml = articles.length
      ? articles
          .map(
            (a) => `<div class="article-block">
              <div class="detail-title">${escapeHtml(a.article_title || '')}</div>
              ${a.why_important ? `<div class="detail-time">💡 ${escapeHtml(a.why_important)}</div>` : ''}
              <div class="detail-body">${escapeHtml(a.article_body || '')}</div>
            </div>`
          )
          .join('')
      : '<p class="empty-inline">심화 아티클 없음</p>';

    notesContent.innerHTML = `
      <section class="study-card"><h3 class="study-card-title">📌 핵심 3줄 요약</h3>${summaryHtml}</section>
      <section class="study-card"><h3 class="study-card-title">🎯 시험 & 교수님 강조 포인트</h3>${examHtml}</section>
      <section class="study-card"><h3 class="study-card-title">🔑 핵심 용어 (${terms.length})</h3>${termsHtml}</section>
      <section class="study-card"><h3 class="study-card-title">📝 상세 강의 필기</h3>${detailsHtml}</section>
      <section class="study-card"><h3 class="study-card-title">📖 심화 개념 아티클</h3>${articlesHtml}</section>
    `;
  }

  function renderMyStudyLists() {
    if (!currentBookmarks.length) {
      bookmarksList.innerHTML = '<div class="empty-inline">저장된 북마크가 없습니다.</div>';
    } else {
      bookmarksList.innerHTML = currentBookmarks
        .map((bm) => {
          const pageLabel = bm.pageNumber ? `p.${bm.pageNumber}` : '';
          const tsLabel = bm.timestamp ? `[${bm.timestamp}]` : '';
          return `<div class="saved-item-card">
            <div class="saved-item-body">
              <div class="saved-item-meta">${escapeHtml([pageLabel, tsLabel].filter(Boolean).join(' '))}</div>
              <div class="saved-item-text">${escapeHtml(bm.label || '북마크')}</div>
            </div>
            <div style="display:flex;gap:4px;">
              ${bm.pageNumber ? `<button type="button" class="btn btn-secondary btn-sm" data-jump-page="${Number(bm.pageNumber) || 1}">이동</button>` : ''}
              <button type="button" class="btn btn-danger-ghost" data-delete-bm="${escapeHtml(bm.id)}">삭제</button>
            </div>
          </div>`;
        })
        .join('');
    }

    if (!currentNotes.length) {
      notesList.innerHTML = '<div class="empty-inline">작성된 메모가 없습니다.</div>';
    } else {
      notesList.innerHTML = currentNotes
        .map((note) => {
          const refs = [note.pageNumber ? `p.${note.pageNumber}` : '', note.timestamp ? `[${note.timestamp}]` : '']
            .filter(Boolean)
            .join(' ');
          return `<div class="saved-item-card">
            <div class="saved-item-body">
              ${refs ? `<div class="saved-item-meta">${escapeHtml(refs)}</div>` : ''}
              <div class="saved-item-text">${escapeHtml(note.content)}</div>
            </div>
            <button type="button" class="btn btn-danger-ghost" data-delete-note="${escapeHtml(note.id)}">삭제</button>
          </div>`;
        })
        .join('');
    }
  }

  async function refreshMyStudy(expectedSeq = currentLoadSeq) {
    const lectureId = activeLecture?.id;
    if (!lectureId) {
      currentNotes = [];
      currentBookmarks = [];
      renderMyStudyLists();
      return;
    }
    const [notes, bookmarks] = await Promise.all([
      store.getNotesForLecture(lectureId),
      store.getBookmarksForLecture(lectureId),
    ]);
    if (expectedSeq !== currentLoadSeq) return;
    currentNotes = notes;
    currentBookmarks = bookmarks;
    renderMyStudyLists();
  }

  async function addQuickBookmark(timestamp = '') {
    if (!activeLecture?.id) return;
    const pageNum = getCurrentPage?.() || 1;
    const ts = timestamp || activeTimestamp || '';
    const labelParts = [`p.${pageNum}`];
    if (ts) labelParts.push(`[${ts}]`);
    await store.saveBookmark({
      lectureId: activeLecture.id,
      pageNumber: pageNum,
      timestamp: ts || undefined,
      label: `북마크 (${labelParts.join(' ')})`,
    });
    await refreshMyStudy();
  }

  async function setLecture(lecture, settings = {}) {
    const seq = ++currentLoadSeq;
    activeLecture = lecture || null;
    activeSegments = [];
    activeTimestamp = '';
    activeSegmentId = '';
    renderNotesAndExam();
    await refreshMyStudy(seq);
    if (seq !== currentLoadSeq) return;

    if (!lecture?.transcript_path) {
      renderTranscript();
      onTranscriptLoaded?.([]);
      return;
    }

    transcriptContent.innerHTML = '<div class="empty-state">전사본을 불러오는 중...</div>';
    const result = await loadTranscript(lecture, settings, store);
    if (seq !== currentLoadSeq) return;
    activeSegments = result.status === 'ok' && Array.isArray(result.parsed?.segments) ? result.parsed.segments : [];
    renderTranscript();
    onTranscriptLoaded?.(activeSegments);
  }

  function init() {
    tabBtns.forEach((btn) => {
      btn.addEventListener('click', () => switchSubTab(btn.dataset.tab));
    });

    transcriptSearch.addEventListener('input', () => renderTranscript());
    ['wheel', 'touchmove', 'keydown'].forEach((type) => {
      panels.transcript.addEventListener(type, () => { followPausedUntil = Date.now() + 6000; }, { passive: true });
    });

    transcriptContent.addEventListener('click', async (e) => {
      const jumpBtn = e.target.closest('[data-jump-page]');
      if (jumpBtn) {
        onJumpToPage?.(Number(jumpBtn.getAttribute('data-jump-page')));
        return;
      }
      const bmBtn = e.target.closest('[data-bookmark-ts]');
      if (bmBtn) {
        await addQuickBookmark(bmBtn.getAttribute('data-bookmark-ts') || '');
        return;
      }
      const segEl = e.target.closest('[data-segment-id]');
      if (segEl) {
        // 글자를 드래그해 고르는 중이면 재생하지 않습니다
        if (String(window.getSelection?.() || '').trim()) return;
        activeSegmentId = segEl.getAttribute('data-segment-id') || '';
        activeTimestamp = segEl.getAttribute('data-timestamp') || '';
        renderTranscript();
        // 전사본 문단을 누르면 그 시각부터 강의 녹음을 재생합니다
        if (activeTimestamp) onPlaySegment?.(activeTimestamp);
      }
    });

    saveNoteBtn.addEventListener('click', async () => {
      if (!activeLecture?.id) return;
      const content = (noteInput.value || '').trim();
      if (!content) return;
      await store.saveNote({
        lectureId: activeLecture.id,
        content,
        pageNumber: getCurrentPage?.() || 1,
        timestamp: activeTimestamp || undefined,
      });
      noteInput.value = '';
      await refreshMyStudy();
    });

    addBookmarkBtn.addEventListener('click', () => addQuickBookmark());

    bookmarksList.addEventListener('click', async (e) => {
      const jumpBtn = e.target.closest('[data-jump-page]');
      if (jumpBtn) {
        onJumpToPage?.(Number(jumpBtn.getAttribute('data-jump-page')));
        return;
      }
      const delBtn = e.target.closest('[data-delete-bm]');
      if (delBtn) {
        await store.deleteBookmark(delBtn.getAttribute('data-delete-bm'));
        await refreshMyStudy();
      }
    });

    notesList.addEventListener('click', async (e) => {
      const delBtn = e.target.closest('[data-delete-note]');
      if (delBtn) {
        await store.deleteNote(delBtn.getAttribute('data-delete-note'));
        await refreshMyStudy();
      }
    });

    exportMdBtn.addEventListener('click', () => {
      if (!activeLecture) return;
      const md = exportStudyMarkdown(
        {
          ...activeLecture,
          title: activeLecture.lecture_title,
          course: activeLecture.course_name,
          date: activeLecture.recorded_date,
        },
        currentNotes,
        currentBookmarks
      );
      const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      const safeTitle =
        String(activeLecture.lecture_title || activeLecture.id || 'study')
          .replace(/[\x00-\x1f\\/:*?"<>|]/g, '_')
          .replace(/^[\s.]+|[\s.]+$/g, '')
          .slice(0, 50) || 'study';
      a.href = url;
      a.download = `${safeTitle}_학습노트.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  return {
    init,
    setLecture,
    followTime,
    addQuickBookmark,
    setMatchMaps: (maps) => {
      segmentToPages = maps?.segmentToPages instanceof Map ? maps.segmentToPages : new Map();
      renderTranscript();
    },
    jumpToSegment: (segmentId) => {
      switchSubTab('transcript');
      activeSegmentId = segmentId;
      renderTranscript();
      const target = transcriptContent.querySelector(`[data-segment-id="${CSS.escape(segmentId)}"]`);
      target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    },
  };
}
