import test from 'node:test';
import assert from 'node:assert/strict';
import { loadLecturesIndex, loadTranscript, loadNote } from '../../docs/js/data-loader.js';
import { createStudyStore } from '../../docs/js/study-store.js';

test('loadLecturesIndex fetches with cache-buster, normalizes, and caches in store', async () => {
  const store = createStudyStore();
  let requestedUrl = '';
  const fetchImpl = async (url) => {
    requestedUrl = url;
    return {
      ok: true,
      status: 200,
      async json() {
        return {
          lectures: [{ id: 'l1', title: '1강' }],
          tasks: [{ id: 't1' }],
          processed_drive_ids: { d1: { name: '1강.m4a', done: true, sha: 'x' }, bad: null },
        };
      },
    };
  };

  const result = await loadLecturesIndex({ url: 'data/lectures.json', fetchImpl, store });
  assert.match(requestedUrl, /^data\/lectures\.json\?t=\d+$/);
  assert.equal(result.lectures.length, 1);
  assert.equal(result.tasks.length, 1);
  assert.deepEqual(result.processed_drive_ids, { d1: { name: '1강.m4a' } });

  const cached = await store.getCachedTranscript('__lectures_index__');
  assert.ok(cached);
  assert.equal(JSON.parse(cached).lectures[0].id, 'l1');
});

test('loadLecturesIndex falls back to cached copy on network failure', async () => {
  const store = createStudyStore();
  await store.cacheTranscript(
    '__lectures_index__',
    JSON.stringify({ lectures: [{ id: 'cached-1' }], tasks: [] })
  );

  const fetchImpl = async () => {
    throw new Error('Network offline');
  };

  const result = await loadLecturesIndex({ fetchImpl, store });
  assert.deepEqual(result, { lectures: [{ id: 'cached-1' }], tasks: [], processed_drive_ids: {} });
});

test('loadLecturesIndex throws when network fails and no cache exists', async () => {
  const store = createStudyStore();
  const fetchImpl = async () => ({ ok: false, status: 503 });

  await assert.rejects(() => loadLecturesIndex({ fetchImpl, store }), /HTTP 503/);
});

test('loadTranscript returns missing when transcript_path is empty or missing', async () => {
  assert.deepEqual(await loadTranscript(null), {
    status: 'missing',
    text: '',
    parsed: null,
    source: 'none',
  });
  assert.deepEqual(await loadTranscript({ transcript_path: '   ' }), {
    status: 'missing',
    text: '',
    parsed: null,
    source: 'none',
  });
});

test('loadTranscript returns cached copy unless forceRefresh is true', async () => {
  const store = createStudyStore();
  const path = 'transcripts/삼킴재활/2026-12-02_강의.md';
  await store.cacheTranscript(path, '# 2026-12-02 | [삼킴재활] 강의\n[00:10] 캐시 내용');

  let fetchCalled = false;
  const fetchImpl = async () => {
    fetchCalled = true;
    return {
      ok: true,
      status: 200,
      async text() {
        return '# 2026-12-02 | [삼킴재활] 강의\n[00:10] 새 내용';
      },
    };
  };

  const fromCache = await loadTranscript({ transcript_path: path }, { fetchImpl }, store);
  assert.equal(fetchCalled, false);
  assert.equal(fromCache.status, 'ok');
  assert.equal(fromCache.source, 'cache');
  assert.equal(fromCache.parsed.segments[0].text, '캐시 내용');

  const refreshed = await loadTranscript(
    { transcript_path: path },
    { fetchImpl, forceRefresh: true },
    store
  );
  assert.equal(fetchCalled, true);
  assert.equal(refreshed.status, 'ok');
  assert.equal(refreshed.source, 'raw');
  assert.equal(refreshed.parsed.segments[0].text, '새 내용');
});

test('loadTranscript falls through local -> raw -> api tiers and caches on success', async () => {
  const store = createStudyStore();
  const path = 'transcripts/과목/강의.md';
  const calls = [];

  const fetchImpl = async (url, init) => {
    calls.push({ url, headers: init?.headers || {} });
    if (url.startsWith('../')) {
      return { ok: false, status: 404 };
    }
    if (url.startsWith('https://raw.githubusercontent.com/')) {
      return { ok: false, status: 404 };
    }
    return {
      ok: true,
      status: 200,
      async text() {
        return '[01:00] API 성공';
      },
    };
  };

  const res = await loadTranscript(
    { transcript_path: path },
    { isLocal: true, token: 'tok_123', fetchImpl },
    store
  );

  assert.equal(calls.length, 3);
  assert.equal(res.status, 'ok');
  assert.equal(res.source, 'api');
  assert.equal(res.parsed.segments[0].text, 'API 성공');
  assert.equal(await store.getCachedTranscript(path), '[01:00] API 성공');
});

test('loadTranscript distinguishes all-404 missing from network/HTTP error', async () => {
  const lecture = { transcript_path: 'transcripts/a/b.md' };

  const missingRes = await loadTranscript(lecture, {
    fetchImpl: async () => ({ ok: false, status: 404 }),
  });
  assert.equal(missingRes.status, 'missing');
  assert.equal(missingRes.parsed, null);

  const errorRes = await loadTranscript(lecture, {
    fetchImpl: async () => ({ ok: false, status: 500 }),
  });
  assert.equal(errorRes.status, 'error');
  assert.match(errorRes.error, /HTTP 500/);
});

test('loadNote resolves note_path with cache and 3-tier fallback', async () => {
  const store = createStudyStore();
  assert.deepEqual(await loadNote({}), { status: 'missing', text: '', source: 'none' });

  const notePath = 'notes/삼킴재활/2026-12-02_강의.md';
  const res = await loadNote(
    { note_path: notePath },
    {
      isLocal: true,
      fetchImpl: async (url) => ({
        ok: url.startsWith('../'),
        status: url.startsWith('../') ? 200 : 404,
        async text() {
          return '# 요약 노트';
        },
      }),
    },
    store
  );

  assert.equal(res.status, 'ok');
  assert.equal(res.source, 'local');
  assert.equal(res.text, '# 요약 노트');
  assert.equal(await store.getCachedTranscript(notePath), '# 요약 노트');
});
