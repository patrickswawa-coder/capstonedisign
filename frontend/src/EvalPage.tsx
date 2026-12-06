// 정확도 평가 화면
//  1) 영상을 보면서 실제로 일어난 위험한 순간을 숫자 키로 표시한다 (정답). 분석 결과는 일부러 보여 주지 않는다.
//  2) "평가 실행"을 누르면 서버가 같은 영상을 분석해 정답과 비교하고, 종류별 정밀도·재현율을 보여 준다.

import { DragEvent, MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import { EvalCategory, EvalReport, EvalStatus, LabelEvent, LabelSummary, evalApi } from "./api";
import { formatClock } from "./labels";

const VIDEO_EXT = /\.(mp4|mov|avi|mkv)$/i;
const ROOTS_KEY = "riskzero.evalRoots";

const COLORS: Record<string, string> = {
  front_vehicle: "#f87171",
  pedestrian: "#f472b6",
  lane_departure: "#a78bfa",
  side_vehicle: "#fb923c",
  braking: "#f4a62a",
  acceleration: "#facc15",
  cornering: "#34d399",
  overspeed: "#38bdf8",
};

const SOURCE_LABEL: Record<string, string> = { video: "영상", sensor: "G센서", gps: "GPS" };
const KIND_LABEL = { hit: "맞힘", missed: "놓침", false_alarm: "오탐" } as const;

const pct = (value: number | null | undefined) => (value == null ? "-" : `${Math.round(value * 100)}%`);

type SaveState = "idle" | "saving" | "saved" | "failed";

export default function EvalPage() {
  const [categories, setCategories] = useState<EvalCategory[]>([]);
  const [defaultRoots, setDefaultRoots] = useState<string[]>([]);
  const [tolerance, setTolerance] = useState(2);
  const [files, setFiles] = useState<File[]>([]);
  const [currentName, setCurrentName] = useState<string | null>(null);
  const [summaries, setSummaries] = useState<Record<string, LabelSummary>>({});
  const [events, setEvents] = useState<LabelEvent[]>([]);
  const [complete, setComplete] = useState(false);
  const [loadedName, setLoadedName] = useState<string | null>(null);
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [duration, setDuration] = useState(0);
  const [current, setCurrent] = useState(0);
  const [rate, setRate] = useState(1);
  const [report, setReport] = useState<EvalReport | null>(null);
  const [status, setStatus] = useState<EvalStatus>({ state: "idle" });
  const [roots, setRoots] = useState(() => localStorage.getItem(ROOTS_KEY) ?? "");
  const [message, setMessage] = useState<string | null>(null);
  const [pendingSeek, setPendingSeek] = useState<number | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const saveChain = useRef<Promise<unknown>>(Promise.resolve());
  const lastAdded = useRef<LabelEvent | null>(null);

  const currentFile = files.find((f) => f.name === currentName) ?? null;
  const ready = currentName !== null && loadedName === currentName;
  const categoryOf = (key: string) => categories.find((c) => c.key === key);

  const refreshSummaries = useCallback(() => {
    evalApi
      .labels()
      .then((list) => setSummaries(Object.fromEntries(list.map((l) => [l.video, l]))))
      .catch(() => undefined);
  }, []);

  // 처음: 정답 종류, 정답 목록, 마지막 평가 결과
  useEffect(() => {
    evalApi
      .categories()
      .then((c) => {
        setCategories(c.categories);
        setDefaultRoots(c.video_roots);
        setTolerance(c.tolerance_sec);
      })
      .catch((e: Error) => setMessage(e.message));
    refreshSummaries();
    evalApi.report().then(setReport).catch(() => undefined);
    evalApi.status().then(setStatus).catch(() => undefined);
  }, [refreshSummaries]);

  // 고른 영상 재생
  useEffect(() => {
    if (!currentFile) {
      setVideoUrl(null);
      return;
    }
    const url = URL.createObjectURL(currentFile);
    setVideoUrl(url);
    setDuration(0);
    setCurrent(0);
    return () => URL.revokeObjectURL(url);
  }, [currentFile]);

  // 영상을 바꾸면 그 영상의 정답을 불러온다
  useEffect(() => {
    if (!currentName) return;
    let cancelled = false;
    setLoadedName(null);
    lastAdded.current = null;
    evalApi
      .label(currentName)
      .then((label) => {
        if (cancelled) return;
        setEvents(label.events);
        setComplete(label.complete);
        setLoadedName(currentName);
        setSaveState("idle");
      })
      .catch((e: Error) => !cancelled && setMessage(e.message));
    return () => {
      cancelled = true;
    };
  }, [currentName]);

  // 저장은 바뀔 때마다 바로, 순서대로
  const persist = useCallback((name: string, nextEvents: LabelEvent[], nextComplete: boolean, length: number) => {
    setSaveState("saving");
    saveChain.current = saveChain.current
      .then(() => evalApi.saveLabel(name, { events: nextEvents, complete: nextComplete, duration_sec: length || null }))
      .then((saved) => {
        setSaveState("saved");
        setSummaries((s) => ({
          ...s,
          [name]: { video: name, complete: saved.complete, count: saved.events.length, updated_at: saved.updated_at },
        }));
      })
      .catch((e: Error) => {
        setSaveState("failed");
        setMessage(e.message);
      });
  }, []);

  function update(nextEvents: LabelEvent[], nextComplete = complete) {
    if (!ready || !currentName) return;
    const sorted = [...nextEvents].sort((a, b) => a.time - b.time);
    setEvents(sorted);
    setComplete(nextComplete);
    persist(currentName, sorted, nextComplete, duration);
  }

  function addLabel(category: string) {
    const video = videoRef.current;
    if (!video || !ready) return;
    const event = { time: Math.round(video.currentTime * 100) / 100, category };
    lastAdded.current = event;
    update([...events, event]);
  }

  function undo() {
    const last = lastAdded.current;
    if (!last) return;
    lastAdded.current = null;
    update(events.filter((e) => e !== last));
  }

  function seek(time: number) {
    const video = videoRef.current;
    if (video) video.currentTime = Math.max(0, time);
  }

  // 키보드: 1~8 정답 표시, Space 재생/멈춤, ←/→ 1초(Shift 5초), Z 방금 표시 취소
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement;
      if (target instanceof HTMLInputElement && !["checkbox", "file", "button", "radio"].includes(target.type)) return;
      if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return;

      const video = videoRef.current;
      if (/^[1-9]$/.test(e.key)) {
        const category = categories[Number(e.key) - 1];
        if (category) {
          e.preventDefault();
          addLabel(category.key);
        }
        return;
      }
      if (!video) return;
      if (e.key === " ") {
        e.preventDefault();
        if (video.paused) video.play().catch(() => undefined);
        else video.pause();
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        const step = (e.shiftKey ? 5 : 1) * (e.key === "ArrowLeft" ? -1 : 1);
        video.currentTime = Math.max(0, Math.min(video.duration || Infinity, video.currentTime + step));
      } else if (e.key === "z" || e.key === "Z") {
        e.preventDefault();
        undo();
      }
    }
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  });

  function pickFiles(list: FileList | null) {
    const videos = Array.from(list ?? []).filter((f) => f.type.startsWith("video/") || VIDEO_EXT.test(f.name));
    if (!videos.length) return;
    setFiles((prev) => {
      const names = new Set(prev.map((f) => f.name));
      return [...prev, ...videos.filter((f) => !names.has(f.name))].sort((a, b) => a.name.localeCompare(b.name));
    });
    if (!currentName) setCurrentName(videos[0].name);
  }

  function nextVideo() {
    const index = files.findIndex((f) => f.name === currentName);
    const next = files[index + 1];
    if (next) setCurrentName(next.name);
  }

  // 평가 결과의 장면을 누르면 그 영상의 그 시각으로
  function openAt(video: string, time: number) {
    if (video === currentName) {
      seek(time);
      videoRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    } else if (files.some((f) => f.name === video)) {
      setCurrentName(video);
      setPendingSeek(time);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } else {
      setMessage(`${video} 을(를) 위쪽 영상 목록에 추가하면 그 장면을 바로 볼 수 있어요.`);
    }
  }

  async function runEvaluation() {
    const list = roots
      .split(";")
      .map((s) => s.trim())
      .filter(Boolean);
    localStorage.setItem(ROOTS_KEY, roots);
    setMessage(null);
    try {
      await evalApi.run(list);
      setStatus({ state: "running", message: "평가 시작" });
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  // 평가 중에는 2초마다 진행 상황을 본다
  useEffect(() => {
    if (status.state !== "running") return;
    const timer = window.setInterval(async () => {
      try {
        const next = await evalApi.status();
        setStatus(next);
        if (next.state === "done") setReport(await evalApi.report());
      } catch {
        /* 서버가 잠깐 응답하지 않아도 다음에 다시 본다 */
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [status.state]);

  const span = Math.max(duration, 1);
  const pos = (t: number) => `${(Math.min(span, Math.max(0, t)) / span) * 100}%`;
  const fileIndex = files.findIndex((f) => f.name === currentName);
  const labeledCount = Object.values(summaries).filter((s) => s.complete).length;
  const atEnd = duration > 0 && current >= duration - 0.5;

  const seekBar = (e: MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    seek(((e.clientX - rect.left) / rect.width) * span);
  };

  return (
    <div
      className="min-h-screen"
      onDragOver={(e: DragEvent) => e.preventDefault()}
      onDrop={(e: DragEvent) => {
        e.preventDefault();
        pickFiles(e.dataTransfer.files);
      }}
    >
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-edge px-4 py-3 sm:px-6">
        <span className="text-lg font-bold tracking-wide">RISKZERO</span>
        <span className="hidden h-5 w-px bg-edge sm:block" />
        <span className="text-[15px] text-sub">정확도 평가</span>
        {currentName && <span className="min-w-0 truncate font-mono text-sm text-mute">{currentName}</span>}
        <span className="ml-auto text-[13px] text-mute">정답 표시 끝낸 영상 {labeledCount}개</span>
        <a
          href="./"
          className="flex min-h-11 items-center rounded-lg border border-edge px-4 text-sm text-sub hover:border-data hover:text-text"
        >
          주행 분석으로
        </a>
      </header>

      {message && (
        <p className="mx-4 mt-4 rounded-lg bg-danger-bg p-3 text-sm text-danger sm:mx-6" role="alert">
          {message}
          <button type="button" className="ml-3 underline" onClick={() => setMessage(null)}>
            닫기
          </button>
        </p>
      )}

      <div className="flex flex-wrap gap-4 p-4 sm:px-6">
        {/* 영상 + 정답 표시 */}
        <div className="flex min-w-0 flex-[999_1_640px] flex-col gap-3">
          <div className="relative overflow-hidden rounded-xl bg-black">
            {videoUrl ? (
              <video
                ref={videoRef}
                src={videoUrl}
                controls
                playsInline
                muted
                className="aspect-video w-full"
                onLoadedMetadata={(e) => {
                  const length = e.currentTarget.duration;
                  setDuration(Number.isFinite(length) ? length : 0);
                  e.currentTarget.playbackRate = rate;
                  if (pendingSeek != null) {
                    e.currentTarget.currentTime = pendingSeek;
                    setPendingSeek(null);
                  }
                }}
                onTimeUpdate={(e) => setCurrent(e.currentTarget.currentTime)}
              />
            ) : (
              <div className="flex aspect-video flex-col items-center justify-center gap-2 border-2 border-dashed border-edge p-6 text-center text-sub">
                <p>블랙박스 영상을 여기에 끌어다 놓거나 오른쪽에서 골라 주세요. 여러 개를 한 번에 골라도 됩니다.</p>
                <p className="text-sm text-mute">영상은 서버로 올리지 않고 이 컴퓨터에서만 재생합니다.</p>
              </div>
            )}
            {videoUrl && (
              <span className="pointer-events-none absolute top-3 right-3 rounded-md bg-bg/85 px-2.5 py-1.5 font-mono text-sm">
                {formatClock(current)}
              </span>
            )}
          </div>

          {/* 표시한 정답이 영상 어디에 있는지 */}
          <div className="relative h-9 cursor-pointer overflow-hidden rounded-md bg-track" onClick={seekBar} aria-label="정답 위치">
            {events.map((e, i) => (
              <button
                key={`${e.time}-${e.category}-${i}`}
                type="button"
                title={`${formatClock(e.time)} ${categoryOf(e.category)?.label ?? e.category}`}
                onClick={(ev) => {
                  ev.stopPropagation();
                  seek(e.time);
                }}
                className="absolute top-1 bottom-1 w-2 -translate-x-1/2 rounded-sm"
                style={{ left: pos(e.time), background: COLORS[e.category] ?? "#e6edf5" }}
              />
            ))}
            {!events.length && (
              <span className="absolute inset-y-0 left-3 flex items-center text-xs text-mute">
                {ready ? "아직 표시한 정답이 없습니다" : "영상을 고르면 정답을 표시할 수 있습니다"}
              </span>
            )}
            <div aria-hidden className="pointer-events-none absolute inset-y-0 w-0.5 bg-text" style={{ left: pos(current) }} />
          </div>

          <div className="flex flex-wrap items-center gap-2 text-sm text-sub">
            <span>재생 속도</span>
            {[0.5, 1, 1.5, 2].map((r) => (
              <button
                key={r}
                type="button"
                onClick={() => {
                  setRate(r);
                  if (videoRef.current) videoRef.current.playbackRate = r;
                }}
                className={`min-h-9 rounded-md px-3 font-mono ${rate === r ? "bg-data text-bg" : "bg-track text-sub hover:text-text"}`}
              >
                {r}x
              </button>
            ))}
            <span className="ml-auto text-xs text-mute">
              Space 재생/멈춤 · ←/→ 1초 (Shift 5초) · 숫자 키 정답 표시 · Z 방금 표시 취소
            </span>
          </div>

          <section className="rounded-xl border border-edge bg-panel p-4" aria-label="정답 종류">
            <h2 className="mb-1 text-base font-semibold">지금 장면에 정답 표시</h2>
            <p className="mb-3 text-[13px] text-mute">
              위험한 순간을 보면 그 종류의 숫자 키를 누르세요. 표시한 시각과 분석 결과가 {tolerance}초 안이면 맞힌 것으로 칩니다.
            </p>
            <div className="grid grid-cols-[repeat(auto-fill,minmax(190px,1fr))] gap-2">
              {categories.map((c, i) => (
                <button
                  key={c.key}
                  type="button"
                  disabled={!ready}
                  onClick={() => addLabel(c.key)}
                  className="flex min-h-16 items-start gap-2.5 rounded-lg border border-edge bg-track p-2.5 text-left hover:border-data disabled:opacity-40"
                >
                  <kbd className="rounded bg-bg px-1.5 py-0.5 font-mono text-sm text-text">{i + 1}</kbd>
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="flex items-center gap-1.5 text-sm font-semibold">
                      <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: COLORS[c.key] }} />
                      {c.label}
                      <span className="text-[11px] font-normal text-mute">{SOURCE_LABEL[c.source]}</span>
                    </span>
                    <span className="text-[11px] leading-snug text-mute">{c.hint}</span>
                  </span>
                </button>
              ))}
            </div>
          </section>
        </div>

        {/* 오른쪽: 영상 목록, 표시한 정답, 평가 */}
        <aside className="flex min-w-0 flex-[1_1_340px] flex-col gap-4">
          <section className="rounded-xl border border-edge bg-panel p-5">
            <h2 className="mb-3 text-base font-semibold">영상 고르기</h2>
            <label className="flex min-h-11 cursor-pointer items-center justify-center rounded-lg border border-dashed border-edge px-3 text-sm text-sub hover:border-data">
              <input
                type="file"
                accept="video/*,.mp4,.mov,.avi,.mkv"
                multiple
                className="hidden"
                onChange={(e) => {
                  pickFiles(e.target.files);
                  e.target.value = "";
                }}
              />
              영상 파일 고르기 (여러 개 가능)
            </label>
            {files.length > 0 && (
              <ul className="mt-3 max-h-64 space-y-1 overflow-y-auto pr-1">
                {files.map((f) => {
                  const s = summaries[f.name];
                  return (
                    <li key={f.name}>
                      <button
                        type="button"
                        onClick={() => setCurrentName(f.name)}
                        className={`flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm ${
                          f.name === currentName ? "bg-track text-text" : "text-sub hover:bg-track/60"
                        }`}
                      >
                        <span className="min-w-0 flex-1 truncate font-mono text-[13px]">{f.name}</span>
                        {s?.complete ? (
                          <span className="shrink-0 rounded bg-ok-bg px-1.5 py-0.5 text-xs text-ok">완료 {s.count}</span>
                        ) : s ? (
                          <span className="shrink-0 rounded bg-track px-1.5 py-0.5 text-xs text-mute">표시 중 {s.count}</span>
                        ) : null}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <section className="rounded-xl border border-edge bg-panel p-5">
            <div className="mb-3 flex items-center gap-2">
              <h2 className="text-base font-semibold">표시한 정답</h2>
              <span className="ml-auto text-xs text-mute">
                {saveState === "saving" ? "저장 중…" : saveState === "saved" ? "저장됨" : saveState === "failed" ? "저장 실패" : ""}
              </span>
            </div>
            {!ready ? (
              <p className="text-sm text-mute">{currentName ? "불러오는 중…" : "영상을 고르면 여기에 표시한 정답이 쌓입니다."}</p>
            ) : (
              <>
                {events.length ? (
                  <ul className="mb-3 max-h-64 space-y-1 overflow-y-auto pr-1">
                    {events.map((e, i) => (
                      <li key={`${e.time}-${e.category}-${i}`} className="flex items-center gap-2 rounded-md bg-track px-2.5 py-1.5">
                        <button type="button" onClick={() => seek(e.time)} className="font-mono text-sm text-data-soft hover:underline">
                          {formatClock(e.time)}
                        </button>
                        <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: COLORS[e.category] }} />
                        <span className="min-w-0 flex-1 truncate text-sm">{categoryOf(e.category)?.label ?? e.category}</span>
                        <button
                          type="button"
                          aria-label="이 정답 지우기"
                          onClick={() => update(events.filter((_, j) => j !== i))}
                          className="px-1.5 text-mute hover:text-danger"
                        >
                          ✕
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="mb-3 text-sm text-mute">위험한 순간이 없었다면 비워 둔 채로 아래를 체크하면 됩니다. 그것도 중요한 정답이에요.</p>
                )}
                <label
                  className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-3 text-sm ${
                    atEnd && !complete ? "border-warn bg-warn-bg" : "border-edge"
                  }`}
                >
                  <input
                    type="checkbox"
                    className="mt-0.5 h-4 w-4"
                    checked={complete}
                    onChange={(e) => update(events, e.target.checked)}
                  />
                  <span>
                    끝까지 다 봤어요
                    <span className="block text-xs text-mute">체크한 영상만 평가에 씁니다 (빠진 정답이 없어야 오탐을 셀 수 있어요)</span>
                  </span>
                </label>
                {fileIndex >= 0 && fileIndex < files.length - 1 && (
                  <button
                    type="button"
                    onClick={nextVideo}
                    className="mt-3 min-h-11 w-full rounded-lg border border-edge text-sm text-sub hover:border-data hover:text-text"
                  >
                    다음 영상 →
                  </button>
                )}
              </>
            )}
          </section>

          <section className="rounded-xl border border-edge bg-panel p-5">
            <h2 className="mb-3 text-base font-semibold">평가 실행</h2>
            <label className="mb-1 block text-[13px] text-sub" htmlFor="eval-roots">
              영상이 들어 있는 폴더 (여러 개면 ; 로 구분)
            </label>
            <input
              id="eval-roots"
              value={roots}
              onChange={(e) => setRoots(e.target.value)}
              placeholder={defaultRoots.join(";") || "C:\\Users\\...\\Desktop\\블박영상"}
              className="mb-3 min-h-11 w-full rounded-lg border border-edge bg-track px-3 font-mono text-[13px] text-text placeholder:text-mute"
            />
            <button
              type="button"
              onClick={runEvaluation}
              disabled={status.state === "running" || labeledCount === 0}
              className="min-h-12 w-full rounded-lg bg-data font-semibold text-bg disabled:bg-track disabled:text-mute"
            >
              {status.state === "running" ? "평가 중…" : "평가 실행"}
            </button>
            {status.state === "running" && (
              <div className="mt-3">
                <div className="h-2 overflow-hidden rounded bg-track">
                  <div
                    className="h-full bg-data transition-all"
                    style={{ width: `${status.total ? ((status.step ?? 0) / status.total) * 100 : 5}%` }}
                  />
                </div>
                <p className="mt-2 text-xs text-mute">{status.message} · 처음엔 영상 1분당 1분쯤 걸리고, 다음부터는 저장해 둔 결과를 씁니다.</p>
              </div>
            )}
            {status.state === "failed" && <p className="mt-3 rounded-lg bg-danger-bg p-3 text-sm text-danger">{status.message}</p>}
            {labeledCount === 0 && <p className="mt-3 text-xs text-mute">"끝까지 다 봤어요"를 체크한 영상이 있어야 평가할 수 있어요.</p>}
          </section>
        </aside>
      </div>

      {report && <ReportView report={report} onOpen={openAt} categories={categories} />}
    </div>
  );
}

function ReportView({
  report,
  onOpen,
  categories,
}: {
  report: EvalReport;
  onOpen: (video: string, time: number) => void;
  categories: EvalCategory[];
}) {
  const label = (key: string) => categories.find((c) => c.key === key)?.label ?? key;
  const o = report.overall;
  const reviewClips = report.clips.filter((c) => c.rows.some((r) => r.kind !== "hit"));

  return (
    <section className="mx-4 mb-8 rounded-xl border border-edge bg-panel p-5 sm:mx-6" aria-label="평가 결과">
      <div className="mb-4 flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <h2 className="text-lg font-semibold">평가 결과</h2>
        <span className="text-[13px] text-mute">
          영상 {report.evaluated_videos}개 · {(report.total_duration_sec / 60).toFixed(1)}분 · 시각 차이 {report.tolerance_sec}초까지 맞힘 ·{" "}
          {new Date(report.generated_at).toLocaleString("ko-KR")}
        </span>
      </div>

      <dl className="mb-5 grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-3">
        {[
          ["정밀도", o.precision, "탐지한 것 중 실제로 맞은 비율"],
          ["재현율", o.recall, "실제 위험 중 잡아낸 비율"],
          ["F1", o.f1, "둘을 합친 점수"],
        ].map(([name, value, hint]) => (
          <div key={name as string} className="rounded-lg bg-track p-3">
            <dt className="text-[13px] text-sub">종류 상관없이 {name as string}</dt>
            <dd className="font-mono text-2xl font-semibold">{pct(value as number | null)}</dd>
            <dd className="text-xs text-mute">{hint as string}</dd>
          </div>
        ))}
        <div className="rounded-lg bg-track p-3">
          <dt className="text-[13px] text-sub">맞힘 / 놓침 / 오탐</dt>
          <dd className="font-mono text-2xl font-semibold">
            {o.tp} / {o.fn} / {o.fp}
          </dd>
        </div>
      </dl>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-sm">
          <thead className="text-left text-[13px] text-mute">
            <tr className="border-b border-edge">
              <th className="py-2 font-normal">종류</th>
              {["평가 영상", "정답", "탐지", "맞힘", "놓침", "오탐", "정밀도", "재현율", "F1", "시각 차이"].map((h) => (
                <th key={h} className="py-2 text-right font-normal">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {report.categories.map((c) => (
              <tr key={c.key} className={`border-b border-edge/60 ${c.truth || c.detected ? "" : "text-mute"}`}>
                <td className="py-2">
                  <span className="mr-2 inline-block h-2.5 w-2.5 rounded-full" style={{ background: COLORS[c.key] }} />
                  {c.label}
                  <span className="ml-1.5 text-xs text-mute">{SOURCE_LABEL[c.source]}</span>
                </td>
                {[c.clips, c.truth, c.detected, c.tp, c.fn, c.fp].map((v, i) => (
                  <td key={i} className="py-2 text-right font-mono">
                    {v}
                  </td>
                ))}
                {[c.precision, c.recall, c.f1].map((v, i) => (
                  <td key={`s${i}`} className="py-2 text-right font-mono">
                    {pct(v)}
                  </td>
                ))}
                <td className="py-2 text-right font-mono">{c.mean_abs_time_error == null ? "-" : `${c.mean_abs_time_error.toFixed(1)}s`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-xs text-mute">
        정답이 없는 종류는 정밀도만, 탐지가 없는 종류는 재현율만 계산됩니다. G센서·GPS가 없는 영상은 그 종류 평가에서 뺐습니다.
      </p>

      {report.sweeps.length > 0 && (
        <div className="mt-6">
          <h3 className="mb-2 text-base font-semibold">G센서 기준값 바꿔 보기</h3>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(260px,1fr))] gap-3">
            {report.sweeps.map((s) => (
              <SweepCard key={s.category} sweep={s} />
            ))}
          </div>
        </div>
      )}

      {reviewClips.length > 0 && (
        <div className="mt-6">
          <h3 className="mb-1 text-base font-semibold">다시 볼 장면</h3>
          <p className="mb-3 text-xs text-mute">누르면 그 영상의 그 시각으로 갑니다 (영상이 위쪽 목록에 있어야 해요).</p>
          <div className="grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">
            {reviewClips.map((clip) => (
              <div key={clip.video} className="rounded-lg bg-track p-3">
                <p className="mb-2 truncate font-mono text-[13px] text-sub">{clip.video}</p>
                <ul className="space-y-1">
                  {clip.rows
                    .filter((r) => r.kind !== "hit")
                    .map((r, i) => (
                      <li key={i}>
                        <button
                          type="button"
                          onClick={() => onOpen(clip.video, Math.max(0, r.time - 2))}
                          className="flex w-full items-center gap-2 rounded px-1.5 py-1 text-left text-sm hover:bg-bg/60"
                        >
                          <span className="font-mono text-data-soft">{formatClock(r.time)}</span>
                          <span className="inline-block h-2 w-2 rounded-full" style={{ background: COLORS[r.category] }} />
                          <span className="min-w-0 flex-1 truncate">{label(r.category)}</span>
                          <span
                            className={`shrink-0 rounded px-1.5 py-0.5 text-xs ${
                              r.kind === "missed" ? "bg-warn-bg text-warn" : "bg-danger-bg text-danger"
                            }`}
                          >
                            {KIND_LABEL[r.kind]}
                          </span>
                        </button>
                      </li>
                    ))}
                </ul>
              </div>
            ))}
          </div>
        </div>
      )}

      {report.skipped.length > 0 && (
        <div className="mt-6 text-sm">
          <h3 className="mb-1 text-base font-semibold">평가에서 뺀 영상</h3>
          <ul className="space-y-0.5 text-sub">
            {report.skipped.map((s) => (
              <li key={s.video}>
                <span className="font-mono text-[13px]">{s.video}</span> <span className="text-mute">· {s.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function SweepCard({ sweep }: { sweep: EvalReport["sweeps"][number] }) {
  const maxF1 = Math.max(0.01, ...sweep.rows.map((r) => r.f1 ?? 0));
  return (
    <div className="rounded-lg bg-track p-3">
      <p className="text-sm font-semibold">{sweep.label}</p>
      <p className="mb-2 text-xs text-mute">
        지금 {sweep.current}g
        {sweep.truth === 0
          ? " · 정답이 없어 판단할 수 없음"
          : sweep.best == null
            ? ` · 어느 값으로도 정답 ${sweep.truth}개를 잡지 못함`
            : ` → 가장 잘 맞는 값 ${sweep.best}g (정답 ${sweep.truth}개)`}
      </p>
      <div className="flex h-16 items-end gap-1" aria-label="기준값별 F1">
        {sweep.rows.map((r) => {
          const isBest = r.value === sweep.best;
          const isCurrent = Math.abs(r.value - sweep.current) < 0.0125;
          return (
            <div
              key={r.value}
              title={`${r.value}g · 정밀도 ${pct(r.precision)} · 재현율 ${pct(r.recall)} · F1 ${pct(r.f1)}`}
              className={`flex-1 rounded-t ${isBest ? "bg-ok" : isCurrent ? "bg-data" : "bg-edge"}`}
              style={{ height: `${Math.max(4, ((r.f1 ?? 0) / maxF1) * 100)}%` }}
            />
          );
        })}
      </div>
      <div className="mt-1 flex justify-between font-mono text-[10px] text-mute">
        <span>{sweep.rows[0]?.value}g</span>
        <span>F1 · 초록 = 추천, 파랑 = 지금</span>
        <span>{sweep.rows[sweep.rows.length - 1]?.value}g</span>
      </div>
    </div>
  );
}
