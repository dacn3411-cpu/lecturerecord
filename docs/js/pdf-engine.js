/**
 * @fileoverview Client-side PDF.js engine wrapper for opening local PDFs, rendering pages
 * to `<canvas>`, extracting per-page text, and closing document handles.
 * Lazy-loads vendored `pdf.min.mjs` and configures its worker. Zero DOM creation.
 */

let pdfjsPromise = null;

/**
 * Lazy-load the vendored PDF.js library and configure its worker URL.
 *
 * @returns {Promise<object>} Loaded `pdfjsLib` module.
 */
async function loadPdfJs() {
  if (!pdfjsPromise) {
    pdfjsPromise = import('../vendor/pdfjs/pdf.min.mjs')
      .then((mod) => {
        if (mod?.GlobalWorkerOptions) {
          mod.GlobalWorkerOptions.workerSrc = new URL(
            '../vendor/pdfjs/pdf.worker.min.mjs',
            import.meta.url
          ).href;
        }
        return mod;
      })
      .catch((err) => {
        pdfjsPromise = null;
        throw err;
      });
  }
  return pdfjsPromise;
}

/**
 * Normalize a `File`, `Blob`, `ArrayBuffer`, or `Uint8Array` into a `Uint8Array`
 * suitable for `pdfjsLib.getDocument({ data })`.
 *
 * @param {File | Blob | ArrayBuffer | Uint8Array | string} fileOrBuffer - Input PDF source.
 * @returns {Promise<{ data?: Uint8Array, url?: string }>} Document source parameters.
 */
async function toDocumentSource(fileOrBuffer) {
  if (!fileOrBuffer) {
    throw new Error('PDF input is required');
  }
  if (typeof fileOrBuffer === 'string') {
    return { url: fileOrBuffer };
  }
  if (Number.isInteger(fileOrBuffer.rangeLength) && typeof fileOrBuffer.requestRange === 'function') {
    return { rangeSource: fileOrBuffer };
  }
  if (fileOrBuffer instanceof Uint8Array) {
    return { data: fileOrBuffer.slice(0) };
  }
  if (fileOrBuffer instanceof ArrayBuffer) {
    return { data: new Uint8Array(fileOrBuffer.slice(0)) };
  }
  if (typeof fileOrBuffer.arrayBuffer === 'function') {
    const buf = await fileOrBuffer.arrayBuffer();
    return { data: new Uint8Array(buf.slice(0)) };
  }
  if (fileOrBuffer.data instanceof Uint8Array || fileOrBuffer.data instanceof ArrayBuffer) {
    return {
      data: fileOrBuffer.data instanceof Uint8Array
        ? fileOrBuffer.data.slice(0)
        : new Uint8Array(fileOrBuffer.data.slice(0)),
    };
  }
  throw new Error('Unsupported PDF input type');
}

/**
 * 큰 PDF(교재)를 통째로 받지 않고, 화면에 필요한 부분만 Range 요청으로 받도록 PDF.js 에 넘길 설정.
 *
 * @param {object} pdfjs - PDF.js module.
 * @param {{ rangeLength: number, requestRange: (begin: number, end: number) => Promise<Uint8Array> }} src
 * @returns {object} getDocument parameters.
 */
function rangeDocumentParams(pdfjs, src) {
  const transport = new pdfjs.PDFDataRangeTransport(src.rangeLength, null);
  transport.requestDataRange = (begin, end) => {
    src
      .requestRange(begin, end)
      .then((chunk) => transport.onDataRange(begin, chunk))
      .catch((err) => {
        if (typeof src.onError === 'function') src.onError(err);
      });
  };
  return {
    range: transport,
    length: src.rangeLength,
    rangeChunkSize: 256 * 1024,
    disableAutoFetch: true,
    disableStream: true,
  };
}

/**
 * Open a PDF from a local `File`, `Blob`, `ArrayBuffer`, `Uint8Array`, or URL.
 *
 * @param {File | Blob | ArrayBuffer | Uint8Array | string} fileOrBuffer - PDF source.
 * @param {object} [options] - Optional settings.
 * @param {object} [options.pdfjsLib] - Optional injected PDF.js module (for testing).
 * @returns {Promise<{ doc: object, numPages: number, fingerprint: string }>} Opened PDF handle.
 */
export async function openPdf(fileOrBuffer, options = {}) {
  const source = await toDocumentSource(fileOrBuffer);
  const pdfjs = options?.pdfjsLib || (await loadPdfJs());
  const loadingTask = pdfjs.getDocument(source.rangeSource ? rangeDocumentParams(pdfjs, source.rangeSource) : source);
  const doc = await loadingTask.promise;

  const numPages = Number(doc?.numPages) || 0;
  const fingerprint = Array.isArray(doc?.fingerprints) && doc.fingerprints[0]
    ? String(doc.fingerprints[0])
    : String(doc?.fingerprint || '');

  return { doc, numPages, fingerprint };
}

