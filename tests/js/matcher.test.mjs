import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { extractSearchTerms, matchPdfPagesToSegments } from '../../docs/js/matcher.js';
import { parseTranscriptMarkdown } from '../../docs/js/transcript-parser.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');
const LECTURES_JSON_PATH = path.join(REPO_ROOT, 'docs/data/lectures.json');
const SAMPLE_TRANSCRIPT_PATH = path.join(
  REPO_ROOT,
  'transcripts/삼킴재활/2026-12-02_삼킴재활 11주차 - 구강기 및 인두기 삼킴의 조절과 신경학적 기전.md'
);

test('extractSearchTerms handles null/invalid lecture safely', () => {
  assert.deepEqual(extractSearchTerms(null), []);
  assert.deepEqual(extractSearchTerms(undefined), []);
  assert.deepEqual(extractSearchTerms({}), []);
});

test('extractSearchTerms extracts KO/EN parentheticals and deduplicates by normalized', () => {
  const lecture = {
    key_terms: [
      { term: '구강기 (Oral Phase)', definition: '음식물을 씹고 식괴를 형성하는 단계' },
      { term: '상부식도괄약근(UES)', definition: '인두와 식도 경계' },
      { term: '구강기 (oral phase)', definition: '중복 테스트' },
      '흡인 (Aspiration)',
    ],
    exam_and_emphasis: [
      '뇌줄기(Brainstem)의 중심패턴발생기(CPG) 역할 (국시 빈출)',
    ],
  };

  const terms = extractSearchTerms(lecture);
  const normalizedSet = new Set(terms.map((t) => t.normalized));

  assert.equal(normalizedSet.size, terms.length, 'normalized terms must be deduplicated');
  assert.ok(normalizedSet.has('구강기 (oral phase)'));
  assert.ok(normalizedSet.has('구강기'));
  assert.ok(normalizedSet.has('oral phase'));
  assert.ok(normalizedSet.has('상부식도괄약근'));
  assert.ok(normalizedSet.has('ues'));
  assert.ok(normalizedSet.has('흡인'));
  assert.ok(normalizedSet.has('aspiration'));
  assert.ok(normalizedSet.has('brainstem'));
  assert.ok(normalizedSet.has('cpg'));
});

test('matchPdfPagesToSegments matches real lecture data from lectures.json and transcript', () => {
  const data = JSON.parse(fs.readFileSync(LECTURES_JSON_PATH, 'utf8'));
  const lecture = data.lectures.find((l) => l.id === '93e51ed3449a');
  assert.ok(lecture, 'Expected lecture 93e51ed3449a in lectures.json');

  const mdText = fs.readFileSync(SAMPLE_TRANSCRIPT_PATH, 'utf8');
  const { segments } = parseTranscriptMarkdown(mdText);
  const terms = extractSearchTerms(lecture);

  assert.ok(terms.length > 0);

  const pagesText = [
    'Slide 1: 강의 개요 및 오늘의 학습 목표 (무관한 페이지)',
    'Slide 2: 구강기 감각 처리와 보조 운동 영역, 반사적 자동화된 패턴 (Oral phase, CPG)',
    'Slide 3: 뇌줄기(Brainstem)와 상식도괄약근(UES) 및 후두개(Epiglottis) 보호 기전',
  ];

  const { pageToSegments, segmentToPages } = matchPdfPagesToSegments(pagesText, segments, terms);

  assert.ok(pageToSegments instanceof Map);
  assert.ok(segmentToPages instanceof Map);
  assert.equal(pageToSegments.has(1), false);
  assert.ok(pageToSegments.has(2) || pageToSegments.has(3));

  for (const [pageNumber, matches] of pageToSegments.entries()) {
    assert.ok(pageNumber >= 1 && pageNumber <= pagesText.length);
    for (let i = 1; i < matches.length; i += 1) {
      assert.ok(matches[i - 1].score >= matches[i].score, 'Matches must be sorted by score desc');
    }
    for (const m of matches) {
      assert.ok(m.score > 0);
      assert.ok(m.matchedTerms.length > 0);
      assert.ok(segmentToPages.has(m.segmentId));
    }
  }
});

test('matchPdfPagesToSegments handles empty inputs gracefully', () => {
  const res = matchPdfPagesToSegments([], [], []);
  assert.equal(res.pageToSegments.size, 0);
  assert.equal(res.segmentToPages.size, 0);
});
