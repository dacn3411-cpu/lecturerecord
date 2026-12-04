import { test } from 'node:test';
import assert from 'node:assert/strict';

import '../../docs/js/lecture-title.js';

test('lectureOverview: 주차·과목명을 떼고 개요만', () => {
  const o = globalThis.lectureOverview;
  assert.equal(o('16주차 - 치료적 관계 형성'), '치료적 관계 형성');
  assert.equal(o('삼킴재활 11주차 - 삼킴의 조절', '삼킴재활'), '삼킴의 조절');
  assert.equal(o('사례기반 정신사회작업치료학 12주차 강의: 조증 중재'), '조증 중재');
  assert.equal(o('사례기반 정신사회작업치료학 - 조현병 약물 치료', '사례기반 정신사회작업치료학'), '조현병 약물 치료');
  assert.equal(o('아동운동재활학 및 장애아동진단 평가 3주차'), '아동운동재활학 및 장애아동진단 평가');
  assert.equal(o('기억력 평가도구(10-Word, Digit Span)'), '기억력 평가도구(10-Word, Digit Span)');
  assert.equal(o('10주차'), '10주차', '개요가 없으면 원래 제목');
  assert.equal(o(undefined), '');
});
