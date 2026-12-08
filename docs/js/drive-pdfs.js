/**
 * @fileoverview Google Drive 강의자료 PDF 목록(`data/pdfs.json`)을 강의와 짝짓고,
 * Drive 공개 파일을 브라우저에서 직접 내려받는 순수 로직 (Node + 브라우저 공용, DOM 비의존).
 *
 * PDF 원본은 GitHub에 올리지 않습니다. 목록만 저장소에 있고, 파일은 볼 때마다 Drive에서 받습니다.
 */

/** 사용자가 다루지 말라고 한 자료 (봇의 pdf_index.EXCLUDED_PDF_KEYWORDS 와 같게 유지). */
const EXCLUDED_NAME_KEYWORDS = ['정신작업치료사례'];

/** 제외 자료인지 (띄어쓰기 무시). */
export function isExcludedPdfName(name) {
  const key = String(name ?? '').normalize('NFC').replace(/\s+/g, '').toLowerCase();
  return EXCLUDED_NAME_KEYWORDS.some((k) => key.includes(k));
}

/** 공백을 없애고 소문자로 바꿔 과목명을 비교합니다. */
export function normalizeCourse(name) {
  return String(name ?? '')
    .normalize('NFC')
    .replace(/\s+/g, '')
    .toLowerCase();
}

/** 강의 제목에서 주차를 뽑습니다. "16주차 - ..." → 16 */
export function lectureWeek(lecture) {
  const m = String(lecture?.lecture_title ?? '').match(/(?<!\d)(\d{1,2})\s*주(?:차)?/);
  if (!m) return null;
  const week = Number(m[1]);
  return week >= 1 && week <= 20 ? week : null;
}

/**
 * 강의에 맞는 순서로 Drive PDF를 정렬합니다.
 * - exact: 같은 과목 + (같은 날짜 또는 같은 주차)
 * - course: 같은 과목
 * - other: 다른 과목
 *
 * @param {Array<object>} files - pdfs.json 의 files 배열.
 * @param {object | null} lecture - 선택한 강의 (course_name, recorded_date, lecture_title).
 * @returns {Array<{ file: object, match: 'exact' | 'course' | 'other' }>}
 */
export function rankDrivePdfsForLecture(files, lecture) {
  const list = Array.isArray(files) ? files.filter((f) => f && f.id) : [];
  const course = normalizeCourse(lecture?.course_name);
  const date = String(lecture?.recorded_date ?? '');
  const week = lectureWeek(lecture);
  const order = { exact: 0, course: 1, other: 2 };
  return list
    .map((file, idx) => {
      let match = 'other';
      if (course && normalizeCourse(file.course) === course) {
        const sameDate = date && file.date === date;
        const sameWeek = week != null && Number(file.week) === week;
        match = sameDate || sameWeek ? 'exact' : 'course';
      }
      return { file, match, idx };
    })
    .sort((a, b) => order[a.match] - order[b.match] || a.idx - b.idx)
    .map(({ file, match }) => ({ file, match }));
}

/** 강의에 딱 맞는 PDF가 하나뿐이면 그 파일을, 아니면 null 을 돌려줍니다 (자동으로 열지 판단용). */
export function pickAutoOpenPdf(files, lecture) {
  const exact = rankDrivePdfsForLecture(files, lecture).filter((r) => r.match === 'exact');
  return exact.length === 1 ? exact[0].file : null;
}

/** 이름 비교용 글자 2개 묶음. "5. 지각.pdf" → {'지각'} */
export function nameBigrams(text) {
  const core = String(text ?? '')
    .normalize('NFC')
    .replace(/\.pdf$/i, '')
    .replace(/^\s*\d+\s*[.)_-]?\s*/, '')
    .replace(/\d+\s*주(?:차)?/g, '')
    .replace(/[^0-9A-Za-z가-힣]/g, '')
    .toLowerCase();
  const out = new Set();
  for (let i = 0; i + 1 < core.length; i += 1) out.add(core.slice(i, i + 2));
  return out;
}

function newestFirst(a, b) {
  return String(b.recorded_date ?? '').localeCompare(String(a.recorded_date ?? ''));
}