/**
 * Render a single PDF page onto a provided `<canvas>` element.
 *
 * @param {{ doc: object, numPages: number }} handle - Opened PDF handle from `openPdf`.
 * @param {number} pageNum - 1-based page number to render.
 * @param {HTMLCanvasElement | object} canvas - Target canvas with `getContext('2d')`.
 * @param {number} [scale=1.5] - Render zoom scale factor.
 * @returns {Promise<{ width: number, height: number }>} Rendered canvas pixel dimensions.
 */
export async function renderPage(handle, pageNum, canvas, scale = 1.5) {
  if (!handle?.doc) {
    throw new Error('Invalid PDF handle');
  }
  const numPages = Number(handle.numPages) || Number(handle.doc.numPages) || 0;
  if (!Number.isInteger(pageNum) || pageNum < 1 || pageNum > numPages) {
    throw new RangeError(`Page number ${pageNum} out of range (1..${numPages})`);
  }
  if (!canvas || typeof canvas.getContext !== 'function') {
    throw new Error('Valid canvas element is required');
  }

  const safeScale = Number.isFinite(scale) && scale > 0 ? scale : 1.5;
  const page = await handle.doc.getPage(pageNum);
  const viewport = page.getViewport({ scale: safeScale });
  const width = Math.ceil(viewport.width);
  const height = Math.ceil(viewport.height);

  canvas.width = width;
  canvas.height = height;

  const canvasContext = canvas.getContext('2d');
  await page.render({ canvasContext, viewport }).promise;

  return { width, height };
}

/**
 * Extract normalized plain text for every page in the opened PDF.
 *
 * @param {{ doc: object, numPages: number }} handle - Opened PDF handle from `openPdf`.
 * @param {(currentPage: number, totalPages: number) => void} [onProgress] - Optional progress callback.
 * @returns {Promise<Array<string>>} Array of page text strings (0-indexed; index 0 is page 1).
 */
export async function extractAllPagesText(handle, onProgress) {
  if (!handle?.doc) {
    throw new Error('Invalid PDF handle');
  }
  const total = Number(handle.numPages) || Number(handle.doc.numPages) || 0;
  /** @type {Array<string>} */
  const pages = [];

  for (let pageNum = 1; pageNum <= total; pageNum += 1) {
    const page = await handle.doc.getPage(pageNum);
    const content = await page.getTextContent();
    const items = Array.isArray(content?.items) ? content.items : [];
    const text = items
      .map((item) => (typeof item?.str === 'string' ? item.str : ''))
      .join(' ')
      .replace(/\s+/g, ' ')
      .trim();
    pages.push(text);
    if (typeof onProgress === 'function') {
      onProgress(pageNum, total);
    }
  }

  return pages;
}

/**
 * 한 페이지의 글자 덩어리 위치를 돌려줍니다 (형광펜 표시용). 좌표는 페이지 크기 대비 비율(0~1)입니다.
 *
 * @param {{ doc: object }} handle - Opened PDF handle.
 * @param {number} pageNum - 1-based page number.
 * @returns {Promise<Array<{ str: string, x: number, y: number, w: number, h: number }>>}
 */
export async function getPageTextBoxes(handle, pageNum) {
  if (!handle?.doc) return [];
  const pdfjs = await loadPdfJs();
  const page = await handle.doc.getPage(pageNum);
  const viewport = page.getViewport({ scale: 1 });
  const content = await page.getTextContent();
  const out = [];
  for (const item of content?.items || []) {
    if (typeof item?.str !== 'string' || !item.str.trim() || !Array.isArray(item.transform)) continue;
    const tx = pdfjs.Util.transform(viewport.transform, item.transform);
    const h = Math.hypot(tx[2], tx[3]) || Number(item.height) || 0;
    const w = Number(item.width) || 0;
    if (!h || !w) continue;
    out.push({
      str: item.str,
      x: tx[4] / viewport.width,
      y: (tx[5] - h) / viewport.height,
      w: w / viewport.width,
      h: (h * 1.15) / viewport.height,
    });
  }
  return out;
}

/**
 * Close and release resources associated with an opened PDF handle.
 *
 * @param {{ doc?: { destroy?: () => Promise<void> | void } } | null | undefined} handle - PDF handle.
 * @returns {Promise<void>}
 */
export async function closePdf(handle) {
  if (handle?.doc && typeof handle.doc.destroy === 'function') {
    await handle.doc.destroy();
  }
}
