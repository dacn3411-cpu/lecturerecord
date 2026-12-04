/**
 * @fileoverview Pure Korean/English term extractor and PDF-page ↔ transcript-segment matcher.
 * Zero DOM/browser globals — safe for both browser ES modules and Node.js unit tests.
 */

const PAREN_RE = /\(([^()]+)\)/g;
const PRECEDING_PAREN_RE = /([가-힣a-zA-Z0-9]+(?:\s+[가-힣a-zA-Z0-9]+)?)\s*\([^()]+\)/g;
const STOP_TERMS = new Set([
  '중요', '국시 빈출', '핵심', '참고', '예시', '현상', '역할', '위치', '기전',
  '방법', '원인', '평가', '조절', '차이', '특징', '과정', '단계', '구조',
  '및', '또는', '등', '대한', '통한', '따른', '있는', '하는', '되는',
]);
const KOREAN_PARTICLES_RE = /(은|는|이|가|을|를|의|에|에서|으로|로|와|과|시|및)$/;

/**
 * Normalize text for case-insensitive, whitespace-tolerant Korean/English matching.
 *
 * @param {string} text - Input string.
 * @returns {string} Normalized lowercase string.
 */
export function normalizeText(text) {
  if (typeof text !== 'string') {
    return '';
  }
  return text.toLowerCase().replace(/\s+/g, ' ').trim();
}

/**
 * Expand a term with parentheticals into full term + outside + inside sub-terms.
 * Handles patterns like `구강기 (Oral Phase)` or `중심패턴발생기 (CPG, Central Pattern Generator)`.
 *
 * @param {string} rawTerm - Raw term string.
 * @returns {string[]} Extracted candidate terms.
 */
function expandTermVariants(rawTerm) {
  const cleaned = rawTerm.trim();
  if (!cleaned) return [];

  const variants = [cleaned];
  const outside = cleaned.replace(PAREN_RE, ' ').replace(/\s+/g, ' ').trim();
  if (outside && outside !== cleaned) {
    variants.push(outside);
  }

  PAREN_RE.lastIndex = 0;
  let match;
  while ((match = PAREN_RE.exec(cleaned)) !== null) {
    for (const part of match[1].split(/[,/;·]+/)) {
      const p = part.trim();
      if (p) variants.push(p);
    }
  }
  return variants;
}

/**
 * Add a term to the deduplicated map, keeping the highest weight entry per normalized key.
 *
 * @param {Map<string, { term: string, normalized: string, weight: number, source: 'key_term' | 'exam' }>} map
 * @param {string} rawTerm
 * @param {number} weight
 * @param {'key_term' | 'exam'} source
 */
function addTerm(map, rawTerm, weight, source) {
  const normalized = normalizeText(rawTerm);
  if (normalized.length < 2 || STOP_TERMS.has(normalized)) {
    return;
  }
  const existing = map.get(normalized);
  if (!existing || weight > existing.weight) {
    map.set(normalized, {
      term: rawTerm.trim(),
      normalized,
      weight,
      source,
    });
  }
}

/**
 * Extract weighted search terms from a lecture object (`key_terms` and `exam_and_emphasis`).
 *
 * @param {object} lecture - Lecture record from `lectures.json`.
 * @returns {Array<{ term: string, normalized: string, weight: number, source: 'key_term' | 'exam' }>} Deduplicated search terms.
 */
export function extractSearchTerms(lecture) {
  if (!lecture || typeof lecture !== 'object') {
    return [];
  }

  /** @type {Map<string, { term: string, normalized: string, weight: number, source: 'key_term' | 'exam' }>} */
  const termMap = new Map();

  const keyTerms = Array.isArray(lecture.key_terms) ? lecture.key_terms : [];
  for (const item of keyTerms) {
    const raw = typeof item === 'string'
      ? item
      : (item && typeof item.term === 'string' ? item.term : '');
    if (!raw.trim()) continue;

    const variants = expandTermVariants(raw);
    variants.forEach((variant, idx) => {
      addTerm(termMap, variant, idx === 0 ? 3 : 2.5, 'key_term');
    });
  }

  const examItems = Array.isArray(lecture.exam_and_emphasis) ? lecture.exam_and_emphasis : [];
  for (const item of examItems) {
    if (typeof item !== 'string' || !item.trim()) continue;
    const trimmed = item.trim();

    if (trimmed.length <= 36) {
      addTerm(termMap, trimmed, 2, 'exam');
    }

    // Extract parenthetical terms (e.g. Brainstem, CPG, UES, CN V)
    PAREN_RE.lastIndex = 0;
    let match;
    while ((match = PAREN_RE.exec(trimmed)) !== null) {
      for (const part of match[1].split(/[,/;·]+/)) {
        addTerm(termMap, part, 2, 'exam');
      }
    }

    // Extract terms immediately preceding parentheses (e.g. 뇌줄기(Brainstem) -> 뇌줄기)
    PRECEDING_PAREN_RE.lastIndex = 0;
    while ((match = PRECEDING_PAREN_RE.exec(trimmed)) !== null) {
      const cleaned = match[1].replace(KOREAN_PARTICLES_RE, '').trim();
      addTerm(termMap, cleaned, 2, 'exam');
    }

    // Extract meaningful standalone keywords from exam sentences
    const withoutParens = trimmed.replace(PAREN_RE, ' ');
    for (const token of withoutParens.split(/[\s,·:;/]+/)) {
      const stem = token.replace(KOREAN_PARTICLES_RE, '').trim();
      if (stem.length >= 2 && stem.length <= 20) {
        addTerm(termMap, stem, 1, 'exam');
      }
    }
  }

  return Array.from(termMap.values());
}

