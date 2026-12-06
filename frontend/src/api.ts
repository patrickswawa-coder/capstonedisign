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
    analysis_info?: Record<string, unknown>;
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
      "분석 서버에 연결할 수 없습니다. backend 폴더에서 'python -m uvicorn main:app'으로 서버를 켜 주세요."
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

export const api = {
  createTrip: () => request<{ trip_id: string }>("/trips", { method: "POST" }),
  uploadVideo: (tripId: string, file: File) => upload(`/trips/${tripId}/video`, file),
  uploadSensor: (tripId: string, file: File) => upload(`/trips/${tripId}/sensor`, file),
  analyze: (tripId: string, videoOnly: boolean) =>
    request(`/trips/${tripId}/analyze${videoOnly ? "?video_only=true" : ""}`, { method: "POST" }),
  getTrip: (tripId: string) => request<Trip>(`/trips/${tripId}`),
};
