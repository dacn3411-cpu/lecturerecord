import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildDeck, recordReview } from '../../docs/js/flashcard-engine.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');
const LECTURES_JSON_PATH = path.join(REPO_ROOT, 'docs/data/lectures.json');

test('buildDeck builds deterministic cards from real lectures.json entry', () => {
  const data = JSON.parse(fs.readFileSync(LECTURES_JSON_PATH, 'utf8'));
  const lecture = data.lectures.find((l) => l.id === '93e51ed3449a');
  assert.ok(lecture);

  const deck = buildDeck(lecture);
  assert.equal(deck.length, lecture.key_terms.length + lecture.exam_and_emphasis.length);

  assert.equal(deck[0].id, '93e51ed3449a:key_term:0');
  assert.equal(deck[0].category, 'key_term');
  assert.equal(deck[0].front, lecture.key_terms[0].term);
  assert.equal(deck[0].back, lecture.key_terms[0].definition);
  assert.equal(deck[0].known, false);
  assert.equal(deck[0].reviews, 0);

  const firstExam = deck[lecture.key_terms.length];
  assert.equal(firstExam.id, '93e51ed3449a:exam:0');
  assert.equal(firstExam.category, 'exam');
  assert.equal(firstExam.back, lecture.exam_and_emphasis[0]);
});

test('buildDeck applies existing progressMap state', () => {
  const lecture = {
    id: 'lec-1',
    lecture_title: '삼킴재활',
    key_terms: [{ term: '식괴 (Bolus)', definition: '삼키기 좋은 덩어리' }],
    exam_and_emphasis: ['CPG 위치 암기'],
  };

  const progress = {
    'lec-1:key_term:0': { known: true, reviews: 3, lastReviewedAt: '2026-12-01T00:00:00.000Z' },
  };

  const deck = buildDeck(lecture, progress);
  assert.equal(deck[0].known, true);
  assert.equal(deck[0].reviews, 3);
  assert.equal(deck[1].known, false);
  assert.equal(deck[1].reviews, 0);
});

test('buildDeck handles null/empty lecture gracefully', () => {
  assert.deepEqual(buildDeck(null), []);
  assert.deepEqual(buildDeck(undefined), []);
  assert.deepEqual(buildDeck({}), []);
});

test('recordReview updates state immutably without mutating input progressMap', () => {
  const initial = {
    'lec-1:key_term:0': { known: false, reviews: 1, lastReviewedAt: '2026-12-01T00:00:00.000Z' },
  };
  const snapshot = structuredClone(initial);

  const next1 = recordReview('lec-1:key_term:0', true, initial);
  assert.deepEqual(initial, snapshot, 'Original progressMap must not be mutated');
  assert.equal(next1['lec-1:key_term:0'].known, true);
  assert.equal(next1['lec-1:key_term:0'].reviews, 2);
  assert.ok(typeof next1['lec-1:key_term:0'].lastReviewedAt === 'string');

  const next2 = recordReview('lec-1:exam:0', false, next1);
  assert.equal(next2['lec-1:exam:0'].known, false);
  assert.equal(next2['lec-1:exam:0'].reviews, 1);
  assert.equal(next1['lec-1:exam:0'], undefined, 'Prior map must remain untouched');
});
