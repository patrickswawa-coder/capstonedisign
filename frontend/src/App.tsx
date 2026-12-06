import { useEffect, useMemo, useRef, useState } from "react";
import { api, Trip } from "./api";
import RoadTimeline, { TimelineEvent } from "./RoadTimeline";
import { GRADE_LABEL, STAGES, eventLabel, formatTime, stageState } from "./labels";

type Phase = "idle" | "uploading" | "analyzing" | "done" | "failed";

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

  async function startAnalysis() {
    if (!videoFile) return;
    stopPolling();
    setTrip(null);
    setSelectedId(null);
    setMessage(null);
    setPhase("uploading");
    setUploaded(false);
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
      id: `v${i}`, time: e.timestamp, type: e.event_type, score: e.risk_score, origin: "video" as const,
    }));
    const s = (trip.sensor_result?.risk_events ?? []).map((e, i) => ({
      id: `s${i}`, time: e.timestamp, type: e.event_type, score: e.risk_score, origin: "sensor" as const,
    }));
    const sp = (trip.speed_result?.risk_events ?? []).map((e, i) => ({
      id: `p${i}`, time: e.timestamp, type: e.event_type, score: e.risk_score, origin: "sensor" as const,
    }));
    return [...v, ...s, ...sp].sort((a, b) => a.time - b.time);
  }, [trip]);

  const matches = useMemo(
    () => (trip?.fusion_result?.matched_events ?? []).map((m) => ({ video: m.video_timestamp, sensor: m.sensor_timestamp })),
    [trip]
  );

  function jumpTo(event: TimelineEvent) {
    setSelectedId(event.id);
    const video = videoRef.current;
    if (video) {
      video.currentTime = Math.max(0, event.time - 1.5); // 사건 1.5초 전부터
      video.play().catch(() => undefined);
    }
  }

  const busy = phase === "uploading" || phase === "analyzing";
  const score = trip?.score_result;
  const timelineLength = duration || Math.max(20, ...events.map((e) => e.time + 2));

  return (
    <div className="min-h-screen">
      <header className="bg-sign text-white">
        <div className="mx-auto flex max-w-6xl items-baseline gap-4 px-4 py-4 sm:px-6">
          <h1 className="font-sign text-3xl leading-none">RiskZero</h1>
          <p className="text-sm text-white/80">블랙박스 영상으로 내 운전의 위험한 순간을 찾아 줍니다</p>
        </div>
        <div className="h-1.5 bg-line" />
      </header>

      <main className="mx-auto grid max-w-6xl gap-6 px-4 py-6 sm:px-6 lg:grid-cols-[320px_1fr]">
        {/* 왼쪽: 올리기와 진행 상황 */}
        <aside className="space-y-6">
          <section className="rounded-md bg-white p-5 shadow-sm">
            <h2 className="mb-4 text-lg font-bold">주행 기록 올리기</h2>

            <label className="block text-sm font-medium">
              블랙박스 영상
              <input
                type="file"
                accept="video/*"
                disabled={busy}
                onChange={(e) => setVideoFile(e.target.files?.[0] ?? null)}
                className="mt-1 block w-full text-sm file:mr-3 file:rounded file:border-0 file:bg-sign file:px-3 file:py-1.5 file:text-white"
              />
            </label>

            <label className="mt-4 block text-sm font-medium">
              G센서·GPS 기록 (CSV, 선택)
              <input
                type="file"
                accept=".csv,text/csv"
                disabled={busy}
                onChange={(e) => setSensorFile(e.target.files?.[0] ?? null)}
                className="mt-1 block w-full text-sm file:mr-3 file:rounded file:border-0 file:bg-asphalt file:px-3 file:py-1.5 file:text-white"
              />
            </label>
            <p className="mt-2 text-xs text-mute">
              CSV가 없으면 영상만으로 분석합니다. 뷰게라·아이나비 원본은 backend\adapters 변환기로 CSV를 만들 수 있습니다.
            </p>

            <button
              type="button"
              onClick={startAnalysis}
              disabled={!videoFile || busy}
              className="mt-5 w-full rounded-md bg-line py-2.5 font-bold text-asphalt hover:brightness-95 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? "분석 중…" : "분석 시작"}
            </button>
          </section>

          {phase !== "idle" && (
            <section className="rounded-md bg-white p-5 shadow-sm" aria-live="polite">
              <h2 className="mb-3 text-lg font-bold">진행 상황</h2>
              <ol className="space-y-2 text-sm">
                <li className="flex items-center gap-2">
                  <StageDot state={uploaded ? "done" : phase === "uploading" ? "running" : "failed"} />
                  파일 올리기
                </li>
                {STAGES.map((stage) => (
                  <li key={stage.key} className="flex items-center gap-2">
                    <StageDot state={stageState((trip as unknown as Record<string, string | null> | null)?.[stage.key])} />
                    {stage.label}
                    {stageState((trip as unknown as Record<string, string | null> | null)?.[stage.key]) === "skipped" && (
                      <span className="text-xs text-mute">(CSV 없음)</span>
                    )}
                  </li>
                ))}
              </ol>
              {message && <p className="mt-4 rounded bg-danger/10 p-3 text-sm text-danger">{message}</p>}
            </section>
          )}
        </aside>

        {/* 오른쪽: 영상, 타임라인, 결과 */}
        <section className="min-w-0 space-y-6">
          <div className="overflow-hidden rounded-md bg-black shadow-sm">
            {videoUrl ? (
              <video
                ref={videoRef}
                src={videoUrl}
                controls
                className="aspect-video w-full"
                onLoadedMetadata={(e) => {
                  setDuration(e.currentTarget.duration);
                  setPlayError(false);
                }}
                onError={() => setPlayError(true)}
                onTimeUpdate={(e) => setCurrent(e.currentTarget.currentTime)}
              />
            ) : (
              <div className="flex aspect-video items-center justify-center p-6 text-center text-white/70">
                왼쪽에서 블랙박스 영상을 고르면 여기에서 재생됩니다.
              </div>
            )}
          </div>
          {playError && (
            <p className="-mt-3 rounded bg-line/30 p-3 text-sm">
              이 영상은 브라우저가 재생하지 못하는 형식입니다. 분석은 그대로 됩니다. 재생도 하려면 H.264로 바꿔 주세요:
              <code className="ml-1 rounded bg-white px-1">ffmpeg -i 원본.mp4 -c:v libx264 -pix_fmt yuv420p 새파일.mp4</code>
            </p>
          )}

          {phase === "done" && trip && (
            <>
              <div className="rounded-md bg-white p-5 shadow-sm">
                <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
                  <h2 className="text-lg font-bold">위험한 순간</h2>
                  <span className="text-xs text-mute">표시를 누르면 그 장면부터 재생합니다</span>
                </div>
                {events.length ? (
                  <RoadTimeline
                    duration={timelineLength}
                    current={current}
                    events={events}
                    matches={matches}
                    selectedId={selectedId}
                    onSelect={jumpTo}
                  />
                ) : (
                  <p className="rounded bg-ground p-4 text-sm">
                    {trip.analysis_mode === "video_only"
                      ? "영상에서는 위험한 순간을 찾지 못했습니다. G센서 기록이 없어서 급정지·급가속·급회전은 확인하지 않았습니다."
                      : "이 주행에서는 위험한 순간을 찾지 못했습니다."}
                  </p>
                )}
              </div>

              <div className="grid gap-6 md:grid-cols-[220px_1fr]">
                <div className="rounded-md bg-sign p-5 text-white shadow-sm">
                  <p className="text-sm text-white/80">안전점수</p>
                  <p className="font-sign text-6xl leading-tight text-line">{score ? Math.round(score.safety_score) : "-"}</p>
                  <p className="text-lg font-bold">{score ? GRADE_LABEL[score.grade] ?? score.grade : ""}</p>
                  <p className="mt-3 text-xs text-white/70">
                    {trip.analysis_mode === "video_only"
                      ? "영상만으로 계산 (급정지 등 G센서 항목 제외)"
                      : trip.speed_result
                        ? "영상, G센서, 제한속도로 계산"
                        : "영상과 G센서로 계산"}
                  </p>
                </div>

                <div className="rounded-md bg-white p-5 shadow-sm">
                  <h2 className="mb-2 text-lg font-bold">운전 코칭</h2>
                  <p className="leading-relaxed">{trip.coaching?.summary}</p>
                  <ul className="mt-3 list-disc space-y-1 pl-5 text-sm leading-relaxed text-mute">
                    {trip.coaching?.recommendations.map((r) => <li key={r}>{r}</li>)}
                  </ul>
                </div>
              </div>

              {trip.speed_result?.speed_summary && (
                <div className="grid grid-cols-2 gap-px overflow-hidden rounded-md bg-ground shadow-sm sm:grid-cols-4">
                  {[
                    ["주행 거리", `${trip.speed_result.speed_summary.distance_km.toFixed(2)} km`],
                    ["최고 속도", `${Math.round(trip.speed_result.speed_summary.max_speed_kmh)} km/h`],
                    ["평균 속도", `${Math.round(trip.speed_result.speed_summary.avg_moving_speed_kmh)} km/h`],
                    ["제한속도 +20 초과", `${trip.speed_result.speed_summary.seconds_over_limit_plus_20}초`],
                  ].map(([label, value]) => (
                    <div key={label} className="bg-white p-4">
                      <p className="text-xs text-mute">{label}</p>
                      <p className="mt-1 text-xl font-bold tabular-nums">{value}</p>
                    </div>
                  ))}
                </div>
              )}

              {events.length > 0 && (
                <div className="overflow-x-auto rounded-md bg-white shadow-sm">
                  <table className="w-full text-left text-sm">
                    <caption className="px-5 pt-4 pb-2 text-left text-lg font-bold">이벤트 목록</caption>
                    <thead className="border-b border-ground text-mute">
                      <tr>
                        <th className="whitespace-nowrap px-3 py-2 sm:px-5 font-medium">시각</th>
                        <th className="whitespace-nowrap px-3 py-2 sm:px-5 font-medium">무엇이</th>
                        <th className="whitespace-nowrap px-3 py-2 sm:px-5 font-medium">찾은 곳</th>
                        <th className="whitespace-nowrap px-3 py-2 sm:px-5 font-medium">위험도</th>
                      </tr>
                    </thead>
                    <tbody>
                      {events.map((e) => (
                        <tr
                          key={e.id}
                          className={`cursor-pointer border-b border-ground last:border-0 hover:bg-ground ${e.id === selectedId ? "bg-line/30" : ""}`}
                          onClick={() => jumpTo(e)}
                        >
                          <td className="whitespace-nowrap px-3 py-2 sm:px-5 tabular-nums">{formatTime(e.time)}</td>
                          <td className="whitespace-nowrap px-3 py-2 sm:px-5 font-medium">{eventLabel(e.type)}</td>
                          <td className="whitespace-nowrap px-3 py-2 sm:px-5">{e.origin === "video" ? "영상" : e.id.startsWith("p") ? "GPS·도로" : "G센서"}</td>
                          <td className="whitespace-nowrap px-3 py-2 sm:px-5">
                            <span className="inline-block h-2 rounded bg-danger align-middle" style={{ width: `${Math.round(e.score * 80)}px` }} />
                            <span className="ml-2 tabular-nums">{e.score.toFixed(2)}</span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </section>
      </main>
    </div>
  );
}

function StageDot({ state }: { state: ReturnType<typeof stageState> }) {
  const style = {
    waiting: "border-2 border-mute/40",
    running: "border-2 border-line bg-line/40 animate-pulse",
    done: "bg-sign",
    skipped: "border-2 border-dashed border-mute/60",
    failed: "bg-danger",
  }[state];
  return <span aria-hidden className={`inline-block h-3.5 w-3.5 shrink-0 rounded-full ${style}`} />;
}
