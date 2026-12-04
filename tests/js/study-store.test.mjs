import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createStudyStore,
  exportStudyMarkdown,
  savePdf,
  getPdf,
  deletePdf,
} from '../../docs/js/study-store.js';

test('PDF CRUD: savePdf, getPdf, listPdfs, deletePdf', async () => {
  const store = createStudyStore();

  const saved1 = await store.savePdf({ id: 'pdf-1', name: 'slides1.pdf', size: 1024, numPages: 12 });
  assert.equal(saved1.id, 'pdf-1');
  assert.ok(saved1.updatedAt);

  const saved2 = await store.savePdf({ name: 'slides2.pdf', size: 2048, numPages: 24 });
  assert.ok(saved2.id.startsWith('pdf_'));

  const fetched = await store.getPdf('pdf-1');
  assert.equal(fetched?.name, 'slides1.pdf');
  assert.equal(await store.getPdf('non-existent'), null);

  const list = await store.listPdfs();
  assert.equal(list.length, 2);

  await store.deletePdf('pdf-1');
  assert.equal(await store.getPdf('pdf-1'), null);
  assert.equal((await store.listPdfs()).length, 1);
});

test('Transcript cache: cacheTranscript and getCachedTranscript', async () => {
  const store = createStudyStore();
  const path = 'transcripts/삼킴재활/2026-12-02_강의.md';

  assert.equal(await store.getCachedTranscript(path), null);
  await store.cacheTranscript(path, '# 전사본\n[00:05] 안녕하세요');
  assert.equal(await store.getCachedTranscript(path), '# 전사본\n[00:05] 안녕하세요');
});

test('Notes CRUD: saveNote, getNotesForLecture, deleteNote', async () => {
  const store = createStudyStore();

  const n1 = await store.saveNote({ lectureId: 'lec-1', pageNumber: 3, timestamp: '04:10', content: '중요 개념' });
  await store.saveNote({ lectureId: 'lec-2', pageNumber: 1, content: '다른 강의' });
  const n3 = await store.saveNote({ lectureId: 'lec-1', pageNumber: 5, content: '시험 출제' });

  const lec1Notes = await store.getNotesForLecture('lec-1');
  assert.equal(lec1Notes.length, 2);
  assert.deepEqual(lec1Notes.map((n) => n.id), [n1.id, n3.id]);

  await store.deleteNote(n1.id);
  const afterDelete = await store.getNotesForLecture('lec-1');
  assert.equal(afterDelete.length, 1);
  assert.equal(afterDelete[0].id, n3.id);
});

test('Bookmarks CRUD: saveBookmark, getBookmarksForLecture, deleteBookmark', async () => {
  const store = createStudyStore();

  const b1 = await store.saveBookmark({ lectureId: 'lec-1', pageNumber: 2, timestamp: '01:20', label: '핵심 슬라이드' });
  await store.saveBookmark({ lectureId: 'lec-2', pageNumber: 7, label: '다른 강의' });

  const lec1Bms = await store.getBookmarksForLecture('lec-1');
  assert.equal(lec1Bms.length, 1);
  assert.equal(lec1Bms[0].label, '핵심 슬라이드');

  await store.deleteBookmark(b1.id);
  assert.deepEqual(await store.getBookmarksForLecture('lec-1'), []);
});

test('Flashcard progress: getFlashcardProgress and saveFlashcardProgress', async () => {
  const store = createStudyStore();
  assert.deepEqual(await store.getFlashcardProgress('lec-1'), {});

  const progress = {
    'card-1': { known: true, reviews: 2, lastReviewedAt: '2026-12-02T00:00:00Z' },
  };
  await store.saveFlashcardProgress('lec-1', progress);
  assert.deepEqual(await store.getFlashcardProgress('lec-1'), progress);
});

