import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const gw = require('../../docs/js/gateway.js');
const G = gw.GATEWAY_URL;

test('rewriteDataUrl: 데이터 요청만 관문 주소로 바꿈', () => {
  const pages = 'https://dacn3411-cpu.github.io/lecturerecord/study.html?lecture=abc';
  const local = 'http://localhost:8765/index.html';
  const cases = [
    ['data/lectures.json?t=1', pages, `${G}/repo/docs/data/lectures.json?t=1`],
    ['data/pdfnotes/index.json', local, `${G}/repo/docs/data/pdfnotes/index.json`],
    ['https://dacn3411-cpu.github.io/lecturerecord/data/fullnotes/x.md', pages, `${G}/repo/docs/data/fullnotes/x.md`],
    [
      'https://raw.githubusercontent.com/dacn3411-cpu/lecturerecord/main/transcripts/%EC%82%BC%ED%82%B4%EC%9E%AC%ED%99%9C/a.md',
      pages,
      `${G}/repo/transcripts/${encodeURIComponent('삼킴재활')}/a.md`,
    ],
    ['js/study-app.js', pages, null],
    ['index.css', local, null],
    ['https://lr-drive.dacn3411.workers.dev/file/abc', pages, null],
    ['https://raw.githubusercontent.com/dacn3411-cpu/lecturerecord/main/scripts/x.py', pages, null],
    ['https://raw.githubusercontent.com/dacn3411-cpu/lecturerecord/main/docs/data/../../x', pages, null],
  ];
  for (const [input, page, expected] of cases) {
    assert.equal(gw.rewriteDataUrl(input, page), expected, input);
  }
});

test('sessionToken: 저장된 토큰이 만료 전일 때만 돌려줌', () => {
  const store = (v) => ({ getItem: () => v });
  assert.equal(gw.sessionToken(store(JSON.stringify({ token: 'abc', expires: 2000 })), 1000), 'abc');
  assert.equal(gw.sessionToken(store(JSON.stringify({ token: 'abc', expires: 900 })), 1000), '');
  assert.equal(gw.sessionToken(store('깨진값'), 1000), '');
  assert.equal(gw.sessionToken(store(null), 1000), '');
});

test('withToken: 주소에 토큰을 붙임', () => {
  assert.equal(gw.withToken(`${G}/file/x`, 'tok'), `${G}/file/x?s=tok`);
  assert.equal(gw.withToken(`${G}/repo/a.md?t=1`, 'tok'), `${G}/repo/a.md?t=1&s=tok`);
  assert.equal(gw.withToken(`${G}/file/x`, ''), `${G}/file/x`);
});
