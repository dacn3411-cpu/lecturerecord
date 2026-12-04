/**
 * @fileoverview 비공개 데이터 관문(Cloudflare Worker) 연결: 공용 비밀번호 로그인 + 데이터 주소 바꾸기.
 *
 * 강의 노트·전사본·할 일 같은 데이터는 비공개 저장소(lecturerecord-data)에 있고,
 * 이 사이트(공개)는 관문 서버를 거쳐 로그인한 사람에게만 데이터를 받습니다.
 *
 * 이 스크립트는 다른 스크립트보다 먼저 불러야 합니다(일반 <script>, 모듈 아님).
 * - window.fetch 를 감싸서 `data/...`, `raw.githubusercontent.com/.../lecturerecord/...` 요청을
 *   관문 주소(/repo/<경로>)로 바꾸고 로그인 토큰을 붙입니다. 그래서 기존 코드를 거의 고치지 않아도 됩니다.
 * - 로그인 토큰이 없거나 만료됐으면 비밀번호 입력 화면을 띄웁니다.
 * - <audio> 처럼 헤더를 못 붙이는 곳은 LRGateway.authUrl() 로 주소에 토큰을 붙입니다.
 *
 * Node 테스트에서는 window 가 없으므로 순수 함수만 내보냅니다.
 */