/**
 * Match PDF page texts against transcript segments using extracted weighted terms.
 *
 * @param {string[]} pagesText - Array of extracted text per PDF page (0-indexed, mapped to 1-based `pageNumber`).
 * @param {Array<{ id: string, timestamp: string, seconds: number, text: string }>} segments - Parsed transcript segments.
 * @param {Array<{ term: string, normalized: string, weight: number, source: 'key_term' | 'exam' }>} terms - Extracted search terms.
 * @returns {{
 *   pageToSegments: Map<number, Array<{ segmentId: string, timestamp: string, score: number, matchedTerms: string[] }>>,
 *   segmentToPages: Map<string, Array<{ pageNumber: number, score: number, matchedTerms: string[] }>>
 * }} Bidirectional relevance maps sorted by descending score.
 */
export function matchPdfPagesToSegments(pagesText, segments, terms) {
  /** @type {Map<number, Array<{ segmentId: string, timestamp: string, score: number, matchedTerms: string[] }>>} */
  const pageToSegments = new Map();
  /** @type {Map<string, Array<{ pageNumber: number, score: number, matchedTerms: string[] }>>} */
  const segmentToPages = new Map();

  if (!Array.isArray(pagesText) || !Array.isArray(segments) || !Array.isArray(terms) || terms.length === 0) {
    return { pageToSegments, segmentToPages };
  }

  const validTerms = terms.filter((t) => t && typeof t.normalized === 'string' && t.normalized.length > 0);
  if (validTerms.length === 0) {
    return { pageToSegments, segmentToPages };
  }

  const segEntries = segments
    .filter((seg) => seg && typeof seg.id === 'string' && typeof seg.text === 'string')
    .map((seg) => {
      const norm = normalizeText(seg.text);
      const hits = validTerms.filter((t) => norm.includes(t.normalized));
      return { seg, hits };
    })
    .filter((entry) => entry.hits.length > 0);

  if (segEntries.length === 0) {
    return { pageToSegments, segmentToPages };
  }

  pagesText.forEach((rawPageText, idx) => {
    const pageNumber = idx + 1;
    const normPage = normalizeText(rawPageText);
    if (!normPage) return;

    const pageHitSet = new Set();
    for (const term of validTerms) {
      if (normPage.includes(term.normalized)) {
        pageHitSet.add(term.normalized);
      }
    }
    if (pageHitSet.size === 0) return;

    for (const { seg, hits } of segEntries) {
      let score = 0;
      const matchedTerms = [];
      for (const term of hits) {
        if (pageHitSet.has(term.normalized)) {
          score += Number(term.weight) || 1;
          matchedTerms.push(term.term);
        }
      }

      if (score > 0) {
        if (!pageToSegments.has(pageNumber)) {
          pageToSegments.set(pageNumber, []);
        }
        pageToSegments.get(pageNumber).push({
          segmentId: seg.id,
          timestamp: seg.timestamp,
          score,
          matchedTerms,
        });

        if (!segmentToPages.has(seg.id)) {
          segmentToPages.set(seg.id, []);
        }
        segmentToPages.get(seg.id).push({
          pageNumber,
          score,
          matchedTerms,
        });
      }
    }
  });

  for (const list of pageToSegments.values()) {
    list.sort((a, b) => b.score - a.score);
  }
  for (const list of segmentToPages.values()) {
    list.sort((a, b) => b.score - a.score || a.pageNumber - b.pageNumber);
  }

  return { pageToSegments, segmentToPages };
}
