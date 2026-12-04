import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  handleRequest,
  isAllowedId,
  isReadablePath,
  makeSessionToken,
  verifySessionToken,
  calendarToken,
  resetAllowCache,
} from '../../worker/drive-proxy.js';

const PDF_ID = '1TestPdfIdAAAAAAAAAAAAAAAAAAAAAAA';
const AUDIO_ID = '1TestAudioIdBBBBBBBBBBBBBBBBBBBBBB';
const SITE = 'https://dacn3411-cpu.github.io';
const ENV = { GITHUB_TOKEN: 'ghp_test', SITE_PASSWORD: '강의노트-1234' };

/** 비공개 저장소(GitHub API)와 Drive 를 흉내 내는 fetch. */
function fakeFetch(calls = []) {
  return async (url, init = {}) => {
    const u = String(url);
    const headers = new Headers(init.headers || {});
    calls.push({ url: u, range: headers.get('Range') || '', auth: headers.get('Authorization') || '' });
    if (u.startsWith('https://api.github.com/repos/dacn3411-cpu/lecturerecord-data/contents/')) {
      const path = decodeURIComponent(u.split('/contents/')[1].split('?')[0]);
      const files = {
        'docs/data/pdfs.json': JSON.stringify({ files: [{ id: `${PDF_ID}~0`, zip_id: PDF_ID }] }),
        'docs/data/lectures.json': JSON.stringify({ processed_drive_ids: { [AUDIO_ID]: { name: 'ADL 1.m4a' } } }),
        'docs/calendar.ics': 'BEGIN:VCALENDAR\nEND:VCALENDAR\n',
        'transcripts/삼킴재활/2026-12-01_x.md': '# 전사본',
      };
      return files[path] != null ? new Response(files[path]) : new Response('Not Found', { status: 404 });
    }
    if (u.startsWith('https://drive.usercontent.google.com/')) {
      const range = headers.get('Range');
      return new Response('%PDF-1.4', {
        status: range ? 206 : 200,
        headers: range ? { 'Content-Range': 'bytes 0-7/100' } : {},
      });
    }
    return new Response('not found', { status: 404 });
  };
}

async function login(f = fakeFetch(), password = ENV.SITE_PASSWORD) {
  return handleRequest(
    new Request('https://w.example/login', {
      method: 'POST',
      headers: { Origin: SITE, 'Content-Type': 'application/json' },
      body: JSON.stringify({ password }),
    }),
    ENV,
    f
  );
}

test('isReadablePath: 데이터 폴더만 읽고 위로 올라가는 경로는 막음', () => {
  for (const [path, expected] of [
    ['docs/data/lectures.json', true],
    ['transcripts/삼킴재활/2026-12-01_x.md', true],
    ['notes/ADL/2026-11-01_x.md', true],
    ['docs/data/../../.github/workflows/x.yml', false],
    ['scripts/process_recordings.py', false],
    ['/etc/passwd', false],
    ['', false],
  ]) {
    assert.equal(isReadablePath(path), expected, path);
  }
});

test('로그인 토큰: 맞는 토큰만 통과, 만료·변조·비밀번호 변경 시 거절', async () => {
  const { token } = await makeSessionToken(ENV);
  assert.equal(await verifySessionToken(ENV, token), true);
  assert.equal(await verifySessionToken(ENV, `${token}x`), false);
  assert.equal(await verifySessionToken({ ...ENV, SITE_PASSWORD: '새비번' }, token), false);
  const old = await makeSessionToken(ENV, Date.now() - 31 * 86400 * 1000);
  assert.equal(await verifySessionToken(ENV, old.token), false);
  assert.equal(await verifySessionToken(ENV, ''), false);
});

test('POST /login: 비밀번호가 맞으면 토큰, 틀리면 401', async () => {
  const ok = await login();
  assert.equal(ok.status, 200);
  const body = await ok.json();
  assert.match(body.token, /^\d+\.[A-Za-z0-9_-]+$/);
  assert.equal(ok.headers.get('Access-Control-Allow-Origin'), SITE);
  const bad = await login(fakeFetch(), '틀림');
  assert.equal(bad.status, 401);
});

test('GET /repo: 로그인해야 비공개 데이터를 주고, 저장소 토큰은 서버에서만 씀', async () => {
  const calls = [];
  const f = fakeFetch(calls);
  const anon = await handleRequest(new Request('https://w.example/repo/docs/data/lectures.json', { headers: { Origin: SITE } }), ENV, f);
  assert.equal(anon.status, 401);
  const { token } = await (await login(f)).json();
  const path = encodeURI('transcripts/삼킴재활/2026-12-01_x.md');
  const ok = await handleRequest(
    new Request(`https://w.example/repo/${path}`, { headers: { Origin: SITE, Authorization: `Bearer ${token}` } }),
    ENV,
    f
  );
  assert.equal(ok.status, 200);
  assert.equal(await ok.text(), '# 전사본');
  assert.match(ok.headers.get('Content-Type'), /markdown/);
  assert.ok(calls.some((c) => c.auth === 'Bearer ghp_test'));
  const missing = await handleRequest(new Request(`https://w.example/repo/docs/data/none.json?s=${token}`, { headers: { Origin: SITE } }), ENV, f);
  assert.equal(missing.status, 404);
  const forbidden = await handleRequest(new Request(`https://w.example/repo/scripts/x.py?s=${token}`, { headers: { Origin: SITE } }), ENV, f);
  assert.equal(forbidden.status, 403);
});

