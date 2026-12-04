import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  normalizeCourse,
  lectureWeek,
  rankDrivePdfsForLecture,
  pickAutoOpenPdf,
  driveDownloadUrl,
  isPdfBytes,
  fetchDrivePdf,
  loadDrivePdfIndex,
  getDriveApiKey,
  setDriveApiKey,
  setDriveProxyUrl,
} from '../../docs/js/drive-pdfs.js';

// 아래 테스트는 중계 서버 없이 Drive 로 바로 받는 경우를 확인합니다
setDriveProxyUrl('');

const files = [
  { id: 'a', name: 'ADL 3주차.pdf', course: '일상생활활동', date: '', week: 3 },
  { id: 'b', name: '삼킴 12주차.pdf', course: '삼킴재활', date: '', week: 12 },
  { id: 'c', name: '2026-12-01 VFSS.pdf', course: '삼킴 재활', date: '2026-12-01', week: null },
  { id: 'd', name: '삼킴 1주차.pdf', course: '삼킴재활', date: '', week: 1 },
];

test('normalizeCourse ignores spaces and case', () => {
  assert.equal(normalizeCourse(' 삼킴 재활 '), normalizeCourse('삼킴재활'));
  assert.equal(normalizeCourse('ADL'), 'adl');
});

test('lectureWeek reads week from real lecture titles', () => {
  for (const [title, expected] of [
    ['16주차 - 정신보건 수련기관 현황', 16],
    ['삼킴재활 11주차 - 구강기 및 인두기', 11],
    ['고위 인지 기능의 평가', null],
    ['123주차', null],
  ]) {
    assert.equal(lectureWeek({ lecture_title: title }), expected, title);
  }
});

test('rankDrivePdfsForLecture puts exact date/week matches first, then same course', () => {
  const lecture = { course_name: '삼킴재활', recorded_date: '2026-12-01', lecture_title: '12주차 - 인두기' };
  const ranked = rankDrivePdfsForLecture(files, lecture);
  assert.deepEqual(
    ranked.map((r) => [r.file.id, r.match]),
    [
      ['b', 'exact'],
      ['c', 'exact'],
      ['d', 'course'],
      ['a', 'other'],
    ]
  );
  assert.deepEqual(rankDrivePdfsForLecture(files, null).map((r) => r.match), ['other', 'other', 'other', 'other']);
  assert.deepEqual(rankDrivePdfsForLecture(null, lecture), []);
});

test('pickAutoOpenPdf opens only when exactly one file matches', () => {
  assert.equal(pickAutoOpenPdf(files, { course_name: '일상생활활동', lecture_title: '3주차 - ADL' }).id, 'a');
  assert.equal(pickAutoOpenPdf(files, { course_name: '삼킴재활', recorded_date: '2026-12-01', lecture_title: '12주차' }), null);
  assert.equal(pickAutoOpenPdf(files, { course_name: '지역사회재활', lecture_title: '3주차' }), null);
});

test('driveDownloadUrl encodes the file id', () => {
  assert.equal(
    driveDownloadUrl('1gX_a-b'),
    'https://drive.usercontent.google.com/download?id=1gX_a-b&export=download&confirm=t'
  );
});

test('isPdfBytes detects the %PDF header', () => {
  const pdf = new TextEncoder().encode('%PDF-1.7\n...').buffer;
  const html = new TextEncoder().encode('<!DOCTYPE html><html>').buffer;
  assert.equal(isPdfBytes(pdf), true);
  assert.equal(isPdfBytes(html), false);
  assert.equal(isPdfBytes(new ArrayBuffer(0)), false);
});

test('fetchDrivePdf returns bytes for a PDF and explains failures in Korean', async () => {
  const pdfBytes = new TextEncoder().encode('%PDF-1.4 test').buffer;
  const ok = async () => ({ ok: true, status: 200, arrayBuffer: async () => pdfBytes });
  assert.equal((await fetchDrivePdf('x', ok)).byteLength, pdfBytes.byteLength);

  const forbidden = async () => ({ ok: false, status: 403 });
  await assert.rejects(fetchDrivePdf('x', forbidden), /링크가 있는 모든 사용자/);

  const htmlPage = async () => ({ ok: true, status: 200, arrayBuffer: async () => new TextEncoder().encode('<html>').buffer });
  await assert.rejects(fetchDrivePdf('x', htmlPage), /다른 내용/);

  const offline = async () => {
    throw new TypeError('Failed to fetch');
  };
  // Drive 가 다른 사이트 요청을 막으면(CORS 실패) 키가 없을 땐 키를 넣으라고 안내
  await assert.rejects(fetchDrivePdf('x', offline), (err) => err.code === 'DRIVE_KEY_NEEDED' && /API 키/.test(err.message));
});

