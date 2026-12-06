// 화면 표시용 함수 (src/labels.ts)
// 실행: npm test  (Node에 들어 있는 테스트 도구만 쓴다)

import assert from "node:assert/strict";
import { test } from "node:test";
import { eventLabel, formatClock, formatKst, formatTime, stageState, timeFromFileName } from "../src/labels.ts";

test("formatClock: 분:초 (소수 첫째 자리 선택)", () => {
  assert.equal(formatClock(0), "00:00.0");
  assert.equal(formatClock(23.04), "00:23.0");
  assert.equal(formatClock(83.5, false), "01:23");
  assert.equal(formatClock(-3), "00:00.0");
});

test("formatTime: 타임라인 눈금", () => {
  assert.equal(formatTime(65.25), "1:05.3");
});

test("timeFromFileName: 블랙박스 파일 이름의 녹화 시각", () => {
  assert.equal(timeFromFileName("MDR_20261201_085740F.mp4"), "2026-12-01 08:57:40");
  assert.equal(timeFromFileName("EVT_2026_11_14_09_29_09_F.mp4"), "2026-11-14 09:29:09");
  assert.equal(timeFromFileName("KakaoTalk_261206_172631.mp4"), null);
  assert.equal(timeFromFileName("120261201_085740.mp4"), null); // 앞에 숫자가 더 붙으면 날짜로 보지 않는다
});

test("formatKst: 서버 UTC 시각 → 한국 시간", () => {
  assert.equal(formatKst("2026-11-30T23:57:40Z"), "2026-12-01 08:57:40");
  assert.equal(formatKst(null), null);
  assert.equal(formatKst("not a date"), null);
});

test("stageState: 분석 단계 상태", () => {
  assert.equal(stageState(undefined), "waiting");
  assert.equal(stageState("uploaded"), "waiting");
  assert.equal(stageState("running"), "running");
  assert.equal(stageState("completed"), "done");
  assert.equal(stageState("skipped"), "skipped");
  assert.equal(stageState("failed"), "failed");
});

test("eventLabel: 모르는 종류는 그대로", () => {
  assert.equal(eventLabel("hard_braking"), "급제동");
  assert.equal(eventLabel("long_overspeed"), "장기과속");
  assert.equal(eventLabel("brand_new_event"), "brand_new_event");
});
