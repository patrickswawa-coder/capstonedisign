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

export interface MatchedEvent {
  video_timestamp: number;
  sensor_timestamp: number;
  video_event_type: string;
  sensor_event_type: string;
  fusion_risk_score: number;
}

export interface Trip {
  trip_id: string;
  status: string;
  error?: string;
  analysis_mode?: string;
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
    analysis_info?: Record<string, unknown>;
  } | null;
  sensor_result?: {
    risk_events: RiskEvent[];
    accel_series?: [number, number][];
    analysis_info?: { min_longitudinal_g?: number | null; max_longitudinal_g?: number | null; [key: string]: unknown };
  } | null;
  speed_result?: {
    risk_events: (RiskEvent & { speed_limit_kmh?: number; max_speed_kmh?: number; duration_sec?: number; road_name?: string })[];
    speed_series?: [number, number, number | null][];
    speed_summary: {
      distance_km: number;
      max_speed_kmh: number;
      avg_moving_speed_kmh: number;
      seconds_over_limit: number;
      seconds_over_limit_plus_20: number;
    } | null;
  } | null;
  fusion_result?: {
    matched_events: MatchedEvent[];
    overall_risk_score?: number;
  } | null;
  score_result?: {
    safety_score: number;
    grade: string;
    total_penalty: number;
  } | null;
  coaching?: {
    summary: string;
    recommendations: string[];
    risk_level?: string;
  } | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(BASE + path, init);
  } catch {
    throw new Error(
      "분석 서버에 연결할 수 없습니다. backend 폴더에서 'python -m uvicorn integrated_api:app'으로 서버를 켜 주세요."
    );
  }
  if (!response.ok) {
    let detail = `${response.status}`;
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* 본문이 JSON이 아니면 상태 코드만 */
    }
    if (response.status === 502 || response.status === 504) {
      throw new Error("분석 서버가 응답하지 않습니다. 서버가 켜져 있는지 확인해 주세요.");
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

function upload(path: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  return request(path, { method: "POST", body: form });
}

// 재준 서버(PostgreSQL, integrated_api)의 주행 결과를 화면이 쓰는 모양으로 맞춘다
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function normalizeTrip(raw: any): Trip {
  if (!raw || !("pipeline_status" in raw) || !Array.isArray(raw.videos)) return raw as Trip;
  const done = raw.pipeline_status === "completed";
  const failed = raw.pipeline_status === "failed";
  const video = raw.videos[0] ?? {};
  const videoOnly = raw.analysis_mode === "video_only";
  const stage = (finished: boolean) => (failed ? "failed" : finished ? "completed" : "analyzing");
  return {
    trip_id: raw.trip_id,
    status: done ? "completed" : failed ? "analysis_failed" : "analysis_running",
    error: raw.error ?? undefined,
    analysis_mode: raw.analysis_mode,
    video_status: stage(video.status === "completed" || done),
    sensor_status: videoOnly ? "skipped" : stage(raw.telemetry_result != null || done),
    fusion_status: stage(raw.fusion_result != null),
    score_status: stage(raw.score_result != null),
    coaching_status: stage(raw.coaching != null),
    safety_score: raw.safety_score,
    video_result: video.result ?? null,
    sensor_result: raw.telemetry_result ?? null,
    speed_result: raw.telemetry_result?.speed_result ?? null,
    fusion_result: raw.fusion_result ?? null,
    score_result: raw.score_result ?? null,
    coaching: raw.coaching ?? null,
  } as Trip;
}

// 재준 서버의 POST /analysis(한 번에 올리고 분석 시작)를 먼저 쓰고,
// 없으면(404) 예전 단계별 API로 올린다.
async function startIntegrated(video: File, telemetry: File | null): Promise<string | null> {
  const form = new FormData();
  form.append("video", video);
  if (telemetry) form.append("telemetry", telemetry);
  let response: Response;
  try {
    response = await fetch(BASE + "/analysis", { method: "POST", body: form });
  } catch {
    throw new Error("분석 서버에 연결할 수 없습니다. 서버가 켜져 있는지 확인해 주세요.");
  }
  if (response.status === 404 || response.status === 405) return null;
  if (!response.ok) {
    let detail = `${response.status}`;
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* 본문이 JSON이 아님 */
    }
    throw new Error(detail);
  }
  const body = await response.json();
  return body.trip_id as string;
}

export const api = {
  createTrip: () => request<{ trip_id: string }>("/trips", { method: "POST" }),
  uploadVideo: (tripId: string, file: File) => upload(`/trips/${tripId}/video`, file),
  uploadSensor: (tripId: string, file: File) => upload(`/trips/${tripId}/sensor`, file),
  analyze: (tripId: string, videoOnly: boolean) =>
    request(`/trips/${tripId}/analyze${videoOnly ? "?video_only=true" : ""}`, { method: "POST" }),
  getTrip: async (tripId: string) => normalizeTrip(await request<unknown>(`/trips/${tripId}`)),

  // 영상(+CSV)을 올리고 분석을 시작한다. 돌려주는 값: trip_id
  start: async (video: File, telemetry: File | null): Promise<string> => {
    const integrated = await startIntegrated(video, telemetry);
    if (integrated) return integrated;
    const { trip_id } = await api.createTrip();
    await api.uploadVideo(trip_id, video);
    if (telemetry) await api.uploadSensor(trip_id, telemetry);
    await api.analyze(trip_id, !telemetry);
    return trip_id;
  },
};
