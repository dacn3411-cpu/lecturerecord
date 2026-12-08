/**
 * @fileoverview 「강좌별 강의 보기」에서 강의자료 PDF를 바로 보는 간단한 뷰어.
 * 학습 화면(study.html)과 같은 방법으로 Drive 중계 서버에서 PDF를 받고(zip 안 PDF·교재 포함),
 * 쪽을 화면 폭에 맞춰 세로로 이어 보여 줍니다. 화면에 들어오는 쪽만 그립니다.
 * app.js(일반 스크립트)에서 window.LRCoursePdf.open(file, container) 로 부릅니다.
 */
import { fetchDrivePdf, driveRangeSource, isBookFile } from './drive-pdfs.js';
import { openPdf, closePdf } from './pdf-engine.js';

let current = null;

function escapeText(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}

async function close() {
  if (!current) return;
  const { handle, observer, container } = current;
  current = null;
  observer?.disconnect();
  container.innerHTML = '';
  container.hidden = true;
  if (handle) await closePdf(handle).catch(() => {});
}

async function renderOne(handle, pageNum, canvas, width) {
  const page = await handle.doc.getPage(pageNum);
  const base = page.getViewport({ scale: 1 });
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const viewport = page.getViewport({ scale: (width / base.width) * ratio });
  canvas.width = Math.ceil(viewport.width);
  canvas.height = Math.ceil(viewport.height);
  await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
}

/**
 * PDF 하나를 container 안에 엽니다.
 * @param {object} file - pdfs.json 항목.
 * @param {HTMLElement} container - 뷰어를 넣을 자리.
 */
async function open(file, container) {
  await close();
  container.hidden = false;
  container.innerHTML = `
    <div class="cpdf-bar">
      <strong class="cpdf-name">${escapeText(file.name)}</strong>
      <span class="cpdf-status">불러오는 중…</span>
      <button type="button" class="btn btn-secondary cpdf-close">닫기</button>
    </div>
    <div class="cpdf-pages" tabindex="0" aria-label="${escapeText(file.name)} 쪽 목록"></div>`;
  const status = container.querySelector('.cpdf-status');
  const pagesEl = container.querySelector('.cpdf-pages');
  container.querySelector('.cpdf-close').addEventListener('click', () => close());
  const token = {};
  current = { container, token };
  container.scrollIntoView({ behavior: 'smooth', block: 'start' });

  let handle;
  try {
    const src = isBookFile(file)
      ? await driveRangeSource(file, { onError: (e) => { status.textContent = e?.message || '일부 쪽을 받지 못했어요.'; } })
      : await fetchDrivePdf(file);
    handle = await openPdf(src);
  } catch (err) {
    if (current?.token === token) status.textContent = err?.message || 'PDF를 열지 못했어요.';
    return;
  }
  if (current?.token !== token) {
    closePdf(handle).catch(() => {});
    return;
  }
  current.handle = handle;
  status.textContent = `${handle.numPages}쪽${isBookFile(file) ? ' · 교재(보는 쪽만 받아요)' : ''}`;

  const width = Math.max(280, pagesEl.clientWidth - 2);
  const firstPage = await handle.doc.getPage(1);
  const vp = firstPage.getViewport({ scale: 1 });
  const placeholderHeight = Math.round((width * vp.height) / vp.width);

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const canvas = entry.target;
        observer.unobserve(canvas);
        renderOne(handle, Number(canvas.dataset.page), canvas, width)
          .then(() => canvas.classList.add('ready'))
          .catch(() => { canvas.replaceWith(Object.assign(document.createElement('p'), { className: 'cpdf-err', textContent: `${canvas.dataset.page}쪽을 그리지 못했어요.` })); });
      });
    },
    { root: null, rootMargin: '600px 0px' }
  );
  current.observer = observer;

  const frag = document.createDocumentFragment();
  for (let p = 1; p <= handle.numPages; p += 1) {
    const wrap = document.createElement('figure');
    wrap.className = 'cpdf-page';
    const canvas = document.createElement('canvas');
    canvas.dataset.page = String(p);
    canvas.style.aspectRatio = `${vp.width} / ${vp.height}`;
    canvas.style.minHeight = `${Math.min(placeholderHeight, 2000)}px`;
    const cap = document.createElement('figcaption');
    cap.textContent = `${p} / ${handle.numPages}`;
    wrap.append(canvas, cap);
    frag.append(wrap);
    observer.observe(canvas);
  }
  pagesEl.append(frag);
}

window.LRCoursePdf = { open, close };
