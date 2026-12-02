"""BARO on RCAEval (``logpipe eval baro TASKS_DIR...``): root cause from metrics alone.

Reads the blind task view ``rcaeval-agent export`` writes (``cases/<id>/task.json`` and
``metrics.csv``, plus ``logts.csv`` and ``tracets_*.csv`` in RE2/RE3) and ranks every case with
:mod:`logpipe.anomaly.baro`; ``rcaeval-agent evaluate`` scores the ``preds.<dataset>.<variant>.jsonl``
it writes. No server, no log replay: a whole dataset takes seconds, which is the point for RE1
(metrics only) and RE2 (resource faults that leave few log lines).

The case is cut the way RCAEval's ``main.py`` cuts it for every method, so the numbers compare
with the published ones: the ``LENGTH // 2`` minutes of rows before the injection and after it
(row counts at RCAEval's assumed step), ``_latency-50`` dropped, ``_latency-90`` read as latency,
gaps carried forward, memory in MB.

Variants:

* ``baro``: BARO's RobustScorer with the injection time given (what RCAEval reports).
* ``baro-median``: the RobustScorer scoring a metric by its typical robust z after the
  injection instead of its peak (logpipe's default): a fault lasts, a spike doesn't.
* ``baro-spread``: the same, but a metric flat before the fault is scaled by its own spread
  instead of by 1, so its unit doesn't decide its score (logpipe's default online).
* ``baro-detect``: no injection time. Multivariate BOCPD over the latency and error series finds
  when the anomaly began (BARO's first change point), and the RobustScorer splits there.
* ``baro-online``: the server's watcher replayed. Rows averaged every ``ONLINE_STEP`` seconds
  arrive one at a time; every 30 s :func:`~logpipe.anomaly.baro.find_change` looks at everything
  so far, as the server does each check. The first change it reports is the alert (before the
  injection: a false alarm); the ranking is the incident's once the case's data is all in. A
  case with no alert after the injection has no ranking: the server would have said nothing.
* ``mmbaro``: multi-source BARO (RE2/RE3): metrics every 15 s, log-template counts (``logts``)
  and trace error and latency series, all ranked together.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from ..anomaly import baro

VARIANTS = ("baro", "baro-median", "baro-spread", "baro-detect", "baro-online", "mmbaro")
LENGTH = 20  # minutes, RCAEval's default --length
ROWS = LENGTH * 60 // 2  # rows on each side: main.py's "minutes -> seconds // 2"
MM_STEP = 15  # the multi-source method reads one metrics row in 15
MM_ROWS = LENGTH * 4 // 2  # rows of logts / tracets on each side (15 s each)
ONLINE_STEP = 5  # seconds per row, as the server's buckets (its default is 10 s)
CHECK_ROWS = 6  # a check every 30 s
SENSITIVITY = 3.0


def read_csv(path: Path) -> tuple[list[str], np.ndarray]:
    """Header and values; blanks and non-numbers are NaN, ±inf too (main.py's replace)."""
    with path.open(newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = []
        for r in reader:
            vals = []
            for v in r:
                try:
                    x = float(v)
                except ValueError:
                    x = math.nan
                vals.append(x if math.isfinite(x) else math.nan)
            rows.append(vals)
    width = len(header)
    data = np.full((len(rows), width), np.nan)
    for i, r in enumerate(rows):
        data[i, : min(width, len(r))] = r[:width]
    return header, data


def ffill(x: np.ndarray) -> np.ndarray:
    """Carry each column's last value forward, then 0 where nothing came before."""
    x = x.copy()
    for j in range(x.shape[1]):
        col = x[:, j]
        ok = ~np.isnan(col)
        idx = np.where(ok, np.arange(len(col)), 0)
        np.maximum.accumulate(idx, out=idx)
        x[:, j] = np.where(ok[idx], col[idx], 0.0)
    return x


def window(times: np.ndarray, inject: float, rows: int) -> tuple[np.ndarray, np.ndarray]:
    """Row indices of the last ``rows`` before ``inject`` and the first ``rows`` from it."""
    before = np.flatnonzero(times < inject)[-rows:]
    after = np.flatnonzero(times >= inject)[:rows]
    return before, after


def metrics(case: Path) -> tuple[list[str], np.ndarray, np.ndarray]:
    """``metrics.csv`` as main.py hands it to a method: names, times and values."""
    header, data = read_csv(case / "metrics.csv")
    t = header.index("time")
    names, cols, seen = [], [], set()
    for j, name in enumerate(header):
        if name.startswith("time") or name.endswith("_latency-50"):
            continue
        if name.endswith("_latency-90"):
            name = name.removesuffix("-90")
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
        cols.append(j)
    values = ffill(data[:, cols])
    mem = np.array([n.endswith("_mem") for n in names])
    values[:, mem] /= 1e6
    return names, data[:, t], values


def sli(names: list[str]) -> np.ndarray:
    """BARO's detection input: latency and error series (all series if there are none)."""
    pick = np.array(
        [
            ("latency" in n or "_error" in n) and "queue-master" not in n and "rabbitmq_" not in n
            for n in names
        ]
    )
    return pick if pick.any() else np.ones(len(names), dtype=bool)


def detect_split(names: list[str], values: np.ndarray) -> int:
    """Rows of the window before the anomaly, by BOCPD: BARO's first change point (the row at
    which the most likely run length collapsed), else the middle of the window."""
    x = values[:, sli(names)]
    x = x[:, baro.varies(x)]  # the reference drops constant series first
    changes = baro.detect(x) if x.size else []
    return changes[0].detected if changes else len(values) // 2


def rank_case(case: Path, variant: str, sensitivity: float = SENSITIVITY) -> tuple[list[str], dict]:
    task = json.loads((case / "task.json").read_text())
    inject = float(task["inject_time"])
    names, times, values = metrics(case)
    before, after = window(times, inject, ROWS)
    info: dict = {}
    if variant == "mmbaro":
        return mm_rank(case, names, times, values, inject), info
    if variant == "baro-online":
        alert, found, final = online(names, times, values, sensitivity)
        if found is None:
            info["missed"] = True
            return [], info
        info["alert_offset_s"] = (alert or 0.0) - inject
        info["change_offset_s"] = datetime.fromisoformat(found["change_at"]).timestamp() - inject
        info["trigger"] = found["trigger"]
        info["first_ranks"] = _ranks(found)
        return _ranks(final), info
    if variant == "baro-detect":
        rows = np.concatenate([before, after])
        split = detect_split(names, values[rows])
        info["detected_offset_s"] = float(times[rows][min(split, len(rows) - 1)] - inject)
        normal, anomal = values[rows[:split]], values[rows[split:]]
    else:
        normal, anomal = values[before], values[after]
    floor = "spread" if variant == "baro-spread" else "one"
    stat = "median" if variant == "baro-median" else "max"
    return [r.name for r in baro.rank(names, normal, anomal, floor, stat)], info


def resample(times: np.ndarray, values: np.ndarray, step: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean per ``step`` seconds (rows without a time are dropped)."""
    ok = np.isfinite(times)
    times, values = times[ok], values[ok]
    buckets = (times // step * step).astype(int)
    keys, inverse = np.unique(buckets, return_inverse=True)
    sums = np.zeros((len(keys), values.shape[1]))
    np.add.at(sums, inverse, values)
    counts = np.bincount(inverse, minlength=len(keys))[:, None]
    return keys.astype(float), sums / counts


def online(names: list[str], times, values, sensitivity: float = SENSITIVITY):
    """The server's own code on a case: every series into a :class:`MetricStore` (one mean per
    ``ONLINE_STEP``), then :func:`~logpipe.server.baro.analyze` at each check as the watcher runs
    it. Returns (the alert's time, what it found, the ranking once all data is in), or Nones."""
    from ..server.baro import MetricStore, Params, analyze

    t, x = resample(times, values, ONLINE_STEP)
    store = MetricStore(step=ONLINE_STEP, keep_hours=2)
    split = [n.split("_", 1) if "_" in n else [n, n] for n in names]
    store.add(
        [
            {
                "ts": float(ts),
                "service": svc,
                "host": "",
                "name": metric,
                "unit": "",
                "kind": "gauge",
                "value": float(v),
                "count": None,
            }
            for i, ts in enumerate(t)
            for (svc, metric), v in zip(split, x[i], strict=True)
            if not math.isnan(v)
        ]
    )
    params = Params(window_minutes=60, sensitivity=sensitivity, min_minutes=0.5)
    for end in range(4 * CHECK_ROWS, len(t) + 1, CHECK_ROWS):
        found = analyze(store, float(t[0]), float(t[end - 1]), params)
        if found is not None:
            at = datetime.fromisoformat(found["change_at"]).timestamp()
            final = analyze(store, float(t[0]), float(t[-1]), params, at=at)
            return float(t[end - 1]), found, final
    return None, None, None


def _ranks(found: dict | None) -> list[str]:
    return [f"{c['service']}_{c['name']}" for c in (found or {}).get("causes", [])]


def _series(path: Path, inject: float, rows: int, drop_last: int = 0):
    """A 15 s series file (logts, tracets) cut around ``inject``: (names, normal, anomal)."""
    if not path.exists():
        return [], np.zeros((0, 0)), np.zeros((0, 0))
    header, data = read_csv(path)
    t = header.index("time")
    cols = [j for j, n in enumerate(header) if not n.startswith("time")]
    before, after = window(data[:, t], inject, rows)
    values = ffill(data[np.concatenate([before, after])][:, cols])
    keep = baro.varies(values)
    names = [header[j] for j, k in zip(cols, keep, strict=True) if k]
    normal, anomal = values[: len(before), keep], values[len(before) :, keep]
    return names, normal[: len(normal) - drop_last] if drop_last else normal, anomal


def mm_rank(case: Path, names, times, values, inject: float) -> list[str]:
    """RCAEval's mmbaro: metrics (one row in 15), logts and trace series, one robust ranking."""
    before, after = window(times, inject, ROWS)
    rows = np.concatenate([before, after])[::MM_STEP]
    sub, subt = values[rows], times[rows]
    ranked = baro.rank(names, sub[subt < inject], sub[subt >= inject])
    scored = [(r.name, r.score) for r in ranked]
    system = json.loads((case / "task.json").read_text()).get("dataset", "")
    sources = [("logts.csv", 0)]
    if system.endswith(("-ob", "-tt")):  # traces are usable on OB and TT only
        sources += [("tracets_err.csv", 2), ("tracets_lat.csv", 0)]
    for fname, drop in sources:
        n, a, b = _series(case / fname, inject, MM_ROWS, drop)
        if n and len(a) and len(b):
            scored += list(zip(n, baro.robust_scores(a, b).tolist(), strict=True))
    scored.sort(key=lambda p: math.inf if math.isnan(p[1]) else -p[1])
    return [n for n, _ in scored]


def run(
    tasks: Path,
    variant: str,
    out: Path,
    limit: int | None = None,
    sensitivity: float = SENSITIVITY,
) -> Path:
    cases = sorted(p for p in (tasks / "cases").iterdir() if p.is_dir())[:limit]
    dataset = tasks.name
    path = out / f"preds.{dataset}.{variant}.jsonl"
    began = time.monotonic()
    lines, offsets, first = [], [], []
    for case in cases:
        start = time.monotonic()
        try:
            ranks, info = rank_case(case, variant, sensitivity)
            pred = {"case_id": case.name, "ranks": ranks, "model": f"logpipe-{variant}"}
        except (OSError, ValueError, KeyError) as error:
            pred, info = {"case_id": case.name, "ranks": [], "error": str(error)}, {}
        pred["usage"] = {"wall_time_s": round(time.monotonic() - start, 3)}
        if "detected_offset_s" in info:
            offsets.append(info["detected_offset_s"])
            pred["detected_offset_s"] = info["detected_offset_s"]
        for key in ("alert_offset_s", "change_offset_s", "missed", "trigger"):
            if key in info:
                pred[key] = info[key]
        if "first_ranks" in info:
            first.append({"case_id": case.name, "ranks": info["first_ranks"]})
        elif variant == "baro-online":
            first.append({"case_id": case.name, "ranks": []})
        lines.append(json.dumps(pred))
    out.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", "utf-8")
    took = time.monotonic() - began
    note = ""
    if variant == "baro-online":
        preds = [json.loads(line) for line in lines]
        alerts = [p["alert_offset_s"] for p in preds if "alert_offset_s" in p]
        early = sum(a < 0 for a in alerts)
        late = [a for a in alerts if a >= 0]
        note = (
            f", alerted {len(late)}/{len(preds)} after the injection"
            f" (median {np.median(late) if late else float('nan'):.0f} s later),"
            f" {early} false alarm(s) before it"
        )
        (out / f"preds.{dataset}.baro-online-first.jsonl").parent.mkdir(parents=True, exist_ok=True)
        (out / f"preds.{dataset}.baro-online-first.jsonl").write_text(
            "".join(json.dumps(f) + "\n" for f in first), "utf-8"
        )
    if offsets:
        off = np.abs(offsets)
        note = f", change found {np.median(off):.0f} s from the injection (median)"
    print(f"{dataset} {variant}: {len(cases)} cases in {took:.1f} s{note} -> {path}")
    return path


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="logpipe eval baro", description=(__doc__ or "").split("\n\n")[0]
    )
    ap.add_argument(
        "tasks", type=Path, nargs="+", help="dataset directories from rcaeval-agent export"
    )
    ap.add_argument("--out", type=Path, help="where preds go (default: TASKS/../..)")
    ap.add_argument("--variants", nargs="*", choices=VARIANTS, help="default: every variant")
    ap.add_argument("--limit", type=int, help="only the first N cases of each dataset")
    ap.add_argument(
        "--sensitivity",
        type=float,
        default=SENSITIVITY,
        help="baro-online: how far (robust z) a watched series must move to alert",
    )
    args = ap.parse_args(argv)
    for tasks in args.tasks:
        variants = args.variants or [
            v for v in VARIANTS if v != "mmbaro" or not tasks.name.startswith("re1")
        ]
        for variant in variants:
            run(tasks, variant, args.out or tasks.parent.parent, args.limit, args.sensitivity)
