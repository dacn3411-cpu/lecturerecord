/**
 * @fileoverview 잘못 올라간 강의 삭제 (학습 화면용). 태스크보드(app.js)의 [이 강의 삭제]와 같은 방식입니다.
 *
 * 1. 이 기기에서 바로 숨깁니다 (localStorage `lr_deleted_lectures`, 태스크보드와 같은 키).
 * 2. GitHub 토큰이 있으면 `lecture_delete` 요청(repository_dispatch)을 보내
 *    봇이 노트·전사본·할 일·노션 페이지를 지웁니다 (scripts/lecture_delete.py).
 * 3. 보내지 못한 것은 `lr_pending_lecture_deletes` 에 남겨 다음에 화면을 열 때 다시 보냅니다.
 */

export const DELETED_KEY = 'lr_deleted_lectures';
export const PENDING_KEY = 'lr_pending_lecture_deletes';

export function readIdList(storage, key) {
  try {
    const v = JSON.parse(storage?.getItem(key) || '[]');
    return Array.isArray(v) ? v.filter((x) => typeof x === 'string' && x) : [];
  } catch {
    return [];
  }
}

function writeIdList(storage, key, ids) {
  try {
    storage?.setItem(key, JSON.stringify(ids));
  } catch {
    /* 저장 실패(시크릿 모드 등)는 무시 */
  }
}

/** 태스크보드 설정 탭에 넣은 GitHub 저장소·토큰. */
export function getGitHubSettings(storage) {
  const get = (k) => {
    try {
      return storage?.getItem(k) || '';
    } catch {
      return '';
    }
  };
  return {
    owner: get('lr_github_owner') || 'dacn3411-cpu',
    repo: get('lr_github_repo') || 'lecturerecord',
    token: get('lr_github_token'),
  };
}

/** 삭제 확인 문구. */
export function deleteConfirmText(lecture) {
  const head = [lecture?.recorded_date, lecture?.course_name].filter(Boolean).join(' · ');
  return (
    `이 강의를 삭제할까요?\n\n${head}\n${lecture?.lecture_title || lecture?.id || ''}\n\n` +
    '강의 노트, 전사본, 전체 정리, 이 강의에서 나온 할 일, 노션 페이지가 함께 지워집니다.'
  );
}

/** 대기 중인 삭제 요청을 보냅니다. 토큰이 없으면 false. */
export async function sendPendingDeletes({ storage, fetchImpl = globalThis.fetch } = {}) {
  const pending = readIdList(storage, PENDING_KEY);
  const settings = getGitHubSettings(storage);
  if (!pending.length || !settings.token) return false;
  const url = `https://api.github.com/repos/${encodeURIComponent(settings.owner)}/${encodeURIComponent(settings.repo)}/dispatches`;
  const resp = await fetchImpl(url, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${settings.token}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ event_type: 'lecture_delete', client_payload: { lecture_ids: pending } }),
  });
  if (!resp.ok) {
    const text = await resp.text().catch(() => '');
    throw new Error(`HTTP ${resp.status}: ${text.slice(0, 140)}`);
  }
  const rest = readIdList(storage, PENDING_KEY).filter((id) => !pending.includes(id));
  writeIdList(storage, PENDING_KEY, rest);
  return true;
}

/**
 * 강의를 이 기기에서 숨기고 저장소 삭제를 요청합니다.
 * @returns {Promise<{status: 'sent' | 'no-token' | 'failed', error?: Error}>}
 */
export async function deleteLecture(lectureId, { storage, fetchImpl = globalThis.fetch } = {}) {
  for (const key of [DELETED_KEY, PENDING_KEY]) {
    const ids = readIdList(storage, key);
    if (!ids.includes(lectureId)) ids.push(lectureId);
    writeIdList(storage, key, ids);
  }
  try {
    const sent = await sendPendingDeletes({ storage, fetchImpl });
    return { status: sent ? 'sent' : 'no-token' };
  } catch (error) {
    return { status: 'failed', error };
  }
}

/** 결과에 맞는 안내 문구. */
export function deleteResultMessage(status) {
  if (status === 'sent') return '강의를 삭제했어요. 1분쯤 뒤 모든 기기에 반영돼요.';
  if (status === 'no-token') return '이 기기에서 숨겼어요. GitHub 토큰이 없어 저장소에서는 아직 지워지지 않았어요 (TaskBoard 설정 탭에서 토큰을 넣어 주세요).';
  return '이 기기에서 숨겼어요. 저장소 반영은 다음에 화면을 열 때 다시 시도해요.';
}
