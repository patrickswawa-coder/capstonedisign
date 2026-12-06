import { useEffect, useMemo, useRef, useState } from "react";
import { api, RiskEvent, Trip } from "./api";
import SyncTimeline, { TimelineEvent, riskTone } from "./SyncTimeline";
import { GRADE_LABEL, MODE_LABEL, STAGES, eventLabel, formatClock, stageState } from "./labels";

type Phase = "idle" | "uploading" | "analyzing" | "done" | "failed";

type SpeedEvent = RiskEvent & { speed_limit_kmh?: number; max_speed_kmh?: number; duration_sec?: number; road_name?: string };
type SensorEvent = RiskEvent & { peak_accel_ms2?: number };

const GRAVITY = 9.80665;

// MDR_20261201_085740F.mp4 → 2026-12-01 08:57:40
function timeFromName(name: string) {
  const m = name.match(/(20\d{2})(\d{2})(\d{2})[_-]?(\d{2})(\d{2})(\d{2})/);
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}` : null;
}

export default function App() {
  const [videoFile, setVideoFile] = useState<File | null>(null);
  const [sensorFile, setSensorFile] = useState<File | null>(null);
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [trip, setTrip] = useState<Trip | null>(null);
  const [duration, setDuration] = useState(0);
  const [current, setCurrent] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [playError, setPlayError] = useState(false);
  const [uploaded, setUploaded] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const pollRef = useRef<number | null>(null);

  // 고른 영상을 바로 재생할 수 있게 (서버로 다시 받지 않음)
  useEffect(() => {
    if (!videoFile) return setVideoUrl(null);
    const url = URL.createObjectURL(videoFile);
    setVideoUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [videoFile]);

  useEffect(() => () => stopPolling(), []);

  function stopPolling() {
    if (pollRef.current !== null) window.clearInterval(pollRef.current);
    pollRef.current = null;
  }

  function reset() {
    stopPolling();
    setTrip(null);
    setSelectedId(null);
    setMessage(null);
    setUploaded(false);
    setPhase("idle");
  }

  async function startAnalysis() {
    if (!videoFile) return;
    reset();
    setPhase("uploading");
    try {
      const trip_id = await api.start(videoFile, sensorFile);
      setUploaded(true);
      setPhase("analyzing");

      const poll = async () => {
        try {
          const t = await api.getTrip(trip_id);
          setTrip(t);
          if (t.status === "completed") {
            stopPolling();
            setPhase("done");
          } else if (t.status === "analysis_failed") {
            stopPolling();
            setPhase("failed");
            setMessage(t.error ?? "분석에 실패했습니다. 서버 터미널의 오류를 확인해 주세요.");
          }
        } catch (error) {
          stopPolling();
          setPhase("failed");
          setMessage((error as Error).message);
        }
      };
      await poll();
      pollRef.current = window.setInterval(poll, 2000);
    } catch (error) {
      setPhase("failed");
      setMessage((error as Error).message);
    }
  }

  const events: TimelineEvent[] = useMemo(() => {
    if (!trip) return [];
    const v = (trip.video_result?.risk_events ?? []).map((e, i) => ({
      id: `v${i}`, time: e.timestamp, length: 1, type: e.event_type, score: e.risk_score, origin: "video" as const,
      detail: `영상 판단 · 위험도 ${e.risk_score.toFixed(2)}`,
    }));
    const s = ((trip.sensor_result?.risk_events ?? []) as SensorEvent[]).map((e, i) => ({
      id: `s${i}`, time: e.timestamp, length: 1, type: e.event_type, score: e.risk_score, origin: "sensor" as const,
      detail: e.peak_accel_ms2 != null ? `G센서 최대 ${(Math.abs(e.peak_accel_ms2) / GRAVITY).toFixed(2)}g` : `G센서 · 위험도 ${e.risk_score.toFixed(2)}`,
    }));
    const sp = ((trip.speed_result?.risk_events ?? []) as SpeedEvent[]).map((e, i) => ({
      id: `p${i}`, time: e.timestamp, length: e.duration_sec ?? 1, type: e.event_type, score: e.risk_score, origin: "speed" as const,
      detail: [e.road_name, e.speed_limit_kmh != null ? `제한 ${e.speed_limit_kmh}` : null, e.max_speed_kmh != null ? `최고 ${e.max_speed_kmh} km/h` : null]
        .filter(Boolean)
        .join(" · "),
    }));
    return [...v, ...s, ...sp].sort((a, b) => a.time - b.time);
  }, [trip]);

  const matches = useMemo(
    () => (trip?.fusion_result?.matched_events ?? []).map((m) => ({ video: m.video_timestamp, sensor: m.sensor_timestamp })),
    [trip]
  );

  const accelSeries = trip?.sensor_result?.accel_series ?? [];
  const speedSeries = trip?.speed_result?.speed_series ?? [];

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

  // 재생 위치의 속도와 제한속도 (영상 위에 표시)
  const live = useMemo(() => {
    if (!speedSeries.length) return null;
    let point = speedSeries[0];
    for (const p of speedSeries) {
      if (p[0] > current) break;
      point = p;
    }
    return { speed: point[1], limit: point[2] };
  }, [speedSeries, current]);

  const busy = phase === "uploading" || phase === "analyzing";
  const done = phase === "done" && trip;
  const score = trip?.score_result;
  const summary = trip?.speed_result?.speed_summary;
  const timelineLength =
    duration || Math.max(20, ...events.map((e) => e.time + e.length + 1), ...speedSeries.map((p) => p[0]), ...accelSeries.map((p) => p[0]));
  const startedAt = videoFile ? timeFromName(videoFile.name) : null;

  const scoreTone = !score ? "data" : score.safety_score >= 80 ? "data" : score.safety_score >= 60 ? "warn" : "danger";
  const toneHex = { data: "#38bdf8", warn: "#f4a62a", danger: "#f87171" }[scoreTone];

  const minG = trip?.sensor_result?.analysis_info?.min_longitudinal_g;
  const kpis: [string, string][] = summary
    ? [
        ["주행 거리", `${summary.distance_km.toFixed(2)} km`],
        ["평균 속도", `${Math.round(summary.avg_moving_speed_kmh)} km/h`],
        ["최고 속도", `${Math.round(summary.max_speed_kmh)} km/h`],
        typeof minG === "number" ? ["최대 감속", `${Math.abs(minG).toFixed(2)} g`] : ["제한 +20 초과", `${summary.seconds_over_limit_plus_20}초`],
      ]
    : [
        ["감지 차량", `${trip?.video_result?.vehicle_count ?? 0}대`],
        ["감지 보행자", `${trip?.video_result?.pedestrian_count ?? 0}명`],
        ["위험 이벤트", `${events.length}건`],
        ["분석 범위", MODE_LABEL[trip?.analysis_mode ?? ""] ?? "-"],
      ];

  return (
    <div className="min-h-screen">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-edge px-4 py-3 sm:px-6">
        <span className="text-lg font-bold tracking-wide">RISKZERO</span>
        <span className="hidden h-5 w-px bg-edge sm:block" />
        <span className="min-w-0 truncate text-[15px] text-sub">{videoFile?.name ?? "블랙박스 영상을 골라 주세요"}</span>
        {startedAt && <span className="font-mono text-sm text-mute">{startedAt} KST</span>}
        <span className="ml-auto flex flex-wrap gap-2">
          {phase === "done" && <span className="rounded-md bg-ok-bg px-2.5 py-1.5 text-[13px] font-semibold text-ok">분석 완료</span>}
          {busy && <span className="rounded-md bg-track px-2.5 py-1.5 text-[13px] font-semibold text-data-soft">분석 중</span>}
          {phase === "failed" && <span className="rounded-md bg-danger-bg px-2.5 py-1.5 text-[13px] font-semibold text-danger">분석 실패</span>}
          {trip?.analysis_mode && <span className="rounded-md bg-track px-2.5 py-1.5 text-[13px] text-sub">{MODE_LABEL[trip.analysis_mode] ?? trip.analysis_mode}</span>}
        </span>
        {(phase === "done" || phase === "failed") && (
          <button
            type="button"
            onClick={reset}
            className="min-h-11 rounded-lg border border-data px-4 text-sm font-semibold text-data-soft hover:bg-data/10"
          >
            새 주행 분석
          </button>
        )}
      </header>

      <div className="flex flex-wrap gap-4 p-4 sm:px-6">
        {/* 영상 */}
        <div className="flex min-w-0 flex-[999_1_640px] flex-col gap-3">
          <div className="relative overflow-hidden rounded-xl bg-black">
            {videoUrl ? (
              <video
                ref={videoRef}
                src={videoUrl}
                controls
                className="aspect-video w-full"
                playsInline
                onLoadedMetadata={(e) => {
                  setDuration(e.currentTarget.duration);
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
                오른쪽에서 블랙박스 영상을 고르면 여기에서 재생됩니다.
              </div>
            )}
            {done && live && (
              <div className="pointer-events-none absolute top-3 left-3 flex flex-wrap gap-2">
                <span className="rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">{Math.round(live.speed)} km/h</span>
                {live.limit != null && <span className="rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">제한 {live.limit}</span>}
                {live.limit != null && live.speed > live.limit + 20 && (
                  <span className="rounded-md bg-warn px-2.5 py-1.5 text-sm font-bold text-[#1a1205]">과속 +{Math.round(live.speed - live.limit)}</span>
                )}
              </div>
            )}
            {videoUrl && (
              <span className="pointer-events-none absolute top-3 right-3 rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">
                {formatClock(current)}
              </span>
            )}
          </div>
          {playError && (
            <p className="rounded-lg border border-warn/50 bg-warn-bg p-3 text-sm text-sub">
              이 영상은 브라우저가 재생하지 못하는 형식입니다. 분석은 그대로 됩니다. 재생도 하려면 H.264로 바꿔 주세요:
              <code className="ml-1 rounded bg-bg px-1 font-mono text-text">ffmpeg -i 원본.mp4 -c:v libx264 -pix_fmt yuv420p 새파일.mp4</code>
            </p>
          )}
        </div>

        {/* 오른쪽 패널 */}
        <aside className="flex flex-[1_1_340px] flex-col gap-4">
          {!done ? (
            <>
              <section className="rounded-xl border border-edge bg-panel p-5">
                <h2 className="mb-4 text-base font-semibold">주행 기록 올리기</h2>
                <label className="block text-sm text-sub">
                  블랙박스 영상
                  <input
                    type="file"
                    accept="video/*"
                    disabled={busy}
                    onChange={(e) => setVideoFile(e.target.files?.[0] ?? null)}
                    className="mt-1.5 block w-full text-sm text-text file:mr-3 file:min-h-10 file:rounded-md file:border-0 file:bg-data file:px-3 file:font-semibold file:text-bg"
                  />
                </label>
                <label className="mt-4 block text-sm text-sub">
                  G센서·GPS 기록 (CSV, 선택)
                  <input
                    type="file"
                    accept=".csv,text/csv"
                    disabled={busy}
                    onChange={(e) => setSensorFile(e.target.files?.[0] ?? null)}
                    className="mt-1.5 block w-full text-sm text-text file:mr-3 file:min-h-10 file:rounded-md file:border file:border-edge file:bg-track file:px-3 file:text-text"
                  />
                </label>
                <p className="mt-2 text-xs leading-relaxed text-mute">
                  CSV가 없으면 영상만으로 분석합니다. 뷰게라 영상은 backend\adapters\vugera_vg_eyeq.py로 G센서·GPS CSV를 만들 수 있습니다.
                </p>
                <button
                  type="button"
                  onClick={startAnalysis}
                  disabled={!videoFile || busy}
                  className="mt-5 min-h-12 w-full rounded-lg bg-data font-bold text-bg hover:bg-data-soft disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {busy ? "분석 중…" : "분석 시작"}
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
                          {state === "skipped" && <span className="text-xs text-mute">(CSV 없음)</span>}
                        </li>
                      );
                    })}
                  </ol>
                  {message && <p className="mt-4 rounded-lg bg-danger-bg p-3 text-sm text-danger">{message}</p>}
                </section>
              )}
            </>
          ) : (
            <>
              <section className="flex items-center gap-5 rounded-xl border border-edge bg-panel p-5">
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
              </section>

              <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-edge bg-edge">
                {kpis.map(([label, value]) => (
                  <div key={label} className="bg-panel px-4 py-3">
                    <dt className="text-[13px] text-mute">{label}</dt>
                    <dd className="mt-1 font-mono text-xl">{value}</dd>
                  </div>
                ))}
              </dl>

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
                      <ul className="mt-2 list-disc space-y-1 pl-5">
                        {trip.coaching.recommendations.map((r) => (
                          <li key={r}>{r}</li>
                        ))}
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
            onSelect={jumpTo}
            onSeek={seek}
          />
        </div>
      )}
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
