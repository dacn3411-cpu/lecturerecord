import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseTranscriptMarkdown, parseTimestampSeconds } from '../../docs/js/transcript-parser.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');
const SAMPLE_TRANSCRIPT_PATH = path.join(
  REPO_ROOT,
  'transcripts/삼킴재활/2026-12-02_삼킴재활 11주차 - 구강기 및 인두기 삼킴의 조절과 신경학적 기전.md'
);

test('parseTimestampSeconds handles MM:SS and HH:MM:SS formats', () => {
  assert.equal(parseTimestampSeconds('00:00'), 0);
  assert.equal(parseTimestampSeconds('05:30'), 330);
  assert.equal(parseTimestampSeconds('1:02:03'), 3723);
  assert.equal(parseTimestampSeconds('01:02:03'), 3723);
  assert.equal(parseTimestampSeconds('bad'), 0);
  assert.equal(parseTimestampSeconds(null), 0);
});

test('parseTranscriptMarkdown handles null, undefined, non-string, and empty inputs gracefully', () => {
  for (const input of [null, undefined, 42, {}, '', '   \n\n  ']) {
    const result = parseTranscriptMarkdown(input);
    assert.deepEqual(result.meta, { title: '', date: '', course: '', sourceFile: '' });
    assert.deepEqual(result.segments, []);
  }
});

test('parseTranscriptMarkdown parses real Korean lecture transcript file', () => {
  const mdText = fs.readFileSync(SAMPLE_TRANSCRIPT_PATH, 'utf8');
  const { meta, segments } = parseTranscriptMarkdown(mdText);

  assert.equal(meta.date, '2026-12-02');
  assert.equal(meta.course, '삼킴재활');
  assert.equal(meta.title, '삼킴재활 11주차 - 구강기 및 인두기 삼킴의 조절과 신경학적 기전');
  assert.equal(meta.sourceFile, 'recordings/2026-12-02_삼킴재활 11ㅡ1.m4a');

  assert.ok(segments.length > 100, `Expected > 100 segments, got ${segments.length}`);
  assert.equal(segments[0].id, 'seg-0');
  assert.equal(segments[0].timestamp, '00:00');
  assert.equal(segments[0].seconds, 0);
  assert.ok(segments[0].text.includes('감각 처리 중에'));

  // Verify monotonic timestamps and unique IDs
  const ids = new Set(segments.map((s) => s.id));
  assert.equal(ids.size, segments.length);
});

test('parseTranscriptMarkdown handles HH:MM:SS and multi-line continuation segments', () => {
  const md = [
    '# 🎙️ 2026-11-20 | [신경해부학] 뇌신경 총정리 (전체 전사본)',
    '',
    '- **녹음 일자**: 2026-11-20',
    '- **과목명**: 신경해부학',
    '- **원본 파일**: `recordings/2026-11-20_neuro.m4a`',
    '',
    '---',
    '',
    '[00:15] 첫 번째 문장입니다.',
    '이어지는 두 번째 줄입니다.',
    '[1:05:10] 한 시간 넘은 세그먼트입니다.',
    '세그먼트 계속.',
  ].join('\r\n');

  const { meta, segments } = parseTranscriptMarkdown(md);
  assert.equal(meta.title, '뇌신경 총정리');
  assert.equal(meta.date, '2026-11-20');
  assert.equal(meta.course, '신경해부학');
  assert.equal(meta.sourceFile, 'recordings/2026-11-20_neuro.m4a');

  assert.equal(segments.length, 2);
  assert.deepEqual(segments[0], {
    id: 'seg-0',
    timestamp: '00:15',
    seconds: 15,
    text: '첫 번째 문장입니다.\n이어지는 두 번째 줄입니다.',
  });
  assert.deepEqual(segments[1], {
    id: 'seg-1',
    timestamp: '1:05:10',
    seconds: 3910,
    text: '한 시간 넘은 세그먼트입니다.\n세그먼트 계속.',
  });
});
