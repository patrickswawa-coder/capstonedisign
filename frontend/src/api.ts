// FastAPI 서버와 주고받는 부분.
// vite.config.ts 의 proxy 덕분에 "/api/..." 가 서버(8000)로 간다.

const BASE = "/api";

export type StageStatus = string | null | undefined;

export interface RiskEvent {
  timestamp: number;
  event_type: string;
  risk_score: number;
  evidence?: Record<string, unknown>;
  peak_accel_g?: number;
}

export interface SpeedEvent extends RiskEvent {
  speed_limit_kmh?: number;
  max_speed_kmh?: number;
  duration_sec?: number;
  road_name?: string;
}

export interface MatchedEvent {
  video_timestamp: number;
  sensor_timestamp: number;
  video_event_type: string;
  sensor_event_type: string;
  fusion_risk_score: number;
  video_event_index?: number;
  sensor_event_index?: number;
}

// 점수 감점 한 건 (서버가 감점이 큰 것부터 보낸다)
export interface PenaltyDetail {
  source: "fusion" | "video" | "sensor" | "speed";
  event_type: string; // 영상·센서 동시는 "front_vehicle_risk+hard_braking"
  timestamp: number | null; // 영상·동시는 영상 시각, G센서·과속은 첫 기록부터 초
  risk_score: number;
  penalty: number;
  reason?: string;
  merged_count?: number; // 같은 순간에 여러 번 잡혀 한 건으로 셈
  duration_sec?: number;
}

export interface FocusArea {
  event_type: string;
  label: string;
  count: number;
  penalty: number;
}

export interface SpeedResult {
  risk_events: SpeedEvent[];
  // [초, 속도, 제한속도, 판단에 쓴 제한속도] — 마지막 값은 제한속도가 내려간 직후에만 제한속도보다 높다
  speed_series?: [number, number, number | null, (number | null)?][];
  speed_summary: {
    distance_km: number;
    max_speed_kmh: number;
    avg_moving_speed_kmh: number;
    seconds_over_limit: number;
    seconds_over_limit_plus_20: number;
  } | null;
}

export interface Trip {
  trip_id: string;
  status: string;
  error?: string;
  analysis_mode?: string;
  start_time?: string | null;
  total_distance?: number | null;
  video_id?: string | null;
  video_status?: StageStatus;
  sensor_status?: StageStatus;
  fusion_status?: StageStatus;
  score_status?: StageStatus;
  coaching_status?: StageStatus;
  safety_score?: number | null;
  video_result?: {
    vehicle_count: number;
    pedestrian_count: number;
    risk_events: RiskEvent[];
    analysis_info?: { analysis_window_sec?: number; [key: string]: unknown };
  } | null;
  sensor_result?: {
    risk_events: RiskEvent[];
    // [초, 앞뒤 가속도 g]
    accel_series?: [number, number][];
    // [초, 속도 km/h] (도로망 과속 판단이 없어도 GPS 속도가 있으면 채워짐)
    speed_series?: [number, number][];
    distance_km?: number | null;
    // 센서 시각 + 이 값 = 영상 시각 (Telemetry 시작 - 영상 시작, 초)
    video_offset_sec?: number;
    analysis_info?: { min_longitudinal_g?: number | null; max_longitudinal_g?: number | null; [key: string]: unknown };
  } | null;
  speed_result?: SpeedResult | null;
  fusion_result?: {
    matched_events: MatchedEvent[];
    overall_risk_score?: number;
    warnings?: string[];
  } | null;
  score_result?: {
    safety_score: number;
    grade: string;
    total_penalty: number;
    penalty_details?: PenaltyDetail[];
    penalty_breakdown?: {
      matched_event_penalty: number;
      video_event_penalty: number;
      sensor_event_penalty: number;
      speed_event_penalty: number;
    };
  } | null;
  coaching?: {
    summary: string;
    recommendations: string[];
    risk_level?: string;
    focus_areas?: FocusArea[];
  } | null;
}

export interface TripSummary {
  trip_id: string;
  start_time: string | null;
  analysis_mode: string | null;
  pipeline_status: string;
  safety_score: number | null;
  grade: string | null;
  total_distance: number | null;
  created_at: string;
}

const NO_SERVER =
  "분석 서버에 연결할 수 없습니다. backend 폴더에서 'python -m uvicorn integrated_api:app'으로 서버를 켜 주세요.";

