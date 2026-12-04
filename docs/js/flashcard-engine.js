/**
 * @fileoverview Pure flashcard deck builder and immutable spaced-review state updater.
 * Zero DOM/browser globals — safe for both browser ES modules and Node.js unit tests.
 */

/**
 * Build a deterministic flashcard deck from a lecture's `key_terms` and `exam_and_emphasis`.
 *
 * @param {object} lecture - Lecture record from `lectures.json`.
 * @param {Record<string, { known?: boolean, reviews?: number, lastReviewedAt?: string }>} [progressMap={}] - Existing review progress keyed by card ID.
 * @returns {Array<{ id: string, front: string, back: string, category: 'key_term' | 'exam', known: boolean, reviews: number }>} Flashcard deck.
 */
export function buildDeck(lecture, progressMap = {}) {
  if (!lecture || typeof lecture !== 'object') {
    return [];
  }

  const progress = progressMap && typeof progressMap === 'object' ? progressMap : {};
  const lectureId = typeof lecture.id === 'string' && lecture.id.trim()
    ? lecture.id.trim()
    : 'lecture';
  const lectureTitle = typeof lecture.lecture_title === 'string' && lecture.lecture_title.trim()
    ? lecture.lecture_title.trim()
    : (typeof lecture.course_name === 'string' && lecture.course_name.trim() ? lecture.course_name.trim() : '핵심 내용');

  /** @type {Array<{ id: string, front: string, back: string, category: 'key_term' | 'exam', known: boolean, reviews: number }>} */
  const deck = [];

  const keyTerms = Array.isArray(lecture.key_terms) ? lecture.key_terms : [];
  keyTerms.forEach((item, index) => {
    const front = typeof item === 'string'
      ? item.trim()
      : (item && typeof item.term === 'string' ? item.term.trim() : '');
    const back = typeof item === 'string'
      ? ''
      : (item && typeof item.definition === 'string' ? item.definition.trim() : '');

    if (!front) return;

    const id = `${lectureId}:key_term:${index}`;
    const state = progress[id] || {};
    deck.push({
      id,
      front,
      back,
      category: 'key_term',
      known: Boolean(state.known),
      reviews: Number.isFinite(state.reviews) ? state.reviews : 0,
    });
  });

  const examItems = Array.isArray(lecture.exam_and_emphasis) ? lecture.exam_and_emphasis : [];
  examItems.forEach((item, index) => {
    if (typeof item !== 'string' || !item.trim()) return;

    const id = `${lectureId}:exam:${index}`;
    const state = progress[id] || {};
    deck.push({
      id,
      front: `[시험·강조 #${index + 1}] ${lectureTitle}`,
      back: item.trim(),
      category: 'exam',
      known: Boolean(state.known),
      reviews: Number.isFinite(state.reviews) ? state.reviews : 0,
    });
  });

  return deck;
}

/**
 * Record a flashcard review result immutably and return an updated progress map.
 *
 * @param {string} cardId - Deterministic flashcard identifier.
 * @param {boolean} knewIt - Whether the learner knew the card (`true` = 알고 있음, `false` = 다시 복습).
 * @param {Record<string, { known: boolean, reviews: number, lastReviewedAt: string }>} [progressMap={}] - Prior progress map.
 * @returns {Record<string, { known: boolean, reviews: number, lastReviewedAt: string }>} New progress map.
 */
export function recordReview(cardId, knewIt, progressMap = {}) {
  const base = progressMap && typeof progressMap === 'object' ? { ...progressMap } : {};

  if (typeof cardId !== 'string' || !cardId.trim()) {
    return base;
  }

  const prev = base[cardId] && typeof base[cardId] === 'object' ? base[cardId] : {};
  const prevReviews = Number.isFinite(prev.reviews) && prev.reviews >= 0 ? prev.reviews : 0;

  base[cardId] = {
    known: Boolean(knewIt),
    reviews: prevReviews + 1,
    lastReviewedAt: new Date().toISOString(),
  };

  return base;
}
