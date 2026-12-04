/**
 * @fileoverview PDF Viewer Pane controller: local PDF upload (drag-and-drop & file picker),
 * IndexedDB saved-PDF list, canvas rendering, page navigation, zoom, full-text search,
 * and matching transcript segment badges.
 */

import { openPdf, renderPage, extractAllPagesText, closePdf, getPageTextBoxes } from './pdf-engine.js';
import {
  loadPdfNotes,
  pointsForPage,
  notedPages,
  timestampToSeconds,
  audioUrlFor,
  findQuoteBoxes,
  loadExamRanges,
  examPages,
  stepInPages,
  leadMarker,
  loadBookNotes,
  bookRefsForPage,
  bookRefsForSlide,
  bookCheckLabels,
} from './pdf-notes.js';
import {
  rankDrivePdfsForLecture,
  pickAutoOpenPdf,
  fetchDrivePdf,
  isBookFile,
  driveRangeSource,
  getDriveApiKey,
  setDriveApiKey,
  DRIVE_PROXY_URL,
} from './drive-pdfs.js';

/**
 * Escape HTML special characters for safe DOM insertion.
 *
 * @param {unknown} value - Untrusted value to escape.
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
 * Create the PDF pane UI controller.
 *
 * @param {object} deps - Dependencies and callbacks.
 * @param {object} deps.store - Study store instance (`savePdf`, `getPdf`, `listPdfs`, `deletePdf`).
 * @param {() => string | null} deps.getActiveLectureId - Returns currently selected lecture ID.
 * @param {(file: object) => void} [deps.onDriveFileChosen] - 사용자가 Drive 자료를 직접 골랐을 때 (그 강의를 띄우는 데 씀).
 * @param {(pageNum: number) => void} [deps.onPageChange] - Called when active page changes.
 * @param {(pagesText: string[]) => void} [deps.onPdfLoaded] - Called when PDF text extraction completes.
 * @param {(segmentId: string) => void} [deps.onJumpToSegment] - Called when user clicks a matching segment badge.
 * @returns {object} PDF pane controller API.
 */
