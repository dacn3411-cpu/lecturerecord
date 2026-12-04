/**
 * @fileoverview Browser data loader for `lectures.json`, lecture transcripts, and lecture notes.
 * Uses 3-tier URL resolution (`url-resolver.js`), parses transcripts (`transcript-parser.js`),
 * and caches fetched payloads in `study-store.js`. Zero DOM creation.
 */

import { buildFetchCandidates } from './url-resolver.js';
import { parseTranscriptMarkdown } from './transcript-parser.js';

const LECTURES_CACHE_KEY = '__lectures_index__';

/**
 * Append a cache-busting timestamp query parameter to a URL.
 *
 * @param {string} url - Base URL.
 * @returns {string} URL with `t=<timestamp>` query parameter.
 */
function withCacheBuster(url) {
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}t=${Date.now()}`;
}

/**
 * Fetch and normalize `data/lectures.json`, caching in `store` when provided
 * and falling back to the cached copy on network or parse failure.
 *
 * @param {object} [options] - Loader options.
 * @param {string} [options.url='data/lectures.json'] - URL to lectures index JSON.
 * @param {typeof fetch} [options.fetchImpl] - Custom fetch implementation (for testing).
 * @param {object | null} [options.store] - Optional study store supporting `cacheTranscript` / `getCachedTranscript`.
 * @returns {Promise<{ lectures: Array<object>, tasks: Array<object>, processed_drive_ids: object }>}
 *   Normalized lectures and tasks, plus the recording names by Drive id (for the "녹음 듣기" button).
 */
/** 녹음 처리 기록에서 이름만 남깁니다 (캐시를 작게 유지). */
function slimDriveIds(raw) {
  const out = {};
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
  for (const [id, meta] of Object.entries(raw)) {
    if (meta && typeof meta === 'object' && typeof meta.name === 'string' && meta.name) out[id] = { name: meta.name };
  }
  return out;
}

export async function loadLecturesIndex(options = {}) {
  const url = typeof options.url === 'string' && options.url.trim() ? options.url.trim() : 'data/lectures.json';
  const fetchImpl = options.fetchImpl || globalThis.fetch;
  const store = options.store || null;

  try {
    if (typeof fetchImpl !== 'function') {
      throw new Error('fetch is not available');
    }
    const res = await fetchImpl(withCacheBuster(url));
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} loading ${url}`);
    }
    const data = await res.json();
    const normalized = {
      lectures: Array.isArray(data?.lectures) ? data.lectures : [],
      tasks: Array.isArray(data?.tasks) ? data.tasks : [],
      processed_drive_ids: slimDriveIds(data?.processed_drive_ids),
    };
    if (store && typeof store.cacheTranscript === 'function') {
      try {
        await store.cacheTranscript(LECTURES_CACHE_KEY, JSON.stringify(normalized));
      } catch {
        // Ignore cache write errors
      }
    }
    return normalized;
  } catch (err) {
    if (store && typeof store.getCachedTranscript === 'function') {
      try {
        const cached = await store.getCachedTranscript(LECTURES_CACHE_KEY);
        if (cached) {
          const parsed = JSON.parse(cached);
          return {
            lectures: Array.isArray(parsed?.lectures) ? parsed.lectures : [],
            tasks: Array.isArray(parsed?.tasks) ? parsed.tasks : [],
            processed_drive_ids: slimDriveIds(parsed?.processed_drive_ids),
          };
        }
      } catch {
        // Ignore cache read/parse errors
      }
    }
    throw err;
  }
}

/**
 * Resolve and fetch a repository-relative Markdown resource through cache and 3-tier candidates.
 *
 * @param {string} repoPath - Repository-relative path.
 * @param {object} [settings] - Resolution & fetch settings.
 * @param {object | null} [store] - Optional study store for caching.
 * @returns {Promise<{ status: 'ok' | 'missing' | 'error', text: string, source: string, error?: string }>}
 */
async function resolveMarkdownResource(repoPath, settings = {}, store = null) {
  const cleanPath = typeof repoPath === 'string' ? repoPath.trim() : '';
  if (!cleanPath) {
    return { status: 'missing', text: '', source: 'none' };
  }

  const opts = settings && typeof settings === 'object' ? settings : {};
  const forceRefresh = Boolean(opts.forceRefresh);
  const fetchImpl = opts.fetchImpl || globalThis.fetch;

  if (!forceRefresh && store && typeof store.getCachedTranscript === 'function') {
    try {
      const cached = await store.getCachedTranscript(cleanPath);
      if (typeof cached === 'string' && cached.length > 0) {
        return { status: 'ok', text: cached, source: 'cache' };
      }
    } catch {
      // Ignore cache read failures and proceed to network
    }
  }

  const candidates = buildFetchCandidates(cleanPath, opts);
  if (candidates.length === 0) {
    return { status: 'missing', text: '', source: 'none' };
  }
  if (typeof fetchImpl !== 'function') {
    return { status: 'error', text: '', source: 'none', error: 'fetch is not available' };
  }

  let sawNon404Error = false;
  let lastError = '';

  for (const candidate of candidates) {
    try {
      const res = await fetchImpl(candidate.url, { headers: candidate.headers });
      if (res.ok) {
        const text = await res.text();
        if (store && typeof store.cacheTranscript === 'function') {
          try {
            await store.cacheTranscript(cleanPath, text);
          } catch {
            // Ignore cache write errors
          }
        }
        return { status: 'ok', text, source: candidate.source };
      }
      if (res.status !== 404) {
        sawNon404Error = true;
        lastError = `HTTP ${res.status} (${candidate.source})`;
      }
    } catch (err) {
      sawNon404Error = true;
      lastError = err instanceof Error ? err.message : String(err);
    }
  }

  if (sawNon404Error) {
    return { status: 'error', text: '', source: 'none', error: lastError || 'Fetch failed' };
  }
  return { status: 'missing', text: '', source: 'none' };
}

/**
 * Load and parse a lecture's verbatim transcript Markdown.
 *
 * @param {object | null | undefined} lecture - Lecture object containing `transcript_path`.
 * @param {object} [settings] - `url-resolver` options plus optional `forceRefresh` and `fetchImpl`.
 * @param {object | null} [store] - Optional study store for caching.
 * @returns {Promise<{
 *   status: 'ok' | 'missing' | 'error',
 *   text: string,
 *   parsed: object | null,
 *   source: string,
 *   error?: string
 * }>}
 */
export async function loadTranscript(lecture, settings = {}, store = null) {
  const result = await resolveMarkdownResource(lecture?.transcript_path, settings, store);
  if (result.status !== 'ok') {
    return { ...result, parsed: null };
  }
  return {
    ...result,
    parsed: parseTranscriptMarkdown(result.text),
  };
}

/**
 * Load a lecture's structured summary/study note Markdown.
 *
 * @param {object | null | undefined} lecture - Lecture object containing `note_path`.
 * @param {object} [settings] - `url-resolver` options plus optional `forceRefresh` and `fetchImpl`.
 * @param {object | null} [store] - Optional study store for caching.
 * @returns {Promise<{
 *   status: 'ok' | 'missing' | 'error',
 *   text: string,
 *   source: string,
 *   error?: string
 * }>}
 */
export async function loadNote(lecture, settings = {}, store = null) {
  return resolveMarkdownResource(lecture?.note_path, settings, store);
}
