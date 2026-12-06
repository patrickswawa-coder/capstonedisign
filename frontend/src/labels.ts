// 서버 값 → 화면에 보이는 말

export const EVENT_LABEL: Record<string, string> = {
  front_vehicle_risk: "앞차 급접근",
  pedestrian_risk: "보행자 근접",
  lane_departure: "차선 이탈",
  side_vehicle_risk: "측면 접근",
  hard_braking: "급제동",
  hard_acceleration: "급가속",
  hard_cornering: "급회전",
  hard_deceleration: "급감속",
  overspeed: "과속",
  long_overspeed: "장기과속",
  impact: "충격",
};

export const GRADE_LABEL: Record<string, string> = {
  excellent: "매우 안전",
  good: "안전",
  normal: "보통",
  caution: "주의",
  danger: "위험",
};

export const STAGES: { key: string; label: string }[] = [
  { key: "video_status", label: "영상 분석" },
  { key: "sensor_status", label: "G센서 분석" },
  { key: "fusion_status", label: "영상·센서 묶기" },
  { key: "score_status", label: "점수 계산" },
  { key: "coaching_status", label: "코칭 작성" },
];

export function stageState(value: string | null | undefined): "waiting" | "running" | "done" | "skipped" | "failed" {
  if (!value || value === "uploaded" || value === "created") return "waiting";
  if (value === "completed") return "done";
  if (value === "skipped") return "skipped";
  if (value === "failed") return "failed";
  return "running";
}

export function eventLabel(type: string) {
  return EVENT_LABEL[type] ?? type;
}

export function formatTime(seconds: number) {
  const m = Math.floor(seconds / 60);
  const s = seconds - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}

// 0:23 처럼 (withTenth면 00:23.0)
export function formatClock(seconds: number, withTenth = true) {
  const safe = Math.max(0, seconds);
  const m = Math.floor(safe / 60);
  const s = safe - m * 60;
  const sec = withTenth ? s.toFixed(1).padStart(4, "0") : String(Math.floor(s)).padStart(2, "0");
  return `${String(m).padStart(2, "0")}:${sec}`;
}

export const MODE_LABEL: Record<string, string> = {
  video_only: "영상만",
  video_gps: "영상 + GPS",
  video_gps_gsensor: "영상 + G센서 + GPS",
  video_gsensor: "영상 + G센서",
};

// 점수 감점 출처
export const PENALTY_LABEL: [key: string, label: string][] = [
  ["matched_event_penalty", "영상·센서 동시"],
  ["video_event_penalty", "영상"],
  ["sensor_event_penalty", "G센서"],
  ["speed_event_penalty", "과속"],
];

const KST_FORMAT = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

// 서버 ISO 시각 → "2026-12-01 08:57:40" (한국 시간)
export function formatKst(iso: string | null | undefined) {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const part = Object.fromEntries(KST_FORMAT.formatToParts(date).map((p) => [p.type, p.value]));
  return `${part.year}-${part.month}-${part.day} ${part.hour}:${part.minute}:${part.second}`;
}

// 블랙박스 파일 이름의 녹화 시각 → "2026-12-01 08:57:40"
//   뷰게라: MDR_20261201_085740F.mp4 / 아이나비: EVT_2026_11_14_09_29_09_F.mp4
export function timeFromFileName(name: string) {
  const m = name.match(/(?<!\d)(20\d{2})[_-]?(\d{2})[_-]?(\d{2})[_-](\d{2})[_-]?(\d{2})[_-]?(\d{2})(?!\d)/);
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}` : null;
}
