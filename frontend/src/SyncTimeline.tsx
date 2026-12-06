// 같은 시간축에 맞춘 4줄 타임라인: 영상 이벤트 / G센서 앞뒤 / 속도·제한 / 위험 판정.
// 아무 줄이나 누르면 그 시점으로 영상이 이동하고, 이벤트 표시를 누르면 그 장면부터 재생한다.

import { MouseEvent, ReactNode } from "react";
import { eventLabel, formatClock } from "./labels";

export interface TimelineEvent {
  id: string;
  time: number;
  length: number; // 초 (과속처럼 길게 이어지는 이벤트)
  type: string;
  score: number;
  origin: "video" | "sensor" | "speed";
  detail: string;
}

interface Props {
  duration: number;
  current: number;
  events: TimelineEvent[];
  matches: { video: number; sensor: number }[];
  accelSeries: [number, number][];
  speedSeries: [number, number, number | null][];
  selectedId: string | null;
  // 영상 AI가 실제로 본 구간의 끝(초). 그 뒤는 영상 이벤트 줄에 빗금으로 표시
  analyzedUntil?: number;
  onSelect: (event: TimelineEvent) => void;
  onSeek: (time: number) => void;
}

const LABEL_W = 116; // 라벨 열 + 간격(px)
const ACCEL_RANGE_G = 0.4;

export function riskTone(score: number) {
  return score >= 0.75 ? "danger" : "warn";
}