async function errorDetail(response: Response) {
  if (response.status === 502 || response.status === 503 || response.status === 504) {
    return "분석 서버가 응답하지 않습니다. 서버가 켜져 있는지 확인해 주세요.";
  }
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
    // FastAPI 입력값 검사 오류: [{loc: ["path", "trip_id"], msg: "..."}]
    if (Array.isArray(body.detail) && body.detail.length) {
      const first = body.detail[0];
      if (first?.loc?.includes("trip_id")) return "주행 기록을 찾을 수 없습니다. 주소의 trip 값을 확인해 주세요.";
      return `요청 값이 올바르지 않습니다. (${(first?.loc ?? []).slice(1).join(".")}: ${first?.msg ?? ""})`;
    }
    return JSON.stringify(body.detail ?? body);
  } catch {
    return `서버 오류 (${response.status})`;
  }
}

async function send(path: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(BASE + path, init);
  } catch {
    throw new Error(NO_SERVER);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await send(path, init);
  if (!response.ok) throw new Error(await errorDetail(response));
  return response.json() as Promise<T>;
}

function upload(path: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  return request(path, { method: "POST", body: form });
}

// 서버(PostgreSQL, integrated_api)의 주행 결과를 화면이 쓰는 모양으로 맞춘다
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function normalizeTrip(raw: any): Trip {
  if (!raw || !("pipeline_status" in raw) || !Array.isArray(raw.videos)) return raw as Trip;
  const done = raw.pipeline_status === "completed";
  const failed = raw.pipeline_status === "failed";
  const video = raw.videos[0] ?? {};
  const videoOnly = raw.analysis_mode === "video_only";

  // 서버는 단계가 끝날 때마다 저장한다.
  // 끝난 단계 = 완료, 처음 안 끝난 단계 = 진행 중(실패면 실패), 그 뒤 = 대기
  const finished: [string, boolean | "skipped"][] = [
    ["video_status", video.status === "completed" || done],
    ["sensor_status", videoOnly ? "skipped" : raw.telemetry_result != null || done],
    ["fusion_status", raw.fusion_result != null],
    ["score_status", raw.score_result != null],
    ["coaching_status", raw.coaching != null],
  ];
  const stages: Record<string, string | null> = {};
  let reached = false;
  for (const [key, state] of finished) {
    if (state === "skipped") stages[key] = "skipped";
    else if (state) stages[key] = "completed";
    else if (!reached) {
      stages[key] = failed ? "failed" : "analyzing";
      reached = true;
    } else stages[key] = null;
  }

  return {
    trip_id: raw.trip_id,
    status: done ? "completed" : failed ? "analysis_failed" : "analysis_running",
    error: raw.error ?? undefined,
    analysis_mode: raw.analysis_mode,
    start_time: raw.start_time ?? null,
    total_distance: raw.total_distance ?? null,
    video_id: video.video_id ?? null,
    ...stages,
    safety_score: raw.safety_score,
    video_result: video.result ?? null,
    sensor_result: raw.telemetry_result ?? null,
    speed_result: raw.telemetry_result?.speed_result ?? null,
    fusion_result: raw.fusion_result ?? null,
    score_result: raw.score_result ?? null,
    coaching: raw.coaching ?? null,
  } as Trip;
}

export interface Started {
  tripId: string;
  warnings: string[];
  // 안내 (예: CSV 대신 영상 안의 GPS·G센서 기록을 꺼내 씀)
  notices: string[];
}

// 서버의 POST /analysis(한 번에 올리고 분석 시작)를 먼저 쓰고,
// 없으면(404) 예전 단계별 API로 올린다.
async function startIntegrated(video: File, telemetry: File | null): Promise<Started | null> {
  const form = new FormData();
  form.append("video", video);
  if (telemetry) form.append("telemetry", telemetry);
  const response = await send("/analysis", { method: "POST", body: form });
  if (response.status === 404 || response.status === 405) return null;
  if (!response.ok) throw new Error(await errorDetail(response));
  const body = await response.json();
  return {
    tripId: body.trip_id as string,
    warnings: (body.warnings as string[]) ?? [],
    notices: (body.notices as string[]) ?? [],
  };
}

