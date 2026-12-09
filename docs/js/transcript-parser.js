/**
 * @fileoverview Pure Markdown parser for timestamped lecture transcripts (`[MM:SS]` / `[HH:MM:SS]`).
 * Zero DOM/browser globals — safe for both browser ES modules and Node.js unit tests.
 */

const HEADER_RE = /^#\s*(?:🎙️\s*)?(?:(\d{4}-\d{2}-\d{2})\s*\|\s*)?(?:\[([^\]]+)\]\s*)?(.+?)(?:\s*\(전체 전사본\))?\s*$/;
const META_DATE_RE = /^-\s*\*\*녹음\s*일자\*\*\s*:\s*(.+)$/;
const META_COURSE_RE = /^-\s*\*\*과목명\*\*\s*:\s*(.+)$/;
const META_SOURCE_RE = /^-\s*\*\*원본\s*파일\*\*\s*:\s*(.+)$/;
const TIMESTAMP_RE = /^\[(\d{1,3}:\d{2}(?::\d{2})?)\]\s*(.*)$/;
const INLINE_TS_RE = /\[(\d{1,3}:\d{2}(?::\d{2})?)\]/g;
const MIN_SEGMENT_CHARS = 80;

/**
 * Convert a `[MM:SS]` or `[HH:MM:SS]` timestamp string into total seconds.
 *
 * @param {string} timestamp - Timestamp without brackets (e.g. `05:30` or `1:02:03`).
 * @returns {number} Total seconds, or 0 if malformed.
 */
export function parseTimestampSeconds(timestamp) {
  if (typeof timestamp !== 'string') {
    return 0;
  }
  const parts = timestamp.trim().split(':').map((p) => Number(p));
  if (parts.some((n) => !Number.isFinite(n) || n < 0)) {
    return 0;
  }
  if (parts.length === 2) {
    return parts[0] * 60 + parts[1];
  }
  if (parts.length === 3) {
    return parts[0] * 3600 + parts[1] * 60 + parts[2];
  }
  return 0;
}

/**
 * Strip optional surrounding backticks from a metadata value.
 *
 * @param {string} value - Raw metadata value.
 * @returns {string} Cleaned string.
 */
function stripBackticks(value) {
  const trimmed = value.trim();
  if (trimmed.startsWith('`') && trimmed.endsWith('`') && trimmed.length >= 2) {
    return trimmed.slice(1, -1).trim();
  }
  return trimmed;
}

/**
 * Parse a lecture transcript Markdown document into structured metadata and timestamped segments.
 * Gracefully handles `null`, `undefined`, non-string, or empty input.
 *
 * @param {string} mdText - Raw transcript Markdown content.
 * @returns {{
 *   meta: { title: string, date: string, course: string, sourceFile: string },
 *   segments: Array<{ id: string, timestamp: string, seconds: number, text: string }>
 * }} Parsed metadata and segments.
 */
export function parseTranscriptMarkdown(mdText) {
  const meta = {
    title: '',
    date: '',
    course: '',
    sourceFile: '',
  };

  if (typeof mdText !== 'string' || !mdText.trim()) {
    return { meta, segments: [] };
  }

  const lines = mdText.replace(/\r\n?/g, '\n').split('\n');
  /** @type {Array<{ id: string, timestamp: string, seconds: number, text: string }>} */
  const segments = [];
  let current = null;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();

    // Parse timestamped segment start
    // 시각 표시가 줄 맨 앞뿐 아니라 문장 사이에 섞여 있는 전사본도 있어 줄 안의 모든 [시각]에서 나눕니다.
    // 다만 문장 사이 [시각]으로 너무 잘게(몇 글자씩) 쪼개지지 않게 앞 문단이 MIN_SEGMENT_CHARS 보다 짧으면 이어 붙입니다.
    if (current || TIMESTAMP_RE.test(trimmed)) {
      if (!trimmed || trimmed === '---') continue;
      INLINE_TS_RE.lastIndex = 0;
      let last = 0;
      let m;
      const pieces = [];
      while ((m = INLINE_TS_RE.exec(trimmed))) {
        pieces.push({ before: trimmed.slice(last, m.index), timestamp: m[1] });
        last = m.index + m[0].length;
      }
      const tail = trimmed.slice(last);
      if (!pieces.length) {
        current.text = current.text ? `${current.text}\n${trimmed}` : trimmed;
        continue;
      }
      pieces.forEach((piece, i) => {
        const before = piece.before.trim();
        if (before && current) current.text = current.text ? `${current.text}${i === 0 ? '\n' : ' '}${before}` : before;
        // 줄 맨 앞의 [시각]은 항상 새 문단, 문장 사이 [시각]은 앞 문단이 짧으면 이어 붙입니다
        const atLineStart = i === 0 && !before;
        const tooShort = !atLineStart && current && current.text.replace(/\s+/g, '').length < MIN_SEGMENT_CHARS;
        if (tooShort) return;
        if (current) {
          current.text = current.text.trim();
          segments.push(current);
        }
        current = {
          id: `seg-${segments.length}`,
          timestamp: piece.timestamp,
          seconds: parseTimestampSeconds(piece.timestamp),
          text: '',
        };
      });
      const rest = tail.trim();
      if (rest) current.text = current.text ? `${current.text} ${rest}` : rest;
      continue;
    }

    // Header & metadata lines before first timestamp
    if (!trimmed || trimmed === '---') {
      continue;
    }

    if (!meta.title && trimmed.startsWith('#')) {
      const hMatch = HEADER_RE.exec(trimmed);
      if (hMatch) {
        if (hMatch[1] && !meta.date) meta.date = hMatch[1].trim();
        if (hMatch[2] && !meta.course) meta.course = hMatch[2].trim();
        if (hMatch[3]) meta.title = hMatch[3].trim();
      }
      continue;
    }

    const dateMatch = META_DATE_RE.exec(trimmed);
    if (dateMatch) {
      meta.date = dateMatch[1].trim();
      continue;
    }

    const courseMatch = META_COURSE_RE.exec(trimmed);
    if (courseMatch) {
      meta.course = courseMatch[1].trim();
      continue;
    }

    const sourceMatch = META_SOURCE_RE.exec(trimmed);
    if (sourceMatch) {
      meta.sourceFile = stripBackticks(sourceMatch[1]);
    }
  }

  if (current) {
    current.text = current.text.trim();
    segments.push(current);
  }

  return { meta, segments };
}
