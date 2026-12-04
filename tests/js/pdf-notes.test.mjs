import { test } from 'node:test';
import assert from 'node:assert/strict';
import { setDriveProxyUrl } from '../../docs/js/drive-pdfs.js';
import { squashText, pointsForPage, notedPages, timestampToSeconds, audioUrlFor, findQuoteBoxes, loadPdfNotes, audioDriveIdForLecture } from '../../docs/js/pdf-notes.js';
import { parseZipDirectory, extractZipEntry, fetchDrivePdf } from '../../docs/js/drive-pdfs.js';
import { deflateRawSync } from 'node:zlib';

const notes = {
  pdf_id: 'Z~1',
  audio_drive_id: 'AUD',
  pages: [
    { page: 3, points: [{ quote: '구강기', said: 'a', timestamp: '12:34', exam: false }] },
    { page: 5, points: [{ quote: 'VFSS', said: 'b', timestamp: '1:02:10', exam: true }, { quote: 'x', said: 'c', timestamp: '', exam: false }] },
    { page: 7, points: [] },
  ],
};

test('squashText ignores spacing and punctuation', () => {
  assert.equal(squashText(' 구강 기 (Oral Phase) '), '구강기oralphase');
  assert.equal(squashText(null), '');
});

test('pointsForPage / notedPages', () => {
  assert.equal(pointsForPage(notes, 5).length, 2);
  assert.deepEqual(pointsForPage(notes, 4), []);
  assert.deepEqual(notedPages(notes), [
    { page: 3, count: 1, exam: false },
    { page: 5, count: 2, exam: true },
  ]);
  assert.deepEqual(notedPages(null), []);
});

test('timestampToSeconds and audio url', () => {
  assert.equal(timestampToSeconds('12:34'), 754);
  assert.equal(timestampToSeconds('1:02:10'), 3730);
  assert.equal(timestampToSeconds('약 10분'), null);
  assert.equal(timestampToSeconds(''), null);
  setDriveProxyUrl('');
  assert.match(audioUrlFor(notes), /id=AUD&/);
  assert.equal(audioUrlFor({}), '');
});

test('findQuoteBoxes matches across items and spacing', () => {
  const items = [
    { str: '삼킴의 단계', x: 0.1, y: 0.1, w: 0.3, h: 0.05 },
    { str: '구강 준비기와', x: 0.1, y: 0.2, w: 0.3, h: 0.05 },
    { str: '구강기 (Oral', x: 0.1, y: 0.3, w: 0.3, h: 0.05 },
    { str: 'Phase)', x: 0.4, y: 0.3, w: 0.1, h: 0.05 },
  ];
  assert.equal(findQuoteBoxes(items, '구강기(Oral Phase)').length, 2);
  assert.equal(findQuoteBoxes(items, '삼킴의 단계').length, 1);
  // 뒤쪽이 슬라이드에 없으면 앞부분으로라도 찾음
  assert.equal(findQuoteBoxes(items, '구강 준비기와 저작 운동')[0].y, 0.2);
  assert.deepEqual(findQuoteBoxes(items, '전혀 없는 말'), []);
  assert.deepEqual(findQuoteBoxes([], 'x'), []);
});

test('loadPdfNotes validates id and handles missing files', async () => {
  const ok = async () => ({ ok: true, json: async () => notes });
  const missing = async () => ({ ok: false, status: 404 });
  assert.equal((await loadPdfNotes('1f0feafd1972', ok)).pdf_id, 'Z~1');
  assert.equal(await loadPdfNotes('1f0feafd1972', missing), null);
  assert.equal(await loadPdfNotes('../x', ok), null);
});

