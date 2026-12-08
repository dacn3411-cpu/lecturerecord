/**
 * @fileoverview Cloudflare Worker: 학습 앱의 비공개 데이터 관문(게이트웨이).
 *
 * 하는 일
 * 1. 공용 비밀번호 로그인: POST /login {password} → 30일짜리 서명 토큰
 * 2. 비공개 데이터 전달: GET /repo/<경로> (로그인 필요) → 비공개 저장소(DATA_REPO)의 파일
 *    읽을 수 있는 경로는 docs/data/, notes/, transcripts/ 아래뿐입니다.
 * 3. 캘린더 구독: GET /calendar/<비밀 토큰>.ics → docs/calendar.ics (삼성 캘린더는 로그인을 못 해서 비밀 주소로)
 *    GET /calendar-url (로그인 필요) → 구독 주소 알려 주기
 * 4. Drive 중계: GET /file/<Drive id>?s=<토큰> (로그인 필요) → Drive 공개 파일을 받아 흘려보냄 (Range 지원)
 *    Drive 는 다른 사이트의 브라우저 요청을 막지만 서버 요청은 막지 않습니다. 앱 목록에 있는 id만 중계합니다.
 *    R2 버킷(FILES, wrangler.toml)에 있으면 R2 에서 바로 주고, 없으면 Drive 에서 통째로 받을 때 R2 에도 복사해 둡니다.
 *
 * 비밀값 (Cloudflare 대시보드 → lr-drive → Settings → Variables and Secrets 에서 'Secret' 으로 등록, 저장소에 넣지 않음)
 * - GITHUB_TOKEN: 비공개 데이터 저장소 Contents 읽기 권한이 있는 GitHub 토큰
 * - SITE_PASSWORD: 앱에 들어갈 때 쓰는 공용 비밀번호 (바꾸면 모든 기기가 다시 로그인)
 */

export const DATA_REPO = 'dacn3411-cpu/lecturerecord-data';
export const DATA_BRANCH = 'main';
export const ALLOWED_ORIGINS = ['https://dacn3411-cpu.github.io', 'http://localhost:8765'];
export const READABLE_PREFIXES = ['docs/data/', 'notes/', 'transcripts/'];
const SESSION_DAYS = 30;
const LIST_TTL_MS = 5 * 60 * 1000;
const ID_RE = /^[A-Za-z0-9_-]{20,100}$/;
const PASS_HEADERS = ['content-type', 'content-length', 'content-range', 'accept-ranges', 'last-modified', 'etag'];
const CONTENT_TYPES = {
  json: 'application/json; charset=utf-8',
  md: 'text/markdown; charset=utf-8',
  txt: 'text/plain; charset=utf-8',
  ics: 'text/calendar; charset=utf-8',
  pdf: 'application/pdf',
};

const encoder = new TextEncoder();

function b64url(bytes) {
  let s = '';
  new Uint8Array(bytes).forEach((b) => {
    s += String.fromCharCode(b);
  });
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function hmac(env, message) {
  const key = await crypto.subtle.importKey(
    'raw',
    encoder.encode(`${env.SITE_PASSWORD}|${env.GITHUB_TOKEN}`),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign']
  );
  return b64url(await crypto.subtle.sign('HMAC', key, encoder.encode(message)));
}

/** 길이가 달라도 시간이 같게 비교합니다. */
function safeEqual(a, b) {
  const x = encoder.encode(String(a));
  const y = encoder.encode(String(b));
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i += 1) diff |= (x[i] || 0) ^ (y[i] || 0);
  return diff === 0;
}

/** 로그인 토큰 만들기: "<만료 시각>.<서명>" */
export async function makeSessionToken(env, now = Date.now()) {
  const exp = Math.floor(now / 1000) + SESSION_DAYS * 86400;
  return { token: `${exp}.${await hmac(env, `session:${exp}`)}`, expires: exp };
}

/** 로그인 토큰 확인. */
export async function verifySessionToken(env, token, now = Date.now()) {
  const m = String(token || '').match(/^(\d{9,12})\.([A-Za-z0-9_-]{20,})$/);
  if (!m || Number(m[1]) * 1000 < now) return false;
  return safeEqual(m[2], await hmac(env, `session:${m[1]}`));
}

/** 캘린더 비밀 주소 토큰 (비밀번호가 바뀌면 함께 바뀜). */
export async function calendarToken(env) {
  return (await hmac(env, 'calendar')).slice(0, 32);
}

/** 비공개 저장소에서 읽어도 되는 경로인지. */
export function isReadablePath(path) {
  const p = String(path || '');
  if (!p || p.includes('..') || p.includes('\\') || p.startsWith('/')) return false;
  return READABLE_PREFIXES.some((prefix) => p.startsWith(prefix));
}

