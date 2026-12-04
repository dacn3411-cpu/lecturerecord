/**
 * @fileoverview '교수님 설명' 데이터(`data/pdfnotes/<강의 id>.json`)를 읽고,
 * 슬라이드 문구를 PDF 글자 위치와 맞춰 형광펜 상자를 계산하는 순수 로직 (DOM 비의존).
 *
 * 데이터는 봇(scripts/pdf_study.py)이 PDF와 녹음 전사본을 Gemini로 대조해 만듭니다.
 */

import { parseTimestampSeconds } from './transcript-parser.js';
import { driveDownloadUrl } from './drive-pdfs.js';

/** 비교용: 공백·문장부호를 없애고 소문자로. */
export function squashText(text) {
  return String(text ?? '')
    .normalize('NFC')
    .replace(/[\s·•▪◦‣\-–—_:;,.()[\]{}'"“”‘’]/g, '')
    .toLowerCase();
}

/** pdfnotes JSON 을 읽습니다. 없으면 null. */
export async function loadPdfNotes(lectureId, fetchImpl = globalThis.fetch) {
  if (!lectureId || !/^[0-9A-Za-z_-]{6,64}$/.test(lectureId)) return null;
  try {
    const resp = await fetchImpl(`data/pdfnotes/${lectureId}.json?t=${Date.now()}`);
    if (!resp.ok) return null;
    const data = await resp.json();
    return data && Array.isArray(data.pages) ? data : null;
  } catch {
    return null;
  }
}

/** 해당 쪽의 교수님 설명 목록. */
export function pointsForPage(notes, page) {
  const found = (notes?.pages || []).find((p) => Number(p.page) === Number(page));
  return found ? found.points || [] : [];
}

/** 설명이 있는 쪽 번호 목록 (시험 강조가 있는 쪽 표시 포함). */
export function notedPages(notes) {
  return (notes?.pages || [])
    .filter((p) => (p.points || []).length)
    .map((p) => ({ page: Number(p.page), count: p.points.length, exam: p.points.some((pt) => pt.exam) }));
}

/** "12:34" → 초. 잘못된 값은 null. */
export function timestampToSeconds(ts) {
  if (!ts || !/^\d{1,3}:\d{2}(?::\d{2})?$/.test(String(ts))) return null;
  return parseTimestampSeconds(String(ts));
}

/** 녹음 재생 주소. Drive 공개 파일은 구간 요청을 지원해서 원하는 시각부터 바로 들을 수 있습니다. */
export function audioUrlFor(notes) {
  return notes?.audio_drive_id ? driveDownloadUrl(notes.audio_drive_id) : '';
}

/**
 * 슬라이드 문구(quote)가 PDF 의 어느 글자 덩어리에 있는지 찾아 상자 목록을 돌려줍니다.
 * 띄어쓰기·줄바꿈이 달라도 찾고, 전체가 안 맞으면 앞/뒤를 줄여 가며(최소 4글자) 찾습니다.
 *
 * @param {Array<{ str: string, x: number, y: number, w: number, h: number }>} items - getPageTextBoxes 결과.
 * @param {string} quote - 슬라이드 문구.
 * @returns {Array<{ x: number, y: number, w: number, h: number }>}
 */
export function findQuoteBoxes(items, quote) {
  const target = squashText(quote);
  if (!target || !Array.isArray(items) || !items.length) return [];
  let joined = '';
  const spans = [];
  items.forEach((item, idx) => {
    const t = squashText(item.str);
    if (!t) return;
    spans.push({ idx, start: joined.length, end: joined.length + t.length });
    joined += t;
  });
  const boxesFor = (start, len) =>
    spans.filter((s) => s.start < start + len && s.end > start).map((s) => {
      const { x, y, w, h } = items[s.idx];
      return { x, y, w, h };
    });
  const tryFind = (needle) => {
    const at = joined.indexOf(needle);
    return at >= 0 ? boxesFor(at, needle.length) : null;
  };
  const whole = tryFind(target);
  if (whole) return whole;
  for (let len = target.length - 1; len >= 4; len -= 1) {
    const head = tryFind(target.slice(0, len));
    if (head) return head;
    const tail = tryFind(target.slice(target.length - len));
    if (tail) return tail;
  }
  return [];
}

/** PDF별 시험범위 (data/pdfnotes/exam_ranges.json). 없으면 빈 객체. */
export async function loadExamRanges(fetchImpl = globalThis.fetch) {
  try {
    const resp = await fetchImpl(`data/pdfnotes/exam_ranges.json?t=${Date.now()}`);
    if (!resp.ok) return {};
    const data = await resp.json();
    return data && typeof data.ranges === 'object' && data.ranges ? data.ranges : {};
  } catch {
    return {};
  }
}

/** 시험범위에 드는 쪽 번호 (제외한 쪽은 뺌). */
export function examPages(range, numPages = 0) {
  if (!range) return [];
  const start = Math.max(1, Number(range.start_page) || 1);
  const last = numPages ? Math.min(numPages, Number(range.end_page) || numPages) : Number(range.end_page) || start;
  const excluded = new Set((range.excluded_pages || []).map(Number));
  const out = [];
  for (let p = start; p <= last; p += 1) if (!excluded.has(p)) out.push(p);
  return out;
}

/** 시험범위 안에서 다음(dir=1)/이전(dir=-1) 쪽. 범위 밖에 있으면 그 방향의 가장 가까운 범위 쪽. 없으면 null. */
export function stepInPages(pages, current, dir) {
  if (!pages.length) return null;
  if (dir > 0) return pages.find((p) => p > current) ?? null;
  for (let i = pages.length - 1; i >= 0; i -= 1) if (pages[i] < current) return pages[i];
  return null;
}

/** 시험범위를 말한 발언 중 대표 하나 (시작 발언 우선, 녹음 시각이 있는 것). */
export function leadMarker(range) {
  const markers = range?.markers || [];
  const order = { start: 0, include: 1, end: 2, exclude: 3 };
  return markers.slice().sort((a, b) => (order[a.kind] ?? 9) - (order[b.kind] ?? 9) || (b.timestamp ? 1 : 0) - (a.timestamp ? 1 : 0))[0] || null;
}

/** 교재 연결 데이터(`data/booknotes/<강의 id>.json`, scripts/book_study.py 가 만듦). 없으면 null. */
export async function loadBookNotes(lectureId, fetchImpl = globalThis.fetch) {
  if (!lectureId || !/^[0-9A-Za-z_-]{6,64}$/.test(lectureId)) return null;
  try {
    const resp = await fetchImpl(`data/booknotes/${lectureId}.json?t=${Date.now()}`);
    if (!resp.ok) return null;
    const data = await resp.json();
    return data && data.book_id && Array.isArray(data.refs) && data.refs.length ? data : null;
  } catch {
    return null;
  }
}

/** 책 PDF 의 이 쪽에 연결된 항목. */
export function bookRefsForPage(book, page) {
  return (book?.refs || []).filter((r) => Number(r.page) === Number(page));
}

/** 이 슬라이드(쪽)에 적혀 있거나 연결된 책 항목. */
export function bookRefsForSlide(book, pdfId, slidePage) {
  if (!pdfId) return [];
  return (book?.refs || []).filter((r) => r.slide && r.slide.pdf_id === pdfId && Number(r.slide.page) === Number(slidePage));
}

/** 근거 표시: 녹음·슬라이드·책 본문 중 무엇으로 확인했는지. */
export function bookCheckLabels(ref) {
  const c = ref?.checks || {};
  const out = [];
  if (c.spoken) out.push('녹음');
  if (c.slide) out.push('슬라이드');
  if (c.text) out.push('책 본문');
  return out;
}

/**
 * 강의 원본 녹음의 Drive 파일 id (scripts/pdf_study.py 의 audio_drive_id_for_lecture 와 같은 규칙).
 * 'recordings/2026-12-03_사례기반 16.m4a' → 처리 기록(processed_drive_ids)에서 이름이 '사례기반 16.m4a' 인 항목.
 * 찾지 못하면 ''.
 */
export function audioDriveIdForLecture(lecture, processedDriveIds) {
  const squash = (t) => String(t ?? '').normalize('NFC').replace(/\s+/g, '').toLowerCase();
  const base = String(lecture?.source_file ?? '')
    .split(/[\\/]/)
    .pop()
    .replace(/^\d{4}-\d{2}-\d{2}_/, '');
  if (!base || !processedDriveIds || typeof processedDriveIds !== 'object') return '';
  const target = squash(base);
  for (const [driveId, meta] of Object.entries(processedDriveIds)) {
    const name = meta && typeof meta === 'object' ? meta.name : '';
    if (name && squash(name) === target) return driveId;
  }
  return '';
}
