import { DragEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, RiskEvent, SpeedEvent, Trip, TripSummary } from "./api";
import SyncTimeline, { TimelineEvent, riskTone } from "./SyncTimeline";
import {
  GRADE_LABEL,
  MODE_LABEL,
  STAGES,
  eventLabel,
  formatClock,
  formatKst,
  stageState,
  timeFromFileName,
} from "./labels";

type Phase = "idle" | "uploading" | "analyzing" | "done" | "failed";

type SensorEvent = RiskEvent & { peak_accel_ms2?: number };

const GRAVITY = 9.80665;
const VIDEO_EXT = /\.(mp4|mov|avi|mkv)$/i;

// 주소창 ?trip=<id> : 새로고침하거나 링크로 다시 열어도 결과를 보여 준다
function tripFromUrl() {
  return new URLSearchParams(window.location.search).get("trip");
}

function setTripInUrl(tripId: string | null) {
  const url = new URL(window.location.href);
  if (tripId) url.searchParams.set("trip", tripId);
  else url.searchParams.delete("trip");
  window.history.replaceState(null, "", url);
}

export default function App() {
  const [videoFile, setVideoFile] = useState<File | null>(null);
  const [sensorFile, setSensorFile] = useState<File | null>(null);
  const [localVideoUrl, setLocalVideoUrl] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [notices, setNotices] = useState<string[]>([]);
  // 안내 (예: CSV 대신 영상 안의 GPS·G센서 기록을 꺼내 씀)
  const [infos, setInfos] = useState<string[]>([]);
  const [trip, setTrip] = useState<Trip | null>(null);
  const [history, setHistory] = useState<TripSummary[]>([]);
  // 재생 중인 영상의 길이. 어느 영상의 길이인지(src)도 같이 기억해서,
  // 결과만 지우고 같은 영상을 다시 분석할 때도 길이를 잃지 않는다.
  const [media, setMedia] = useState<{ src: string; duration: number } | null>(null);
  const [current, setCurrent] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [playError, setPlayError] = useState(false);
  const [uploaded, setUploaded] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const pollRef = useRef<number | null>(null);
  const followingRef = useRef<string | null>(null);

  // 고른 영상을 바로 재생할 수 있게 (서버로 다시 받지 않음)
  useEffect(() => {
    if (!videoFile) return setLocalVideoUrl(null);
    const url = URL.createObjectURL(videoFile);
    setLocalVideoUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [videoFile]);

  const stopPolling = useCallback(() => {
    if (pollRef.current !== null) window.clearTimeout(pollRef.current);
    pollRef.current = null;
    followingRef.current = null;
  }, []);

  const refreshHistory = useCallback(() => {
    api.history().then(setHistory).catch(() => setHistory([]));
  }, []);

  // 분석 상태를 2초마다 확인한다 (응답이 늦어도 요청이 겹치지 않게 순서대로)
  const follow = useCallback(
    async (tripId: string) => {
      stopPolling();
      followingRef.current = tripId;
      const tick = async () => {
        if (followingRef.current !== tripId) return;
        try {
          const t = await api.getTrip(tripId);
          if (followingRef.current !== tripId) return;
          setTrip(t);
          if (t.status === "completed") {
            followingRef.current = null;
            setPhase("done");
            refreshHistory();
          } else if (t.status === "analysis_failed") {
            followingRef.current = null;
            setPhase("failed");
            setMessage(t.error ?? "분석에 실패했습니다. 서버 터미널의 오류를 확인해 주세요.");
            refreshHistory();
          } else {
            setPhase("analyzing");
            pollRef.current = window.setTimeout(tick, 2000);
          }
        } catch (error) {
          if (followingRef.current !== tripId) return;
          followingRef.current = null;
          setPhase("failed");
          setMessage((error as Error).message);
        }
      };
      await tick();
    },
    [stopPolling, refreshHistory]
  );

  // 처음 열 때: 주소에 trip이 있으면 그 결과를 불러온다
  useEffect(() => {
    refreshHistory();
    const tripId = tripFromUrl();
    if (tripId) {
      setUploaded(true);
      setPhase("analyzing");
      follow(tripId);
    }
    return stopPolling;
  }, [follow, refreshHistory, stopPolling]);

  function clearResult() {
    stopPolling();
    setTrip(null);
    setSelectedId(null);
    setMessage(null);
    setNotices([]);
    setInfos([]);
    setUploaded(false);
    setCurrent(0);
    setPhase("idle");
  }

  function newAnalysis() {
    clearResult();
    setVideoFile(null);
    setSensorFile(null);
    setTripInUrl(null);
    refreshHistory();
  }

  function openTrip(tripId: string) {
    clearResult();
    setVideoFile(null);
    setSensorFile(null);
    setUploaded(true);
    setPhase("analyzing");
    setTripInUrl(tripId);
    follow(tripId);
  }

  async function startAnalysis() {
    if (!videoFile) return;
    clearResult();
    setPhase("uploading");
    try {
      const { tripId, warnings, notices: info } = await api.start(videoFile, sensorFile);
      setNotices(warnings);
      setInfos(info);
      setUploaded(true);
      setPhase("analyzing");
      setTripInUrl(tripId);
      await follow(tripId);
    } catch (error) {
      setPhase("failed");
      setMessage((error as Error).message);
    }
  }

  // 파일 끌어다 놓기: 영상은 영상 칸, CSV는 센서 칸으로
  function pickFiles(files: FileList | null) {
    for (const file of Array.from(files ?? [])) {
      if (file.type.startsWith("video/") || VIDEO_EXT.test(file.name)) setVideoFile(file);
      else if (/\.csv$/i.test(file.name)) setSensorFile(file);
    }
  }

  // ---------------------------------------------------------
  // 화면에 쓸 값
  // ---------------------------------------------------------

  // 센서·과속 시각은 Telemetry 첫 기록 기준 → 영상 시간축으로 옮긴다
  const offset = trip?.sensor_result?.video_offset_sec ?? 0;

  const matched = trip?.fusion_result?.matched_events ?? [];
  const matchedVideo = useMemo(() => new Set(matched.map((m) => m.video_event_index)), [matched]);
  const matchedSensor = useMemo(() => new Set(matched.map((m) => m.sensor_event_index)), [matched]);

  const events: TimelineEvent[] = useMemo(() => {
    if (!trip) return [];
    const both = " · 영상·센서 동시";
    const v = (trip.video_result?.risk_events ?? []).map((e, i) => ({
      id: `v${i}`, time: e.timestamp, length: 1, type: e.event_type, score: e.risk_score, origin: "video" as const,
      detail: `영상 판단 · 위험도 ${e.risk_score.toFixed(2)}${matchedVideo.has(i) ? both : ""}`,
    }));
    const s = ((trip.sensor_result?.risk_events ?? []) as SensorEvent[]).map((e, i) => ({
      id: `s${i}`, time: e.timestamp + offset, length: 1, type: e.event_type, score: e.risk_score, origin: "sensor" as const,
      detail:
        (e.peak_accel_ms2 != null ? `G센서 최대 ${(Math.abs(e.peak_accel_ms2) / GRAVITY).toFixed(2)}g` : `G센서 · 위험도 ${e.risk_score.toFixed(2)}`) +
        (matchedSensor.has(i) ? both : ""),
    }));
    const sp = ((trip.speed_result?.risk_events ?? []) as SpeedEvent[]).map((e, i) => ({
      id: `p${i}`, time: e.timestamp + offset, length: e.duration_sec ?? 1, type: e.event_type, score: e.risk_score, origin: "speed" as const,
      detail: [e.road_name, e.speed_limit_kmh != null ? `제한 ${e.speed_limit_kmh}` : null, e.max_speed_kmh != null ? `최고 ${e.max_speed_kmh} km/h` : null]
        .filter(Boolean)
        .join(" · "),
    }));
    return [...v, ...s, ...sp].sort((a, b) => a.time - b.time);
  }, [trip, offset, matchedVideo, matchedSensor]);

  const matches = useMemo(() => matched.map((m) => ({ video: m.video_timestamp, sensor: m.sensor_timestamp + offset })), [matched, offset]);

  const accelSeries = useMemo<[number, number][]>(
    () => (trip?.sensor_result?.accel_series ?? []).map(([t, g]) => [t + offset, g]),
    [trip, offset]
  );

  // 도로망 과속 판단이 있으면 제한속도까지, 없으면 GPS 속도만
  const speedSeries = useMemo<[number, number, number | null][]>(() => {
    const withLimit = trip?.speed_result?.speed_series;
    if (withLimit?.length) return withLimit.map(([t, v, limit]) => [t + offset, v, limit]);
    return (trip?.sensor_result?.speed_series ?? []).map(([t, v]) => [t + offset, v, null]);
  }, [trip, offset]);

  function seek(time: number) {
    const video = videoRef.current;
    if (video) video.currentTime = Math.max(0, time);
    setCurrent(Math.max(0, time));
  }

  function jumpTo(event: TimelineEvent) {
    setSelectedId(event.id);
    seek(Math.max(0, event.time - 1.5)); // 사건 1.5초 전부터
    videoRef.current?.play().catch(() => undefined);
  }

  // 과속 판단에 쓴 제한속도 (제한속도가 내려간 직후에는 감속할 여유만큼 높다)
  const judgedLimits = useMemo(() => (trip?.speed_result?.speed_series ?? []).map((p) => p[3] ?? p[2]), [trip]);

  // 재생 위치의 속도와 제한속도 (영상 위에 표시)
  const live = useMemo(() => {
    if (!speedSeries.length || current < speedSeries[0][0] - 1) return null;
    let index = 0;
    for (let i = 0; i < speedSeries.length; i++) {
      if (speedSeries[i][0] > current) break;
      index = i;
    }
    const [, speed, limit] = speedSeries[index];
    return { speed, limit, judged: judgedLimits[index] ?? limit };
  }, [speedSeries, judgedLimits, current]);

  const busy = phase === "uploading" || phase === "analyzing";
  const done = phase === "done" && trip;
  const score = trip?.score_result;
  const summary = trip?.speed_result?.speed_summary;
  const videoSrc = localVideoUrl ?? (trip?.video_id ? api.videoUrl(trip.video_id) : null);
  const duration = media && media.src === videoSrc ? media.duration : 0;
  const analyzedUntil = trip?.video_result?.analysis_info?.analysis_window_sec;
  const warnings = [...notices, ...(trip?.fusion_result?.warnings ?? [])];
  const timelineLength =
    duration || Math.max(20, ...events.map((e) => e.time + e.length + 1), ...speedSeries.map((p) => p[0]), ...accelSeries.map((p) => p[0]));
  const startedAt = (videoFile && timeFromFileName(videoFile.name)) || formatKst(trip?.start_time);
  const title = videoFile?.name ?? (trip ? `주행 기록 ${startedAt ?? ""}`.trim() : "블랙박스 영상을 골라 주세요");

  const scoreTone = !score ? "data" : score.safety_score >= 80 ? "data" : score.safety_score >= 60 ? "warn" : "danger";
  const toneHex = { data: "#38bdf8", warn: "#f4a62a", danger: "#f87171" }[scoreTone];

  const minG = trip?.sensor_result?.analysis_info?.min_longitudinal_g;
  const gpsSpeeds = speedSeries.map((p) => p[1]);
  const distance = summary?.distance_km ?? trip?.sensor_result?.distance_km ?? trip?.total_distance;
  const kpis: [string, string][] = summary
    ? [
        ["주행 거리", `${summary.distance_km.toFixed(2)} km`],
        ["평균 속도", `${Math.round(summary.avg_moving_speed_kmh)} km/h`],
        ["최고 속도", `${Math.round(summary.max_speed_kmh)} km/h`],
        typeof minG === "number" ? ["최대 감속", `${Math.abs(minG).toFixed(2)} g`] : ["제한 +20 초과", `${summary.seconds_over_limit_plus_20}초`],
      ]
    : gpsSpeeds.length
      ? [
          ["주행 거리", distance != null ? `${distance.toFixed(2)} km` : "-"],
          ["최고 속도", `${Math.round(Math.max(...gpsSpeeds))} km/h`],
          ["최대 감속", typeof minG === "number" ? `${Math.abs(minG).toFixed(2)} g` : "-"],
          ["위험 이벤트", `${events.length}건`],
        ]
      : [
          ["감지 차량", `${trip?.video_result?.vehicle_count ?? 0}대`],
          ["감지 보행자", `${trip?.video_result?.pedestrian_count ?? 0}명`],
          ["위험 이벤트", `${events.length}건`],
          typeof minG === "number" ? ["최대 감속", `${Math.abs(minG).toFixed(2)} g`] : ["분석 범위", MODE_LABEL[trip?.analysis_mode ?? ""] ?? "-"],
        ];

  // 감점 내역: 감점이 큰 것부터, 누르면 그 장면으로
  const penaltyItems = [...(score?.penalty_details ?? [])]
    .sort((a, b) => b.penalty - a.penalty)
    .map((d, i) => ({
      key: `${d.source}${i}`,
      types: d.event_type.split("+"),
      label: d.event_type.split("+").map(eventLabel).join(" + "),
      reason: [d.reason, d.merged_count && d.merged_count > 1 ? `${d.merged_count}번 잡혀 한 번만 셈` : null].filter(Boolean).join(" · "),
      time: (d.timestamp ?? 0) + (d.source === "sensor" || d.source === "speed" ? offset : 0),
      penalty: d.penalty,
    }));
  const shownPenalties = penaltyItems.slice(0, 4);
  const otherPenalties = penaltyItems.slice(4);

  function jumpToPenalty(item: (typeof penaltyItems)[number]) {
    const event = events.find((e) => item.types.includes(e.type) && Math.abs(e.time - item.time) < 1.5);
    if (event) return jumpTo(event);
    seek(Math.max(0, item.time - 1.5));
    videoRef.current?.play().catch(() => undefined);
  }

  return (
    <div className="min-h-screen">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-edge px-4 py-3 sm:px-6">
        <span className="text-lg font-bold tracking-wide">RISKZERO</span>
        <span className="hidden h-5 w-px bg-edge sm:block" />
        <span className="min-w-0 truncate text-[15px] text-sub">{title}</span>
        {startedAt && videoFile && <span className="font-mono text-sm text-mute">{startedAt} KST</span>}
        <span className="ml-auto flex flex-wrap gap-2">
          {phase === "done" && <span className="rounded-md bg-ok-bg px-2.5 py-1.5 text-[13px] font-semibold text-ok">분석 완료</span>}
          {busy && <span className="rounded-md bg-track px-2.5 py-1.5 text-[13px] font-semibold text-data-soft">분석 중</span>}
          {phase === "failed" && <span className="rounded-md bg-danger-bg px-2.5 py-1.5 text-[13px] font-semibold text-danger">분석 실패</span>}
          {trip?.analysis_mode && <span className="rounded-md bg-track px-2.5 py-1.5 text-[13px] text-sub">{MODE_LABEL[trip.analysis_mode] ?? trip.analysis_mode}</span>}
        </span>
        {(phase === "done" || phase === "failed") && (
          <button
            type="button"
            onClick={newAnalysis}
            className="min-h-11 rounded-lg border border-data px-4 text-sm font-semibold text-data-soft hover:bg-data/10"
          >
            새 주행 분석
          </button>
        )}
        <a
          href="?page=eval"
          className="flex min-h-11 items-center rounded-lg border border-edge px-4 text-sm text-sub hover:border-data hover:text-text"
        >
          정확도 평가
        </a>
      </header>

      <div className="flex flex-wrap gap-4 p-4 sm:px-6">
        {/* 영상 */}
        <div className="flex min-w-0 flex-[999_1_640px] flex-col gap-3">
          <div className="relative overflow-hidden rounded-xl bg-black">
            {videoSrc ? (
              <video
                ref={videoRef}
                src={videoSrc}
                controls
                className="aspect-video w-full"
                playsInline
                onLoadedMetadata={(e) => {
                  const length = e.currentTarget.duration;
                  setMedia({ src: e.currentTarget.getAttribute("src") ?? "", duration: Number.isFinite(length) ? length : 0 });
                  setPlayError(false);
                  // 고르자마자 재생 (브라우저 자동재생 규칙 때문에 소리는 끈 채로 시작, 영상 아래에서 켤 수 있음)
                  e.currentTarget.muted = true;
                  e.currentTarget.play().catch(() => undefined);
                }}
                onError={() => setPlayError(true)}
                onTimeUpdate={(e) => setCurrent(e.currentTarget.currentTime)}
              />
            ) : (
              <div className="flex aspect-video items-center justify-center border-2 border-dashed border-edge p-6 text-center text-sub">
                {phase === "analyzing" ? "주행 기록을 불러오는 중입니다…" : "오른쪽에서 블랙박스 영상을 고르면 여기에서 재생됩니다."}
              </div>
            )}
            {done && live && (
              <div className="pointer-events-none absolute top-3 left-3 flex flex-wrap gap-2">
                <span className="rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">{Math.round(live.speed)} km/h</span>
                {live.limit != null && <span className="rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">제한 {live.limit}</span>}
                {live.limit != null && live.judged != null && live.speed > live.judged + 20 && (
                  <span className="rounded-md bg-warn px-2.5 py-1.5 text-sm font-bold text-[#1a1205]">과속 +{Math.round(live.speed - live.limit)}</span>
                )}
              </div>
            )}
            {videoSrc && (
              <span className="pointer-events-none absolute top-3 right-3 rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">
                {formatClock(current)}
              </span>
            )}
          </div>
          {playError && (
            <p className="rounded-lg border border-warn/50 bg-warn-bg p-3 text-sm text-sub">
              {localVideoUrl
                ? "이 영상은 브라우저가 재생하지 못하는 형식입니다. 분석은 그대로 됩니다. 재생도 하려면 H.264로 바꿔 주세요:"
                : "서버에서 영상을 재생하지 못했습니다. 파일이 지워졌거나 브라우저가 재생하지 못하는 형식입니다. H.264로 바꾸려면:"}
              <code className="ml-1 rounded bg-bg px-1 font-mono text-text">ffmpeg -i 원본.mp4 -c:v libx264 -pix_fmt yuv420p 새파일.mp4</code>
            </p>
          )}
        </div>

        {/* 오른쪽 패널 */}
        <aside className="flex flex-[1_1_340px] flex-col gap-4">
          {!done ? (
            <>
              <section
                className="rounded-xl border border-edge bg-panel p-5"
                onDragOver={(e: DragEvent) => {
                  if (!busy) e.preventDefault();
                }}
                onDrop={(e: DragEvent) => {
                  e.preventDefault();
                  if (!busy) pickFiles(e.dataTransfer.files);
                }}
              >
                <h2 className="mb-4 text-base font-semibold">주행 기록 올리기</h2>
                <FilePick
                  label="블랙박스 영상"
                  accept="video/*,.mp4,.mov,.avi,.mkv"
                  file={videoFile}
                  disabled={busy}
                  primary
                  onPick={setVideoFile}
                />
                <FilePick
                  label="G센서·GPS 기록 (CSV, 선택)"
                  accept=".csv,text/csv"
                  file={sensorFile}
                  disabled={busy}
                  onPick={setSensorFile}
                />
                <p className="mt-3 text-xs leading-relaxed text-mute">
                  파일을 이 칸에 끌어다 놓아도 됩니다. CSV가 없으면 블랙박스 원본 영상(뷰게라 VG-EyeQ, 아이나비 V3000K) 안의
                  GPS·G센서 기록을 자동으로 꺼내 과속·급정지까지 분석합니다. 카톡 등으로 다시 압축한 영상에는 기록이 없으니 원본 파일을 올려 주세요.
                </p>
                <button
                  type="button"
                  onClick={startAnalysis}
                  disabled={!videoFile || busy}
                  className="mt-5 min-h-12 w-full rounded-lg bg-data font-bold text-bg hover:bg-data-soft disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {phase === "uploading" ? "올리는 중…" : busy ? "분석 중…" : "분석 시작"}
                </button>
              </section>

              {phase !== "idle" && (
                <section className="rounded-xl border border-edge bg-panel p-5" aria-live="polite">
                  <h2 className="mb-3 text-base font-semibold">진행 상황</h2>
                  <ol className="space-y-2.5 text-sm text-sub">
                    <li className="flex items-center gap-2.5">
                      <StageDot state={uploaded ? "done" : phase === "uploading" ? "running" : "failed"} />
                      파일 올리기
                    </li>
                    {STAGES.map((stage) => {
                      const state = stageState((trip as unknown as Record<string, string | null> | null)?.[stage.key]);
                      return (
                        <li key={stage.key} className="flex items-center gap-2.5">
                          <StageDot state={state} />
                          {stage.label}
                          {state === "skipped" && (
                            <span className="text-xs text-mute">{trip?.fusion_result?.warnings?.length ? "(기록을 읽지 못함)" : "(기록 없음)"}</span>
                          )}
                        </li>
                      );
                    })}
                  </ol>
                  {phase === "analyzing" && <p className="mt-3 text-xs text-mute">영상 1분 분석에 보통 30초~2분 걸립니다.</p>}
                  {message && <p className="mt-4 rounded-lg bg-danger-bg p-3 text-sm text-danger">{message}</p>}
                  <Notices items={infos} tone="info" className="mt-4" />
                  <Notices items={warnings} className="mt-4" />
                </section>
              )}

              {phase === "idle" && history.length > 0 && (
                <section className="rounded-xl border border-edge bg-panel p-5">
                  <h2 className="mb-3 text-base font-semibold">최근 분석</h2>
                  <ul className="flex max-h-72 flex-col gap-1.5 overflow-y-auto pr-1">
                    {history.map((h) => (
                      <li key={h.trip_id}>
                        <button
                          type="button"
                          onClick={() => openTrip(h.trip_id)}
                          className="flex w-full items-center gap-3 rounded-lg bg-track px-3 py-2.5 text-left hover:bg-edge"
                        >
                          <span className={`w-10 shrink-0 text-center font-mono text-lg font-semibold ${scoreClass(h.safety_score)}`}>
                            {h.safety_score != null ? Math.round(h.safety_score) : "–"}
                          </span>
                          <span className="flex min-w-0 flex-col">
                            <span className="truncate font-mono text-sm">{formatKst(h.start_time ?? h.created_at)}</span>
                            <span className="truncate text-xs text-mute">
                              {h.pipeline_status === "completed"
                                ? [MODE_LABEL[h.analysis_mode ?? ""], h.total_distance != null ? `${h.total_distance.toFixed(1)} km` : null]
                                    .filter(Boolean)
                                    .join(" · ")
                                : h.pipeline_status === "failed"
                                  ? "분석 실패"
                                  : "분석 중"}
                            </span>
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </>
          ) : (
            <>
              <section className="rounded-xl border border-edge bg-panel p-5">
                <div className="flex items-center gap-5">
                  <svg width="112" height="112" viewBox="0 0 120 120" role="img" aria-label={`안전점수 ${score ? Math.round(score.safety_score) : "-"}점`} className="shrink-0">
                    <circle cx="60" cy="60" r="50" fill="none" stroke="#243041" strokeWidth="10" />
                    <circle
                      cx="60" cy="60" r="50" fill="none" stroke={toneHex} strokeWidth="10" strokeLinecap="round"
                      strokeDasharray={`${((score?.safety_score ?? 0) / 100) * 314.16} 314.16`}
                      transform="rotate(-90 60 60)"
                    />
                  </svg>
                  <div>
                    <p className="text-sm text-mute">안전점수</p>
                    <p className="font-mono text-5xl leading-none font-semibold">{score ? Math.round(score.safety_score) : "-"}</p>
                    <p className={`mt-1.5 text-[15px] font-semibold ${scoreTone === "data" ? "text-ok" : scoreTone === "warn" ? "text-warn" : "text-danger"}`}>
                      {score ? GRADE_LABEL[score.grade] ?? score.grade : ""}
                      {score && score.total_penalty > 0 && <span className="font-normal text-mute"> · 감점 {score.total_penalty.toFixed(1)}</span>}
                    </p>
                  </div>
                </div>
                {penaltyItems.length > 0 && (
                  <div className="mt-4 border-t border-edge pt-3">
                    <p className="mb-1 text-[13px] text-mute">감점 내역</p>
                    <ul>
                      {shownPenalties.map((item) => (
                        <li key={item.key}>
                          <button
                            type="button"
                            onClick={() => jumpToPenalty(item)}
                            className="-mx-2 flex w-[calc(100%+1rem)] items-baseline gap-3 rounded-md px-2 py-1.5 text-left text-[13px] hover:bg-track"
                          >
                            <span className="w-11 shrink-0 font-mono text-mute">{formatClock(item.time, false)}</span>
                            <span className="min-w-0 flex-1">
                              <span className="font-semibold">{item.label}</span>
                              {item.reason && <span className="block truncate text-sub">{item.reason}</span>}
                            </span>
                            <span className="shrink-0 font-mono text-warn">−{item.penalty.toFixed(1)}</span>
                          </button>
                        </li>
                      ))}
                    </ul>
                    {otherPenalties.length > 0 && (
                      <p className="mt-1 text-[13px] text-mute">
                        그 밖에 {otherPenalties.length}건 · −{otherPenalties.reduce((sum, item) => sum + item.penalty, 0).toFixed(1)}
                      </p>
                    )}
                  </div>
                )}
              </section>

              <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-edge bg-edge">
                {kpis.map(([label, value]) => (
                  <div key={label} className="bg-panel px-4 py-3">
                    <dt className="text-[13px] text-mute">{label}</dt>
                    <dd className="mt-1 font-mono text-xl">{value}</dd>
                  </div>
                ))}
              </dl>

              <Notices items={infos} tone="info" />
              <Notices items={warnings} />

              <section className="flex min-h-0 flex-1 flex-col rounded-xl border border-edge bg-panel p-4">
                <h2 className="mb-3 text-sm font-semibold text-sub">이벤트 {events.length}</h2>
                {events.length ? (
                  <ul className="flex max-h-64 flex-col gap-2 overflow-y-auto pr-1">
                    {events.map((e) => {
                      const tone = riskTone(e.score);
                      const selected = e.id === selectedId;
                      return (
                        <li key={e.id}>
                          <button
                            type="button"
                            onClick={() => jumpTo(e)}
                            className={`flex w-full items-start gap-3 rounded-lg border p-3 text-left ${
                              tone === "danger" ? "border-danger bg-danger-bg" : "border-warn bg-warn-bg"
                            } ${selected ? "ring-2 ring-text" : ""}`}
                          >
                            <span className={`pt-0.5 font-mono text-sm ${tone === "danger" ? "text-danger" : "text-warn"}`}>{formatClock(e.time, false)}</span>
                            <span className="flex min-w-0 flex-col gap-0.5">
                              <span className="text-[15px] font-semibold">
                                {eventLabel(e.type)}
                                {e.origin === "speed" && e.length > 1 && ` · ${Math.round(e.length)}초`}
                              </span>
                              <span className="text-[13px] text-sub">{e.detail}</span>
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="rounded-lg bg-track p-3 text-sm text-sub">
                    {trip.analysis_mode === "video_only"
                      ? "영상에서는 위험한 순간을 찾지 못했습니다. G센서 기록이 없어 급정지·급가속은 확인하지 않았습니다."
                      : "이 주행에서는 위험한 순간을 찾지 못했습니다."}
                  </p>
                )}
                {trip.coaching?.summary && (
                  <div className="mt-4 border-t border-edge pt-3 text-sm leading-relaxed text-sub">
                    <p>
                      <span className="font-semibold text-text">코칭</span> · {trip.coaching.summary}
                    </p>
                    {trip.coaching.recommendations.length > 0 && (
                      <ul className="mt-2.5 space-y-2">
                        {trip.coaching.recommendations.map((r) => {
                          const m = r.match(/^\[(.+?)\]\s*(.*)$/);
                          return (
                            <li key={r} className="flex items-start gap-2">
                              {m ? (
                                <>
                                  <span className="mt-0.5 shrink-0 rounded bg-track px-1.5 py-0.5 text-xs font-semibold whitespace-nowrap text-text">{m[1]}</span>
                                  <span>{m[2]}</span>
                                </>
                              ) : (
                                <span>· {r}</span>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </div>
                )}
              </section>
            </>
          )}
        </aside>
      </div>

      {done && (
        <div className="px-4 pb-6 sm:px-6">
          <SyncTimeline
            duration={timelineLength}
            current={current}
            events={events}
            matches={matches}
            accelSeries={accelSeries}
            speedSeries={speedSeries}
            selectedId={selectedId}
            analyzedUntil={analyzedUntil}
            onSelect={jumpTo}
            onSeek={seek}
          />
        </div>
      )}
    </div>
  );
}

function scoreClass(score: number | null) {
  if (score == null) return "text-mute";
  return score >= 80 ? "text-ok" : score >= 60 ? "text-warn" : "text-danger";
}

function FilePick(props: {
  label: string;
  accept: string;
  file: File | null;
  disabled: boolean;
  primary?: boolean;
  onPick: (file: File | null) => void;
}) {
  const { label, accept, file, disabled, primary, onPick } = props;
  return (
    <div className="mt-4 first-of-type:mt-0">
      <p className="text-sm text-sub">{label}</p>
      <div className="mt-1.5 flex items-center gap-2">
        <label
          className={`flex min-h-11 min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-lg border px-3 text-sm ${
            disabled ? "cursor-not-allowed opacity-50" : "hover:border-data"
          } ${file ? "border-edge bg-track" : "border-dashed border-edge"}`}
        >
          <input
            type="file"
            accept={accept}
            disabled={disabled}
            className="sr-only"
            onChange={(e) => {
              onPick(e.target.files?.[0] ?? null);
              e.target.value = "";
            }}
          />
          <span
            className={`shrink-0 rounded-md px-2.5 py-1 text-[13px] font-semibold ${primary ? "bg-data text-bg" : "border border-edge bg-panel text-text"}`}
          >
            {file ? "바꾸기" : "파일 선택"}
          </span>
          <span className={`min-w-0 truncate ${file ? "text-text" : "text-mute"}`}>{file ? file.name : "선택한 파일 없음"}</span>
        </label>
        {file && !disabled && (
          <button
            type="button"
            onClick={() => onPick(null)}
            aria-label={`${label} 지우기`}
            className="min-h-11 shrink-0 rounded-lg px-3 text-sm text-mute hover:bg-track hover:text-text"
          >
            ✕
          </button>
        )}
      </div>
    </div>
  );
}

function Notices({ items, tone = "warn", className = "" }: { items: string[]; tone?: "warn" | "info"; className?: string }) {
  if (!items.length) return null;
  const style = tone === "info" ? "border-data/40 bg-track" : "border-warn/40 bg-warn-bg";
  return (
    <div className={`space-y-2 ${className}`}>
      {items.map((text) => (
        <p key={text} className={`rounded-lg border p-3 text-[13px] leading-relaxed text-sub ${style}`}>
          {text}
        </p>
      ))}
    </div>
  );
}

function StageDot({ state }: { state: ReturnType<typeof stageState> }) {
  const style = {
    waiting: "border-2 border-mute/50",
    running: "border-2 border-data bg-data/40 animate-pulse",
    done: "bg-data",
    skipped: "border-2 border-dashed border-mute",
    failed: "bg-danger",
  }[state];
  return <span aria-hidden className={`inline-block h-3.5 w-3.5 shrink-0 rounded-full ${style}`} />;
}
