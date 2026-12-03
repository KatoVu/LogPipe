// Service metrics (sent to /v1/metrics) and what BARO makes of them: when the latency and error
// series changed, and which service's metric rose furthest past its own normal range. A change
// opens by itself; "Find the cause" asks BARO about the current range, and clicking a chart asks
// it about that moment.
import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import {
  api, useAction, usePoll,
  type Analysis, type Indicator, type MetricCause, type MetricChange, type MetricFinding, type MetricMeta, type MetricSeries, type MetricsOverview,
} from "../api";
import { clock, TimeRange, useRange } from "../charts";
import { Card, CopyBlock, Drawer, Empty, Loading, PageHead, TimeAgo, fmt, time } from "../ui";

export const INDICATORS: Record<Indicator, { label: string; color: string }> = {
  error: { label: "errors", color: "var(--lvl-error)" },
  latency: { label: "latency", color: "#e07b1a" },
  cpu: { label: "CPU", color: "#3b6fd4" },
  mem: { label: "memory", color: "#9b5de5" },
  disk: { label: "disk", color: "#8a6d3b" },
  net: { label: "network", color: "#2a9d8f" },
  traffic: { label: "traffic", color: "#5c7cfa" },
  other: { label: "other", color: "#8a8f98" },
};

export function val(v: number | undefined | null, unit = "") {
  if (v === undefined || v === null || Number.isNaN(v)) return "–";
  const a = Math.abs(v);
  const n = a >= 1000 ? fmt(Math.round(v)) : v.toLocaleString(undefined, { maximumFractionDigits: a < 1 ? 3 : a < 10 ? 2 : 1 });
  return unit && unit !== "1" ? `${n} ${unit}` : n;
}

function Ind({ m }: { m: Pick<MetricMeta, "indicator"> }) {
  const i = INDICATORS[m.indicator] ?? INDICATORS.other;
  return <span className="ind" style={{ ["--ind" as string]: i.color }}>{i.label}</span>;
}

function seriesLabel(m: MetricMeta) {
  return <><strong>{m.service}</strong> <span className="mono small">{m.name}</span>{m.host && <span className="muted small"> on {m.host}</span>}</>;
}

