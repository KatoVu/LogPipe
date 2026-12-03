"""Service metrics (``POST /v1/metrics``) and BARO on them: when did the system change, and which
service's metric points at the cause.

:class:`MetricStore` keeps every series (service, metric, host) as means per ``step`` seconds in a
fixed ring of the last ``keep`` hours, so writes cost O(1) and memory is bounded. Closed buckets
also go to the store's ``service_metrics`` table (ClickHouse, MongoDB, or through the dataplane),
which charts longer ranges and refills the ring after a restart. Counters become rates and
histograms means; bytes become MB, seconds of latency ms, ratios and CPU seconds per second %, so
a robust score compares like with like.

:class:`MetricWatch` checks every ``check_seconds``. Multivariate BOCPD runs over the last
``baro_window_minutes`` of the latency and error series (every series when there are none) and
proposes change points; one whose watched series typically moved ``baro_sensitivity`` robust z or
more and has held ``baro_min_minutes`` becomes a ``metrics`` warning. BARO's RobustScorer then
ranks every series by how far it rose past its own normal range, and the ranking names the likely
root-cause service. While the warning is open the ranking follows the anomaly as it grows; it
resolves once the series it reported have stopped moving for ``baro_resolve_minutes``, as "back to
normal" when they are near where they were before the change, else as "settled at a new level".
The watcher keeps looking while warnings are open, leaving out the series they already report, so
a second incident gets its own warning.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from ..anomaly import baro
from ..settings import get_settings

LOGGER = logging.getLogger("logpipe.baro")
CAUSES = 15  # ranked series kept on a warning
SIGNALS = 6
BASELINE_SECONDS = 300  # a change needs this much normal before it to be judged against
RANK_SECONDS = 600  # causes are ranked on 10 minutes either side of the change, as BARO and RCAEval


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds")


def epoch(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def normalize(name: str, unit: str, value: float, rate: bool) -> tuple[float, str]:
    """A value in the unit logpipe compares in: MB, ms, %; a rate per second when ``rate``."""
    u, n = unit.strip(), name.lower()
    if rate and "cpu" in n and u in ("s", "seconds"):  # CPU seconds per second: cores busy
        return value * 100, "%"
    if u in ("By", "bytes", "B"):
        value, u = value / 1e6, "MB"
    elif u in ("s", "seconds") and baro.indicator(name) == "latency":
        value, u = value * 1000, "ms"
    elif u in ("us", "µs") and baro.indicator(name) == "latency":
        value, u = value / 1000, "ms"
    elif u == "1" and ("utilization" in n or "ratio" in n):
        value, u = value * 100, "%"
    if rate:
        u = f"{u}/s" if u and u not in ("1", "{count}") else "/s"
    return value, u


class Series:
    """One series' means per bucket, in a ring: slot ``(t // step) % cap`` holds bucket ``t``."""

    __slots__ = (
        "cap",
        "counter",
        "counts",
        "host",
        "id",
        "indicator",
        "name",
        "service",
        "step",
        "sums",
        "times",
        "unit",
    )

    def __init__(
        self, sid: str, service: str, host: str, name: str, unit: str, step: int, cap: int
    ):
        self.id, self.service, self.host, self.name, self.unit = sid, service, host, name, unit
        self.indicator = baro.indicator(name)
        self.step, self.cap = step, cap
        self.times = np.full(cap, -1, dtype=np.int64)
        self.sums = np.zeros(cap)
        self.counts = np.zeros(cap, dtype=np.int32)
        self.counter: tuple[float, float, float, float] | None = None  # start, ts, value, count

    def add(self, ts: float, value: float, n: int = 1) -> None:
        bucket = int(ts // self.step * self.step)
        slot = (bucket // self.step) % self.cap
        if self.times[slot] != bucket:
            if self.times[slot] > bucket:  # older than the ring holds
                return
            self.times[slot], self.sums[slot], self.counts[slot] = bucket, 0.0, 0
        self.sums[slot] += value * n
        self.counts[slot] += n

    def values(self, buckets: np.ndarray) -> np.ndarray:
        """Mean per bucket, NaN where nothing arrived."""
        slots = (buckets // self.step) % self.cap
        hit = (self.times[slots] == buckets) & (self.counts[slots] > 0)
        out = np.full(len(buckets), np.nan)
        out[hit] = self.sums[slots[hit]] / self.counts[slots[hit]]
        return out

    def meta(self) -> dict:
        return {
            "id": self.id,
            "service": self.service,
            "host": self.host,
            "name": self.name,
            "unit": self.unit,
            "indicator": self.indicator,
        }


class MetricStore:
    def __init__(
        self, sink=None, control=None, *, step: int = 10, keep_hours: float = 6, cap: int = 2000
    ):
        self.sink, self.control = sink, control
        self.step = step
        self.slots = max(int(keep_hours * 3600 // step), 60)
        self.cap = cap
        self.series: dict[str, Series] = {}
        self.dropped: set[str] = set()  # series refused because the store was full
        self.received = 0
        self._lock = threading.Lock()
        self._dirty: set[int] = set()  # buckets with points the sink hasn't had yet
        self._warm()

    def _new(self, sid: str, service: str, host: str, name: str, unit: str) -> Series | None:
        if len(self.series) >= self.cap:
            if len(self.dropped) < 10 * self.cap:  # ids with a request id in them never end
                self.dropped.add(sid)
            return None
        s = self.series[sid] = Series(sid, service, host, name, unit, self.step, self.slots)
        if self.control is not None:
            self.control.put("metric_series", sid, s.meta())
        return s

    def add(self, points: list[dict]) -> int:
        """OTLP points (:func:`~.otlp.metric_points`) into the ring; returns how many were kept."""
        kept = 0
        with self._lock:
            for p in points:
                sid = f"{p['service']}|{p['name']}|{p['host']}"
                s = self.series.get(sid)
                kind = p["kind"]
                rate = kind in ("total", "delta")
                if s is None:
                    unit = normalize(p["name"], p["unit"], 0.0, rate)[1]
                    s = self._new(sid, p["service"], p["host"], p["name"], unit)
                    if s is None:
                        continue
                value = self._read(s, p)
                if value is None or not math.isfinite(value):
                    continue
                s.add(p["ts"], normalize(p["name"], p["unit"], value, rate)[0])
                if self.sink is not None:
                    self._dirty.add(int(p["ts"] // self.step * self.step))
                kept += 1
            self.received += kept
        return kept

    @staticmethod
    def _read(s: Series, p: dict) -> float | None:
        """The point as one number: a gauge as is, a counter as a rate, a histogram as a mean."""
        kind, value, ts, start = p["kind"], p["value"], p["ts"], p.get("start") or 0.0
        count = p.get("count") or 0.0
        if kind == "gauge":
            return value
        if kind == "delta":
            return value / (ts - start) if ts > start > 0 else None
        if kind == "hist_delta":
            return value / count if count else None
        prev, s.counter = s.counter, (start, ts, value, count)
        if prev is None or prev[0] != start or ts <= prev[1] or value < prev[2]:
            return None  # the first point of a counter, or it restarted: no interval yet
        if kind == "total":
            return (value - prev[2]) / (ts - prev[1])
        n = count - prev[3]
        return (value - prev[2]) / n if n > 0 else None  # hist_total

    def add_rows(self, ts: float, values: dict[str, float], meta: dict[str, dict]) -> None:
        """Ready-made means (a refill from the sink): ``values`` by series id."""
        with self._lock:
            for sid, v in values.items():
                s = self.series.get(sid)
                if s is None:
                    parts = sid.split("|", 2)
                    m = meta.get(sid) or {"service": parts[0], "name": parts[-2], "host": parts[-1]}
                    s = self._new(
                        sid,
                        m.get("service", ""),
                        m.get("host", ""),
                        m.get("name", sid),
                        m.get("unit", ""),
                    )
                    if s is None:
                        continue
                s.add(ts, v)

    def _warm(self) -> None:
        if self.sink is None:
            return
        try:
            meta = {d["id"]: d for d in self.control.all("metric_series")} if self.control else {}
            got = self.sink.query(int(self.slots * self.step // 60), self.step)
        except Exception:  # the history is a convenience: start empty rather than not at all
            LOGGER.warning("could not refill service metrics from the store", exc_info=True)
            return
        by_ts: dict[float, dict[str, float]] = {}
        for sid, points in got.items():
            for b, v in points:
                by_ts.setdefault(b, {})[sid] = v
        for b in sorted(by_ts):
            self.add_rows(b, by_ts[b], meta)

    def flush(self, now: float | None = None) -> int:
        """Buckets that got points and are closed (two steps old, so late points are in) to the
        sink; returns how many were written. shortcut: a point later than that writes its
        bucket again, and the sink averages both rows; fine for a straggler, not for agents that
        routinely ship minutes late."""
        if self.sink is None:
            return 0
        now = time.time() if now is None else now
        upto = int(now // self.step * self.step) - 2 * self.step
        with self._lock:
            due = sorted(b for b in self._dirty if b <= upto)
            self._dirty.difference_update(due)
            buckets = np.array(due, dtype=np.int64)
            rows = {s.id: s.values(buckets) for s in self.series.values()} if due else {}
        written = 0
        for i, b in enumerate(due):
            values = {sid: float(v[i]) for sid, v in rows.items() if not math.isnan(v[i])}
            if values:
                self.sink.write(float(b), values)
                written += 1
        return written

    def matrix(self, start: float, end: float, ids: list[str] | None = None):
        """(series, bucket times, values) from ``start`` to ``end``: one row per bucket, NaN
        where a series sent nothing."""
        b0 = int(start // self.step * self.step)
        buckets = np.arange(b0, int(end) + 1, self.step, dtype=np.int64)
        with self._lock:
            chosen = (
                [self.series[i] for i in ids if i in self.series]
                if ids
                else list(self.series.values())
            )
            x = (
                np.column_stack([s.values(buckets) for s in chosen])
                if chosen
                else np.zeros((len(buckets), 0))
            )
        return chosen, buckets.astype(float), x

    def window(self, start: float, end: float, ids: list[str] | None = None, rows: int = 2000):
        """Like :meth:`matrix`, but a range older than the ring reaches back is read from the
        sink, at a coarser step so it stays under ``rows`` rows."""
        now = time.time()
        if self.sink is None or start >= now - self.slots * self.step:
            return self.matrix(start, end, ids)
        step = max(self.step, math.ceil((end - start) / rows / self.step) * self.step)
        got = self.sink.query(math.ceil((now - start) / 60), step)
        with self._lock:
            chosen = (
                [self.series[i] for i in ids if i in self.series]
                if ids
                else list(self.series.values())
            )
        b0 = int(start // step * step)
        buckets = np.arange(b0, int(end) + 1, step, dtype=np.int64)
        x = np.full((len(buckets), len(chosen)), np.nan)
        for j, s in enumerate(chosen):
            for b, v in got.get(s.id, ()):
                i = int((int(b) - b0) // step)
                if 0 <= i < len(buckets):
                    x[i, j] = v
        return chosen, buckets.astype(float), x

    def services(self) -> list[str]:
        with self._lock:
            return sorted({s.service for s in self.series.values()})


@dataclass(frozen=True)
class Params:
    window_minutes: float = 60
    sensitivity: float = 5.0
    min_minutes: float = 2
    resolve_minutes: float = 5
    hazard: float = baro.HAZARD

    @classmethod
    def of(cls, settings) -> Params:
        return cls(
            settings.baro_window_minutes,
            settings.baro_sensitivity,
            settings.baro_min_minutes,
            settings.baro_resolve_minutes,
            settings.baro_hazard,
        )


def _usable(x: np.ndarray, rows_min: int) -> np.ndarray:
    """Columns with enough data in the window to judge (half its buckets, or ``rows_min``)."""
    have = (~np.isnan(x)).sum(axis=0)
    return have >= max(rows_min, len(x) // 2)


def explain(series: list[Series], x: np.ndarray, split: int, rows: int) -> list[dict]:
    """BARO's ranking of every series across the split: the ``rows`` before are normal, the
    ``rows`` after anomalous. An older past can hold an earlier incident, which makes the same
    fault look normal, and a longer after lets the calm that follows a fault dilute it."""
    names = [s.id for s in series]
    normal, anomal = x[max(0, split - rows) : split], x[split : split + rows]
    ranked = baro.rank(names, normal, anomal, stat=baro.STAT)
    by_id = {s.id: (i, s) for i, s in enumerate(series)}
    out = []
    for r in ranked[:CAUSES]:
        i, s = by_id[r.name]
        out.append(
            s.meta()
            | {
                "score": round(r.score, 2),
                "before": round(float(np.nanmedian(normal[:, i])), 4),
                "peak": round(float(np.nanmax(anomal[:, i])), 4),
                "now": round(float(x[-1, i]), 4),
            }
        )
    return out


def services_of(causes: list[dict]) -> list[str]:
    """Services in the order they first appear in the ranking: the likely root cause first."""
    seen: list[str] = []
    for c in causes:
        if c["service"] not in seen:
            seen.append(c["service"])
    return seen


def analyze(
    store: MetricStore,
    start: float,
    end: float,
    p: Params,
    at: float | None = None,
    after: float | None = None,
    skip: set[str] | None = None,
) -> dict | None:
    """BARO over ``start``..``end``: the change (found by BOCPD, or ``at`` when given) and the
    ranked series. None when there's too little data or, without ``at``, no change at or above
    the sensitivity (starting after ``after``, and moving series other than ``skip``; skipped
    series are still ranked)."""
    step = store.step
    series, times, raw = store.window(start, end)
    if not series:
        return None
    first = np.flatnonzero(~np.isnan(raw).all(axis=1))
    if len(first) == 0:
        return None
    times, raw = times[first[0] :], raw[first[0] :]  # the window starts where data does
    min_after = max(int(p.min_minutes * 60 // step), 2)
    keep = _usable(raw, min_after * 2)
    series = [s for s, k in zip(series, keep, strict=True) if k]
    x = baro.fill(raw[:, keep])
    if len(x) < min_after * 2 or not series:
        return None
    watch = np.array([s.indicator in baro.SLI for s in series])
    if at is not None:
        split = int(np.searchsorted(times, at))
        if split < 2 or split >= len(x):
            return None
        found = None
        z = baro.shift(x[:split], x[split:], watch if watch.any() else None)
        cols = np.flatnonzero(watch) if watch.any() else np.arange(len(series))
        signals = sorted(((int(j), float(z[j])) for j in cols), key=lambda c: -c[1])[:SIGNALS]
        strength = max((v for _, v in signals), default=0.0)
    else:
        after_row = int(np.searchsorted(times, after, side="right")) if after is not None else 0
        cols = np.flatnonzero([s.id not in (skip or ()) for s in series])
        if len(cols) == 0:
            return None
        # every latency and error series skipped: the rest still need the resource margin
        margin = baro.RESOURCE_FACTOR if watch.any() and not watch[cols].any() else 1.0
        found = baro.watch(
            x[:, cols],
            watch[cols],
            hazard=p.hazard,
            min_before=max(2 * min_after, int(BASELINE_SECONDS // step)),
            min_after=min_after,
            after=after_row,
            sensitivity=p.sensitivity * margin,
        )
        if found is None:
            return None
        split, strength = found.split, found.strength
        signals = [(int(cols[j]), v) for j, v in found.signals[:SIGNALS]]
    causes = explain(series, x, split, int(RANK_SECONDS // step))
    return {
        "trigger": found.kind if found else ("sli" if watch.any() else "resource"),
        "change_at": iso(times[split]),
        "detected_at": iso(times[found.detected - 1]) if found else None,
        "strength": round(strength, 2),
        "signals": [series[j].meta() | {"z": round(v, 2)} for j, v in signals],
        "causes": causes,
        "services": services_of(causes),
        "window": {"start": iso(times[0]), "end": iso(times[-1]), "step": step},
        "series": len(series),
    }


def moved(store: MetricStore, ids: list[str], normal: tuple[float, float], recent: float, now):
    """How far the ``ids`` series typically sat from ``recent`` to ``now``, next to where they were
    over the ``normal`` (start, end) span: the largest robust z, latency and errors counting only a
    rise. Infinite when there is no data to tell."""
    series, times, raw = store.window(normal[0], now, ids)
    if not series:
        return math.inf
    x = baro.fill(raw)
    end, cut = np.searchsorted(times, [normal[1], recent])
    if end < 2 or cut >= len(x):
        return math.inf
    up = np.array([s.indicator in baro.SLI for s in series])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        z = baro.shift(x[:end], x[cut:], up)
    return float(np.nanmax(z)) if np.isfinite(z).any() else math.inf


def describe(found: dict) -> tuple[str, str]:
    """A warning's title and detail, in words."""
    sig = found["signals"]
    what = (
        ", ".join(dict.fromkeys(f"{s['service']} {s['indicator']}" for s in sig[:2])) or "metrics"
    )
    verb = "rose" if found.get("trigger", "sli") == "sli" else "changed"
    top = found["causes"][0] if found["causes"] else None
    title = f"{what} {verb}"
    if top:
        title += f"; most likely cause: {top['service']} ({top['indicator']})"
    lines = []
    if top:
        unit = f" {top['unit']}" if top["unit"] else ""
        lines.append(
            f"{top['service']} {top['name']} went from about {top['before']:.4g}{unit} to"
            f" {top['peak']:.4g}{unit} (BARO score {top['score']:.3g})."
        )
    others = found["services"][1:4]
    if others:
        lines.append("Next most likely: " + ", ".join(others) + ".")
    return title, " ".join(lines)


class MetricWatch:
    def __init__(self, store: MetricStore, control, check_seconds: float | None = None):
        self.store, self.control = store, control
        self.check_seconds = check_seconds or get_settings().metrics.check_seconds
        self._next = 0.0
        self.last_check: str | None = None
        self.last_error: str | None = None
        self._lock = threading.Lock()

    def _open(self) -> list[dict]:
        docs = self.control.all("warning")
        return [w for w in docs if w["kind"] == "metrics" and w["status"] == "open"]

    def _after(self) -> float | None:
        """Changes before this were reported already (or dismissed): only later ones count."""
        latest = None
        for w in self.control.all("warning"):
            if w["kind"] != "metrics":
                continue
            t = epoch(w.get("resolved_at") or w["change_at"])
            latest = t if latest is None else max(latest, t)
        return latest

    def tick(self, server, now: float | None = None) -> None:
        if not server.settings.baro_enabled:
            return
        now = time.time() if now is None else now
        self.store.flush(now)
        if now < self._next:
            return
        self._next = now + self.check_seconds
        self.check(server, Params.of(server.settings), now)

    def check(self, server, p: Params, now: float) -> dict | None:
        """One look: follow every open change, then look for a new one in the series they don't
        report. Returns the warning opened, else the last one followed."""
        with self._lock:
            self.last_check = iso(now)
            try:
                touched = None
                for doc in self._open():
                    touched = self._follow(doc, p, now) or touched
                skip = {s["id"] for d in self._open() for s in d.get("signals") or ()}
                return self._look(server, p, now, skip) or touched
            except Exception as error:  # a bad series must not stop the housekeeping loop
                self.last_error = str(error)
                LOGGER.exception("metrics check failed")
                return None

    def _look(self, server, p: Params, now: float, skip: set[str]) -> dict | None:
        start = now - p.window_minutes * 60
        found = analyze(self.store, start, now, p, after=self._after(), skip=skip)
        if found is None:
            return None
        title, detail = describe(found)
        subject = found["change_at"]
        doc = server._warn("metrics", subject, title, detail, [])
        return self.control.update(
            "warning",
            doc["id"],
            **found,
            updated_at=iso(now),
            quiet_since=None,
            window_minutes=p.window_minutes,
        )

    def _follow(self, doc: dict, p: Params, now: float) -> dict | None:
        """Re-rank with the anomaly so far (capped at a window), and resolve once the series it
        reported have stopped moving."""
        at = epoch(doc["change_at"])
        end = min(now, at + p.window_minutes * 60)
        found = analyze(self.store, at - p.window_minutes * 60, end, p, at=at)
        if found is None:
            return None
        ids = [s["id"] for s in doc.get("signals") or found["signals"]]
        recent = max(at, now - p.min_minutes * 60)
        calm = moved(self.store, ids, (at - p.window_minutes * 60, recent), recent, now)
        calm = calm < p.sensitivity / 2
        quiet = doc.get("quiet_since") if calm else None
        if calm and quiet is None:
            quiet = iso(now)
        fields = {k: found[k] for k in ("causes", "services", "series", "window")} | {
            "updated_at": iso(now),
            "quiet_since": quiet,
        }
        title, detail = describe(found | {"signals": doc.get("signals") or found["signals"]})
        fields |= {"title": title, "detail": detail}
        if quiet and now - epoch(quiet) >= p.resolve_minutes * 60:
            back = moved(self.store, ids, (at - RANK_SECONDS, at), recent, now) < p.sensitivity / 2
            fields |= {
                "status": "resolved",
                "resolution": "metrics back to normal"
                if back
                else "metrics settled at a new level",
                "resolved_at": iso(now),
            }
        return self.control.update("warning", doc["id"], **fields)

    def status(self) -> dict:
        return {
            "last_check": self.last_check,
            "last_error": self.last_error,
            "check_seconds": self.check_seconds,
        }


def _thin(times: np.ndarray, x: np.ndarray, points: int) -> tuple[np.ndarray, np.ndarray]:
    """At most ``points`` rows: means of consecutive groups (NaN-aware)."""
    n = len(times)
    if n <= points or not x.shape[1]:
        return times, x
    group = math.ceil(n / points)
    pad = (-n) % group
    if pad:
        times = np.concatenate([times, np.full(pad, times[-1])])
        x = np.vstack([x, np.full((pad, x.shape[1]), np.nan)])
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        xs = np.nanmean(x.reshape(-1, group, x.shape[1]), axis=1)
    return times[::group], xs


def _points(times: np.ndarray, col: np.ndarray) -> list[list[float]]:
    return [
        [t * 1000, round(float(v), 4)] for t, v in zip(times, col, strict=True) if not math.isnan(v)
    ]


def overview(store: MetricStore, minutes: int, p: Params, points: int = 90) -> dict:
    """Every series of the last ``minutes``, by service, thinned for sparklines, each with how
    unusual its latest ``min_minutes`` are next to the rest of the window (``z``)."""
    now = time.time()
    series, times, raw = store.window(now - minutes * 60, now)
    recent = max(int(p.min_minutes * 60 // store.step), 2)
    z = np.zeros(len(series))
    if len(series) and len(raw) > 2 * recent:
        x = baro.fill(raw)
        ok = ~np.isnan(x).any(axis=0)
        watch = np.array([s.indicator in baro.SLI for s in series])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            z[ok] = baro.shift(x[:-recent, ok], x[-recent:, ok], watch[ok])
    t, xs = _thin(times, raw, points)
    by: dict[str, list[dict]] = {}
    for j, s in enumerate(series):
        col = raw[:, j]
        seen = np.flatnonzero(~np.isnan(col))
        if len(seen) == 0:
            continue
        by.setdefault(s.service, []).append(
            s.meta()
            | {
                "last": round(float(col[seen[-1]]), 4),
                "last_at": iso(float(times[seen[-1]])),
                "z": round(float(z[j]), 2),
                "unusual": bool(z[j] >= p.sensitivity),
                "points": _points(t, xs[:, j]),
            }
        )
    order = {"error": 0, "latency": 1, "cpu": 2, "mem": 3, "traffic": 4}
    services = [
        {
            "service": name,
            "series": sorted(
                rows, key=lambda r: (order.get(r["indicator"], 9), r["name"], r["host"])
            ),
            "unusual": sum(r["unusual"] for r in rows),
            "z": max(r["z"] for r in rows),
        }
        for name, rows in by.items()
    ]
    services.sort(key=lambda s: (-s["unusual"], s["service"]))
    return {
        "step": store.step,
        "minutes": minutes,
        "services": services,
        "series": len(store.series),
        "dropped": len(store.dropped),
        "received": store.received,
        "max_series": store.cap,
    }


def detail(store: MetricStore, ids: list[str], minutes: int, points: int = 600) -> dict:
    """Chosen series over ``minutes`` at up to ``points`` points each."""
    now = time.time()
    series, times, raw = store.window(now - minutes * 60, now, ids)
    t, xs = _thin(times, raw, points)
    return {
        "step": store.step,
        "series": [s.meta() | {"points": _points(t, xs[:, j])} for j, s in enumerate(series)],
    }
