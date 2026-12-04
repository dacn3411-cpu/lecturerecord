import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  DELETED_KEY,
  PENDING_KEY,
  deleteConfirmText,
  deleteLecture,
  deleteResultMessage,
  readIdList,
  sendPendingDeletes,
} from '../../docs/js/lecture-delete.js';

function memoryStorage(init = {}) {
  const data = new Map(Object.entries(init));
  return {
    getItem: (k) => (data.has(k) ? data.get(k) : null),
    setItem: (k, v) => data.set(k, String(v)),
    removeItem: (k) => data.delete(k),
  };
}

function fakeFetch(calls, status = 204) {
  return async (url, init) => {
    calls.push({ url, init });
    return new Response(status === 204 ? null : 'Bad credentials', { status });
  };
}

test('readIdList: 깨진 값·문자열 아닌 값은 버림', () => {
  for (const [raw, expected] of [
    [null, []],
    ['not json', []],
    ['{"a":1}', []],
    ['["a1b2c3", 3, "", "d4e5f6"]', ['a1b2c3', 'd4e5f6']],
  ]) {
    const storage = memoryStorage(raw == null ? {} : { [DELETED_KEY]: raw });
    assert.deepEqual(readIdList(storage, DELETED_KEY), expected, String(raw));
  }
});

test('deleteLecture: 토큰이 있으면 숨기고 lecture_delete 요청을 보낸 뒤 대기열을 비움', async () => {
  const storage = memoryStorage({ lr_github_token: 'tok', [PENDING_KEY]: '["old111"]' });
  const calls = [];
  const result = await deleteLecture('93e51ed3449a', { storage, fetchImpl: fakeFetch(calls) });
  assert.equal(result.status, 'sent');
  assert.deepEqual(readIdList(storage, DELETED_KEY), ['93e51ed3449a']);
  assert.deepEqual(readIdList(storage, PENDING_KEY), []);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://api.github.com/repos/dacn3411-cpu/lecturerecord/dispatches');
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.event_type, 'lecture_delete');
  assert.deepEqual(body.client_payload.lecture_ids, ['old111', '93e51ed3449a']);
  assert.equal(calls[0].init.headers.Authorization, 'Bearer tok');
});

test('deleteLecture: 토큰이 없거나 전송 실패면 숨기기만 하고 대기열에 남김', async () => {
  const noToken = memoryStorage();
  const calls = [];
  assert.equal((await deleteLecture('abc123', { storage: noToken, fetchImpl: fakeFetch(calls) })).status, 'no-token');
  assert.equal(calls.length, 0);
  assert.deepEqual(readIdList(noToken, DELETED_KEY), ['abc123']);
  assert.deepEqual(readIdList(noToken, PENDING_KEY), ['abc123']);

  const failing = memoryStorage({ lr_github_token: 'tok' });
  const r = await deleteLecture('abc123', { storage: failing, fetchImpl: fakeFetch([], 401) });
  assert.equal(r.status, 'failed');
  assert.match(r.error.message, /HTTP 401/);
  assert.deepEqual(readIdList(failing, PENDING_KEY), ['abc123']);
  // 같은 강의를 다시 눌러도 중복으로 쌓이지 않음
  await deleteLecture('abc123', { storage: failing, fetchImpl: fakeFetch([], 401) });
  assert.deepEqual(readIdList(failing, DELETED_KEY), ['abc123']);
});

test('sendPendingDeletes: 대기열이 비어 있으면 보내지 않음', async () => {
  const calls = [];
  assert.equal(await sendPendingDeletes({ storage: memoryStorage({ lr_github_token: 't' }), fetchImpl: fakeFetch(calls) }), false);
  assert.equal(calls.length, 0);
});

test('확인·결과 문구', () => {
  const text = deleteConfirmText({ recorded_date: '2026-11-17', course_name: '일상생활활동', lecture_title: '손 인지 동작 프로그램' });
  assert.match(text, /2026-11-17 · 일상생활활동/);
  assert.match(text, /손 인지 동작 프로그램/);
  for (const s of ['sent', 'no-token', 'failed']) assert.ok(deleteResultMessage(s).length > 0, s);
});
