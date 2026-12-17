import { useEffect, useMemo, useRef, useState } from "react";

export interface ChartSeries {
  key: string;
  label: string;
  /** Categorical slot (1-8), assigned by entity in a fixed order, never by rank. */
  slot: number;
  points: [number, number][];
}

interface Props {
  series: ChartSeries[];
  format: (v: number) => string;
  /** Seconds between points; a gap larger than twice this breaks the line. */
  step: number;
  yMin?: number;
  yMax?: number;
  height?: number;
  title: string;
}

const PAD = { top: 10, right: 12, bottom: 24, left: 52 };

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / exp;
  const nice = n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10;
  return nice * exp;
}

function timeLabel(t: number, span: number): string {
  const d = new Date(t * 1000);
  if (span > 2 * 86400) return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", hour12: false });
}

/** Time-series line chart. One y-axis, recessive grid, crosshair tooltip, legend, table view. */
export function LineChart({ series, format, step, yMin = 0, yMax, height = 200, title }: Props) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [hover, setHover] = useState<number | null>(null);
  const [showTable, setShowTable] = useState(false);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(240, entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const { times, tMin, tMax, top } = useMemo(() => {
    const all = new Set<number>();
    let max = 0;
    for (const s of series) for (const [t, v] of s.points) {
      all.add(t);
      if (v > max) max = v;
    }
    const times = [...all].sort((a, b) => a - b);
    return {
      times,
      tMin: times[0] ?? 0,
      tMax: times[times.length - 1] ?? 1,
      top: yMax ?? niceMax(max * 1.1),
    };
  }, [series, yMax]);

  if (times.length === 0) {
    return <div className="empty">No data for this period yet.</div>;
  }

  const plotW = width - PAD.left - PAD.right;
  const plotH = height - PAD.top - PAD.bottom;
  const span = Math.max(1, tMax - tMin);
  const x = (t: number) => PAD.left + ((t - tMin) / span) * plotW;
  const y = (v: number) => PAD.top + plotH - ((Math.min(Math.max(v, yMin), top) - yMin) / (top - yMin || 1)) * plotH;

  const paths = series.map((s) => {
    let d = "";
    let prev: number | null = null;
    for (const [t, v] of s.points) {
      const move = prev === null || t - prev > step * 2.5;
      d += `${move ? "M" : "L"}${x(t).toFixed(1)},${y(v).toFixed(1)}`;
      prev = t;
    }
    return d;
  });

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => yMin + f * (top - yMin));
  const xTicks = Array.from({ length: 5 }, (_, i) => tMin + (span * i) / 4);

  function onMove(e: React.PointerEvent<SVGSVGElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * width;
    const t = tMin + ((px - PAD.left) / plotW) * span;
    let best = times[0];
    for (const tt of times) if (Math.abs(tt - t) < Math.abs(best - t)) best = tt;
    setHover(best);
  }

  const hoverX = hover !== null ? x(hover) : 0;
  const tooltipLeft = hover !== null ? Math.min(Math.max(hoverX + 12, 0), width - 170) : 0;

  return (
    <div className="chart" ref={wrapRef}>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        height={height}
        role="img"
        aria-label={title}
        onPointerMove={onMove}
        onPointerLeave={() => setHover(null)}
      >
        {yTicks.map((v) => (
          <g key={v}>
            <line className="grid-line" x1={PAD.left} x2={width - PAD.right} y1={y(v)} y2={y(v)} />
            <text className="axis-label" x={PAD.left - 6} y={y(v) + 4} textAnchor="end">{format(v)}</text>
          </g>
        ))}
        {xTicks.map((t, i) => (
          <text key={t} className="axis-label" x={x(t)} y={height - 6}
            textAnchor={i === 0 ? "start" : i === xTicks.length - 1 ? "end" : "middle"}>
            {timeLabel(t, span)}
          </text>
        ))}
        {series.map((s, i) => (
          <path key={s.key} className="series-line" d={paths[i]} stroke={`var(--series-${s.slot})`} />
        ))}
        {hover !== null && (
          <g>
            <line className="crosshair" x1={hoverX} x2={hoverX} y1={PAD.top} y2={PAD.top + plotH} />
            {series.map((s) => {
              const p = s.points.find(([t]) => t === hover);
              return p ? (
                <circle key={s.key} cx={hoverX} cy={y(p[1])} r={4} fill={`var(--series-${s.slot})`}
                  stroke="var(--surface-1)" strokeWidth={2} />
              ) : null;
            })}
          </g>
        )}
        {/* Hit area larger than the lines. */}
        <rect x={PAD.left} y={0} width={plotW} height={height} fill="transparent" />
      </svg>
      {hover !== null && (
        <div className="tooltip" style={{ left: tooltipLeft, top: 8 }} role="status">
          <div className="t">{new Date(hover * 1000).toLocaleString("en-US")}</div>
          {series.map((s) => {
            const p = s.points.find(([t]) => t === hover);
            return (
              <div className="r" key={s.key}>
                <span className="key"><span className="swatch" style={{ background: `var(--series-${s.slot})` }} /> {s.label}</span>
                <strong>{p ? format(p[1]) : "–"}</strong>
              </div>
            );
          })}
        </div>
      )}
      <div className="row between">
        {series.length >= 2 ? (
          <div className="legend" aria-label="Legend">
            {series.map((s) => (
              <span className="key" key={s.key}>
                <span className="swatch" style={{ background: `var(--series-${s.slot})` }} />
                {s.label}
              </span>
            ))}
          </div>
        ) : <span />}
        <button className="btn ghost small" type="button" onClick={() => setShowTable((v) => !v)}
          aria-expanded={showTable}>
          {showTable ? "Hide table" : "Table"}
        </button>
      </div>
      {showTable && (
        <div className="table-wrap" style={{ maxHeight: 240, overflowY: "auto" }}>
          <table>
            <thead>
              <tr>
                <th>Time</th>
                {series.map((s) => <th key={s.key} className="num">{s.label}</th>)}
              </tr>
            </thead>
            <tbody>
              {[...times].reverse().map((t) => (
                <tr key={t}>
                  <td>{new Date(t * 1000).toLocaleString("en-US")}</td>
                  {series.map((s) => {
                    const p = s.points.find(([pt]) => pt === t);
                    return <td key={s.key} className="num">{p ? format(p[1]) : "–"}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