function makeZip(files) {
  // files: [{ name, data(Uint8Array), method }]
  const enc = new TextEncoder();
  const locals = [];
  const centrals = [];
  let offset = 0;
  for (const f of files) {
    const name = enc.encode(f.name);
    const body = f.method === 8 ? new Uint8Array(deflateRawSync(f.data)) : f.data;
    const lh = new Uint8Array(30 + name.length);
    const lv = new DataView(lh.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(8, f.method, true);
    lv.setUint32(18, body.length, true);
    lv.setUint32(22, f.data.length, true);
    lv.setUint16(26, name.length, true);
    lh.set(name, 30);
    const ch = new Uint8Array(46 + name.length);
    const cv = new DataView(ch.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(10, f.method, true);
    cv.setUint32(20, body.length, true);
    cv.setUint32(24, f.data.length, true);
    cv.setUint16(28, name.length, true);
    cv.setUint32(42, offset, true);
    ch.set(name, 46);
    locals.push(lh, body);
    centrals.push(ch);
    offset += lh.length + body.length;
  }
  const cdSize = centrals.reduce((n, c) => n + c.length, 0);
  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(8, files.length, true);
  ev.setUint16(10, files.length, true);
  ev.setUint32(12, cdSize, true);
  ev.setUint32(16, offset, true);
  const parts = [...locals, ...centrals, eocd];
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let p = 0;
  for (const part of parts) {
    out.set(part, p);
    p += part.length;
  }
  return out;
}

test('zip: parse directory and extract stored + deflated PDFs', async () => {
  const pdfA = new TextEncoder().encode('%PDF-1.4 stored');
  const pdfB = new TextEncoder().encode('%PDF-1.7 ' + 'deflated '.repeat(50));
  const zip = makeZip([
    { name: '폴더/', data: new Uint8Array(0), method: 0 },
    { name: 'a.pdf', data: pdfA, method: 0 },
    { name: 'b.pdf', data: pdfB, method: 8 },
  ]);
  assert.equal(parseZipDirectory(zip).length, 3);
  assert.deepEqual(new Uint8Array(await extractZipEntry(zip, 1)), pdfA);
  assert.deepEqual(new Uint8Array(await extractZipEntry(zip, 2)), pdfB);
  await assert.rejects(extractZipEntry(zip, 9), /찾지 못했습니다/);
  assert.throws(() => parseZipDirectory(new Uint8Array(40)), /zip 파일이 아니거나/);

  let calls = 0;
  const fetchZip = async () => {
    calls += 1;
    return { ok: true, arrayBuffer: async () => zip.buffer.slice(0) };
  };
  const out = await fetchDrivePdf({ id: 'Z~2', zip_id: 'ZIP1', zip_index: 2 }, fetchZip);
  assert.deepEqual(new Uint8Array(out), pdfB);
  await fetchDrivePdf({ id: 'Z~1', zip_id: 'ZIP1', zip_index: 1 }, fetchZip);
  assert.equal(calls, 1, 'zip 은 한 번만 받음');
});

import { examPages, stepInPages, leadMarker, loadExamRanges } from '../../docs/js/pdf-notes.js';
import { loadDrivePdfIndex } from '../../docs/js/drive-pdfs.js';

test('examPages / stepInPages walk only exam pages', () => {
  const range = { start_page: 5, end_page: 9, excluded_pages: [7] };
  const pages = examPages(range, 30);
  assert.deepEqual(pages, [5, 6, 8, 9]);
  assert.deepEqual(examPages({ start_page: 28, end_page: 40 }, 30), [28, 29, 30]);
  assert.deepEqual(examPages(null, 30), []);
  assert.equal(stepInPages(pages, 6, 1), 8);
  assert.equal(stepInPages(pages, 8, -1), 6);
  assert.equal(stepInPages(pages, 1, 1), 5, '범위 앞에서 다음 → 범위 시작');
  assert.equal(stepInPages(pages, 20, -1), 9, '범위 뒤에서 이전 → 범위 끝');
  assert.equal(stepInPages(pages, 9, 1), null);
  assert.equal(stepInPages([], 3, 1), null);
});

test('leadMarker prefers the start statement with a timestamp', () => {
  const range = { markers: [
    { kind: 'end', timestamp: '40:00', said: '여기까지' },
    { kind: 'start', timestamp: '', said: '대충 여기부터' },
    { kind: 'start', timestamp: '12:00', said: '여기부터 기말' },
  ] };
  assert.equal(leadMarker(range).said, '여기부터 기말');
  assert.equal(leadMarker({}), null);
});

test('loadExamRanges returns {} when missing', async () => {
  assert.deepEqual(await loadExamRanges(async () => ({ ok: false })), {});
  assert.deepEqual(await loadExamRanges(async () => ({ ok: true, json: async () => ({ ranges: { P: { start_page: 2 } } }) })), { P: { start_page: 2 } });
});

test('loadDrivePdfIndex drops files the user excluded', async () => {
  const files = [{ id: 'a', name: '11. 치료적 관계형성.pdf' }, { id: 'b', name: '12. 정신작업치료사례.pdf' }];
  const out = await loadDrivePdfIndex('x', async () => ({ ok: true, json: async () => ({ files }) }));
  assert.deepEqual(out.map((f) => f.id), ['a']);
});

test('audioDriveIdForLecture finds the original recording by file name', () => {
  const processed = {
    a1: { name: '사례기반 16.m4a', recorded_date: '2026-12-03' },
    b2: { name: '신경계 3주차.m4a' },
  };
  const cases = [
    [{ source_file: 'recordings/2026-12-03_사례기반 16.m4a' }, 'a1'],
    [{ source_file: 'recordings/processed/신경계/2026-11-20_신경계3주차.m4a' }, 'b2'],
    [{ source_file: 'recordings/2026-12-01_없는 파일.m4a' }, ''],
    [{}, ''],
  ];
  for (const [lecture, expected] of cases) {
    assert.equal(audioDriveIdForLecture(lecture, processed), expected, lecture.source_file);
  }
  assert.equal(audioDriveIdForLecture(cases[0][0], null), '');
});