export default function SyncTimeline(props: Props) {
  const { duration, current, events, matches, accelSeries, speedSeries, selectedId, analyzedUntil, onSelect, onSeek } = props;
  const span = Math.max(duration, 1);
  const x = (t: number) => (Math.min(span, Math.max(0, t)) / span) * 1000;
  const pct = (t: number) => `${(x(t) / 10).toFixed(3)}%`;
  const step = [5, 10, 15, 30, 60, 120, 300].find((n) => span / n <= 6) ?? 600;
  const ticks = Array.from({ length: Math.floor(span / step) + 1 }, (_, i) => i * step);

  const seek = (e: MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    onSeek(((e.clientX - rect.left) / rect.width) * span);
  };

  const videoEvents = events.filter((e) => e.origin === "video");
  const sensorEvents = events.filter((e) => e.origin === "sensor");
  const speedEvents = events.filter((e) => e.origin === "speed");

  // G센서 곡선
  const accelPath = accelSeries.length
    ? "M" + accelSeries.map(([t, g]) => `${x(t).toFixed(1)} ${(30 - (Math.max(-ACCEL_RANGE_G, Math.min(ACCEL_RANGE_G, g)) / ACCEL_RANGE_G) * 28).toFixed(1)}`).join(" L")
    : "";

  // 속도 곡선과 제한속도 계단선
  const maxSpeed = Math.max(0, ...speedSeries.map((p) => Math.max(p[1], p[2] ?? 0)));
  const vmax = Math.max(120, Math.ceil((maxSpeed + 5) / 20) * 20);
  const vy = (v: number) => (60 - (v / vmax) * 56).toFixed(1);
  const speedPath = speedSeries.length ? "M" + speedSeries.map(([t, v]) => `${x(t).toFixed(1)} ${vy(v)}`).join(" L") : "";
  let limitPath = "";
  let prev: number | null = null;
  for (const [t, , limit] of speedSeries) {
    if (limit == null) {
      prev = null;
      continue;
    }
    if (prev == null) limitPath += `M${x(t).toFixed(1)} ${vy(limit)} `;
    else if (prev !== limit) limitPath += `L${x(t).toFixed(1)} ${vy(prev)} L${x(t).toFixed(1)} ${vy(limit)} `;
    else limitPath += `L${x(t).toFixed(1)} ${vy(limit)} `;
    prev = limit;
  }

  const marker = (e: TimelineEvent, extra = "") => {
    const selected = e.id === selectedId;
    const tone = riskTone(e.score);
    return (
      <button
        key={e.id}
        type="button"
        onClick={(ev) => {
          ev.stopPropagation();
          onSelect(e);
        }}
        title={`${formatClock(e.time)} ${eventLabel(e.type)} · ${e.detail}`}
        className={`absolute -translate-x-1/2 whitespace-nowrap rounded px-2 py-0.5 text-xs font-semibold ${extra} ${
          selected
            ? "bg-text text-bg"
            : tone === "danger"
              ? "bg-danger text-bg"
              : "bg-warn text-[#1a1205]"
        }`}
        style={{ left: pct(e.time) }}
      >
        {eventLabel(e.type)}
      </button>
    );
  };

  const row = (label: string, height: string, body: ReactNode) => (
    <div className="flex items-center gap-3">
      <span className="w-[104px] shrink-0 text-[13px] text-sub">{label}</span>
      <div className={`relative min-w-0 flex-1 cursor-pointer overflow-hidden rounded-md bg-track ${height}`} onClick={seek}>
        {body}
      </div>
    </div>
  );

  const empty = (text: string) => <span className="absolute inset-y-0 left-3 flex items-center text-xs text-mute">{text}</span>;

  return (
    <section className="rounded-xl border border-edge bg-panel px-5 py-4" aria-label="동기화 타임라인">
      <div className="relative mb-2 h-4 font-mono text-xs text-mute" style={{ marginLeft: LABEL_W }}>
        {ticks.map((t) => (
          <span
            key={t}
            className={`absolute ${t === 0 ? "" : t / span > 0.95 ? "-translate-x-full" : "-translate-x-1/2"}`}
            style={{ left: pct(t) }}
          >
            {formatClock(t, false)}
          </span>
        ))}
      </div>

      <div className="relative flex flex-col gap-2">
        {row(
          "영상 이벤트",
          "h-8",
          <>
            {analyzedUntil != null && analyzedUntil < span - 1 && (
              <div
                title={`영상 AI는 앞 ${Math.round(analyzedUntil)}초까지만 분석합니다`}
                className="absolute inset-y-0 right-0 flex items-center justify-end overflow-hidden pr-2 text-[11px] text-mute"
                style={{
                  left: pct(analyzedUntil),
                  backgroundImage: "repeating-linear-gradient(135deg, #243041 0 6px, transparent 6px 12px)",
                }}
              >
                <span className="rounded bg-track px-1.5">분석 범위 밖</span>
              </div>
            )}
            {videoEvents.length ? videoEvents.map((e) => marker(e, "top-1/2 -translate-y-1/2")) : empty("감지 없음")}
          </>
        )}

        {row(
          "G센서 앞뒤",
          "h-16",
          accelPath ? (
            <>
              <svg viewBox="0 0 1000 60" preserveAspectRatio="none" aria-hidden className="absolute inset-0 h-full w-full">
                <line x1="0" y1="30" x2="1000" y2="30" stroke="#243041" vectorEffect="non-scaling-stroke" />
                <path d={accelPath} fill="none" stroke="#38bdf8" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
              </svg>
              <span className="absolute top-1 right-2 font-mono text-[10px] text-mute">±{ACCEL_RANGE_G}g</span>
              {sensorEvents.map((e) => marker(e, "bottom-1"))}
            </>
          ) : sensorEvents.length ? (
            sensorEvents.map((e) => marker(e, "top-1/2 -translate-y-1/2"))
          ) : (
            empty("G센서 기록 없음 · 블랙박스 원본 영상이나 CSV가 있으면 표시됩니다")
          )
        )}

        {row(
          "속도 / 제한",
          "h-[72px]",
          speedPath ? (
            <>
              <svg viewBox="0 0 1000 60" preserveAspectRatio="none" aria-hidden className="absolute inset-0 h-full w-full">
                {speedEvents.map((e) => (
                  <rect key={e.id} x={x(e.time)} y="0" width={Math.max(2, x(e.time + e.length) - x(e.time))} height="60" fill="#f4a62a" fillOpacity="0.22" />
                ))}
                <path d={limitPath} fill="none" stroke="#8b98a9" strokeWidth="1.5" strokeDasharray="6 5" vectorEffect="non-scaling-stroke" />
                <path d={speedPath} fill="none" stroke="#e6edf5" strokeWidth="2" vectorEffect="non-scaling-stroke" />
              </svg>
              <span className="absolute top-1 right-2 font-mono text-[10px] text-mute">{vmax} km/h</span>
              {speedEvents.map((e) => marker(e, "bottom-1"))}
            </>
          ) : (
            empty("GPS 기록 없음 · 블랙박스 원본 영상이나 CSV가 있으면 표시됩니다")
          )
        )}

        {row(
          "위험 판정",
          "h-8",
          events.length || matches.length ? (
            <>
              {matches.map((m, i) => {
                const a = Math.min(m.video, m.sensor);
                const b = Math.max(m.video, m.sensor);
                return (
                  <div
                    key={`m${i}`}
                    title="영상과 G센서가 같은 사건으로 판단"
                    className="absolute top-0.5 bottom-0.5 rounded border-2 border-danger"
                    style={{ left: pct(a - 0.5), width: `max(10px, calc(${pct(b + 0.5)} - ${pct(a - 0.5)}))` }}
                  />
                );
              })}
              {events.map((e) => (
                <button
                  key={e.id}
                  type="button"
                  aria-label={`${formatClock(e.time)} ${eventLabel(e.type)}`}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    onSelect(e);
                  }}
                  className={`absolute top-1 bottom-1 rounded ${riskTone(e.score) === "danger" ? "bg-danger" : "bg-warn"} ${
                    e.id === selectedId ? "ring-2 ring-text" : ""
                  }`}
                  style={{ left: pct(e.time), width: `max(8px, calc(${pct(e.time + Math.max(1, e.length))} - ${pct(e.time)}))` }}
                />
              ))}
            </>
          ) : (
            empty("위험 없음")
          )
        )}

        <div
          aria-hidden
          className="pointer-events-none absolute -top-1 -bottom-1 w-0.5 bg-text"
          style={{ left: `calc(${LABEL_W}px + (100% - ${LABEL_W}px) * ${Math.min(1, Math.max(0, current / span))})` }}
        />
      </div>
    </section>
  );
}