/**
 * Drive PDF 를 골랐을 때 학습 패널에 띄울 강의를 고릅니다.
 * 1) 봇이 이 PDF 로 '교수님 설명'을 만든 강의 (가장 최근)
 * 2) 같은 과목 중 제목이 PDF 이름과 가장 많이 겹치는 강의 (같은 주차·날짜면 가산점)
 * 확실한 근거가 없으면 null (엉뚱한 강의를 띄우지 않음). 교재는 강의 하나에 묶지 않습니다.
 *
 * @param {object} file - pdfs.json 항목.
 * @param {Array<object>} lectures - lectures.json 의 강의 목록.
 * @param {Record<string, {pdf_id?: string}>} [pdfIndex] - data/pdfnotes/index.json.
 * @returns {object | null}
 */
export function pickLectureForPdf(file, lectures, pdfIndex = {}) {
  if (!file?.id || isBookFile(file)) return null;
  const list = Array.isArray(lectures) ? lectures.filter((l) => l && l.id) : [];
  const linked = list.filter((l) => pdfIndex?.[l.id]?.pdf_id === file.id).sort(newestFirst);
  if (linked.length) return linked[0];

  const course = normalizeCourse(file.course);
  if (!course) return null;
  const grams = nameBigrams(file.name);
  let best = null;
  let bestScore = 0;
  for (const lec of list.filter((l) => normalizeCourse(l.course_name) === course).sort(newestFirst)) {
    const title = nameBigrams(lec.lecture_title);
    let score = 0;
    grams.forEach((g) => {
      if (title.has(g)) score += 2;
    });
    const week = lectureWeek(lec);
    if (week != null && Number(file.week) === week) score += 3;
    if (file.date && file.date === lec.recorded_date) score += 3;
    if (score > bestScore) {
      best = lec;
      bestScore = score;
    }
  }
  return best;
}

/**
 * 학습 화면을 처음 열 때 띄울 강의: 마지막으로 본 강의가 남아 있으면 그것, 없으면 가장 최근 강의.
 * @param {Array<object>} lectures
 * @param {string} [lastId]
 * @returns {object | null}
 */
export function pickStartLecture(lectures, lastId = '') {
  const list = Array.isArray(lectures) ? lectures.filter((l) => l && l.id) : [];
  return list.find((l) => l.id === lastId) || [...list].sort(newestFirst)[0] || null;
}

const DRIVE_KEY_STORAGE = 'lr.driveApiKey';

/**
 * 이 기기에 저장한 Google Drive API 키 (없으면 '').
 * 키는 저장소·서버에 올리지 않고 이 브라우저(localStorage)에만 둡니다.
 */
export function getDriveApiKey() {
  try {
    return String(globalThis.localStorage?.getItem(DRIVE_KEY_STORAGE) || '').trim();
  } catch {
    return '';
  }
}

/** Drive API 키 저장 (빈 값이면 지움). */
export function setDriveApiKey(key) {
  try {
    const clean = String(key || '').trim();
    if (clean) globalThis.localStorage?.setItem(DRIVE_KEY_STORAGE, clean);
    else globalThis.localStorage?.removeItem(DRIVE_KEY_STORAGE);
  } catch {
    // 저장 공간을 쓸 수 없는 브라우저(시크릿 모드 등)
  }
}

/**
 * Drive 중계 서버(Cloudflare Worker, worker/drive-proxy.js) 주소. 비밀값이 아니라 저장소에 둡니다.
 * 비어 있으면 중계 없이 Drive API 키(있을 때) 또는 Drive 주소로 바로 받습니다.
 */
export const DRIVE_PROXY_URL = 'https://lr-drive.dacn3411.workers.dev';
let driveProxyUrl = DRIVE_PROXY_URL;

/** 중계 서버 주소 바꾸기 (테스트·임시 확인용). 빈 값이면 중계를 쓰지 않습니다. */
export function setDriveProxyUrl(url) {
  driveProxyUrl = String(url || '').trim();
}