export const api = {
  createTrip: () => request<{ trip_id: string }>("/trips", { method: "POST" }),
  uploadVideo: (tripId: string, file: File) => upload(`/trips/${tripId}/video`, file),
  uploadSensor: (tripId: string, file: File) => upload(`/trips/${tripId}/sensor`, file),
  // 모드는 서버가 정한다 (CSV가 없으면 영상 안의 GPS·G센서 기록을 먼저 찾아 본다)
  analyze: (tripId: string) => request(`/trips/${tripId}/analyze`, { method: "POST" }),
  getTrip: async (tripId: string) => normalizeTrip(await request<unknown>(`/trips/${tripId}`)),

  // 최근 분석 기록 (서버가 오래된 버전이면 빈 목록)
  history: async (): Promise<TripSummary[]> => {
    const response = await send("/analysis/history?limit=12");
    if (!response.ok) return [];
    const body = await response.json();
    return (body.trips as TripSummary[]) ?? [];
  },

  // 서버에 저장된 영상 (결과 화면을 다시 열 때 재생용)
  videoUrl: (videoId: string) => `${BASE}/videos/${videoId}/file`,

  // 영상(+CSV)을 올리고 분석을 시작한다.
  start: async (video: File, telemetry: File | null): Promise<Started> => {
    const integrated = await startIntegrated(video, telemetry);
    if (integrated) return integrated;
    const { trip_id } = await api.createTrip();
    await api.uploadVideo(trip_id, video);
    if (telemetry) await api.uploadSensor(trip_id, telemetry);
    await api.analyze(trip_id);
    return { tripId: trip_id, warnings: [], notices: [] };
  },
};

// ---------------------------------------------------------
// 정확도 평가 (정답 표시 · 평가 실행 · 결과)
// ---------------------------------------------------------

export interface EvalCategory {
  key: string;
  label: string;
  source: "video" | "sensor" | "gps";
  hint: string;
}

export interface LabelEvent {
  time: number;
  category: string;
  note?: string;
}

export interface VideoLabel {
  video: string;
  duration_sec: number | null;
  complete: boolean;
  events: LabelEvent[];
  updated_at: string | null;
}

export interface LabelSummary {
  video: string;
  complete: boolean;
  count: number;
  updated_at: string | null;
}

interface Scores {
  precision: number | null;
  recall: number | null;
  f1: number | null;
}

export interface EvalCategoryResult extends Scores {
  key: string;
  label: string;
  source: string;
  clips: number;
  truth: number;
  detected: number;
  tp: number;
  fp: number;
  fn: number;
  mean_abs_time_error: number | null;
}

export interface EvalSweep {
  category: string;
  label: string;
  setting: string;
  current: number;
  best: number | null;
  truth: number;
  rows: ({ value: number; tp: number; fp: number; fn: number } & Scores)[];
}

export interface EvalClipRow {
  kind: "hit" | "missed" | "false_alarm";
  category: string;
  time: number;
  detected_at?: number;
  detail?: string | null;
}

export interface EvalClip {
  video: string;
  duration: number;
  video_window: number;
  telemetry: string | null;
  has_gps: boolean;
  truth: number;
  detected: number;
  rows: EvalClipRow[];
}

export interface EvalReport {
  generated_at: string;
  tolerance_sec: number;
  video_roots: string[];
  evaluated_videos: number;
  total_duration_sec: number;
  skipped: { video: string; reason: string }[];
  overall: { tp: number; fp: number; fn: number } & Scores;
  categories: EvalCategoryResult[];
  clips: EvalClip[];
  sweeps: EvalSweep[];
}

export interface EvalStatus {
  state: "idle" | "running" | "done" | "failed";
  step?: number;
  total?: number;
  message?: string;
  updated_at?: string;
}

const JSON_HEADERS = { "Content-Type": "application/json" };
const labelUrl = (video: string) => `/evaluation/labels/${encodeURIComponent(video)}`;

export const evalApi = {
  categories: () =>
    request<{ categories: EvalCategory[]; tolerance_sec: number; video_roots: string[] }>("/evaluation/categories"),
  labels: async () => (await request<{ labels: LabelSummary[] }>("/evaluation/labels")).labels,
  label: (video: string) => request<VideoLabel>(labelUrl(video)),
  saveLabel: (video: string, body: { events: LabelEvent[]; complete: boolean; duration_sec: number | null }) =>
    request<VideoLabel>(labelUrl(video), { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(body) }),
  report: async (): Promise<EvalReport | null> => {
    const response = await send("/evaluation/report");
    if (response.status === 404) return null;
    if (!response.ok) throw new Error(await errorDetail(response));
    return response.json();
  },
  run: (videoRoots: string[]) =>
    request<{ started: boolean; video_roots: string[] }>("/evaluation/run", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ video_roots: videoRoots }),
    }),
  status: () => request<EvalStatus>("/evaluation/status"),
};