function corsHeaders(origin) {
  const headers = new Headers();
  if (ALLOWED_ORIGINS.includes(origin)) {
    headers.set('Access-Control-Allow-Origin', origin);
    headers.set('Vary', 'Origin');
    headers.set('Access-Control-Allow-Methods', 'GET, HEAD, POST, OPTIONS');
    headers.set('Access-Control-Allow-Headers', 'Range, Authorization, Content-Type');
    headers.set('Access-Control-Expose-Headers', 'Content-Range, Content-Length, Accept-Ranges');
    headers.set('Access-Control-Max-Age', '86400');
  }
  return headers;
}

function textResponse(status, message, origin) {
  const headers = corsHeaders(origin);
  headers.set('Content-Type', 'text/plain; charset=utf-8');
  headers.set('Cache-Control', 'no-store');
  return new Response(message, { status, headers });
}

function jsonResponse(status, body, origin) {
  const headers = corsHeaders(origin);
  headers.set('Content-Type', 'application/json; charset=utf-8');
  headers.set('Cache-Control', 'no-store');
  return new Response(JSON.stringify(body), { status, headers });
}

/** 비공개 저장소의 파일을 GitHub API 로 읽습니다. */
async function fetchRepoFile(env, path, fetchImpl) {
  const encoded = path.split('/').map(encodeURIComponent).join('/');
  return fetchImpl(`https://api.github.com/repos/${DATA_REPO}/contents/${encoded}?ref=${DATA_BRANCH}`, {
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: 'application/vnd.github.raw',
      'User-Agent': 'lr-drive-gateway',
      'X-GitHub-Api-Version': '2022-11-28',
    },
  });
}

let listCache = { text: '', at: 0 };

/** 테스트용: 목록 캐시 비우기. */
export function resetAllowCache() {
  listCache = { text: '', at: 0 };
}

/** 이 앱 목록(자료·녹음)에 있는 Drive 파일 id 인지. 큰 JSON 은 파싱하지 않고 문자열로 찾습니다. */
export async function isAllowedId(env, id, fetchImpl = globalThis.fetch) {
  if (!ID_RE.test(String(id || ''))) return false;
  if (!listCache.text || Date.now() - listCache.at > LIST_TTL_MS) {
    const parts = await Promise.all(
      ['docs/data/pdfs.json', 'docs/data/lectures.json'].map(async (p) => {
        try {
          const resp = await fetchRepoFile(env, p, fetchImpl);
          return resp.ok ? await resp.text() : '';
        } catch {
          return '';
        }
      })
    );
    const text = parts.join('\n');
    if (text.trim()) listCache = { text, at: Date.now() };
  }
  return listCache.text.includes(`"${id}"`);
}

function bearerToken(request, url) {
  const auth = request.headers.get('Authorization') || '';
  const m = auth.match(/^Bearer\s+(.+)$/i);
  return m ? m[1].trim() : url.searchParams.get('s') || '';
}

function configured(env) {
  return Boolean(env?.GITHUB_TOKEN && env?.SITE_PASSWORD);
}

/**
 * 요청 처리 (Cloudflare Worker 의 fetch 핸들러).
 * @param {Request} request
 * @param {{ GITHUB_TOKEN?: string, SITE_PASSWORD?: string }} env
 * @param {typeof fetch} [fetchImpl] - 테스트용 fetch.
 * @param {{ waitUntil(p: Promise<unknown>): void }} [ctx] - R2 복사를 응답 뒤에도 이어 가기 위한 Worker ctx.
 */