/**
 * Drive 공개 파일 다운로드 주소.
 * Drive 는 다른 사이트(이 앱)에서 drive.usercontent 주소로 받는 요청을 403으로 막기 때문에,
 * 1) 중계 서버가 있으면 그 주소(키 불필요), 2) 이 기기에 API 키가 있으면 Drive API 주소를 씁니다.
 */
export function driveDownloadUrl(fileId, apiKey = getDriveApiKey(), proxy = driveProxyUrl) {
  if (proxy) {
    const url = `${String(proxy).replace(/\/+$/, '')}/file/${encodeURIComponent(fileId)}`;
    // 중계 서버는 로그인한 사람만 씁니다. <audio> 는 헤더를 못 붙여서 주소에 토큰을 붙입니다 (js/gateway.js)
    const gw = globalThis.LRGateway;
    return gw && typeof gw.token === 'function' ? gw.withToken(url, gw.token()) : url;
  }
  if (apiKey) {
    return `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(fileId)}?alt=media&key=${encodeURIComponent(apiKey)}`;
  }
  return `https://drive.usercontent.google.com/download?id=${encodeURIComponent(fileId)}&export=download&confirm=t`;
}

/** Drive 가 브라우저 요청을 막았을 때의 오류. code 가 'DRIVE_KEY_NEEDED' 면 화면에서 키 입력 버튼을 보여 줍니다. */
export function driveBlockedError() {
  if (driveProxyUrl) {
    const err = new Error('강의자료 서버에 연결하지 못했습니다. 인터넷 연결을 확인하고 잠시 뒤 다시 시도해 주세요.');
    err.code = 'DRIVE_NETWORK';
    return err;
  }
  const hasKey = Boolean(getDriveApiKey());
  const err = new Error(
    hasKey
      ? 'Drive에 연결하지 못했습니다. 인터넷 연결을 확인하고, 계속 안 되면 Drive API 키를 다시 확인해 주세요.'
      : 'Google Drive가 이 앱에서 파일을 바로 받는 것을 막고 있어요. Drive API 키를 한 번 넣어 주면 열 수 있어요.'
  );
  err.code = hasKey ? 'DRIVE_NETWORK' : 'DRIVE_KEY_NEEDED';
  return err;
}

/** Drive API 응답 오류 메시지 (키가 틀렸거나 API 가 꺼진 경우 포함). */
function driveHttpError(status, what) {
  if (!driveProxyUrl && getDriveApiKey() && (status === 400 || status === 403)) {
    const err = new Error('Drive API 키가 올바르지 않거나 Google Cloud에서 Drive API가 꺼져 있어요. 키를 확인해 주세요.');
    err.code = 'DRIVE_KEY_INVALID';
    return err;
  }
  if (driveProxyUrl) {
    return new Error(
      status === 401
        ? '로그인이 만료됐어요. 페이지를 새로고침해 비밀번호를 다시 넣어 주세요.'
        : status === 403 || status === 404
          ? `이 ${what}을(를) 찾지 못했습니다. 강의자료 목록이 바뀌었을 수 있어요. 잠시 뒤 다시 시도해 주세요.`
          : `${what}을(를) 받지 못했습니다 (HTTP ${status}). 잠시 뒤 다시 시도해 주세요.`
    );
  }
  return new Error(
    status === 403 || status === 404
      ? `Drive에서 이 ${what}을(를) 열 수 없습니다. 파일 공유가 "링크가 있는 모든 사용자"로 되어 있는지 확인해 주세요.`
      : `Drive에서 ${what}을(를) 받지 못했습니다 (HTTP ${status}).`
  );
}

/** 내려받은 데이터가 진짜 PDF인지 (`%PDF` 로 시작하는지) 확인합니다. */
export function isPdfBytes(buffer) {
  if (!buffer || buffer.byteLength < 5) return false;
  const head = new Uint8Array(buffer, 0, Math.min(1024, buffer.byteLength));
  for (let i = 0; i + 3 < head.length; i += 1) {
    if (head[i] === 0x25 && head[i + 1] === 0x50 && head[i + 2] === 0x44 && head[i + 3] === 0x46) return true;
  }
  return false;
}

