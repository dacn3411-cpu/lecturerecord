/**
 * @fileoverview Pure 3-tier URL candidate resolver for fetching lecture transcripts and notes.
 * Zero DOM/browser globals — safe for both browser ES modules and Node.js unit tests.
 */

const DEFAULT_OWNER = 'dacn3411-cpu';
const DEFAULT_REPO = 'lecturerecord';
const DEFAULT_BRANCH = 'main';

/**
 * Normalize and segment-encode a repository-relative path for safe URL construction.
 * Strips leading slashes and `./` prefixes, then applies `encodeURIComponent` per segment.
 *
 * @param {string} rawPath - Repository-relative path (e.g. `transcripts/삼킴재활/2026-12-02_강의.md`).
 * @returns {string} Segment-encoded path, or empty string if invalid/empty.
 */
export function encodeRepoPath(rawPath) {
  if (typeof rawPath !== 'string') {
    return '';
  }
  const stripped = rawPath.trim().replace(/^(\.\/+|\/+)+/, '');
  if (!stripped) {
    return '';
  }
  const segments = stripped.split('/').filter((seg) => seg.length > 0 && seg !== '.');
  if (segments.length === 0 || segments.some((seg) => seg === '..')) {
    return '';
  }
  return segments.map((seg) => encodeURIComponent(seg)).join('/');
}

/**
 * Build ordered fetch candidates for a repository-relative resource path.
 *
 * Resolution tiers:
 * 1. `local` (when `isLocal === true`): `../<encodedPath>`
 * 2. `raw` (when `owner` & `repo` are non-empty): `https://raw.githubusercontent.com/<owner>/<repo>/<branch>/<encodedPath>`
 * 3. `api` (when `token` is non-empty and `owner` & `repo` are non-empty): GitHub Contents API with raw accept header
 *
 * @param {string} path - Repository-relative path to transcript or note file.
 * @param {object} [options] - Resolution options.
 * @param {string} [options.owner='dacn3411-cpu'] - GitHub repository owner.
 * @param {string} [options.repo='lecturerecord'] - GitHub repository name.
 * @param {string} [options.branch='main'] - GitHub branch name.
 * @param {string} [options.token=''] - Optional GitHub personal access token for private/rate-limited fallback.
 * @param {boolean} [options.isLocal=false] - Whether running on localhost/127.0.0.1 where `../` resolves to repo root.
 * @returns {Array<{ url: string, headers: Record<string, string>, source: 'local' | 'raw' | 'api' }>} Ordered fetch candidates.
 */
export function buildFetchCandidates(path, options = {}) {
  const encodedPath = encodeRepoPath(path);
  if (!encodedPath) {
    return [];
  }

  const opts = options && typeof options === 'object' ? options : {};
  const owner = typeof opts.owner === 'string' ? opts.owner.trim() : DEFAULT_OWNER;
  const repo = typeof opts.repo === 'string' ? opts.repo.trim() : DEFAULT_REPO;
  const branch = typeof opts.branch === 'string' && opts.branch.trim()
    ? opts.branch.trim()
    : DEFAULT_BRANCH;
  const token = typeof opts.token === 'string' ? opts.token.trim() : '';
  const isLocal = Boolean(opts.isLocal);

  /** @type {Array<{ url: string, headers: Record<string, string>, source: 'local' | 'raw' | 'api' }>} */
  const candidates = [];

  if (isLocal) {
    candidates.push({
      url: `../${encodedPath}`,
      headers: {},
      source: 'local',
    });
  }

  if (owner && repo) {
    const encodedOwner = encodeURIComponent(owner);
    const encodedRepo = encodeURIComponent(repo);
    const encodedBranch = encodeURIComponent(branch);

    candidates.push({
      url: `https://raw.githubusercontent.com/${encodedOwner}/${encodedRepo}/${encodedBranch}/${encodedPath}`,
      headers: {},
      source: 'raw',
    });

    if (token) {
      candidates.push({
        url: `https://api.github.com/repos/${encodedOwner}/${encodedRepo}/contents/${encodedPath}?ref=${encodedBranch}`,
        headers: {
          Accept: 'application/vnd.github.raw+json',
          Authorization: `Bearer ${token}`,
        },
        source: 'api',
      });
    }
  }

  return candidates;
}
