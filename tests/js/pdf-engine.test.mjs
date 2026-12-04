import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {
  openPdf,
  renderPage,
  extractAllPagesText,
  closePdf,
} from '../../docs/js/pdf-engine.js';

function createMockPdfjs(pagesData = [['Hello', 'World'], ['삼킴재활', '11주차']]) {
  let destroyed = false;
  const mockDoc = {
    numPages: pagesData.length,
    fingerprints: ['fp-abc-123'],
    async getPage(pageNum) {
      const items = pagesData[pageNum - 1].map((str) => ({ str }));
      return {
        getViewport({ scale }) {
          return { width: 600 * scale, height: 800 * scale, scale };
        },
        render({ canvasContext, viewport }) {
          return {
            promise: Promise.resolve({ canvasContext, viewport }),
          };
        },
        async getTextContent() {
          return { items };
        },
      };
    },
    async destroy() {
      destroyed = true;
    },
    get _destroyed() {
      return destroyed;
    },
  };

  return {
    getDocument(src) {
      return {
        src,
        promise: Promise.resolve(mockDoc),
      };
    },
  };
}

test('vendored pdfjs-dist@6.5.438 files exist in docs/vendor/pdfjs/', async () => {
  const vendorDir = path.resolve('docs/vendor/pdfjs');
  const files = await fs.readdir(vendorDir);
  assert.ok(files.includes('pdf.min.mjs'));
  assert.ok(files.includes('pdf.worker.min.mjs'));
  assert.ok(files.includes('LICENSE'));
});

test('openPdf supports Uint8Array, ArrayBuffer, and File/Blob-like inputs', async () => {
  const pdfjsLib = createMockPdfjs();

  const h1 = await openPdf(new Uint8Array([1, 2, 3]), { pdfjsLib });
  assert.equal(h1.numPages, 2);
  assert.equal(h1.fingerprint, 'fp-abc-123');

  const buf = new Uint8Array([4, 5, 6]).buffer;
  const h2 = await openPdf(buf, { pdfjsLib });
  assert.equal(h2.numPages, 2);

  const blobLike = {
    async arrayBuffer() {
      return new Uint8Array([7, 8, 9]).buffer;
    },
  };
  const h3 = await openPdf(blobLike, { pdfjsLib });
  assert.equal(h3.numPages, 2);

  await assert.rejects(() => openPdf(null, { pdfjsLib }), /PDF input is required/);
});

test('openPdf clones input buffer so worker transfer does not detach caller ArrayBuffer', async () => {
  const callerBuf = new Uint8Array([10, 20, 30, 40]).buffer;
  const callerView = new Uint8Array([50, 60, 70, 80]);

  const transferringPdfjs = {
    getDocument(src) {
      // Simulate PDF.js worker transferring/detaching src.data.buffer via structuredClone transfer
      structuredClone(src.data, { transfer: [src.data.buffer] });
      return createMockPdfjs().getDocument(src);
    },
  };

  await openPdf(callerBuf, { pdfjsLib: transferringPdfjs });
  assert.equal(callerBuf.byteLength, 4, 'caller ArrayBuffer must not be detached');
  assert.deepEqual(Array.from(new Uint8Array(callerBuf)), [10, 20, 30, 40]);

  await openPdf(callerView, { pdfjsLib: transferringPdfjs });
  assert.equal(callerView.buffer.byteLength, 4, 'caller Uint8Array buffer must not be detached');
  assert.deepEqual(Array.from(callerView), [50, 60, 70, 80]);
});

test('renderPage resizes canvas and validates page range', async () => {
  const pdfjsLib = createMockPdfjs();
  const handle = await openPdf(new Uint8Array([1]), { pdfjsLib });

  const mockCtx = { tag: '2d-ctx' };
  const canvas = {
    width: 0,
    height: 0,
    getContext(type) {
      return type === '2d' ? mockCtx : null;
    },
  };

  const dims = await renderPage(handle, 1, canvas, 2);
  assert.deepEqual(dims, { width: 1200, height: 1600 });
  assert.equal(canvas.width, 1200);
  assert.equal(canvas.height, 1600);

  await assert.rejects(() => renderPage(handle, 0, canvas), RangeError);
  await assert.rejects(() => renderPage(handle, 3, canvas), RangeError);
});

test('extractAllPagesText extracts normalized text per page and reports progress', async () => {
  const pdfjsLib = createMockPdfjs([
    ['  구강기  ', '인두기\n\n삼킴'],
    ['연하반사', '   기전   '],
  ]);
  const handle = await openPdf(new Uint8Array([1]), { pdfjsLib });

  const progress = [];
  const texts = await extractAllPagesText(handle, (cur, total) => {
    progress.push([cur, total]);
  });

  assert.deepEqual(texts, ['구강기 인두기 삼킴', '연하반사 기전']);
  assert.deepEqual(progress, [
    [1, 2],
    [2, 2],
  ]);
});

test('closePdf destroys document handle safely', async () => {
  const pdfjsLib = createMockPdfjs();
  const handle = await openPdf(new Uint8Array([1]), { pdfjsLib });
  assert.equal(handle.doc._destroyed, false);
  await closePdf(handle);
  assert.equal(handle.doc._destroyed, true);
  await closePdf(null);
});
