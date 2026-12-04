/**
 * @fileoverview Flashcard Active Recall modal controller integrating `flashcard-engine.js`
 * and `study-store.js` for spaced review persistence.
 */

import { buildDeck, recordReview } from './flashcard-engine.js';

/**
 * Create the Flashcard modal controller.
 *
 * @param {object} deps - Dependencies.
 * @param {object} deps.store - Study store (`getFlashcardProgress`, `saveFlashcardProgress`).
 * @returns {object} Flashcard controller API.
 */
export function createFlashcardController({ store }) {
  const modal = document.getElementById('flashcard-modal');
  const cardEl = document.getElementById('flashcard-card');
  const categoryEl = document.getElementById('flashcard-category');
  const textEl = document.getElementById('flashcard-text');
  const hintEl = document.getElementById('flashcard-hint');
  const progressEl = document.getElementById('flashcard-progress');
  const closeBtn = document.getElementById('close-flashcard-btn');
  const prevBtn = document.getElementById('flashcard-prev-btn');
  const flipBtn = document.getElementById('flashcard-flip-btn');
  const nextBtn = document.getElementById('flashcard-next-btn');
  const knowBtn = document.getElementById('flashcard-know-btn');
  const reviewBtn = document.getElementById('flashcard-review-btn');

  let activeLecture = null;
  let progressMap = {};
  let deck = [];
  let currentIndex = 0;
  let isFlipped = false;
  let openSeq = 0;
  let previousFocusEl = null;

  function renderCard() {
    if (!deck.length) {
      categoryEl.textContent = '알림';
      textEl.textContent = '이 강의에는 생성된 플래시카드가 없습니다.';
      hintEl.textContent = '핵심 용어나 시험 강조 항목이 있는 강의를 선택하세요.';
      progressEl.textContent = '0 / 0';
      cardEl.classList.remove('flipped');
      prevBtn.disabled = true;
      nextBtn.disabled = true;
      flipBtn.disabled = true;
      knowBtn.disabled = true;
      reviewBtn.disabled = true;
      return;
    }

    const card = deck[currentIndex];
    const knownCount = deck.filter((c) => c.known).length;
    progressEl.textContent = `${currentIndex + 1} / ${deck.length} (알고 있음 ${knownCount})`;

    categoryEl.textContent = card.category === 'exam' ? '시험 강조' : '핵심 용어';
    cardEl.classList.toggle('flipped', isFlipped);

    if (isFlipped) {
      textEl.textContent = card.back || '(상세 해설 없음)';
      hintEl.textContent = '정답 / 설명 — 아래 버튼으로 복습 상태를 기록하세요';
    } else {
      textEl.textContent = card.front;
      hintEl.textContent = '클릭하거나 Space 키를 눌러 정답을 확인하세요';
    }

    prevBtn.disabled = deck.length <= 1;
    nextBtn.disabled = deck.length <= 1;
    flipBtn.disabled = false;
    knowBtn.disabled = false;
    reviewBtn.disabled = false;
  }

  function flip() {
    if (!deck.length) return;
    isFlipped = !isFlipped;
    renderCard();
  }

  function move(delta) {
    if (!deck.length) return;
    currentIndex = (currentIndex + delta + deck.length) % deck.length;
    isFlipped = false;
    renderCard();
  }

  async function markCard(knewIt) {
    if (!deck.length || !activeLecture?.id) return;
    const card = deck[currentIndex];
    progressMap = recordReview(card.id, knewIt, progressMap);
    await store.saveFlashcardProgress(activeLecture.id, progressMap);
    deck = buildDeck(activeLecture, progressMap);
    if (deck.length > 1) {
      currentIndex = (currentIndex + 1) % deck.length;
    }
    isFlipped = false;
    renderCard();
  }

  async function open(lecture) {
    const seq = ++openSeq;
    previousFocusEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    activeLecture = lecture || null;
    const loadedProgress = activeLecture?.id
      ? await store.getFlashcardProgress(activeLecture.id)
      : {};
    if (seq !== openSeq) return;
    progressMap = loadedProgress;
    deck = buildDeck(activeLecture, progressMap);
    currentIndex = 0;
    isFlipped = false;
    modal.hidden = false;
    renderCard();
    cardEl?.focus();
  }

  function close() {
    ++openSeq;
    modal.hidden = true;
    if (previousFocusEl && typeof previousFocusEl.focus === 'function') {
      previousFocusEl.focus();
    }
    previousFocusEl = null;
  }

  function isOpen() {
    return !modal.hidden;
  }

  function init() {
    closeBtn.addEventListener('click', close);
    modal.addEventListener('click', (e) => {
      if (e.target === modal) close();
    });
    cardEl.addEventListener('click', flip);
    cardEl.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        e.stopPropagation();
        flip();
      }
    });
    flipBtn.addEventListener('click', flip);
    prevBtn.addEventListener('click', () => move(-1));
    nextBtn.addEventListener('click', () => move(1));
    knowBtn.addEventListener('click', () => markCard(true));
    reviewBtn.addEventListener('click', () => markCard(false));
  }

  return {
    init,
    open,
    close,
    flip,
    isOpen,
  };
}