test('exportStudyMarkdown formats lecture header, bookmarks, and notes', () => {
  const md = exportStudyMarkdown(
    { id: 'lec-1', title: '삼킴재활 11주차', course: '삼킴재활', date: '2026-12-02' },
    [{ pageNumber: 4, timestamp: '12:30', content: '연하반사 기전 정리' }],
    [{ pageNumber: 4, timestamp: '12:00', label: '시험 강조' }]
  );

  assert.ok(md.includes('# 2026-12-02 | [삼킴재활] 삼킴재활 11주차'));
  assert.ok(md.includes('## 북마크'));
  assert.ok(md.includes('- p.4 [12:00] 시험 강조'));
  assert.ok(md.includes('## 내 필기'));
  assert.ok(md.includes('### p.4 [12:30]'));
  assert.ok(md.includes('연하반사 기전 정리'));

  const emptyMd = exportStudyMarkdown(null, [], []);
  assert.ok(emptyMd.includes('등록된 북마크 없음'));
  assert.ok(emptyMd.includes('작성된 필기 없음'));
});

test('gracefully falls back to in-memory store when indexedDB.open throws', async () => {
  const brokenIdb = {
    open() {
      throw new Error('SecurityError: IndexedDB disabled');
    },
  };
  const store = createStudyStore({ indexedDB: brokenIdb });
  const saved = await store.saveNote({ lectureId: 'lec-fallback', content: 'works in memory' });
  const notes = await store.getNotesForLecture('lec-fallback');
  assert.equal(notes.length, 1);
  assert.equal(notes[0].id, saved.id);
});

test('top-level default store exports work', async () => {
  const rec = await savePdf({ id: 'top-pdf', name: 'top.pdf' });
  assert.equal((await getPdf(rec.id))?.name, 'top.pdf');
  await deletePdf(rec.id);
  assert.equal(await getPdf(rec.id), null);
});

test('does not silently fall back to memory on DataCloneError or QuotaExceededError (no split-brain)', async () => {
  function createMockIdb({ putError = null, abortError = null } = {}) {
    const dbData = new Map();
    const mockDb = {
      objectStoreNames: { contains: () => true },
      transaction() {
        const tx = {
          oncomplete: null,
          onabort: null,
          onerror: null,
          error: abortError,
          objectStore() {
            return {
              put(item) {
                if (putError) throw putError;
                const req = { onsuccess: null, onerror: null, result: item.id };
                queueMicrotask(() => {
                  if (abortError) {
                    req.onsuccess?.();
                    tx.onabort?.();
                  } else {
                    dbData.set(item.id, item);
                    req.onsuccess?.();
                    tx.oncomplete?.();
                  }
                });
                return req;
              },
              getAll() {
                const req = { onsuccess: null, onerror: null, result: Array.from(dbData.values()) };
                queueMicrotask(() => {
                  req.onsuccess?.();
                  tx.oncomplete?.();
                });
                return req;
              },
            };
          },
        };
        return tx;
      },
    };
    return {
      open() {
        const req = { onupgradeneeded: null, onsuccess: null, onerror: null, onblocked: null, result: mockDb };
        queueMicrotask(() => req.onsuccess?.());
        return req;
      },
    };
  }

  const dataCloneErr = Object.assign(new Error('Cannot clone'), { name: 'DataCloneError' });
  const store1 = createStudyStore({ indexedDB: createMockIdb({ putError: dataCloneErr }) });
  await assert.rejects(() => store1.savePdf({ id: 'p1', name: 'bad.pdf' }), { name: 'DataCloneError' });
  assert.deepEqual(await store1.listPdfs(), []);

  const quotaErr = Object.assign(new Error('Quota exceeded'), { name: 'QuotaExceededError' });
  const store2 = createStudyStore({ indexedDB: createMockIdb({ abortError: quotaErr }) });
  await assert.rejects(() => store2.savePdf({ id: 'p2', name: 'huge.pdf' }), { name: 'QuotaExceededError' });
  assert.deepEqual(await store2.listPdfs(), []);
});
