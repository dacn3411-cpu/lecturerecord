import { test } from 'node:test';
import assert from 'node:assert/strict';
import { bookRefsForPage, bookRefsForSlide, bookCheckLabels, loadBookNotes } from '../../docs/js/pdf-notes.js';
import { isBookFile, driveRangeSource } from '../../docs/js/drive-pdfs.js';
import { openPdf } from '../../docs/js/pdf-engine.js';

const book = {
  book_id: 'BOOK',
  refs: [
    { page: 359, printed_page: 341, slide: { pdf_id: 'Z~5', page: 3 }, checks: { spoken: true, slide: true, text: true } },
    { page: 232, printed_page: 214, slide: null, checks: { spoken: true, slide: false, text: false } },
    { page: 359, printed_page: 341, slide: null, checks: {} },
  ],
};

test('bookRefsForPage / bookRefsForSlide: 책 쪽·슬라이드 쪽으로 연결 항목 찾기', () => {
  assert.equal(bookRefsForPage(book, 359).length, 2);
  assert.equal(bookRefsForPage(book, 1).length, 0);
  assert.deepEqual(bookRefsForSlide(book, 'Z~5', 3).map((r) => r.printed_page), [341]);
  assert.equal(bookRefsForSlide(book, 'Z~5', 4).length, 0);
  assert.equal(bookRefsForSlide(book, '', 3).length, 0);
});

test('bookCheckLabels: 녹음·슬라이드·책 본문 근거 표시', () => {
  assert.deepEqual(bookCheckLabels(book.refs[0]), ['녹음', '슬라이드', '책 본문']);
  assert.deepEqual(bookCheckLabels(book.refs[1]), ['녹음']);
  assert.deepEqual(bookCheckLabels({}), []);
});

test('loadBookNotes: 연결이 없거나 id가 이상하면 null', async () => {
  const ok = async () => ({ ok: true, json: async () => book });
  assert.equal((await loadBookNotes('74a0bffcc929', ok)).book_id, 'BOOK');
  assert.equal(await loadBookNotes('../x', ok), null);
  assert.equal(await loadBookNotes('74a0bffcc929', async () => ({ ok: true, json: async () => ({ book_id: 'B', refs: [] }) })), null);
  assert.equal(await loadBookNotes('74a0bffcc929', async () => ({ ok: false })), null);
});

test('isBookFile: 큰 PDF·kind=book 만 교재, zip 안 PDF는 아님', () => {
  assert.equal(isBookFile({ id: 'b', kind: 'book' }), true);
  assert.equal(isBookFile({ id: 'b', size: 176748502 }), true);
  assert.equal(isBookFile({ id: 's', size: 900000 }), false);
  assert.equal(isBookFile({ id: 'z~1', zip_id: 'z', size: 90 * 1024 * 1024 }), false);
});

function rangeFetch(bytes, status = 206) {
  const calls = [];
  const impl = async (url, opts) => {
    const m = /bytes=(\d+)-(\d+)/.exec(opts?.headers?.Range || '');
    calls.push(m ? [Number(m[1]), Number(m[2])] : null);
    const slice = m ? bytes.slice(Number(m[1]), Number(m[2]) + 1) : bytes;
    return { status, ok: status < 300, arrayBuffer: async () => slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength) };
  };
  return { impl, calls };
}

test('driveRangeSource: 처음 1KB로 확인한 뒤 요청한 구간만 받기', async () => {
  const bytes = new Uint8Array(5000);
  bytes.set([0x25, 0x50, 0x44, 0x46, 0x2d], 0);
  bytes[3000] = 7;
  const { impl, calls } = rangeFetch(bytes);
  const src = await driveRangeSource({ id: 'BOOK', size: 5000 }, { fetchImpl: impl });
  assert.equal(src.rangeLength, 5000);
  assert.deepEqual(calls, [[0, 1023]]);
  const chunk = await src.requestRange(3000, 3010);
  assert.equal(chunk.length, 10);
  assert.equal(chunk[0], 7);
  assert.deepEqual(calls[1], [3000, 3009]);
});

test('driveRangeSource: 부분 받기를 지원하지 않거나 PDF가 아니면 오류', async () => {
  const pdf = new Uint8Array(2000);
  pdf.set([0x25, 0x50, 0x44, 0x46], 0);
  await assert.rejects(driveRangeSource({ id: 'B', size: 2000 }, { fetchImpl: rangeFetch(pdf, 200).impl }), /필요한 부분/);
  await assert.rejects(driveRangeSource({ id: 'B', size: 2000 }, { fetchImpl: rangeFetch(new Uint8Array(2000)).impl }), /PDF 대신/);
  await assert.rejects(driveRangeSource({ id: 'B' }, { fetchImpl: rangeFetch(pdf).impl }), /크기 정보/);
});

test('openPdf: Range 소스면 PDF.js 에 range transport 로 넘김', async () => {
  let params = null;
  class FakeTransport {
    constructor(length) {
      this.length = length;
      this.got = [];
    }
    onDataRange(begin, chunk) {
      this.got.push([begin, chunk.length]);
    }
  }
  const pdfjsLib = {
    PDFDataRangeTransport: FakeTransport,
    getDocument(p) {
      params = p;
      return { promise: Promise.resolve({ numPages: 544, fingerprints: ['f'] }) };
    },
  };
  const src = { rangeLength: 176748502, requestRange: async (b, e) => new Uint8Array(e - b) };
  const handle = await openPdf(src, { pdfjsLib });
  assert.equal(handle.numPages, 544);
  assert.equal(params.length, 176748502);
  assert.equal(params.disableAutoFetch, true);
  assert.ok(params.range instanceof FakeTransport);
  params.range.requestDataRange(100, 200);
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(params.range.got, [[100, 100]]);
});
