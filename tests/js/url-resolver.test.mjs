import test from 'node:test';
import assert from 'node:assert/strict';
import { buildFetchCandidates, encodeRepoPath } from '../../docs/js/url-resolver.js';

const KOREAN_TRANSCRIPT_PATH =
  'transcripts/삼킴재활/2026-12-02_삼킴재활 11주차 - 구강기 및 인두기 삼킴의 조절과 신경학적 기전.md';

test('encodeRepoPath encodes Korean segments while preserving slashes', () => {
  const encoded = encodeRepoPath(KOREAN_TRANSCRIPT_PATH);
  assert.ok(encoded.startsWith('transcripts/%EC%82%BC%ED%82%B4%EC%9E%AC%ED%99%9C/'));
  assert.ok(encoded.includes('%20'));
  assert.ok(!encoded.includes('삼킴재활'));
  assert.equal(decodeURIComponent(encoded), KOREAN_TRANSCRIPT_PATH);
});

test('encodeRepoPath strips leading slashes and ./ prefixes', () => {
  assert.equal(encodeRepoPath('/notes/a.md'), 'notes/a.md');
  assert.equal(encodeRepoPath('./notes/a.md'), 'notes/a.md');
  assert.equal(encodeRepoPath('///././notes/a.md'), 'notes/a.md');
});

test('encodeRepoPath rejects .. path traversal segments', () => {
  assert.equal(encodeRepoPath('..'), '');
  assert.equal(encodeRepoPath('../secret.txt'), '');
  assert.equal(encodeRepoPath('./../secret.txt'), '');
  assert.equal(encodeRepoPath('notes/../../secret.txt'), '');
  assert.equal(encodeRepoPath('notes/../a.md'), '');
});

test('buildFetchCandidates returns empty array for empty, null, undefined, or non-string paths', () => {
  assert.deepEqual(buildFetchCandidates(''), []);
  assert.deepEqual(buildFetchCandidates('   '), []);
  assert.deepEqual(buildFetchCandidates('/'), []);
  assert.deepEqual(buildFetchCandidates('./'), []);
  assert.deepEqual(buildFetchCandidates(null), []);
  assert.deepEqual(buildFetchCandidates(undefined), []);
  assert.deepEqual(buildFetchCandidates(12345), []);
});

test('buildFetchCandidates returns only raw tier by default (non-local, no token)', () => {
  const candidates = buildFetchCandidates(KOREAN_TRANSCRIPT_PATH);
  assert.equal(candidates.length, 1);
  assert.equal(candidates[0].source, 'raw');
  assert.deepEqual(candidates[0].headers, {});
  assert.equal(
    candidates[0].url,
    `https://raw.githubusercontent.com/dacn3411-cpu/lecturerecord/main/${encodeRepoPath(KOREAN_TRANSCRIPT_PATH)}`
  );
});

test('buildFetchCandidates includes local tier first when isLocal is true', () => {
  const candidates = buildFetchCandidates('/' + KOREAN_TRANSCRIPT_PATH, { isLocal: true });
  assert.equal(candidates.length, 2);
  assert.equal(candidates[0].source, 'local');
  assert.equal(candidates[0].url, `../${encodeRepoPath(KOREAN_TRANSCRIPT_PATH)}`);
  assert.deepEqual(candidates[0].headers, {});
  assert.equal(candidates[1].source, 'raw');
});

test('buildFetchCandidates includes api tier when token is provided and trims token', () => {
  const candidates = buildFetchCandidates(KOREAN_TRANSCRIPT_PATH, {
    owner: 'custom-owner',
    repo: 'custom-repo',
    branch: 'dev',
    token: '  ghp_secret123  ',
    isLocal: true,
  });

  assert.equal(candidates.length, 3);
  assert.deepEqual(
    candidates.map((c) => c.source),
    ['local', 'raw', 'api']
  );

  const api = candidates[2];
  assert.equal(
    api.url,
    `https://api.github.com/repos/custom-owner/custom-repo/contents/${encodeRepoPath(KOREAN_TRANSCRIPT_PATH)}?ref=dev`
  );
  assert.deepEqual(api.headers, {
    Accept: 'application/vnd.github.raw+json',
    Authorization: 'Bearer ghp_secret123',
  });
});

test('buildFetchCandidates omits api tier when token is whitespace-only', () => {
  const candidates = buildFetchCandidates('notes/test.md', { token: '   \t\n  ' });
  assert.equal(candidates.length, 1);
  assert.equal(candidates[0].source, 'raw');
});
