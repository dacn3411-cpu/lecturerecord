/**
 * @fileoverview 「강좌별 강의 보기」 강의자료 PDF 뷰어.
 * 칸 두 개(슬라이드 + 교재 등)를 나란히 열 수 있고, 「크게 보기」로 화면 전체를 씁니다.
 * 학습 화면과 같은 방법으로 Drive 중계 서버에서 PDF를 받습니다(zip 안 PDF, 큰 교재는 쪽 단위로).
 * 화면 가까이 있는 쪽만 그리고, 멀어진 쪽은 비워서 600쪽 교재도 휴대폰에서 버팁니다.
 * app.js(일반 스크립트)에서 window.LRCoursePdf.open(file, container, slot) 로 부릅니다.
 */
import { fetchDrivePdf, driveRangeSource, isBookFile } from './drive-pdfs.js';
import { openPdf, closePdf } from './pdf-engine.js';

const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2];
const MAX_PIXEL_WIDTH = 3000;
const state = { container: null, panes: [null, null], wide: false };

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}

function notify() {
  if (typeof window.onCoursePdfChange === 'function') {
    window.onCoursePdfChange(state.panes.map((p) => (p ? p.file.id : null)));
  }
}

function paneEl(slot) {
  return state.container?.querySelector(`.cpdf-pane[data-slot="${slot}"]`) || null;
}

function ensureShell(container) {
  if (state.container === container && container.querySelector('.cpdf-panes')) return;
  state.container = container;
  container.innerHTML = `
    <div class="cpdf-top">
      <span class="cpdf-hint">자료 두 개를 나란히 볼 수 있어요</span>
      <button type="button" class="cpdf-btn cpdf-wide" aria-pressed="false">크게 보기</button>
      <button type="button" class="cpdf-btn cpdf-close-all">모두 닫기</button>
    </div>
    <div class="cpdf-panes">
      <section class="cpdf-pane" data-slot="0" hidden></section>
      <section class="cpdf-pane" data-slot="1" hidden></section>
    </div>`;
  container.querySelector('.cpdf-wide').addEventListener('click', () => setWide(!state.wide));
  container.querySelector('.cpdf-close-all').addEventListener('click', () => close());
}

function setWide(on) {
  const c = state.container;
  if (!c) return;
  state.wide = on;
  c.classList.toggle('wide', on);
  document.documentElement.classList.toggle('cpdf-lock', on);
  const btn = c.querySelector('.cpdf-wide');
  if (btn) {
    btn.textContent = on ? '작게 보기' : '크게 보기';
    btn.setAttribute('aria-pressed', String(on));
  }
  if (on && c.requestFullscreen && !document.fullscreenElement) c.requestFullscreen().catch(() => {});
  if (!on && document.fullscreenElement === c) document.exitFullscreen().catch(() => {});
  if (!on) c.scrollIntoView({ block: 'start' });
}

document.addEventListener('fullscreenchange', () => {
  if (!document.fullscreenElement && state.wide) setWide(false);
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && state.wide) setWide(false);
});

function disposePane(slot) {
  const p = state.panes[slot];
  state.panes[slot] = null;
  const el = paneEl(slot);
  if (el) {
    el.hidden = true;
    el.innerHTML = '';
  }
  if (p) {
    p.dead = true;
    p.observer?.disconnect();
    p.ro?.disconnect();
    if (p.handle) closePdf(p.handle).catch(() => {});
  }
}

function afterChange() {
  const c = state.container;
  if (!c) return;
  const open = state.panes.filter(Boolean).length;
  c.querySelector('.cpdf-panes')?.classList.toggle('two', open === 2);
  if (!open) {
    if (state.wide) setWide(false);
    c.hidden = true;
    c.innerHTML = '';
    state.container = null;
  }
  notify();
}

/** 칸 하나를 닫습니다. */
function closePane(slot) {
  disposePane(slot);
  afterChange();
}

