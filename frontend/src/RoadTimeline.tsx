// 주행 시간축을 도로처럼 그린 타임라인.
// 노란 중앙선 위쪽 = 영상이 잡은 위험, 아래쪽 = G센서가 잡은 위험.
// 두 쪽이 같은 사건으로 묶이면 세로 띠로 이어 준다. 표시를 누르면 영상이 그 시점으로 간다.

import { eventLabel, formatTime } from "./labels";

export interface TimelineEvent {
  id: string;
  time: number;
  type: string;
  score: number;
  origin: "video" | "sensor";
}

interface Props {
  duration: number;
  current: number;
  events: TimelineEvent[];
  matches: { video: number; sensor: number }[];
  selectedId: string | null;
  onSelect: (event: TimelineEvent) => void;
}

export default function RoadTimeline({ duration, current, events, matches, selectedId, onSelect }: Props) {
  const span = Math.max(duration, 1);
  const pct = (t: number) => `${Math.min(100, Math.max(0, (t / span) * 100))}%`;
  const step = [1, 2, 5, 10, 30, 60].find((n) => span / n <= 8) ?? 120;
  const ticks = Array.from({ length: Math.floor(span / step) + 1 }, (_, i) => i * step);

  return (
    <div className="select-none">
      <div className="relative h-36 overflow-hidden rounded-md bg-asphalt" aria-label="주행 위험 타임라인">
        {/* 차로 가장자리 흰 선 */}
        <div className="absolute inset-x-0 top-2 h-0.5 bg-white/60" />
        <div className="absolute inset-x-0 bottom-2 h-0.5 bg-white/60" />
        {/* 노란 중앙선 (점선) */}
        <div
          className="absolute inset-x-0 top-1/2 h-1 -translate-y-1/2"
          style={{ backgroundImage: "repeating-linear-gradient(90deg, #ffd400 0 28px, transparent 28px 44px)" }}
        />

        {/* 같은 사건으로 묶인 구간 */}
        {matches.map((m, i) => {
          const a = Math.min(m.video, m.sensor);
          const b = Math.max(m.video, m.sensor);
          return (
            <div
              key={`m${i}`}
              className="absolute top-3 bottom-3 rounded-sm bg-danger/35 ring-2 ring-danger"
              style={{ left: pct(a), width: `max(10px, calc(${pct(b)} - ${pct(a)}))` }}
              title="영상과 G센서가 같은 사건으로 판단"
            />
          );
        })}

        {/* 재생 위치 */}
        <div className="pointer-events-none absolute top-0 bottom-0 w-0.5 bg-white" style={{ left: pct(current) }} />

        {events.map((e) => {
          const top = e.origin === "video";
          const selected = e.id === selectedId;
          return (
            <button
              key={e.id}
              type="button"
              onClick={() => onSelect(e)}
              className={`absolute -translate-x-1/2 rounded-full border-2 px-2 py-0.5 text-xs font-bold whitespace-nowrap transition-transform ${
                top ? "top-5" : "bottom-5"
              } ${
                selected
                  ? "scale-110 border-line bg-line text-asphalt"
                  : e.score >= 0.75
                    ? "border-danger bg-danger text-white"
                    : "border-white bg-asphalt-soft text-white"
              }`}
              style={{ left: pct(e.time) }}
              title={`${formatTime(e.time)} ${eventLabel(e.type)} (위험도 ${e.score.toFixed(2)})`}
            >
              {eventLabel(e.type)}
            </button>
          );
        })}

        <span className="absolute top-1/2 left-2 -translate-y-[160%] text-[11px] text-white/70">영상</span>
        <span className="absolute top-1/2 left-2 translate-y-[60%] text-[11px] text-white/70">센서·속도</span>
      </div>

      <div className="relative mt-1 h-4 text-[11px] text-mute">
        {ticks.map((t) => (
          <span
            key={t}
            className={`absolute whitespace-nowrap ${t === 0 ? "" : t / span > 0.95 ? "-translate-x-full" : "-translate-x-1/2"}`}
            style={{ left: pct(t) }}
          >
            {t}초
          </span>
        ))}
      </div>
    </div>
  );
}