export async function handleRequest(request, env = {}, fetchImpl = globalThis.fetch, ctx = null) {
  const origin = request.headers.get('Origin') || '';
  const url = new URL(request.url);
  if (request.method === 'OPTIONS') {
    return new Response(null, { status: 204, headers: corsHeaders(origin) });
  }
  if (origin && !ALLOWED_ORIGINS.includes(origin)) {
    return textResponse(403, '이 사이트에서는 쓸 수 없습니다.', origin);
  }
  if (!configured(env)) {
    return textResponse(503, '관문 서버 설정(GITHUB_TOKEN, SITE_PASSWORD)이 아직 없습니다.', origin);
  }

  // 1. 로그인
  if (url.pathname === '/login') {
    if (request.method !== 'POST') return textResponse(405, 'POST 로 보내 주세요.', origin);
    let password = '';
    try {
      password = String((await request.json())?.password || '');
    } catch {
      password = '';
    }
    if (!password || !safeEqual(password, env.SITE_PASSWORD)) {
      await new Promise((r) => setTimeout(r, 800));
      return jsonResponse(401, { error: '비밀번호가 맞지 않습니다.' }, origin);
    }
    return jsonResponse(200, await makeSessionToken(env), origin);
  }

  // 3. 캘린더 비밀 주소 (로그인 없이)
  const cal = url.pathname.match(/^\/calendar\/([A-Za-z0-9_-]{16,64})\.ics$/);
  if (cal) {
    if (!safeEqual(cal[1], await calendarToken(env))) return textResponse(404, '없는 주소입니다.', origin);
    const upstream = await fetchRepoFile(env, 'docs/calendar.ics', fetchImpl);
    if (!upstream.ok) return textResponse(upstream.status, '캘린더를 읽지 못했습니다.', origin);
    const headers = corsHeaders(origin);
    headers.set('Content-Type', CONTENT_TYPES.ics);
    headers.set('Cache-Control', 'private, max-age=300');
    return new Response(upstream.body, { status: 200, headers });
  }

  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return textResponse(405, 'GET 만 지원합니다.', origin);
  }

  // 여기부터는 로그인 필요
  if (!(await verifySessionToken(env, bearerToken(request, url)))) {
    return jsonResponse(401, { error: '로그인이 필요합니다.' }, origin);
  }

  if (url.pathname === '/calendar-url') {
    return jsonResponse(200, { url: `${url.origin}/calendar/${await calendarToken(env)}.ics` }, origin);
  }

  // 2. 비공개 데이터
  if (url.pathname.startsWith('/repo/')) {
    const path = decodeURIComponent(url.pathname.slice('/repo/'.length));
    if (!isReadablePath(path)) return textResponse(403, '읽을 수 없는 경로입니다.', origin);
    const upstream = await fetchRepoFile(env, path, fetchImpl);
    const headers = corsHeaders(origin);
    headers.set('Cache-Control', 'no-store');
    if (!upstream.ok) {
      headers.set('Content-Type', 'text/plain; charset=utf-8');
      return new Response(upstream.status === 404 ? '없는 파일입니다.' : '데이터를 읽지 못했습니다.', {
        status: upstream.status === 404 ? 404 : 502,
        headers,
      });
    }
    const ext = path.split('.').pop().toLowerCase();
    headers.set('Content-Type', CONTENT_TYPES[ext] || 'application/octet-stream');
    return new Response(request.method === 'HEAD' ? null : upstream.body, { status: 200, headers });
  }

  // 4. Drive 중계
  const m = url.pathname.match(/^\/file\/([^/]+)$/);
  if (!m) return textResponse(404, '사용법: /login, /repo/<경로>, /file/<Drive id>', origin);
  const id = decodeURIComponent(m[1]);
  if (!(await isAllowedId(env, id, fetchImpl))) {
    return textResponse(403, '이 앱 자료 목록에 없는 파일입니다.', origin);
  }
  const key = `drive/${id}`;
  if (env.FILES) {
    try {
      const obj = request.method === 'HEAD' ? await env.FILES.head(key) : await env.FILES.get(key, { range: request.headers });
      if (obj) return r2Response(obj, request, origin);
    } catch {
      // R2 가 안 되면 Drive 로 계속
    }
  }
  const upstreamHeaders = new Headers();
  const range = request.headers.get('Range');
  if (range) upstreamHeaders.set('Range', range);
  const upstream = await fetchImpl(
    `https://drive.usercontent.google.com/download?id=${encodeURIComponent(id)}&export=download&confirm=t`,
    { method: request.method, headers: upstreamHeaders, redirect: 'follow' }
  );
  const headers = corsHeaders(origin);
  for (const name of PASS_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) headers.set(name, value);
  }
  headers.set('Cache-Control', 'private, max-age=3600');
  let body = upstream.body;
  const len = Number(upstream.headers.get('content-length'));
  const type = upstream.headers.get('content-type') || 'application/octet-stream';
  // 통째로 받은 파일만 R2 에 복사 (Drive 의 확인 화면 HTML 은 제외)
  if (env.FILES && ctx && body && request.method === 'GET' && upstream.status === 200 && len > 0 && !type.startsWith('text/html')) {
    const [toClient, toR2] = body.tee();
    body = toClient;
    const sized = typeof FixedLengthStream === 'function' ? toR2.pipeThrough(new FixedLengthStream(len)) : toR2;
    ctx.waitUntil(env.FILES.put(key, sized, { httpMetadata: { contentType: type } }).catch(() => {}));
  }
  return new Response(body, { status: upstream.status, headers });
}

/** R2 객체를 Range 까지 맞춰 돌려줍니다. */
function r2Response(obj, request, origin) {
  const headers = corsHeaders(origin);
  obj.writeHttpMetadata(headers);
  headers.set('ETag', obj.httpEtag);
  headers.set('Accept-Ranges', 'bytes');
  headers.set('Cache-Control', 'private, max-age=3600');
  const r = request.method === 'GET' && request.headers.has('Range') ? obj.range : null;
  if (!r) {
    headers.set('Content-Length', String(obj.size));
    return new Response(obj.body || null, { status: 200, headers });
  }
  const offset = r.offset ?? obj.size - r.suffix;
  const length = r.length ?? obj.size - offset;
  headers.set('Content-Length', String(length));
  headers.set('Content-Range', `bytes ${offset}-${offset + length - 1}/${obj.size}`);
  return new Response(obj.body, { status: 206, headers });
}

export default {
  fetch(request, env, ctx) {
    return handleRequest(request, env, globalThis.fetch, ctx);
  },
};