export function createPdfPaneController({
  store,
  getActiveLectureId,
  onDriveFileChosen,
  onPageChange,
  onPdfLoaded,
  onJumpToSegment,
}) {
  const fileInput = document.getElementById('pdf-file-input');
  const dropzone = document.getElementById('pdf-dropzone');
  const emptyState = document.getElementById('pdf-empty-state');
  const canvasWrap = document.getElementById('pdf-canvas-wrap');
  const canvas = document.getElementById('pdf-canvas');
  const prevBtn = document.getElementById('pdf-prev-btn');
  const nextBtn = document.getElementById('pdf-next-btn');
  const pageInput = document.getElementById('pdf-page-input');
  const pageIndicator = document.getElementById('pdf-page-indicator');
  const zoomOutBtn = document.getElementById('pdf-zoom-out-btn');
  const zoomFitBtn = document.getElementById('pdf-zoom-fit-btn');
  const zoomInBtn = document.getElementById('pdf-zoom-in-btn');
  const searchInput = document.getElementById('pdf-search-input');
  const searchStatus = document.getElementById('pdf-search-status');
  const savedSelect = document.getElementById('saved-pdf-select');
  const deletePdfBtn = document.getElementById('delete-pdf-btn');
  const filenameBar = document.getElementById('pdf-filename-bar');
  const filenameDisplay = document.getElementById('pdf-filename-display');
  const errorBanner = document.getElementById('pdf-error-banner');
  const matchesList = document.getElementById('pdf-matches-list');
  const driveSelect = document.getElementById('drive-pdf-select');
  const hlLayer = document.getElementById('pdf-hl-layer');
  const profSection = document.getElementById('prof-notes');
  const profCount = document.getElementById('prof-notes-count');
  const profPages = document.getElementById('prof-notes-pages');
  const profList = document.getElementById('prof-notes-list');
  const audioBar = document.getElementById('prof-audio-bar');
  const audioEl = document.getElementById('prof-audio');
  const audioLabel = document.getElementById('prof-audio-label');
  const audioClose = document.getElementById('prof-audio-close');
  const examBar = document.getElementById('exam-range-bar');
  const examTitle = document.getElementById('exam-range-title');
  const examSaid = document.getElementById('exam-range-said');
  const examGoBtn = document.getElementById('exam-range-go');
  const examOnlyBtn = document.getElementById('exam-range-only');
  const examPlayBtn = document.getElementById('exam-range-play');
  const profTitle = profSection?.querySelector('.prof-notes-title');
  const bookReturnBar = document.getElementById('book-return-bar');
  const bookReturnLabel = document.getElementById('book-return-label');
  const bookReturnBtn = document.getElementById('book-return-btn');
  const bookRefsBox = document.getElementById('book-refs');
  const bookRefsCount = document.getElementById('book-refs-count');
  const bookRefsList = document.getElementById('book-refs-list');
  const driveKeyBtn = document.getElementById('drive-key-btn');
  /** @type {(() => void) | null} 키를 넣은 뒤 다시 시도할 작업 */
  let retryAfterKey = null;

  /** Drive 오류 표시. 키가 필요하거나 틀린 경우 바로 키를 넣는 버튼을 함께 보여 줍니다. */
  function showDriveError(err, retry) {
    const needsKey = err?.code === 'DRIVE_KEY_NEEDED' || err?.code === 'DRIVE_KEY_INVALID';
    if (!needsKey) {
      showError(err?.message || 'Drive에서 파일을 열지 못했습니다.');
      return;
    }
    retryAfterKey = retry || null;
    errorBanner.innerHTML = `${escapeHtml(err.message)} <button type="button" class="btn btn-secondary btn-sm" data-drive-key>🔑 Drive API 키 넣기</button>`;
    errorBanner.hidden = false;
  }

  function promptDriveKey() {
    const current = getDriveApiKey();
    const input = window.prompt(
      'Google Drive API 키를 붙여 넣으세요 (AIza로 시작).\n이 기기 브라우저에만 저장되고 GitHub에는 올라가지 않아요. 비우면 지웁니다.',
      current
    );
    if (input === null) return;
    const key = input.trim();
    if (key && !/^AIza[0-9A-Za-z_-]{20,}$/.test(key)) {
      showError('API 키 형식이 아니에요. "AIza"로 시작하는 키를 그대로 붙여 넣어 주세요.');
      return;
    }
    setDriveApiKey(key);
    clearError();
    const retry = retryAfterKey;
    retryAfterKey = null;
    if (key && retry) retry();
  }

  let currentHandle = null;
  let currentPdfId = '';
  let currentPage = 0;
  let numPages = 0;
  let scale = 1.25;
  /** @type {string[]} */
  let pagesText = [];
  /** @type {number[]} */
  let searchMatches = [];
  let searchMatchIdx = 0;
  /** @type {Promise<void> | null} */
  let renderPromise = null;
  let renderQueued = false;
  /** @type {Map<number, Array<{ segmentId: string, timestamp: string, score: number, matchedTerms: string[] }>>} */
  let pageToSegments = new Map();
  let currentOpenSeq = 0;
  /** @type {Array<object>} Drive 강의자료 목록 (data/pdfs.json) */
  let driveFiles = [];
  /** @type {object | null} */
  let activeLecture = null;
  let currentDriveId = '';
  /** @type {object | null} 교수님 설명 (data/pdfnotes/<강의 id>.json) */
  let pdfNotes = null;
  let lectureSeq = 0;
  let profRenderSeq = 0;
  /** @type {Record<string, object>} PDF별 시험범위 (data/pdfnotes/exam_ranges.json) */
  let examRanges = {};
  let examOnly = false;
  /** @type {object | null} 교재 연결 (data/booknotes/<강의 id>.json) */
  let bookNotes = null;
  /** @type {{ file: object, page: number } | null} 책을 열기 전에 보던 슬라이드 */
  let bookReturn = null;

  /** 지금 열린 PDF 가 이 강의의 교재(책)인지 */
  function inBook() {
    return Boolean(bookNotes && currentHandle && currentDriveId && currentDriveId === bookNotes.book_id);
  }

  function bookFileEntry() {
    if (!bookNotes) return null;
    return (
      driveFiles.find((f) => f.id === bookNotes.book_id) || {
        id: bookNotes.book_id,
        name: bookNotes.book_name,
        size: bookNotes.book_size,
        kind: 'book',
      }
    );
  }

  function checksHtml(ref) {
    const labels = bookCheckLabels(ref);
    if (!labels.length) return '';
    const strong = labels.length >= 2;
    return `<span class="book-checks" title="이 연결을 확인한 근거">${labels
      .map((l) => `<span class="book-check${strong ? ' is-strong' : ''}">${escapeHtml(l)} ✓</span>`)
      .join('')}</span>`;
  }

  /** 교재 항목 카드. inBookView 면 '책 N쪽 열기' 대신 슬라이드로 가는 링크를 보여 줍니다. */
  function bookRefCard(ref, inBookView) {
    const idx = bookNotes.refs.indexOf(ref);
    const sec = timestampToSeconds(ref.timestamp);
    const canPlay = sec != null && Boolean(bookNotes.audio_drive_id);
    const printed = ref.printed_page >= 1 ? `책 ${ref.printed_page}쪽` : `책 앞부분(PDF ${ref.page}쪽)`;
    const slide = ref.slide
      ? `<button type="button" class="book-ref-slide" data-open-slide="${escapeHtml(ref.slide.pdf_id)}" data-slide-page="${Number(ref.slide.page)}">슬라이드 ${escapeHtml(
          ref.slide.pdf_name || ''
        )} ${Number(ref.slide.page)}쪽</button>`
      : '';
    return `<li class="book-ref${ref.exam ? ' is-exam' : ''}" data-book-ref="${idx}">
      <div class="book-ref-head">
        ${
          inBookView
            ? `<strong class="book-return-label">${escapeHtml(printed)}</strong>`
            : `<button type="button" class="book-ref-open" data-open-book="${idx}">📖 ${escapeHtml(printed)}에서 보기</button>`
        }
        ${ref.exam ? '<span class="prof-exam">시험 강조</span>' : ''}
        ${checksHtml(ref)}
      </div>
      ${ref.quote ? `<p class="prof-said"><mark class="prof-quote">${escapeHtml(ref.quote)}</mark></p>` : ''}
      ${ref.said ? `<p class="prof-said"><span class="prof-label">교수님</span>${escapeHtml(ref.said)}</p>` : ''}
      ${ref.explanation ? `<p class="prof-extra"><span class="prof-label">부가설명</span>${escapeHtml(ref.explanation)}</p>` : ''}
      ${canPlay ? `<button type="button" class="prof-play" data-play-ts="${escapeHtml(ref.timestamp)}" data-play-drive="${escapeHtml(bookNotes.audio_drive_id)}">▶ ${escapeHtml(ref.timestamp)}부터 듣기</button>` : ''}
      ${slide}
    </li>`;
  }

  /** 슬라이드를 볼 때: 이 강의에서 교재로 이어지는 곳 목록 (지금 슬라이드에 연결된 것이 맨 위). */
  function renderBookRefs() {
    if (!bookRefsBox) return;
    if (!bookNotes || inBook()) {
      bookRefsBox.hidden = true;
      return;
    }
    const here = bookRefsForSlide(bookNotes, currentDriveId, currentPage);
    const rest = bookNotes.refs.filter((r) => !here.includes(r));
    bookRefsBox.hidden = false;
    bookRefsCount.textContent = here.length ? `이 슬라이드 ${here.length}곳 · 전체 ${bookNotes.refs.length}곳` : `${bookNotes.refs.length}곳`;
    bookRefsList.innerHTML = here.concat(rest).map((r) => bookRefCard(r, false)).join('');
  }

  /** 책을 볼 때: 이 쪽에 연결된 교수님 설명과 형광펜. */
  function renderBookView(seq) {
    if (profTitle) profTitle.textContent = '교재 연결';
    const refs = bookNotes.refs;
    const pages = [...new Set(refs.map((r) => Number(r.page)))].sort((a, b) => a - b);
    profPages.innerHTML = `<span class="prof-pages-label">연결된 쪽</span>${pages
      .map((pg) => {
        const r = refs.find((x) => Number(x.page) === pg);
        const label = r?.printed_page >= 1 ? r.printed_page : `앞${pg}`;
        return `<button type="button" class="prof-page-chip${pg === currentPage ? ' is-current' : ''}${
          refs.some((x) => Number(x.page) === pg && x.exam) ? ' has-exam' : ''
        }" data-goto-page="${pg}" aria-label="책 ${label}쪽">${label}</button>`;
      })
      .join('')}`;
    const here = bookRefsForPage(bookNotes, currentPage);
    profCount.textContent = here.length ? `이 쪽 ${here.length}개 · 전체 ${refs.length}개` : `전체 ${refs.length}개`;
    if (!here.length) {
      const next = pages.find((pg) => pg > currentPage);
      profList.innerHTML = `<li class="prof-empty">이 쪽은 강의와 연결된 곳이 아니에요.${
        next ? ` <button type="button" class="btn btn-secondary btn-sm" data-goto-page="${next}">다음 연결 쪽으로</button>` : ''
      }</li>`;
      return;
    }
    profList.innerHTML = here.map((r) => bookRefCard(r, true)).join('');
    drawHighlights(here.map((r) => ({ quote: r.quote, exam: r.exam, book: true })), seq);
  }

  function renderBookReturnBar() {
    if (!bookReturnBar) return;
    if (!inBook()) {
      bookReturnBar.hidden = true;
      return;
    }
    const printed = currentPage - (Number(bookNotes.page_offset) || 0);
    bookReturnBar.hidden = false;
    bookReturnLabel.textContent = `📖 교재 ${printed >= 1 ? `${printed}쪽` : `PDF ${currentPage}쪽`} 보는 중`;
    bookReturnBtn.hidden = !bookReturn?.file;
  }

  /** 교재(책)를 필요한 부분만 받아서 엽니다. */
  async function openBookFromDrive(file, page = 1) {
    clearError();
    filenameDisplay.textContent = `Drive에서 교재 여는 중: ${file.name} (필요한 쪽만 받아요)`;
    filenameBar.hidden = false;
    try {
      const src = await driveRangeSource(file, { onError: (err) => showError(err?.message || '교재 일부를 받지 못했습니다.') });
      await openFromBuffer(src, file.name, null, { driveId: file.id, isBook: true, initialPage: page });
    } catch (err) {
      showDriveError(err, () => openBookFromDrive(file, page));
      if (!currentHandle) filenameBar.hidden = true;
    }
  }

  async function openBookRef(idx) {
    const ref = bookNotes?.refs?.[Number(idx)];
    if (!ref) return;
    if (inBook()) {
      await goToPage(ref.page);
      return;
    }
    const current = driveFiles.find((f) => f.id === currentDriveId);
    bookReturn = current ? { file: current, page: currentPage } : null;
    const book = bookFileEntry();
    if (book) await openBookFromDrive(book, Number(ref.page));
    canvasWrap?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  async function openSlide(pdfId, page) {
    const file = driveFiles.find((f) => f.id === pdfId);
    if (!file) return;
    if (currentDriveId !== file.id) await openFromDrive(file);
    if (currentDriveId === file.id) await goToPage(page);
    canvasWrap?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function currentExamRange() {
    return (currentHandle && currentDriveId && examRanges[currentDriveId]) || null;
  }

  function currentExamPages() {
    return examPages(currentExamRange(), numPages);
  }

  function showError(message) {
    errorBanner.textContent = message;
    errorBanner.hidden = false;
  }

  function clearError() {
    errorBanner.textContent = '';
    errorBanner.hidden = true;
  }

  function resetViewerState() {
    if (canvasWrap) {
      canvasWrap.hidden = true;
    }
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
    }
    currentPage = 0;
    numPages = 0;
    pagesText = [];
    searchMatches = [];
    searchMatchIdx = 0;
    pageIndicator.textContent = '- / -';
    pageInput.value = '1';
    pageInput.disabled = true;
    prevBtn.disabled = true;
    nextBtn.disabled = true;
    searchStatus.textContent = '';
    filenameBar.hidden = true;
    filenameDisplay.textContent = '';
    emptyState.hidden = false;
    renderMatches();
    if (profSection) profSection.hidden = true;
    if (hlLayer) hlLayer.innerHTML = '';
    if (examBar) examBar.hidden = true;
  }

  function updateToolbarState() {
    const hasDoc = Boolean(currentHandle && numPages > 0);
    pageInput.disabled = !hasDoc;
    pageInput.max = String(Math.max(1, numPages));
    pageInput.value = String(hasDoc ? currentPage : 1);
    pageIndicator.textContent = hasDoc ? `${currentPage} / ${numPages}` : '- / -';
    prevBtn.disabled = !hasDoc || currentPage <= 1;
    nextBtn.disabled = !hasDoc || currentPage >= numPages;
    const pages = examOnly ? currentExamPages() : [];
    if (hasDoc && examOnly && pages.length) {
      prevBtn.disabled = stepInPages(pages, currentPage, -1) == null;
      nextBtn.disabled = stepInPages(pages, currentPage, 1) == null;
      const idx = pages.indexOf(currentPage);
      pageIndicator.textContent = idx >= 0 ? `${currentPage} / ${numPages} · 범위 ${idx + 1}/${pages.length}` : `${currentPage} / ${numPages} · 범위 밖`;
    }
    zoomFitBtn.textContent = `${Math.round((scale / 1.25) * 100)}%`;
  }

  function renderMatches() {
    if (!currentPage || !pageToSegments.has(currentPage)) {
      matchesList.innerHTML = '<span class="matches-empty">현재 페이지와 일치하는 전사 구간이 없습니다.</span>';
      return;
    }
    const items = pageToSegments.get(currentPage).slice(0, 6);
    matchesList.innerHTML = items
      .map((item) => {
        const terms = item.matchedTerms.slice(0, 2).map(escapeHtml).join(', ');
        return `<button type="button" class="match-badge" data-segment-id="${escapeHtml(item.segmentId)}" title="${escapeHtml(item.matchedTerms.join(', '))}">[${escapeHtml(item.timestamp)}] ${terms}</button>`;
      })
      .join('');
  }

  async function renderCurrentPage() {
    if (!currentHandle || currentPage < 1 || currentPage > numPages) return;
    if (renderPromise) {
      renderQueued = true;
      return renderPromise;
    }
    renderPromise = (async () => {
      do {
        renderQueued = false;
        const targetPage = currentPage;
        try {
          await renderPage(currentHandle, targetPage, canvas, scale);
        } catch (err) {
          if (err?.name === 'RenderingCancelledException') {
            continue;
          }
          throw err;
        }
        emptyState.hidden = true;
        if (canvasWrap) {
          canvasWrap.hidden = false;
        }
        updateToolbarState();
        renderMatches();
        renderProfNotes();
        renderExamBar();
        if (typeof onPageChange === 'function') {
          onPageChange(targetPage);
        }
      } while (renderQueued && currentHandle);
    })().finally(() => {
      renderPromise = null;
    });
    return renderPromise;
  }

  /** 지금 열린 PDF 가 교수님 설명이 만들어진 PDF 인지 */
  function notesApply() {
    return Boolean(pdfNotes && currentHandle && currentDriveId && pdfNotes.pdf_id === currentDriveId);
  }

  function renderProfNotes() {
    const seq = ++profRenderSeq;
    if (hlLayer) hlLayer.innerHTML = '';
    if (!profSection) return;
    renderBookReturnBar();
    if (profTitle) profTitle.textContent = '교수님 설명';
    if (inBook()) {
      profSection.hidden = false;
      if (bookRefsBox) bookRefsBox.hidden = true;
      renderBookView(seq);
      return;
    }
    renderBookRefs();
    if (!pdfNotes || !currentHandle) {
      profSection.hidden = !bookNotes;
      profCount.textContent = '';
      profPages.innerHTML = '';
      profList.innerHTML = bookNotes && !pdfNotes ? '<li class="prof-empty">이 강의는 슬라이드 대신 교재에서 볼 곳이 정리돼 있어요.</li>' : '';
      return;
    }
    profSection.hidden = false;
    if (!notesApply()) {
      const file = driveFiles.find((f) => f.id === pdfNotes.pdf_id);
      profCount.textContent = '';
      profPages.innerHTML = '';
      profList.innerHTML = file
        ? `<li class="prof-empty">교수님 설명은 <b>${escapeHtml(file.name)}</b>에 표시돼요. <button type="button" class="btn btn-secondary btn-sm" data-open-drive="${escapeHtml(file.id)}">이 자료 열기</button></li>`
        : '<li class="prof-empty">이 강의의 교수님 설명 자료를 Drive 목록에서 찾지 못했어요.</li>';
      return;
    }
    const examSet = examOnly ? new Set(currentExamPages()) : null;
    const pages = notedPages(pdfNotes).filter((p) => !examSet || examSet.has(p.page));
    const total = pages.reduce((n, p) => n + p.count, 0);
    profPages.innerHTML = pages.length
      ? `<span class="prof-pages-label">설명한 쪽</span>${pages
          .map(
            (p) =>
              `<button type="button" class="prof-page-chip${p.page === currentPage ? ' is-current' : ''}${p.exam ? ' has-exam' : ''}" data-goto-page="${p.page}" aria-label="${p.page}쪽${p.exam ? ', 시험 강조' : ''}">${p.page}</button>`
          )
          .join('')}`
      : '';
    const points = pointsForPage(pdfNotes, currentPage);
    profCount.textContent = points.length ? `이 쪽 ${points.length}개 · 전체 ${total}개` : `전체 ${total}개`;
    if (!points.length) {
      const next = pages.find((p) => p.page > currentPage);
      profList.innerHTML = `<li class="prof-empty">이 쪽은 교수님이 따로 설명하지 않았어요.${
        next ? ` <button type="button" class="btn btn-secondary btn-sm" data-goto-page="${next.page}">다음 설명 ${next.page}쪽으로</button>` : ''
      }</li>`;
      return;
    }
    const hasAudio = Boolean(audioUrlFor(pdfNotes));
    profList.innerHTML = points
      .map((pt, i) => {
        const sec = timestampToSeconds(pt.timestamp);
        const play =
          sec != null && hasAudio
            ? `<button type="button" class="prof-play" data-play-ts="${escapeHtml(pt.timestamp)}">▶ ${escapeHtml(pt.timestamp)}부터 듣기</button>`
            : pt.timestamp
              ? `<span class="prof-ts">${escapeHtml(pt.timestamp)}</span>`
              : '';
        return `<li class="prof-point${pt.exam ? ' is-exam' : ''}" data-point="${i}">
          <div class="prof-point-head">
            <span class="prof-num" aria-hidden="true">${i + 1}</span>
            ${pt.quote ? `<mark class="prof-quote">${escapeHtml(pt.quote)}</mark>` : ''}
            ${pt.exam ? '<span class="prof-exam">시험 강조</span>' : ''}
          </div>
          ${pt.said ? `<p class="prof-said"><span class="prof-label">교수님</span>${escapeHtml(pt.said)}</p>` : ''}
          ${pt.explanation ? `<p class="prof-extra"><span class="prof-label">부가설명</span>${escapeHtml(pt.explanation)}</p>` : ''}
          ${play}
        </li>`;
      })
      .join('');
    drawHighlights(points, seq);
  }

  async function drawHighlights(points, seq) {
    if (!hlLayer || !currentHandle) return;
    const page = currentPage;
    let items = [];
    try {
      items = await getPageTextBoxes(currentHandle, page);
    } catch {
      return;
    }
    if (seq !== profRenderSeq || page !== currentPage) return;
    const pct = (v) => `${(v * 100).toFixed(3)}%`;
    hlLayer.innerHTML = points
      .map((pt, i) =>
        findQuoteBoxes(items, pt.quote)
          .map(
            (b, j) =>
              `<button type="button" class="pdf-hl${pt.exam ? ' is-exam' : ''}${pt.book ? ' is-book' : ''}" data-point="${i}" style="left:${pct(b.x)};top:${pct(b.y)};width:${pct(b.w)};height:${pct(b.h)}" aria-label="교수님 설명 ${i + 1}">${
                j === 0 ? `<span class="pdf-hl-num">${i + 1}</span>` : ''
              }</button>`
          )
          .join('')
      )
      .join('');
  }

  function renderExamBar() {
    if (!examBar) return;
    const range = currentExamRange();
    if (!range) {
      examBar.hidden = true;
      if (examOnly) {
        examOnly = false;
        examOnlyBtn?.setAttribute('aria-pressed', 'false');
      }
      return;
    }
    const pages = currentExamPages();
    examBar.hidden = false;
    examBar.classList.toggle('is-on', examOnly);
    const excluded = (range.excluded_pages || []).length ? ` (${range.excluded_pages.join(', ')}쪽 제외)` : '';
    examTitle.textContent = `${range.exam_name || '시험'} 범위 ${range.start_page}–${Math.min(range.end_page, numPages || range.end_page)}쪽${excluded}`;
    const lead = leadMarker(range);
    const outside = examOnly && !pages.includes(currentPage) ? ' · 지금 쪽은 범위 밖이에요' : '';
    examSaid.textContent = lead?.said ? `교수님 “${lead.said}”${outside}` : outside.replace(' · ', '');
    examOnlyBtn.setAttribute('aria-pressed', String(examOnly));
    examOnlyBtn.textContent = examOnly ? '전체 쪽 보기' : '시험범위만 보기';
    const canPlay = Boolean(lead?.audio_drive_id && timestampToSeconds(lead?.timestamp) != null);
    examPlayBtn.hidden = !canPlay;
    if (canPlay) examPlayBtn.textContent = `▶ ${lead.timestamp} 교수님 말 듣기`;
  }

  function playAt(ts, audioDriveId = '') {
    const sec = timestampToSeconds(ts);
    const url = audioDriveId ? audioUrlFor({ audio_drive_id: audioDriveId }) : audioUrlFor(pdfNotes);
    if (sec == null || !url || !audioEl) return;
    const start = Math.max(0, sec - 2);
    audioBar.hidden = false;
    audioLabel.textContent = `${ts}부터`;
    audioLabel.dataset.ts = ts;
    audioLabel.dataset.driveId = audioDriveId || pdfNotes?.audio_drive_id || '';
    if (audioEl.dataset.src !== url) {
      audioEl.dataset.src = url;
      audioEl.src = url;
      audioEl.addEventListener('loadedmetadata', () => { audioEl.currentTime = start; }, { once: true });
      audioEl.play().catch(() => {});
      return;
    }
    if (audioEl.readyState >= 1) {
      audioEl.currentTime = start;
    } else {
      audioEl.addEventListener('loadedmetadata', () => { audioEl.currentTime = start; }, { once: true });
    }
    audioEl.play().catch(() => {});
  }

  function focusPoint(idx) {
    const card = profList?.querySelector(`[data-point="${idx}"]`) || (inBook() ? profList?.children[Number(idx)] : null);
    if (!card) return;
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    card.classList.remove('is-flash');
    void card.offsetWidth;
    card.classList.add('is-flash');
  }

  async function goToPage(pageNum) {
    if (!currentHandle || numPages <= 0) return false;
    const target = Math.max(1, Math.min(numPages, Number(pageNum) || 1));
    currentPage = target;
    await renderCurrentPage();
    return true;
  }

  async function refreshSavedList(selectedId = currentPdfId) {
    const list = await store.listPdfs();
    if (!list.length) {
      savedSelect.innerHTML = '<option value="">저장된 PDF 없음</option>';
      deletePdfBtn.hidden = true;
      return;
    }
    savedSelect.innerHTML = ['<option value="">저장된 PDF 선택...</option>']
      .concat(
        list.map(
          (item) =>
            `<option value="${escapeHtml(item.id)}"${item.id === selectedId ? ' selected' : ''}>${escapeHtml(item.name)} (${Number(item.numPages) || 0}p)</option>`
        )
      )
      .join('');
    deletePdfBtn.hidden = !selectedId;
  }

  async function openFromBuffer(buffer, name, existingRecord = null, meta = {}) {
    const seq = ++currentOpenSeq;
    clearError();
    let nextHandle = null;
    try {
      nextHandle = await openPdf(buffer);
      if (seq !== currentOpenSeq) {
        await closePdf(nextHandle).catch(() => {});
        return;
      }
      if (!nextHandle || nextHandle.numPages <= 0) {
        throw new Error('유효한 PDF 페이지가 없습니다.');
      }
      // 교재는 수백 쪽이라 전체 글자를 뽑지 않습니다 (필요한 쪽만 받기 때문)
      const extractedPagesText = meta?.isBook
        ? []
        : existingRecord?.pagesText?.length
          ? existingRecord.pagesText
          : await extractAllPagesText(nextHandle);
      if (seq !== currentOpenSeq) {
        await closePdf(nextHandle).catch(() => {});
        return;
      }

      if (currentHandle) {
        await closePdf(currentHandle);
      }
      currentHandle = nextHandle;
      nextHandle = null;
      numPages = currentHandle.numPages;
      currentPage = Math.max(1, Math.min(numPages, Number(meta?.initialPage) || 1));
      pagesText = extractedPagesText;

      let saveWarning = '';
      currentDriveId = existingRecord?.driveId || meta?.driveId || '';
      renderDriveOptions();
      if (existingRecord?.id) {
        currentPdfId = existingRecord.id;
      } else if (meta?.isBook) {
        currentPdfId = '';
      } else {
        try {
          const bufferCopy =
            buffer instanceof ArrayBuffer
              ? buffer.slice(0)
              : ArrayBuffer.isView(buffer)
                ? buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength)
                : buffer;
          const saved = await store.savePdf({
            ...meta,
            name,
            lectureId: getActiveLectureId?.() || '',
            numPages,
            pagesText,
            data: bufferCopy,
          });
          if (seq !== currentOpenSeq) return;
          currentPdfId = saved.id;
        } catch (saveErr) {
          if (seq !== currentOpenSeq) return;
          currentPdfId = '';
          saveWarning =
            saveErr?.name === 'QuotaExceededError'
              ? '브라우저 저장 공간(IndexedDB)이 부족하여 현재 세션에서만 PDF를 표시합니다.'
              : 'PDF를 브라우저 저장소에 저장하지 못했습니다. 현재 세션에서만 표시됩니다.';
        }
      }

      filenameDisplay.textContent = `📄 ${name} (${numPages}페이지)`;
      filenameBar.hidden = false;
      await refreshSavedList(currentPdfId);
      if (seq !== currentOpenSeq) return;
      await renderCurrentPage();
      if (seq !== currentOpenSeq) return;
      if (saveWarning) {
        showError(saveWarning);
      }
      if (typeof onPdfLoaded === 'function') {
        onPdfLoaded(pagesText);
      }
    } catch {
      if (nextHandle) {
        await closePdf(nextHandle).catch(() => {});
      }
      if (seq !== currentOpenSeq) return;
      if (!currentHandle) {
        currentPdfId = '';
        resetViewerState();
        await refreshSavedList('').catch(() => {});
        if (typeof onPdfLoaded === 'function') {
          onPdfLoaded([]);
        }
      }
      showError('올바른 PDF 파일이 아니거나 손상된 파일입니다. 다른 PDF를 선택해 주세요.');
    }
  }

  async function handleFile(file) {
    if (!file) return;
    const buf = await file.arrayBuffer();
    await openFromBuffer(buf, file.name);
  }

  function renderDriveOptions() {
    if (!driveSelect) return;
    if (!driveFiles.length) {
      driveSelect.innerHTML = '<option value="">Drive 강의자료 없음</option>';
      driveSelect.disabled = true;
      return;
    }
    driveSelect.disabled = false;
    const ranked = rankDrivePdfsForLecture(driveFiles, activeLecture);
    const groups = [
      ['exact', '이 강의 자료'],
      ['course', '같은 과목'],
      ['other', '다른 과목'],
    ];
    const optionHtml = (r) =>
      `<option value="${escapeHtml(r.file.id)}"${r.file.id === currentDriveId ? ' selected' : ''}>${escapeHtml(
        (r.match === 'other' ? `[${r.file.course}] ${r.file.name}` : r.file.name) +
          (pdfNotes?.pdf_id === r.file.id ? ' · 교수님 설명' : '') +
          (isBookFile(r.file) ? ' · 교재' : '')
      )}</option>`;
    driveSelect.innerHTML =
      `<option value="">Drive 강의자료 (${driveFiles.length})</option>` +
      groups
        .map(([key, label]) => {
          const items = ranked.filter((r) => r.match === key);
          return items.length ? `<optgroup label="${label}">${items.map(optionHtml).join('')}</optgroup>` : '';
        })
        .join('');
  }

  /** Drive 에서 PDF 를 엽니다. 이 기기에 이미 받아 둔 적이 있으면 다시 받지 않습니다. */
  async function openFromDrive(file) {
    if (!file?.id) return;
    if (isBookFile(file)) {
      const first = bookNotes?.book_id === file.id ? bookNotes.refs[0] : null;
      await openBookFromDrive(file, first ? Number(first.page) : 1);
      return;
    }
    clearError();
    try {
      const saved = (await store.listPdfs()).find((p) => p.driveId === file.id);
      if (saved) {
        const rec = await store.getPdf(saved.id);
        if (rec?.data) {
          await openFromBuffer(rec.data, rec.name, rec);
          return;
        }
      }
      filenameDisplay.textContent = `Drive에서 받는 중: ${file.name}`;
      filenameBar.hidden = false;
      const buffer = await fetchDrivePdf(file);
      await openFromBuffer(buffer, file.name, null, { driveId: file.id });
    } catch (err) {
      showDriveError(err, () => openFromDrive(file));
      if (!currentHandle) filenameBar.hidden = true;
    }
  }

  function setDriveFiles(files) {
    driveFiles = Array.isArray(files) ? files : [];
    renderDriveOptions();
  }

  /** 강의를 바꾸면 그 강의 자료를 목록 맨 위로 올리고, 딱 맞는 자료가 하나면 자동으로 엽니다. */
  async function setLecture(lecture, { autoOpen = true } = {}) {
    const seq = ++lectureSeq;
    activeLecture = lecture || null;
    pdfNotes = null;
    bookNotes = null;
    bookReturn = null;
    renderDriveOptions();
    renderProfNotes();
    const [notes, book] = await Promise.all([loadPdfNotes(lecture?.id), loadBookNotes(lecture?.id)]);
    if (seq !== lectureSeq) return;
    pdfNotes = notes;
    bookNotes = book;
    renderDriveOptions();
    // 교수님 설명이 만들어진 PDF 가 있으면 그 자료를, 없으면 강의에 딱 맞는 자료를 자동으로 엽니다
    const target = (notes && driveFiles.find((f) => f.id === notes.pdf_id)) || pickAutoOpenPdf(driveFiles, activeLecture);
    if (autoOpen && target && target.id !== currentDriveId) {
      await openFromDrive(target);
    } else {
      renderProfNotes();
    }
  }

  function runPdfSearch(advance = false) {
    const query = (searchInput.value || '').trim().toLowerCase();
    if (!query || !pagesText.length) {
      searchMatches = [];
      searchMatchIdx = 0;
      searchStatus.textContent = '';
      return;
    }
    const hits = [];
    pagesText.forEach((text, idx) => {
      if (text.toLowerCase().includes(query)) {
        hits.push(idx + 1);
      }
    });
    searchMatches = hits;
    if (!hits.length) {
      searchStatus.textContent = '0건 일치';
      return;
    }
    if (advance) {
      searchMatchIdx = (searchMatchIdx + 1) % hits.length;
    } else {
      searchMatchIdx = 0;
    }
    searchStatus.textContent = `${hits.length}건 일치 (${searchMatchIdx + 1} / ${hits.length})`;
    goToPage(hits[searchMatchIdx]);
  }

  function init() {
    fileInput.addEventListener('change', async (e) => {
      const file = e.target.files?.[0];
      if (file) {
        await handleFile(file);
      }
      fileInput.value = '';
    });

    dropzone.addEventListener('dragover', (e) => {
      e.preventDefault();
      dropzone.classList.add('drag-over');
    });
    dropzone.addEventListener('dragleave', () => dropzone.classList.remove('drag-over'));
    dropzone.addEventListener('drop', async (e) => {
      e.preventDefault();
      dropzone.classList.remove('drag-over');
      const file = e.dataTransfer?.files?.[0];
      if (file) await handleFile(file);
    });

    const step = (dir) => {
      const pages = examOnly ? currentExamPages() : [];
      if (examOnly && pages.length) {
        const target = stepInPages(pages, currentPage, dir);
        if (target != null) goToPage(target);
        return;
      }
      goToPage(currentPage + dir);
    };
    prevBtn.addEventListener('click', () => step(-1));
    nextBtn.addEventListener('click', () => step(1));

    examGoBtn?.addEventListener('click', () => {
      const pages = currentExamPages();
      if (pages.length) goToPage(pages[0]);
    });
    examOnlyBtn?.addEventListener('click', () => {
      examOnly = !examOnly;
      const pages = currentExamPages();
      if (examOnly && pages.length && !pages.includes(currentPage)) {
        goToPage(pages[0]);
      } else {
        updateToolbarState();
        renderExamBar();
        renderProfNotes();
      }
    });
    examPlayBtn?.addEventListener('click', () => {
      const lead = leadMarker(currentExamRange());
      if (lead) playAt(lead.timestamp, lead.audio_drive_id);
    });
    loadExamRanges().then((ranges) => {
      examRanges = ranges;
      renderExamBar();
      updateToolbarState();
    });
    pageInput.addEventListener('change', () => goToPage(pageInput.value));

    zoomOutBtn.addEventListener('click', () => {
      scale = Math.max(0.6, Number((scale - 0.2).toFixed(2)));
      renderCurrentPage();
    });
    zoomFitBtn.addEventListener('click', () => {
      scale = 1.25;
      renderCurrentPage();
    });
    zoomInBtn.addEventListener('click', () => {
      scale = Math.min(2.6, Number((scale + 0.2).toFixed(2)));
      renderCurrentPage();
    });

    searchInput.addEventListener('input', () => runPdfSearch(false));
    searchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        runPdfSearch(true);
      }
    });

    savedSelect.addEventListener('change', async () => {
      const id = savedSelect.value;
      deletePdfBtn.hidden = !id;
      if (!id) return;
      const rec = await store.getPdf(id);
      const file = rec?.driveId ? driveFiles.find((f) => f.id === rec.driveId) : null;
      if (file && typeof onDriveFileChosen === 'function') onDriveFileChosen(file);
      if (rec?.data) {
        await openFromBuffer(rec.data, rec.name, rec);
      }
    });

    driveSelect?.addEventListener('change', async () => {
      const file = driveFiles.find((f) => f.id === driveSelect.value);
      if (!file) return;
      // 자료를 고르면 그 자료의 강의도 학습 패널에 띄웁니다 (모바일에서는 강의 목록이 ☰ 안에 숨어 있음)
      if (typeof onDriveFileChosen === 'function') onDriveFileChosen(file);
      await openFromDrive(file);
    });

    deletePdfBtn.addEventListener('click', async () => {
      if (!currentPdfId) return;
      await store.deletePdf(currentPdfId);
      currentPdfId = '';
      if (currentHandle) {
        await closePdf(currentHandle);
        currentHandle = null;
      }
      resetViewerState();
      await refreshSavedList('');
      if (typeof onPdfLoaded === 'function') {
        onPdfLoaded([]);
      }
    });

    profSection?.addEventListener('click', async (e) => {
      const play = e.target.closest('[data-play-ts]');
      if (play) {
        playAt(play.getAttribute('data-play-ts'), play.getAttribute('data-play-drive') || '');
        return;
      }
      const bookBtn = e.target.closest('[data-open-book]');
      if (bookBtn) {
        await openBookRef(bookBtn.getAttribute('data-open-book'));
        return;
      }
      const slideBtn = e.target.closest('[data-open-slide]');
      if (slideBtn) {
        bookReturn = null;
        await openSlide(slideBtn.getAttribute('data-open-slide'), Number(slideBtn.getAttribute('data-slide-page')));
        return;
      }
      const gotoBtn = e.target.closest('[data-goto-page]');
      if (gotoBtn) {
        await goToPage(Number(gotoBtn.getAttribute('data-goto-page')));
        canvasWrap?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        return;
      }
      const openBtn = e.target.closest('[data-open-drive]');
      if (openBtn) {
        const file = driveFiles.find((f) => f.id === openBtn.getAttribute('data-open-drive'));
        if (file) await openFromDrive(file);
      }
    });

    // 중계 서버가 있으면 키가 필요 없어 버튼을 숨깁니다
    if (driveKeyBtn && DRIVE_PROXY_URL) driveKeyBtn.hidden = true;
    driveKeyBtn?.addEventListener('click', promptDriveKey);
    errorBanner.addEventListener('click', (e) => {
      if (e.target.closest('[data-drive-key]')) promptDriveKey();
    });

    bookReturnBtn?.addEventListener('click', async () => {
      const back = bookReturn;
      bookReturn = null;
      if (back?.file) await openSlide(back.file.id, back.page);
    });

    hlLayer?.addEventListener('click', (e) => {
      const hl = e.target.closest('[data-point]');
      if (hl) focusPoint(hl.getAttribute('data-point'));
    });

    // 브라우저가 Drive 녹음을 바로 재생하지 못하면 Drive 재생 화면으로 넘어가는 링크를 보여줍니다
    audioEl?.addEventListener('error', () => {
      const driveId = audioLabel?.dataset.driveId;
      if (!driveId) return;
      const ts = audioLabel.dataset.ts || '';
      audioLabel.innerHTML = `<a href="https://drive.google.com/file/d/${encodeURIComponent(driveId)}/view" target="_blank" rel="noopener">Drive에서 듣기${ts ? ` (${escapeHtml(ts)}로 이동)` : ''}</a>`;
    });

    audioClose?.addEventListener('click', () => {
      audioEl?.pause();
      if (audioBar) audioBar.hidden = true;
    });

    matchesList.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-segment-id]');
      if (btn && typeof onJumpToSegment === 'function') {
        onJumpToSegment(btn.getAttribute('data-segment-id'));
      }
    });

    if (typeof window !== 'undefined') {
      window.addEventListener('pagehide', () => {
        if (currentHandle) {
          const handle = currentHandle;
          currentHandle = null;
          closePdf(handle).catch(() => {});
        }
      });
    }

    refreshSavedList();
  }

  return {
    init,
    goToPage,
    getCurrentPage: () => currentPage,
    getPagesText: () => pagesText,
    setMatchMaps: (maps) => {
      pageToSegments = maps?.pageToSegments instanceof Map ? maps.pageToSegments : new Map();
      renderMatches();
    },
    refreshSavedList,
    setDriveFiles,
    setLecture,
    openFromDrive,
  };
}