(function initGateway(root) {
  'use strict';

  var GATEWAY_URL = 'https://lr-drive.dacn3411.workers.dev';
  var SESSION_KEY = 'lr.session';
  var SITE_PATH = '/lecturerecord/';
  var RAW_PREFIX = 'https://raw.githubusercontent.com/dacn3411-cpu/lecturerecord/main/';
  var READABLE = ['docs/data/', 'notes/', 'transcripts/', 'recordings/'];

  function isReadable(path) {
    return (
      typeof path === 'string' &&
      path.indexOf('..') === -1 &&
      READABLE.some(function (p) {
        return path.indexOf(p) === 0;
      })
    );
  }

  /**
   * 데이터 요청 주소를 관문 주소로 바꿉니다. 데이터가 아니면 null.
   * @param {string} input - fetch 에 넘긴 주소 (상대 주소 가능).
   * @param {string} pageHref - 현재 페이지 주소 (상대 주소 기준).
   * @returns {string | null}
   */
  function rewriteDataUrl(input, pageHref) {
    var u;
    try {
      u = new URL(String(input), pageHref);
    } catch (e) {
      return null;
    }
    var page;
    try {
      page = new URL(pageHref);
    } catch (e) {
      return null;
    }
    var repoPath = null;
    if (u.href.indexOf(RAW_PREFIX) === 0) {
      repoPath = decodeURIComponent(u.pathname.slice('/dacn3411-cpu/lecturerecord/main/'.length));
    } else if (u.origin === page.origin) {
      // GitHub Pages: /lecturerecord/data/x.json, 로컬 서버(docs 가 루트): /data/x.json
      var base = page.pathname.indexOf(SITE_PATH) === 0 ? SITE_PATH : '/';
      if (u.pathname.indexOf(base + 'data/') === 0) {
        repoPath = 'docs/' + decodeURIComponent(u.pathname.slice(base.length));
      }
    }
    if (!repoPath || !isReadable(repoPath)) return null;
    var encoded = repoPath
      .split('/')
      .map(function (s) {
        return encodeURIComponent(s);
      })
      .join('/');
    return GATEWAY_URL + '/repo/' + encoded + u.search;
  }

  /** 저장된 로그인 토큰 (없거나 만료면 ''). */
  function sessionToken(storage, nowSec) {
    try {
      var raw = storage && storage.getItem(SESSION_KEY);
      if (!raw) return '';
      var s = JSON.parse(raw);
      if (!s || !s.token || Number(s.expires) <= nowSec) return '';
      return String(s.token);
    } catch (e) {
      return '';
    }
  }

  /** 주소에 토큰을 붙입니다 (헤더를 못 쓰는 <audio> 등). */
  function withToken(url, token) {
    if (!token) return url;
    return url + (url.indexOf('?') === -1 ? '?' : '&') + 's=' + encodeURIComponent(token);
  }

  var api = {
    GATEWAY_URL: GATEWAY_URL,
    SESSION_KEY: SESSION_KEY,
    rewriteDataUrl: rewriteDataUrl,
    sessionToken: sessionToken,
    withToken: withToken,
    isReadable: isReadable,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (!root || !root.document || !root.fetch) return;

  var storage = null;
  try {
    storage = root.localStorage;
  } catch (e) {
    storage = null;
  }
  function currentToken() {
    return sessionToken(storage, Math.floor(Date.now() / 1000));
  }

  var loginShown = false;
  function showLogin(message) {
    if (loginShown) return;
    loginShown = true;
    var render = function () {
      var wrap = document.createElement('div');
      wrap.id = 'lr-login';
      wrap.setAttribute('role', 'dialog');
      wrap.setAttribute('aria-modal', 'true');
      wrap.innerHTML =
        '<style>' +
        '#lr-login{position:fixed;inset:0;z-index:2147483000;display:flex;align-items:center;justify-content:center;padding:16px;background:#f4f6f8;font-family:Pretendard,system-ui,sans-serif;color:#17212b}' +
        '@media (prefers-color-scheme: dark){#lr-login{background:#0f141a;color:#e6edf3}#lr-login .box{background:#161d25;border-color:#2a3542}#lr-login input{background:#0f141a;color:#e6edf3;border-color:#2a3542}}' +
        '#lr-login .box{width:100%;max-width:360px;background:#fff;border:1px solid #dde3ea;border-radius:16px;padding:28px 24px}' +
        '#lr-login h1{margin:0 0 6px;font-size:1.25rem;font-weight:600}' +
        '#lr-login p{margin:0 0 20px;font-size:.9rem;opacity:.75;line-height:1.5}' +
        '#lr-login input{width:100%;box-sizing:border-box;padding:12px 14px;font-size:1rem;border:1px solid #cfd6de;border-radius:10px;margin-bottom:12px}' +
        '#lr-login button{width:100%;padding:12px;font-size:1rem;font-weight:600;border:0;border-radius:10px;background:#0b72c6;color:#fff;cursor:pointer}' +
        '#lr-login button:disabled{opacity:.6}' +
        '#lr-login .err{min-height:1.2em;margin:10px 0 0;font-size:.85rem;color:#c62828}' +
        '</style>' +
        '<form class="box" autocomplete="on">' +
        '<h1>TaskBoard</h1>' +
        '<p>강의 노트와 일정은 비공개예요. 비밀번호를 넣어 주세요. 이 기기에서는 30일 동안 다시 묻지 않습니다.</p>' +
        '<input type="password" name="password" autocomplete="current-password" placeholder="비밀번호" aria-label="비밀번호" required />' +
        '<button type="submit">들어가기</button>' +
        '<p class="err" role="alert"></p>' +
        '</form>';
      document.body.appendChild(wrap);
      var form = wrap.querySelector('form');
      var input = wrap.querySelector('input');
      var btn = wrap.querySelector('button');
      var err = wrap.querySelector('.err');
      if (message) err.textContent = message;
      input.focus();
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        btn.disabled = true;
        err.textContent = '';
        rawFetch(GATEWAY_URL + '/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password: input.value }),
        })
          .then(function (resp) {
            return resp.json().then(function (body) {
              if (!resp.ok || !body.token) throw new Error(body.error || '로그인하지 못했습니다.');
              try {
                storage.setItem(SESSION_KEY, JSON.stringify(body));
              } catch (e2) {
                throw new Error('이 브라우저는 로그인을 저장할 수 없어요 (시크릿 모드인지 확인해 주세요).');
              }
              root.location.reload();
            });
          })
          .catch(function (e3) {
            err.textContent = e3 && e3.message && !/fetch/i.test(e3.message) ? e3.message : '서버에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.';
            btn.disabled = false;
          });
      });
    };
    if (document.body) render();
    else document.addEventListener('DOMContentLoaded', render);
  }

  var rawFetch = root.fetch.bind(root);
  root.fetch = function gatewayFetch(input, init) {
    var href = typeof input === 'string' ? input : input && input.url;
    var target = href ? rewriteDataUrl(href, root.location.href) : null;
    var isGateway = !target && href && String(href).indexOf(GATEWAY_URL + '/') === 0 && String(href).indexOf('/login') === -1;
    if (!target && !isGateway) return rawFetch(input, init);
    var token = currentToken();
    if (!token) {
      showLogin('');
      return Promise.reject(new Error('로그인이 필요합니다.'));
    }
    var opts = Object.assign({}, init || {});
    var headers = new Headers(opts.headers || (typeof input === 'object' && input.headers) || {});
    headers.set('Authorization', 'Bearer ' + token);
    opts.headers = headers;
    delete opts.cache;
    return rawFetch(target || href, opts).then(function (resp) {
      if (resp.status === 401) {
        try {
          storage.removeItem(SESSION_KEY);
        } catch (e) {
          /* 무시 */
        }
        showLogin('로그인이 만료됐어요. 다시 넣어 주세요.');
      }
      return resp;
    });
  };

  root.LRGateway = Object.assign({}, api, {
    token: currentToken,
    /** 관문 주소 + 토큰 (audio src 등). repoPath 는 저장소 기준 경로. */
    authUrl: function (url) {
      var target = rewriteDataUrl(url, root.location.href) || url;
      return withToken(target, currentToken());
    },
    logout: function () {
      try {
        storage.removeItem(SESSION_KEY);
      } catch (e) {
        /* 무시 */
      }
      root.location.reload();
    },
  });

  if (!currentToken()) showLogin('');
})(typeof window !== 'undefined' ? window : undefined);
