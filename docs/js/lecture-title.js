/**
 * 화면용 강의 제목: 앞에 붙은 "N주차"·과목명을 떼고 개요만 남깁니다 (날짜는 화면에 따로 나옴).
 * 데이터의 lecture_title 은 그대로 둡니다 (PDF 짝 맞추기가 제목 속 주차를 씀).
 * 일반 스크립트(app.js)와 모듈(study-app.js) 둘 다에서 쓰려고 globalThis 에 붙입니다.
 */
globalThis.lectureOverview = function lectureOverview(title, course = '') {
  const raw = String(title || '').trim();
  let t = raw
    .replace(/\s*(?<!\d)\d{1,2}\s*주차$/, '')
    .replace(/^[^\-–:]{0,20}?(?<!\d)\d{1,2}\s*주차(?:\s*강의)?\s*[-–:]?\s*/, '');
  if (course && t.startsWith(course)) t = t.slice(course.length).replace(/^\s*[-–:]\s*/, '');
  return t || raw;
};