/**
 * zip 중앙 디렉터리를 읽어 항목 목록을 돌려줍니다 (봇의 Python `zipfile.infolist()` 와 같은 순서).
 *
 * @param {ArrayBuffer | Uint8Array} buffer - zip 데이터.
 * @returns {Array<{ method: number, compSize: number, size: number, offset: number }>}
 */
export function parseZipDirectory(buffer) {
  const u8 = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const view = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  let eocd = -1;
  for (let i = u8.length - 22; i >= Math.max(0, u8.length - 65557); i -= 1) {
    if (view.getUint32(i, true) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) throw new Error('zip 파일이 아니거나 손상되었습니다.');
  const count = view.getUint16(eocd + 10, true);
  let p = view.getUint32(eocd + 16, true);
  if (count === 0xffff || p === 0xffffffff) throw new Error('너무 큰 zip(ZIP64)은 열 수 없습니다. PDF로 풀어서 올려 주세요.');
  const entries = [];
  for (let i = 0; i < count; i += 1) {
    if (view.getUint32(p, true) !== 0x02014b50) throw new Error('zip 목록을 읽지 못했습니다.');
    const nameLen = view.getUint16(p + 28, true);
    const extraLen = view.getUint16(p + 30, true);
    const commentLen = view.getUint16(p + 32, true);
    entries.push({
      method: view.getUint16(p + 10, true),
      compSize: view.getUint32(p + 20, true),
      size: view.getUint32(p + 24, true),
      offset: view.getUint32(p + 42, true),
    });
    p += 46 + nameLen + extraLen + commentLen;
  }
  return entries;
}

/**
 * zip 에서 index 번째 파일을 꺼냅니다. 압축(deflate)은 브라우저 내장 DecompressionStream 으로 풉니다.
 *
 * @param {ArrayBuffer | Uint8Array} buffer - zip 데이터.
 * @param {number} index - 중앙 디렉터리 순서 (pdfs.json 의 zip_index).
 * @returns {Promise<ArrayBuffer>}
 */
export async function extractZipEntry(buffer, index) {
  const u8 = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const entry = parseZipDirectory(u8)[Number(index)];
  if (!entry) throw new Error('zip 안에서 PDF를 찾지 못했습니다. 목록이 갱신될 때까지 기다려 주세요.');
  const view = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  if (view.getUint32(entry.offset, true) !== 0x04034b50) throw new Error('zip 파일이 손상되었습니다.');
  const start = entry.offset + 30 + view.getUint16(entry.offset + 26, true) + view.getUint16(entry.offset + 28, true);
  const raw = u8.slice(start, start + entry.compSize);
  if (entry.method === 0) return raw.buffer;
  if (entry.method !== 8) throw new Error('지원하지 않는 zip 압축 방식입니다. PDF로 풀어서 올려 주세요.');
  const stream = new Blob([raw]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
  return new Response(stream).arrayBuffer();
}

const zipCache = new Map();

async function fetchDriveBytes(fileId, fetchImpl) {
  let resp;
  try {
    resp = await fetchImpl(driveDownloadUrl(fileId));
  } catch {
    throw driveBlockedError();
  }
  if (!resp.ok) {
    throw driveHttpError(resp.status, '파일');
  }
  return resp.arrayBuffer();
}

/**
 * Drive 에서 PDF 를 받아 ArrayBuffer 로 돌려줍니다.
 * pdfs.json 항목이 zip 안의 PDF(zip_id)면 zip 을 받아 그 PDF 만 꺼냅니다.
 *
 * @param {string | object} fileOrId - Drive 파일 id 또는 pdfs.json 항목.
 * @param {typeof fetch} [fetchImpl] - 테스트용 fetch.
 * @returns {Promise<ArrayBuffer>}
 */
export async function fetchDrivePdf(fileOrId, fetchImpl = globalThis.fetch) {
  if (fileOrId && typeof fileOrId === 'object' && fileOrId.repo_path) {
    let resp;
    try {
      resp = await fetchImpl(fileOrId.repo_path);
    } catch {
      throw driveBlockedError();
    }
    if (!resp.ok) {
      throw driveHttpError(resp.status, 'PDF');
    }
    const buffer = await resp.arrayBuffer();
    if (!isPdfBytes(buffer)) {
      throw new Error('PDF 대신 다른 내용이 왔습니다. 잠시 뒤 다시 시도해 주세요.');
    }
    return buffer;
  }
  if (fileOrId && typeof fileOrId === 'object' && fileOrId.zip_id) {
    const zipId = fileOrId.zip_id;
    if (!zipCache.has(zipId)) {
      zipCache.set(zipId, fetchDriveBytes(zipId, fetchImpl).catch((err) => {
        zipCache.delete(zipId);
        throw err;
      }));
    }
    const zipBuf = await zipCache.get(zipId);
    const pdf = await extractZipEntry(zipBuf, fileOrId.zip_index);
    if (!isPdfBytes(pdf)) throw new Error('zip 안 파일이 PDF가 아닙니다.');
    return pdf;
  }
  const fileId = typeof fileOrId === 'object' ? fileOrId?.id : fileOrId;
  let resp;
  try {
    resp = await fetchImpl(driveDownloadUrl(fileId));
  } catch {
    throw driveBlockedError();
  }
  if (!resp.ok) {
    throw driveHttpError(resp.status, 'PDF');
  }
  const buffer = await resp.arrayBuffer();
  if (!isPdfBytes(buffer)) {
    throw new Error('PDF 대신 다른 내용이 왔습니다. 잠시 뒤 다시 시도해 주세요.');
  }
  return buffer;
}

/** pdfs.json 을 읽어 files 배열을 돌려줍니다. 없거나 깨졌으면 빈 배열. */
export async function loadDrivePdfIndex(url = 'data/pdfs.json', fetchImpl = globalThis.fetch) {
  try {
    const resp = await fetchImpl(`${url}?t=${Date.now()}`);
    if (!resp.ok) return [];
    const data = await resp.json();
    return Array.isArray(data?.files) ? data.files.filter((f) => !isExcludedPdfName(f?.name)) : [];
  } catch {
    return [];
  }
}

/** 교재(책)처럼 커서 통째로 받지 않고 필요한 쪽만 받아야 하는 PDF 인지. */
export function isBookFile(file) {
  if (!file || file.zip_id || file.repo_path) return false;
  return file.kind === 'book' || (Number.isInteger(file.size) && file.size >= 40 * 1024 * 1024);
}

/**
 * 큰 PDF 를 Range 요청으로 필요한 부분만 받는 소스 (pdf-engine 의 openPdf 에 넘김).
 * 처음 1KB 를 받아 Drive 가 부분 받기(206)를 지원하고 PDF 가 맞는지 먼저 확인합니다.
 *
 * @param {object} file - pdfs.json 항목 (id, size 필요).
 * @param {{ fetchImpl?: typeof fetch, onError?: (err: Error) => void }} [opts]
 * @returns {Promise<{ rangeLength: number, requestRange: Function, onError?: Function }>}
 */
export async function driveRangeSource(file, { fetchImpl = globalThis.fetch, onError } = {}) {
  const size = Number(file?.size);
  if (!file?.id || !Number.isInteger(size) || size <= 0) {
    throw new Error('책 PDF 크기 정보가 아직 없어요. 자료 목록이 갱신될 때까지 기다려 주세요.');
  }
  const url = driveDownloadUrl(file.id);
  const requestRange = async (begin, end) => {
    let resp;
    try {
      resp = await fetchImpl(url, { headers: { Range: `bytes=${begin}-${end - 1}` } });
    } catch {
      throw driveBlockedError();
    }
    if (resp.status !== 206) {
      if (!resp.ok) throw driveHttpError(resp.status, '책 PDF');
      throw new Error(`교재 PDF의 필요한 부분을 받지 못했습니다 (HTTP ${resp.status}).`);
    }
    return new Uint8Array(await resp.arrayBuffer());
  };
  const head = await requestRange(0, Math.min(1024, size));
  if (!isPdfBytes(head.buffer)) {
    throw new Error('PDF 대신 다른 내용이 왔습니다. 잠시 뒤 다시 시도해 주세요.');
  }
  return { rangeLength: size, requestRange, onError };
}