/** 모든 칸을 닫습니다. */
async function close() {
  disposePane(0);
  disposePane(1);
  afterChange();
}

function currentPage(p) {
  const figs = p.figures;
  if (!figs?.length) return 1;
  const top = p.pagesEl.scrollTop + 40;
  let lo = 0;
  let hi = figs.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (figs[mid].offsetTop <= top) lo = mid;
    else hi = mid - 1;
  }
  return lo + 1;
}

function goTo(p, n) {
  const fig = p.figures?.[Math.min(Math.max(1, n), p.figures.length) - 1];
  if (fig) p.pagesEl.scrollTop = fig.offsetTop - 8;
}

function blank(cv) {
  cv._task?.cancel?.();
  cv._task = null;
  cv.width = 1;
  cv.height = 1;
  cv.classList.remove('ready');
  delete cv.dataset.w;
}

async function renderCanvas(p, cv) {
  const w = p.width;
  if (cv.dataset.w === String(w) || cv.dataset.busy === String(w)) return;
  cv.dataset.busy = String(w);
  try {
    const page = await p.handle.doc.getPage(Number(cv.dataset.page));
    if (p.dead || w !== p.width) return;
    const base = page.getViewport({ scale: 1 });
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const scale = Math.min((w / base.width) * ratio, MAX_PIXEL_WIDTH / base.width);
    const vp = page.getViewport({ scale });
    const tmp = document.createElement('canvas');
    tmp.width = Math.ceil(vp.width);
    tmp.height = Math.ceil(vp.height);
    cv._task?.cancel?.();
    const task = page.render({ canvasContext: tmp.getContext('2d'), viewport: vp });
    cv._task = task;
    await task.promise;
    if (p.dead || w !== p.width || cv._task !== task) return;
    cv._task = null;
    cv.width = tmp.width;
    cv.height = tmp.height;
    cv.getContext('2d').drawImage(tmp, 0, 0);
    cv.style.aspectRatio = `${base.width} / ${base.height}`;
    cv.dataset.w = String(w);
    cv.classList.add('ready');
  } catch (err) {
    if (err?.name !== 'RenderingCancelledException') {
      p.statusEl.textContent = `${cv.dataset.page}쪽을 그리지 못했어요.`;
    }
  } finally {
    if (cv.dataset.busy === String(w)) delete cv.dataset.busy;
  }
}

function layout(p, force = false) {
  if (p.dead || !p.figures) return;
  const avail = p.pagesEl.clientWidth - 24;
  if (avail <= 0) return;
  const w = Math.round(Math.max(200, avail * p.zoom));
  if (!force && w === p.width) return;
  const anchor = p.width ? currentPage(p) : 1;
  p.width = w;
  p.figures.forEach((fig) => {
    const cv = fig.firstChild;
    cv.style.width = `${w}px`;
    p.observer.unobserve(cv);
    p.observer.observe(cv);
  });
  if (anchor > 1) goTo(p, anchor);
}

function setZoom(p, dir) {
  const i = ZOOMS.indexOf(p.zoom);
  const next = ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, i + dir))];
  if (next === p.zoom) return;
  p.zoom = next;
  p.zoomEl.textContent = `${Math.round(next * 100)}%`;
  layout(p, true);
}

/**
 * PDF 하나를 칸(slot 0 또는 1)에 엽니다. slot 을 안 주면 교재는 1, 나머지는 0.
 * @param {object} file - pdfs.json 항목.
 * @param {HTMLElement} container - 뷰어 자리.
 * @param {number} [slot]
 */