test('캘린더: 비밀 주소만 열리고 주소는 로그인해야 알려 줌', async () => {
  const f = fakeFetch();
  const cal = await calendarToken(ENV);
  const ok = await handleRequest(new Request(`https://w.example/calendar/${cal}.ics`), ENV, f);
  assert.equal(ok.status, 200);
  assert.match(await ok.text(), /BEGIN:VCALENDAR/);
  const guess = await handleRequest(new Request('https://w.example/calendar/AAAAAAAAAAAAAAAAAAAAAAAA.ics'), ENV, f);
  assert.equal(guess.status, 404);
  const { token } = await (await login(f)).json();
  const urlResp = await handleRequest(new Request(`https://w.example/calendar-url?s=${token}`, { headers: { Origin: SITE } }), ENV, f);
  assert.equal((await urlResp.json()).url, `https://w.example/calendar/${cal}.ics`);
});

test('Drive 중계: 로그인 + 목록에 있는 파일만, Range 그대로', async () => {
  resetAllowCache();
  const calls = [];
  const f = fakeFetch(calls);
  for (const [id, expected] of [
    [PDF_ID, true],
    [AUDIO_ID, true],
    ['1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA', false],
    ['../etc/passwd', false],
  ]) {
    assert.equal(await isAllowedId(ENV, id, f), expected, id);
  }
  const anon = await handleRequest(new Request(`https://w.example/file/${PDF_ID}`, { headers: { Origin: SITE } }), ENV, f);
  assert.equal(anon.status, 401);
  const { token } = await (await login(f)).json();
  const resp = await handleRequest(
    new Request(`https://w.example/file/${PDF_ID}?s=${token}`, { headers: { Origin: SITE, Range: 'bytes=0-7' } }),
    ENV,
    f
  );
  assert.equal(resp.status, 206);
  assert.equal(resp.headers.get('Content-Range'), 'bytes 0-7/100');
  assert.equal(calls.find((c) => c.url.includes('usercontent')).range, 'bytes=0-7');
  const notListed = await handleRequest(
    new Request(`https://w.example/file/1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA?s=${token}`, { headers: { Origin: SITE } }),
    ENV,
    f
  );
  assert.equal(notListed.status, 403);
});

test('다른 사이트 요청·설정 없는 서버는 거절, preflight 는 허용', async () => {
  const f = fakeFetch();
  const other = await handleRequest(new Request('https://w.example/repo/docs/data/lectures.json', { headers: { Origin: 'https://evil.example' } }), ENV, f);
  assert.equal(other.status, 403);
  const unconfigured = await handleRequest(new Request('https://w.example/repo/docs/data/lectures.json', { headers: { Origin: SITE } }), {}, f);
  assert.equal(unconfigured.status, 503);
  const pre = await handleRequest(new Request('https://w.example/repo/x', { method: 'OPTIONS', headers: { Origin: SITE } }), ENV, f);
  assert.equal(pre.status, 204);
  assert.match(pre.headers.get('Access-Control-Allow-Headers'), /Authorization/);
});

/** R2 버킷을 흉내 냅니다 (Range 는 bytes=a-b 만). */
function fakeR2() {
  const store = new Map();
  const meta = (key) => {
    const { bytes, contentType } = store.get(key);
    return {
      size: bytes.length,
      httpEtag: '"e1"',
      writeHttpMetadata: (h) => h.set('Content-Type', contentType),
    };
  };
  return {
    store,
    async head(key) {
      return store.has(key) ? meta(key) : null;
    },
    async get(key, { range } = {}) {
      if (!store.has(key)) return null;
      const m = range?.get?.('Range')?.match(/bytes=(\d+)-(\d+)/);
      const offset = m ? Number(m[1]) : 0;
      const length = m ? Number(m[2]) - offset + 1 : store.get(key).bytes.length;
      return { ...meta(key), range: m ? { offset, length } : undefined, body: new Blob([store.get(key).bytes.slice(offset, offset + length)]).stream() };
    },
    async put(key, stream, opts) {
      store.set(key, { bytes: new Uint8Array(await new Response(stream).arrayBuffer()), contentType: opts?.httpMetadata?.contentType });
    },
  };
}

test('R2: 처음엔 Drive 에서 받으며 복사, 다음부터는 Drive 없이 R2 에서 (Range 포함)', async () => {
  resetAllowCache();
  const calls = [];
  const f = async (url, init) => {
    if (String(url).startsWith('https://drive.usercontent.google.com/')) {
      calls.push(String(url));
      return new Response('%PDF-1.4 hello', { headers: { 'Content-Type': 'application/pdf', 'Content-Length': '14' } });
    }
    return fakeFetch()(url, init);
  };
  const FILES = fakeR2();
  const env = { ...ENV, FILES };
  const pending = [];
  const ctx = { waitUntil: (p) => pending.push(p) };
  const { token } = await (await login(f)).json();
  const url = `https://w.example/file/${PDF_ID}?s=${token}`;

  const first = await handleRequest(new Request(url, { headers: { Origin: SITE } }), env, f, ctx);
  assert.equal(await first.text(), '%PDF-1.4 hello');
  await Promise.all(pending);
  assert.equal(new TextDecoder().decode(FILES.store.get(`drive/${PDF_ID}`).bytes), '%PDF-1.4 hello');
  assert.equal(calls.length, 1);

  const full = await handleRequest(new Request(url, { headers: { Origin: SITE } }), env, f, ctx);
  assert.equal(full.status, 200);
  assert.equal(full.headers.get('Content-Type'), 'application/pdf');
  assert.equal(await full.text(), '%PDF-1.4 hello');

  const part = await handleRequest(new Request(url, { headers: { Origin: SITE, Range: 'bytes=0-3' } }), env, f, ctx);
  assert.equal(part.status, 206);
  assert.equal(part.headers.get('Content-Range'), 'bytes 0-3/14');
  assert.equal(await part.text(), '%PDF');
  assert.equal(calls.length, 1, 'R2 에 있으면 Drive 에 다시 가지 않음');
});