test('Drive API 키가 있으면 다른 사이트 요청을 허용하는 Drive API 주소를 쓰고, 키 오류를 알려 줌', async () => {
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  try {
    assert.match(driveDownloadUrl('ID1'), /drive\.usercontent\.google\.com/);
    setDriveApiKey('  AIzaTESTKEY  ');
    assert.equal(getDriveApiKey(), 'AIzaTESTKEY');
    assert.equal(driveDownloadUrl('ID1'), 'https://www.googleapis.com/drive/v3/files/ID1?alt=media&key=AIzaTESTKEY');
    let seen = '';
    const pdfBytes = new TextEncoder().encode('%PDF-1.4').buffer;
    await fetchDrivePdf('ID1', async (url) => {
      seen = url;
      return { ok: true, status: 200, arrayBuffer: async () => pdfBytes };
    });
    assert.match(seen, /googleapis\.com\/drive\/v3\/files\/ID1/);
    await assert.rejects(fetchDrivePdf('ID1', async () => ({ ok: false, status: 400 })), (err) => err.code === 'DRIVE_KEY_INVALID');
    await assert.rejects(
      fetchDrivePdf('ID1', async () => {
        throw new TypeError('Failed to fetch');
      }),
      (err) => err.code === 'DRIVE_NETWORK'
    );
    setDriveApiKey('');
    assert.equal(getDriveApiKey(), '');
  } finally {
    delete globalThis.localStorage;
  }
});

test('loadDrivePdfIndex returns [] when the index is missing or broken', async () => {
  assert.deepEqual(await loadDrivePdfIndex('data/pdfs.json', async () => ({ ok: false })), []);
  assert.deepEqual(await loadDrivePdfIndex('data/pdfs.json', async () => ({ ok: true, json: async () => ({ nope: 1 }) })), []);
  const got = await loadDrivePdfIndex('data/pdfs.json', async () => ({ ok: true, json: async () => ({ files }) }));
  assert.equal(got.length, 4);
});

test('pickLectureForPdf: 교수님 설명이 연결된 강의를 먼저, 없으면 같은 과목에서 이름이 겹치는 강의', async () => {
  const { pickLectureForPdf } = await import('../../docs/js/drive-pdfs.js');
  const lectures = [
    { id: '0aef852a11aa', course_name: '감각과인지재활', recorded_date: '2026-11-01', lecture_title: '10주차 - 시지각 재활: 시공간 지각 평가 및 편측 무시 평가도구 분석' },
    { id: '7e52fcbd6ec4', course_name: '감각과인지재활', recorded_date: '2026-11-30', lecture_title: '기억의 분류와 장기기억 체계 및 인지재활 임상 적용' },
    { id: '020a6e832ab3', course_name: '사례기반 정신사회작업치료학', recorded_date: '2026-12-01', lecture_title: '15주차 - 치료적 관계 형성' },
    { id: 'b519a3597b38', course_name: '사례기반 정신사회작업치료학', recorded_date: '2026-11-26', lecture_title: '조현병 약물 치료' },
  ];
  const index = { b519a3597b38: { pdf_id: 'zip~1' } };
  const cases = [
    [{ id: 'x~0', name: '5. 지각.pdf', course: '감각과인지재활' }, '0aef852a11aa'],
    [{ id: 'x~1', name: '8. 기억.pdf', course: '감각과 인지재활' }, '7e52fcbd6ec4'],
    [{ id: 'zip~1', name: '10. 조현병,알콜중독장애 중재.pdf', course: '사례기반 정신사회작업치료학' }, 'b519a3597b38'],
    [{ id: 'x~2', name: '3. 주의집중.pdf', course: '감각과인지재활' }, null],
    [{ id: 'x~3', name: '1. 개론.pdf', course: '삼킴재활' }, null],
    [{ id: 'book', name: '정신사회작업치료학.pdf', course: '사례기반 정신사회작업치료학', size: 176748502 }, null],
  ];
  for (const [file, expected] of cases) {
    assert.equal(pickLectureForPdf(file, lectures, index)?.id ?? null, expected, file.name);
  }
});

test('pickStartLecture: 마지막에 본 강의, 없으면 최신 강의', async () => {
  const { pickStartLecture } = await import('../../docs/js/drive-pdfs.js');
  const lectures = [
    { id: 'a', recorded_date: '2026-11-01' },
    { id: 'b', recorded_date: '2026-12-03' },
    { id: 'c', recorded_date: '2026-11-20' },
  ];
  assert.equal(pickStartLecture(lectures, 'c').id, 'c');
  assert.equal(pickStartLecture(lectures, 'deleted').id, 'b');
  assert.equal(pickStartLecture(lectures).id, 'b');
  assert.equal(pickStartLecture([], 'a'), null);
});

test('중계 서버 주소가 있으면 키 없이 중계 주소로 받고, 끝나면 원래대로', () => {
  setDriveProxyUrl('https://lr-drive.example.workers.dev/');
  try {
    assert.equal(driveDownloadUrl('1gX_a-b', ''), 'https://lr-drive.example.workers.dev/file/1gX_a-b');
    assert.equal(driveDownloadUrl('1gX_a-b', 'AIzaKEY'), 'https://lr-drive.example.workers.dev/file/1gX_a-b');
  } finally {
    setDriveProxyUrl('');
  }
  assert.match(driveDownloadUrl('1gX_a-b', ''), /drive\.usercontent/);
});

test('중계 서버를 쓸 때 오류 문구에 Drive 공유·API 키 안내가 나오지 않음', async () => {
  setDriveProxyUrl('https://w.example');
  try {
    for (const [status, pattern] of [
      [401, /로그인이 만료/],
      [403, /찾지 못했습니다/],
      [404, /찾지 못했습니다/],
      [502, /HTTP 502/],
    ]) {
      await assert.rejects(fetchDrivePdf('ID1', async () => ({ ok: false, status })), (err) => {
        assert.match(err.message, pattern, String(status));
        assert.doesNotMatch(err.message, /Drive|API 키|링크가 있는/, String(status));
        return true;
      });
    }
  } finally {
    setDriveProxyUrl('');
  }
});