async function open(file, container, slot) {
  ensureShell(container);
  container.hidden = false;
  const s = slot === 0 || slot === 1 ? slot : isBookFile(file) ? 1 : 0;
  disposePane(s);
  const el = paneEl(s);
  el.hidden = false;
  el.innerHTML = `
    <div class="cpdf-bar">
      <strong class="cpdf-name" title="${esc(file.name)}">${esc(file.name.replace(/\.pdf$/i, ''))}</strong>
      <span class="cpdf-status">불러오는 중…</span>
      <span class="cpdf-tools" hidden>
        <label class="cpdf-jump"><input type="number" min="1" inputmode="numeric" aria-label="쪽 이동" /><span class="cpdf-total"></span></label>
        <button type="button" class="cpdf-btn cpdf-zoom-out" aria-label="작게">−</button>
        <span class="cpdf-zoom">100%</span>
        <button type="button" class="cpdf-btn cpdf-zoom-in" aria-label="크게">+</button>
      </span>
      <button type="button" class="cpdf-btn cpdf-pane-close" aria-label="이 칸 닫기">닫기</button>
    </div>
    <div class="cpdf-pages" tabindex="0" aria-label="${esc(file.name)} 쪽 목록"></div>`;
  const p = {
    slot: s,
    file,
    zoom: 1,
    width: 0,
    statusEl: el.querySelector('.cpdf-status'),
    pagesEl: el.querySelector('.cpdf-pages'),
    zoomEl: el.querySelector('.cpdf-zoom'),
  };
  state.panes[s] = p;
  el.querySelector('.cpdf-pane-close').addEventListener('click', () => closePane(s));
  afterChange();
  if (!state.wide) container.scrollIntoView({ behavior: 'smooth', block: 'start' });

  let handle;
  try {
    const book = isBookFile(file);
    const src = book
      ? await driveRangeSource(file, { onError: (e) => { p.statusEl.textContent = e?.message || '일부 쪽을 받지 못했어요.'; } })
      : await fetchDrivePdf(file);
    handle = await openPdf(src);
  } catch (err) {
    if (!p.dead) p.statusEl.textContent = err?.message || 'PDF를 열지 못했어요.';
    return;
  }
  if (p.dead) {
    closePdf(handle).catch(() => {});
    return;
  }
  p.handle = handle;
  const n = handle.numPages;
  p.statusEl.textContent = '';
  p.statusEl.hidden = true;
  const tools = el.querySelector('.cpdf-tools');
  tools.hidden = false;
  const input = tools.querySelector('input');
  input.max = String(n);
  input.value = '1';
  tools.querySelector('.cpdf-total').textContent = `/ ${n}`;
  input.addEventListener('change', () => goTo(p, Number(input.value) || 1));
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') goTo(p, Number(input.value) || 1); });
  tools.querySelector('.cpdf-zoom-out').addEventListener('click', () => setZoom(p, -1));
  tools.querySelector('.cpdf-zoom-in').addEventListener('click', () => setZoom(p, 1));

  const first = (await handle.doc.getPage(1)).getViewport({ scale: 1 });
  if (p.dead) return;
  p.observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        const cv = entry.target;
        if (entry.isIntersecting) renderCanvas(p, cv);
        else if (cv.dataset.w || cv.dataset.busy) blank(cv);
      });
    },
    { root: p.pagesEl, rootMargin: '1200px 0px' }
  );
  const frag = document.createDocumentFragment();
  p.figures = [];
  for (let i = 1; i <= n; i += 1) {
    const fig = document.createElement('figure');
    fig.className = 'cpdf-page';
    const cv = document.createElement('canvas');
    cv.dataset.page = String(i);
    cv.width = 1;
    cv.height = 1;
    cv.style.aspectRatio = `${first.width} / ${first.height}`;
    const cap = document.createElement('figcaption');
    cap.textContent = `${i} / ${n}`;
    fig.append(cv, cap);
    frag.append(fig);
    p.figures.push(fig);
  }
  p.pagesEl.append(frag);

  let raf = 0;
  p.pagesEl.addEventListener('scroll', () => {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (document.activeElement !== input) input.value = String(currentPage(p));
    });
  });
  let t = 0;
  p.ro = new ResizeObserver(() => {
    clearTimeout(t);
    t = setTimeout(() => layout(p), 150);
  });
  p.ro.observe(p.pagesEl);
  layout(p, true);
}

window.LRCoursePdf = { open, close, closePane };
