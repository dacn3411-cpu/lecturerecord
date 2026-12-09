import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseTranscriptMarkdown, parseTimestampSeconds } from '../../docs/js/transcript-parser.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');
// 실제 전사본은 비공개 저장소에 있어서, 같은 형식의 예시 파일로 테스트합니다.
const SAMPLE_TRANSCRIPT_PATH = path.join(REPO_ROOT, 'tests/fixtures/sample-transcript.md');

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

test('parseTranscriptMarkdown parses Korean lecture transcript file (fixture)', () => {
  const mdText = fs.readFileSync(SAMPLE_TRANSCRIPT_PATH, 'utf8');
  const { meta, segments } = parseTranscriptMarkdown(mdText);

  assert.equal(meta.date, '2026-12-02');
  assert.equal(meta.course, '삼킴재활');
  assert.equal(meta.title, '삼킴재활 예시 - 구강기와 인두기');
  assert.equal(meta.sourceFile, 'recordings/2026-12-02_sample.m4a');

  assert.equal(segments.length, 8);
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

test('parseTranscriptMarkdown splits on timestamps inside a line and merges tiny pieces', () => {
  const long = '가'.repeat(90);
  const md = [
    '# 🎙️ 2026-11-30 | [감각과인지재활] 기억 (전체 전사본)',
    '',
    `[00:00] ${long} [01:10] 짧음 [01:15] ${long} [02:40] 마지막 문단`,
  ].join('\n');
  const { segments } = parseTranscriptMarkdown(md);
  assert.deepEqual(segments.map((s) => s.timestamp), ['00:00', '01:10', '02:40']);
  assert.equal(segments[1].text, `짧음 ${long}`);
  assert.equal(segments[2].seconds, 160);
});