/** A tiny line over the range; red when the latest minutes are unusual. */
function Spark({ s }: { s: MetricSeries }) {
  const data = s.points.map(([t, v]) => ({ t, v }));
  return (
    <div className="spark" aria-hidden="true">
      <ResponsiveContainer width="100%" height={28}>
        <LineChart data={data} margin={{ top: 3, right: 0, bottom: 3, left: 0 }}>
          <YAxis hide domain={["auto", "auto"]} />
          <Line dataKey="v" stroke={s.unusual ? "var(--bad)" : (INDICATORS[s.indicator] ?? INDICATORS.other).color}
            strokeWidth={1.5} dot={false} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

type ChartLine = { id: string; label: string; unit: string; color: string; points: [number, number][] };

/** Lines over time with the change marked: a dashed line where it began, shaded after it. */
function ChangeChart({ lines, at, step, height = 160, onPick, picked }: {
  lines: ChartLine[]; at?: number; step: number; height?: number; onPick?: (t: number) => void; picked?: number | null;
}) {
  const data = useMemo(() => {
    const rows = new Map<number, Record<string, number>>();
    for (const l of lines) for (const [t, v] of l.points) rows.set(t, { ...(rows.get(t) ?? { t }), [l.id]: v });
    return [...rows.values()].sort((a, b) => a.t - b.t);
  }, [lines]);
  if (!data.length) return <div className="chart-empty muted small" style={{ height }}>No data in this range</div>;
  const end = data[data.length - 1].t;
  const twoUnits = new Set(lines.map((l) => l.unit)).size > 1;
  return (
    <ResponsiveContainer width="100%" height={height}>
      <LineChart data={data} margin={{ top: 16, right: 8, bottom: 0, left: 0 }} style={onPick ? { cursor: "crosshair" } : undefined}
        onClick={(e) => { const row = data[Number(e?.activeTooltipIndex)]; if (onPick && row) onPick(row.t); }}>
        <CartesianGrid vertical={false} stroke="var(--grid)" />
        <XAxis dataKey="t" type="number" scale="time" domain={["dataMin", "dataMax"]} tickFormatter={(t: number) => clock(t, step)}
          tick={{ fill: "var(--muted)", fontSize: 11 }} axisLine={{ stroke: "var(--line)" }} tickLine={false} minTickGap={40} />
        {lines.map((l, i) => (
          <YAxis key={l.id} yAxisId={twoUnits ? l.id : "v"} hide={twoUnits ? i > 0 : false} width={48}
            tick={{ fill: "var(--muted)", fontSize: 11 }} axisLine={false} tickLine={false} tickFormatter={(n: number) => val(n)} />
        )).filter((_, i) => twoUnits || i === 0)}
        {at !== undefined && at <= end && <ReferenceArea yAxisId={twoUnits ? lines[0].id : "v"} x1={at} x2={end} fill="var(--bad)" fillOpacity={0.06} />}
        {at !== undefined && <ReferenceLine yAxisId={twoUnits ? lines[0].id : "v"} x={at} stroke="var(--bad)" strokeDasharray="4 3" label={{ value: "change", fill: "var(--bad)", fontSize: 11, position: "top" }} />}
        {picked != null && <ReferenceLine yAxisId={twoUnits ? lines[0].id : "v"} x={picked} stroke="var(--accent)" />}
        <Tooltip isAnimationActive={false} cursor={{ stroke: "var(--line-strong)" }}
          content={({ active, payload }) => active && payload?.length ? (
            <div className="chart-tip">
              <div className="muted">{clock(payload[0].payload.t, step)}</div>
              {lines.map((l) => payload[0].payload[l.id] !== undefined && (
                <div key={l.id}><i className="sw" style={{ background: l.color }} />{l.label}: <strong className="num">{val(payload[0].payload[l.id], l.unit)}</strong></div>
              ))}
            </div>
          ) : null} />
        {lines.map((l) => (
          <Line key={l.id} yAxisId={twoUnits ? l.id : "v"} dataKey={l.id} stroke={l.color} strokeWidth={2} dot={false}
            isAnimationActive={false} connectNulls />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

const CAUSE_COLORS = ["var(--bad)", "#e07b1a", "#3b6fd4"];

/** The top causes' own series around the change, fetched in full. */
function CausesChart({ f }: { f: MetricFinding }) {
  const at = Date.parse(f.change_at);
  const minutes = Math.min(10080, Math.max(15, Math.ceil((Date.now() - Date.parse(f.window.start)) / 60000) + 1));
  const top = f.causes.slice(0, 3);
  const ids = top.map((c) => c.id).join(",");
  const { data } = usePoll<{ step: number; series: (MetricMeta & { points: [number, number][] })[] }>(
    ids ? `/api/metrics/series?ids=${encodeURIComponent(ids)}&minutes=${minutes}` : null, 15000);
  if (!data) return <div className="chart-empty muted small" style={{ height: 160 }}>Loading…</div>;
  const start = Date.parse(f.window.start);
  const lines = data.series.map((s) => ({
    id: s.id, label: `${s.service} ${s.name}`, unit: s.unit, color: CAUSE_COLORS[top.findIndex((c) => c.id === s.id)] ?? "var(--muted)",
    points: s.points.filter(([t]) => t >= start),
  }));
  return <ChangeChart lines={lines} at={at} step={data.step} />;
}

function CauseList({ causes }: { causes: MetricCause[] }) {
  const max = Math.max(1e-9, ...causes.map((c) => Math.abs(c.score)));
  return (
    <ol className="causes">
      {causes.slice(0, 8).map((c, i) => (
        <li key={c.id}>
          <span className="cause-n">{i + 1}</span>
          <span className="cause-bar" style={{ width: `${Math.max(2, (Math.max(0, c.score) / max) * 100)}%` }} />
          <span className="cause-what"><Ind m={c} /> {seriesLabel(c)}</span>
          <span className="cause-val num small">{val(c.before, c.unit)} → <strong>{val(c.peak, c.unit)}</strong></span>
          <span className="cause-score num small" title="How far it rose past its own normal for at least 30% of the 10 minutes after the change, in interquartile ranges">{val(c.score)}</span>
        </li>
      ))}
    </ol>
  );
}

function askAbout(f: MetricFinding) {
  const at = new Date(f.change_at);
  return `what caused the failure around ${at.toISOString().slice(11, 19)} UTC? (metrics point at ${f.services.slice(0, 3).join(", ")})`;
}

/** BARO's answer, in words, numbers and a chart. */
export function FindingView({ f, change }: { f: MetricFinding; change?: MetricChange }) {
  const go = useNavigate();
  const ask = useAction(() => api<{ id: string }>("/api/ask", { method: "POST", json: { question: askAbout(f) } }));
  const resolve = useAction(() => api(`/api/warnings/${encodeURIComponent(change!.id)}/resolve`, { method: "POST", json: { note: "dismissed" } }));
  const top = f.causes[0];
  const lag = f.detected_at ? Math.max(0, Math.round((Date.parse(f.detected_at) - Date.parse(f.change_at)) / 1000)) : null;
  return (
    <div className="finding stack">
      <div className="finding-head">
        <div>
          <div className="finding-verdict">
            {top ? <>Most likely root cause: <strong>{top.service}</strong> <Ind m={top} /></> : "No series changed enough to rank"}
          </div>
          <div className="muted small">
            Began {time(f.change_at)}{lag !== null && lag >= f.window.step && ` · detected ${lag < 90 ? `${lag}s` : `${Math.round(lag / 60)} min`} later`}
            {" · "}{f.trigger === "sli" ? "latency or errors rose" : "resource series changed (no latency or error series moved)"}
            {" · "}{f.series} series compared
          </div>
        </div>
        <div className="row">
          {change?.status === "open" && <button className="btn small" disabled={resolve.isPending} onClick={() => resolve.mutate()}
            title="Close it now; it also closes by itself once its metrics stop moving">Dismiss</button>}
          <button className="btn small primary" disabled={ask.isPending}
            onClick={() => ask.mutate(undefined, { onSuccess: (p) => go(`/query?plan=${p.id}`) })}
            title="Ask reads the logs around this time; the services BARO ranked are in the question">Investigate the logs</button>
        </div>
      </div>
      {(ask.error || resolve.error) && <div className="error-text small">{(ask.error ?? resolve.error)!.message}</div>}
      {f.signals.length > 0 && (
        <div className="row wrap small">
          <span className="muted">What moved:</span>
          {f.signals.map((s) => <span key={s.id} className="chip"><Ind m={s} /> {s.service} <span className="muted">{s.name}</span> <strong className="num" title="Robust z: its typical value since the change, in interquartile ranges from its normal">z {val(s.z)}</strong></span>)}
        </div>
      )}
      <div className="grid cols-2 finding-body">
        <div>
          <div className="section-title">Ranked by how far each rose past its normal</div>
          <CauseList causes={f.causes} />
          {f.services.length > 1 && <div className="small muted" style={{ marginTop: 6 }}>Services in order: {f.services.slice(0, 6).join(" → ")}</div>}
        </div>
        <div>
          <div className="section-title">The top three around the change</div>
          <CausesChart f={f} />
        </div>
      </div>
    </div>
  );
}

function ChangeRow({ c, open, onOpen }: { c: MetricChange; open: boolean; onOpen: () => void }) {
  return (
    <li className={`change-row ${open ? "on" : ""}`}>
      <button type="button" onClick={onOpen} aria-expanded={open}>
        {c.status === "open" ? <span className="badge bad">Open</span>
          : c.resolution?.includes("new level") ? <span className="badge warn" title="Stopped changing, but not back where it was before">New level</span>
          : <span className="badge good" title={c.resolution}>Resolved</span>}
        <span className="grow ellipsis">{c.title}</span>
        <span className="muted small nowrap">{time(c.change_at)}{c.resolved_at && <> · closed <TimeAgo iso={c.resolved_at} /></>}</span>
      </button>
    </li>
  );
}

function Changes({ changes, selected, select }: { changes: MetricChange[]; selected: string | null; select: (id: string | null) => void }) {
  const shown = [...changes].sort((a, b) => (a.status === "open" ? 0 : 1) - (b.status === "open" ? 0 : 1) || b.change_at.localeCompare(a.change_at)).slice(0, 12);
  const current = changes.find((c) => c.id === selected) ?? (shown[0]?.status === "open" ? shown[0] : undefined);
  const open = changes.filter((c) => c.status === "open").length;
  return (
    <Card title={<>Changes BARO found {open > 0 && <span className="count-pill bad">{open} open</span>}</>}
      hint="Each began where the latency and error series changed together (Bayesian change point detection); the ranking compares every series after it with its own normal before it.">
      {shown.length === 0 ? <Empty title="No changes so far">The latency and error series have stayed within their usual range.</Empty> : (
        <>
          <ul className="changes">{shown.map((c) => <ChangeRow key={c.id} c={c} open={current?.id === c.id} onOpen={() => select(current?.id === c.id ? null : c.id)} />)}</ul>
          {current && <div className="change-detail"><FindingView f={current} change={current} /></div>}
        </>
      )}
    </Card>
  );
}

function ServiceCard({ svc, open }: { svc: MetricsOverview["services"][number]; open: (id: string) => void }) {
  return (
    <section className={`card svc-card ${svc.unusual ? "unusual" : ""}`}>
      <div className="card-head">
        <h2>{svc.service}</h2>
        {svc.unusual > 0 ? <span className="badge bad">{svc.unusual} unusual</span> : <span className="badge good">normal</span>}
      </div>
      <ul className="metric-rows">
        {svc.series.map((s) => (
          <li key={s.id}>
            <button type="button" className={s.unusual ? "unusual" : ""} onClick={() => open(s.id)}
              title={`${s.name}${s.host ? ` on ${s.host}` : ""}: last ${val(s.last, s.unit)} (${s.unusual ? "unusual: " : ""}${val(s.z)}× its usual spread from the rest of the range)`}>
              <span className="ind-dot" style={{ background: (INDICATORS[s.indicator] ?? INDICATORS.other).color }} aria-label={(INDICATORS[s.indicator] ?? INDICATORS.other).label} />
              <span className="metric-name mono small ellipsis">{s.name}{s.host && <span className="muted"> · {s.host}</span>}</span>
              <Spark s={s} />
              <span className="metric-last num small">{val(s.last, s.unit)}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** One series in full; click the chart to ask BARO what changed from that moment. */
function SeriesDrawer({ id, minutes, changes, onClose }: { id: string; minutes: number; changes: MetricChange[]; onClose: () => void }) {
  const { data } = usePoll<{ step: number; series: (MetricMeta & { points: [number, number][] })[] }>(`/api/metrics/series?ids=${encodeURIComponent(id)}&minutes=${minutes}`, 10000);
  const [picked, setPicked] = useState<number | null>(null);
  const analyze = useAction((at: number) => api<Analysis>("/api/metrics/analyze", { method: "POST", json: { at: new Date(at).toISOString(), minutes } }));
  const s = data?.series[0];
  const start = s?.points[0]?.[0] ?? 0;
  const marks = changes.filter((c) => Date.parse(c.change_at) >= start);
  return (
    <Drawer onClose={onClose}>
      {!s ? <Loading /> : (
        <div className="stack">
          <div>
            <h2 style={{ margin: 0 }}>{seriesLabel(s)}</h2>
            <div className="muted small"><Ind m={s} /> {s.unit && <>in {s.unit} · </>}one value per {data!.step} s</div>
          </div>
          <ChangeChart lines={[{ id: s.id, label: s.name, unit: s.unit, color: (INDICATORS[s.indicator] ?? INDICATORS.other).color, points: s.points }]}
            at={marks.length ? Date.parse(marks[marks.length - 1].change_at) : undefined} step={data!.step} height={220}
            picked={picked} onPick={(t) => { setPicked(t); analyze.reset(); }} />
          <div className="row">
            {picked === null ? <span className="muted small">Click the chart where trouble began to rank every series from that moment.</span> : (
              <>
                <button className="btn small primary" disabled={analyze.isPending} onClick={() => analyze.mutate(picked)}>
                  Rank causes from {clock(picked, 1)}</button>
                <button className="btn small ghost" onClick={() => { setPicked(null); analyze.reset(); }}>Clear</button>
              </>
            )}
          </div>
          {analyze.error && <div className="error-text small">{analyze.error.message}</div>}
          {analyze.data && (analyze.data.found ? <FindingView f={analyze.data} />
            : <Empty title="Not enough data around that moment">Pick a time with a few minutes of data on both sides.</Empty>)}
        </div>
      )}
    </Drawer>
  );
}

const OTEL = `exporters:
  otlphttp/logpipe:
    endpoint: https://YOUR-LOGPIPE        # logs, traces and metrics all go here
    headers: { Authorization: "Bearer lp_..." }
service:
  pipelines:
    metrics: { receivers: [otlp, hostmetrics], exporters: [otlphttp/logpipe] }`;

function SendMetrics() {
  return (
    <Card title="Send your services' metrics" hint="Any OpenTelemetry SDK or Collector can send them; logpipe-agent sends host and container CPU and memory by itself.">
      <div className="stack small">
        <p style={{ margin: 0 }}>Point an OTLP/HTTP exporter at <span className="mono">/v1/metrics</span> with an API key. Gauges are kept as they are,
          counters become rates per second and histograms means; bytes are shown in MB, durations in ms. Each series needs a
          <span className="mono"> service.name</span>.</p>
        <CopyBlock text={OTEL} />
        <p className="muted" style={{ margin: 0 }}>Latency and error series are what BARO watches for a change; CPU, memory and the rest are ranked to find where it started, and alert on their own when they move a lot further.
          {" "}<Link to="/settings#keys">Create an API key</Link> · <Link to="/settings#metrics">Detection settings</Link></p>
      </div>
    </Card>
  );
}

export default function Metrics() {
  const [range, minutes, setRange] = useRange("1h");
  const [params, setParams] = useSearchParams();
  const { data, error } = usePoll<MetricsOverview>(`/api/metrics?minutes=${minutes}`, 10000);
  const find = useAction(() => api<Analysis>("/api/metrics/analyze", { method: "POST", json: { minutes } }));
  const [filter, setFilter] = useState("");
  const set = (key: string, v: string | null) => {
    const next = new URLSearchParams(params);
    if (v) next.set(key, v); else next.delete(key);
    setParams(next, { replace: true });
  };
  if (!data) return <><PageHead title="Metrics" /><Loading error={error} /></>;
  const services = data.services.filter((s) => !filter || s.service.toLowerCase().includes(filter.toLowerCase())
    || s.series.some((m) => m.name.toLowerCase().includes(filter.toLowerCase())));
  const unusual = data.services.reduce((a, s) => a + s.unusual, 0);
  return (
    <>
      <PageHead title="Metrics"
        sub="Each service's CPU, memory, latency, errors and traffic. BARO watches latency and errors for a change, then ranks every series by how far it left its own normal to point at where the trouble started."
        actions={<>
          <TimeRange value={range} onChange={setRange} />
          <button className="btn primary" disabled={find.isPending || !data.series} onClick={() => find.mutate()}
            title="Look for a change in this range now and rank its likely causes">{find.isPending ? "Looking…" : "Find the cause"}</button>
        </>} />
      <div className="row small muted" style={{ marginBottom: 10, flexWrap: "wrap" }}>
        {data.watch.enabled
          ? <><span className="dot good" aria-hidden="true" /> BARO checks every {data.watch.check_seconds} s{data.watch.last_check && <>, last <TimeAgo iso={data.watch.last_check} /></>} · sensitivity {data.watch.sensitivity} over the last {data.watch.window_minutes} min</>
          : <><span className="dot" aria-hidden="true" /> BARO is off: changes aren't looked for.</>}
        {" · "}<Link to="/settings#metrics">Settings</Link>
        {" · "}{fmt(data.series)} series{data.dropped > 0 && <span className="warn-text"> · {fmt(data.dropped)} refused (limit {fmt(data.max_series)})</span>}
        {unusual > 0 && <span className="bad-text"> · {unusual} unusual now</span>}
      </div>
      {data.watch.last_error && <div className="callout warn" style={{ marginBottom: 12 }}><div className="grow"><strong>The last check failed:</strong> {data.watch.last_error}</div></div>}
      {find.data && (
        <Card title="What BARO found in this range" actions={<button className="btn small ghost" onClick={() => find.reset()}>Close</button>}>
          {find.data.found ? <FindingView f={find.data} />
            : <Empty title="No change stands out">Nothing in the latency and error series (or, without them, the other series) moved past the sensitivity in the last {minutes >= 60 ? `${minutes / 60} h` : `${minutes} min`}. Click a chart below to rank causes from a moment you choose.</Empty>}
        </Card>
      )}
      {find.error && <div className="error-text">{find.error.message}</div>}
      <div className="stack">
        {data.series === 0 && data.changes.length === 0 ? <SendMetrics /> : (
          <>
            <Changes changes={data.changes} selected={params.get("change")} select={(id) => set("change", id)} />
            <div className="spread">
              <h2 className="section-title" style={{ margin: 0 }}>Services</h2>
              <input type="search" className="small" placeholder="Filter services or metrics" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter services or metrics" style={{ maxWidth: 260 }} />
            </div>
            {services.length === 0 ? <Empty title="Nothing matches">No service or metric has that in its name.</Empty> : (
              <div className="svc-grid">{services.map((s) => <ServiceCard key={s.service} svc={s} open={(id) => set("series", id)} />)}</div>
            )}
          </>
        )}
      </div>
      {params.get("series") && <SeriesDrawer id={params.get("series")!} minutes={minutes} changes={data.changes} onClose={() => set("series", null)} />}
    </>
  );
}
