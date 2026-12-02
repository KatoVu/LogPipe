"""BARO: when did the system change, and which metric changed most?

After Pham, Ha and Zhang, "BARO: Robust Root Cause Analysis for Microservices via Multivariate
Bayesian Online Change Point Detection" (FSE 2024), and its MIT reference code
(github.com/phamquiluan/baro). Two parts:

* :func:`bocpd`: multivariate Bayesian online change point detection (Adams & MacKay) over the
  service-level indicators (latency and error series), each scaled to [0, 1]. Every observation
  is a vector; a Student-t predictive (a Gaussian with a Wishart prior on its precision) is kept
  per run length, with a constant hazard ``1/HAZARD``. The anomaly starts where the most likely
  run length collapses.
* :func:`robust_scores`, BARO's RobustScorer: each metric's values after the change, centred on
  its median before it and divided by its interquartile range then; the score is the largest of
  them. Median and IQR ignore the spikes a normal period carries, which a mean and a standard
  deviation would not, so a metric with a noisy but stable past is not blamed. logpipe scores
  the 70th percentile after the change instead of the largest (``stat=STAT``): the level the
  metric held for at least 30 % of the time, which a lasting or intermittent fault reaches and
  a single spike doesn't. Across RCAEval's nine suites that ranks the root cause first in 86 %
  of cases on average, against the reference's 42 % and the median's 73 %.

The reference computes the run-length posterior in probability space and inverts a matrix per run
length per step. This keeps it in log space (no underflow when there are many series) and updates
each run length's precision with a rank-one (Sherman-Morrison) step, so a step costs O(r·d²)
instead of O(r·d³), and drops runs whose probability is negligible (below e^-30 of the most
likely), so r stays small; the most likely run length is the same.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np
from scipy.special import gammaln

HAZARD = 50  # the reference's constant hazard: a change every 50 steps a priori
PRUNE = 30.0  # runs below e^-PRUNE of the most likely one are dropped
STAT = "q70"  # logpipe's RobustScorer summary; anywhere from q60 to q80 scores the same on RCAEval


def minmax(x: np.ndarray) -> np.ndarray:
    """Each column scaled to [0, 1]; a constant column becomes 0 (as the reference does)."""
    x = np.asarray(x, dtype=float)
    low, high = np.nanmin(x, axis=0), np.nanmax(x, axis=0)
    span = high - low
    ok = np.isfinite(span) & (span > 0)
    out = np.zeros_like(x)
    out[:, ok] = (x[:, ok] - low[ok]) / span[ok]
    return np.nan_to_num(out)


def bocpd(x: np.ndarray, hazard: float = HAZARD) -> np.ndarray:
    """The most likely run length before each observation and after the last: ``maxes[t]`` is
    the argmax of the run-length posterior given ``x[:t]`` (length ``n + 1``). ``x`` is (n, d),
    already scaled (:func:`minmax`)."""
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    n, d = x.shape
    maxes = np.zeros(n + 1, dtype=int)
    if n == 0 or d == 0:
        return maxes
    log_h, log_1mh = math.log(1 / hazard), math.log1p(-1 / hazard)
    # One slot per run, by the step it started at, so nothing shifts as runs grow. The prior is
    # the reference's MultivariateT(dims=d): mean 0, kappa 1, dof d + 1, scale I. ``prec`` is the
    # reference's ``scale`` (a precision-like matrix) and ``logdet`` is log|prec⁻¹|.
    mu, prec = np.zeros((n + 1, d)), np.empty((n + 1, d, d))
    kappa, dof, logdet = np.ones(n + 1), np.full(n + 1, d + 1.0), np.zeros(n + 1)
    prec[:] = np.eye(d)
    log_r = np.full(n + 1, -np.inf)  # log P(the current run started at step k | data so far)
    log_r[0] = 0.0
    live = np.zeros(1, dtype=int)  # starts still worth tracking
    for t in range(n):
        c = x[t] - mu[live]
        p = prec[live]
        u = np.einsum("rij,rj->ri", p, c)
        q = np.einsum("ri,ri->r", c, u)  # cᵀ·prec·c
        k = kappa[live]
        nu = dof[live] - d + 1
        expanded = k * nu / (k + 1)
        # multivariate t: loc mu, shape inv(expanded · prec), nu degrees of freedom
        log_pred = (
            gammaln((nu + d) / 2)
            - gammaln(nu / 2)
            - d / 2 * np.log(nu * math.pi)
            - (logdet[live] - d * np.log(expanded)) / 2
            - (nu + d) / 2 * np.log1p(expanded * q / nu)
        )
        joint = log_r[live] + log_pred
        log_r[t + 1] = np.logaddexp.reduce(joint + log_h)
        log_r[live] = joint + log_1mh
        both = np.append(live, t + 1)
        log_r[both] -= np.logaddexp.reduce(log_r[both])
        maxes[t + 1] = t + 1 - int(both[np.argmax(log_r[both])])

        a = k / (k + 1)
        prec[live] = p - (a / (1 + a * q))[:, None, None] * np.einsum("ri,rj->rij", u, u)
        logdet[live] += np.log1p(a * q)
        mu[live] = (k[:, None] * mu[live] + x[t]) / (k + 1)[:, None]
        kappa[live] += 1
        dof[live] += 1
        # a run this unlikely (e^-PRUNE of the best) can't come back to win: stop tracking it
        top = log_r[both].max()
        live = both[log_r[both] > top - PRUNE]
    return maxes


def change_points(maxes: Sequence[int] | np.ndarray) -> list[tuple[int, int]]:
    """(index, jump) wherever the most likely run length moves by more than one step (the
    reference's ``find_cps``): index ``i`` is where ``maxes`` changed, i.e. after ``i``
    observations. The run that won then began at ``i - maxes[i]``."""
    return [
        (i, abs(int(maxes[i]) - int(maxes[i - 1])))
        for i in range(1, len(maxes))
        if abs(int(maxes[i]) - int(maxes[i - 1])) > 1
    ]


def iqr_scale(normal: np.ndarray, floor: str = "one") -> tuple[np.ndarray, np.ndarray]:
    """Per column: the median and the interquartile range of the normal period.

    ``floor`` says what a zero IQR (a metric flat before the change) becomes: ``"one"`` is
    scikit-learn's RobustScaler and so the reference (the metric's own unit then sets its score),
    ``"spread"`` falls back to the column's standard deviation, then to 1 % of its median, then
    to 1, so the score stays in units of the metric's own past variation."""
    normal = np.asarray(normal, dtype=float)
    median = np.nanmedian(normal, axis=0)
    q25, q75 = np.nanpercentile(normal, [25, 75], axis=0)
    scale = q75 - q25
    tiny = ~(scale >= 10 * np.finfo(float).eps)
    if floor == "spread" and tiny.any():
        sd = np.nanstd(normal, axis=0)
        alt = np.where(sd >= 10 * np.finfo(float).eps, sd, 0.01 * np.abs(median))
        alt = np.where(alt >= 10 * np.finfo(float).eps, alt, 1.0)
        scale = np.where(tiny, alt, scale)
    else:
        scale = np.where(tiny, 1.0, scale)
    return np.nan_to_num(median), scale


def robust_scores(
    normal: np.ndarray, anomal: np.ndarray, floor: str = "one", stat: str = "max"
) -> np.ndarray:
    """BARO's RobustScorer: per column, ``(value - median) / IQR`` after the change, with median
    and IQR from before it, summed up by ``stat``: ``"max"`` (the reference: the peak),
    ``"median"``, or ``"qN"``, the Nth percentile (logpipe's default :data:`STAT`). Higher means
    the metric rose further past its usual range; columns are (n, d)."""
    anomal = np.asarray(anomal, dtype=float)
    if len(anomal) == 0:
        return np.zeros(anomal.shape[1] if anomal.ndim == 2 else 0)
    median, scale = iqr_scale(normal, floor)
    z = (anomal - median) / scale
    if stat == "median":
        return np.nanmedian(z, axis=0)
    if stat.startswith("q"):
        return np.nanpercentile(z, float(stat[1:]), axis=0)
    return np.nanmax(z, axis=0)


def varies(x: np.ndarray) -> np.ndarray:
    """Columns not equal to their first row everywhere (the reference's ``drop_constant``)."""
    return (x != x[:1]).any(axis=0) if len(x) else np.zeros(x.shape[1], dtype=bool)


@dataclass(frozen=True)
class Ranked:
    name: str
    score: float


def rank(
    names: Sequence[str],
    normal: np.ndarray,
    anomal: np.ndarray,
    floor: str = "one",
    stat: str = "max",
) -> list[Ranked]:
    """Every metric that varies both before and after the change, highest score first.
    A metric constant on one side has no usable baseline or no change, and is left out."""
    normal, anomal = np.asarray(normal, dtype=float), np.asarray(anomal, dtype=float)
    keep = varies(normal) & varies(anomal)
    if not keep.any():
        return []
    scores = robust_scores(normal[:, keep], anomal[:, keep], floor, stat)
    kept = [n for n, k in zip(names, keep, strict=True) if k]
    out = [Ranked(n, float(s)) for n, s in zip(kept, scores, strict=True)]
    # stable: ties keep the input order, as Python's sort in the reference does
    return sorted(out, key=lambda r: math.inf if math.isnan(r.score) else -r.score)


@dataclass(frozen=True)
class Change:
    at: int  # first observation of the new run
    detected: int  # observations seen when the posterior moved there
    jump: int  # how far the most likely run length fell


def detect(x: np.ndarray, hazard: float = HAZARD, scaled: bool = False) -> list[Change]:
    """Change points of a window (n, d); scaled to [0, 1] first unless ``scaled``."""
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    maxes = bocpd(x if scaled else minmax(x), hazard)
    return [Change(i - int(maxes[i]), i, j) for i, j in change_points(maxes)]


RELATIVE = 0.1  # a change smaller than this share of a series' usual level is noise
SLI = ("latency", "error")  # what users feel; BARO watches these for the change
INDICATORS = (
    ("error", ("error", "fail", "5xx", "exception", "fault")),
    ("latency", ("latency", "duration", "response_time", "resp_time", "_lat", ".lat")),
    ("cpu", ("cpu",)),
    ("mem", ("mem", "rss", "heap")),
    ("disk", ("disk", "filesystem", "blkio", "diskio", ".fs.", "io.")),
    ("net", ("net", "socket", "tcp", "conn")),
    ("traffic", ("request", "rps", "throughput", "workload", "calls", "count", "rate")),
)


def indicator(name: str) -> str:
    """What a metric measures, from its name: error, latency, cpu, mem, disk, net, traffic or
    other (``http.server.request.duration`` -> latency, ``container_cpu_usage`` -> cpu)."""
    n = name.split("{", 1)[0].lower()
    for kind, words in INDICATORS:
        if any(w in n for w in words):
            return kind
    return "other"


def fill(x: np.ndarray) -> np.ndarray:
    """Gaps carried forward, and back from a column's first value; an empty column stays NaN."""
    x = np.array(x, dtype=float)
    for j in range(x.shape[1]):
        col = x[:, j]
        ok = np.flatnonzero(~np.isnan(col))
        if len(ok) == 0:
            continue
        idx = np.where(np.isnan(col), 0, np.arange(len(col)))
        idx[: ok[0]] = ok[0]
        np.maximum.accumulate(idx, out=idx)
        x[:, j] = col[idx]
    return x


def shift(normal: np.ndarray, anomal: np.ndarray, upward: np.ndarray | None = None) -> np.ndarray:
    """How far each column typically sits from its past after the change: the median robust z
    (IQR scaled, the spread floor so units don't matter, and never less than ``RELATIVE`` of the
    usual level, so 4.6 ms becoming 4.8 ms is not a change however steady 4.6 ms was). Columns marked ``upward`` count only a
    rise (latency and errors getting better is not a fault); the rest count either way."""
    median, scale = iqr_scale(normal, "spread")
    scale = np.maximum(scale, RELATIVE * np.abs(median))
    z = np.nanmedian((np.asarray(anomal, dtype=float) - median) / scale, axis=0)
    if upward is None:
        return np.abs(z)
    return np.where(upward, np.maximum(z, 0), np.abs(z))


@dataclass(frozen=True)
class Finding:
    split: int  # first row of the anomaly
    detected: int  # rows seen when BOCPD moved there
    strength: float  # the largest typical robust z of a watched series after the split
    signals: tuple[tuple[int, float], ...]  # (column, typical z) that moved, strongest first
    kind: str = "sli"  # "sli": latency or errors moved; "resource": only other series did


def find_change(
    x: np.ndarray,
    watch: np.ndarray,
    *,
    hazard: float = HAZARD,
    min_before: int = 10,
    min_after: int = 6,
    after: int = 0,
    max_dims: int = 40,
    sensitivity: float = 0.0,
) -> Finding | None:
    """The strongest change in the window ``x`` (rows in time order, gaps filled) whose
    anomaly began at row ``after`` or later and has lasted ``min_after`` rows.

    BOCPD runs over the ``watch`` columns (the SLIs; every varying column when none varies) and
    proposes change points; each is weighed by how far the watched series typically moved
    (:func:`shift`), and the strongest one at or above ``sensitivity`` wins. At most
    ``max_dims`` columns go into BOCPD: those that moved most in the latest ``min_after`` rows.
    """
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < min_before + min_after:
        return None
    usable = varies(x) & ~np.isnan(x).any(axis=0)
    cols = np.flatnonzero(watch & usable)
    upward = True
    if len(cols) == 0:
        cols, upward = np.flatnonzero(usable), False
    if len(cols) == 0:
        return None
    if len(cols) > max_dims:
        moved = shift(x[: n - min_after, cols], x[n - min_after :, cols])
        cols = cols[np.argsort(-moved, kind="stable")[:max_dims]]
    xs = x[:, cols]
    up = np.full(len(cols), upward)
    best: Finding | None = None
    for change in detect(xs, hazard):
        s = change.at
        if s < max(min_before, after) or n - s < min_after:
            continue
        z = shift(xs[:s], xs[s:], up)
        strength = float(z.max())
        if strength < sensitivity or (best is not None and strength <= best.strength):
            continue
        order = np.argsort(-z, kind="stable")
        signals = tuple((int(cols[j]), float(z[j])) for j in order if z[j] >= sensitivity / 2)
        best = Finding(s, change.detected, strength, signals[:10])
    return best


RESOURCE_FACTOR = 2.0  # resource series (cpu, memory, ...) must move this much further to alert


def watch(
    x: np.ndarray,
    sli: np.ndarray,
    *,
    sensitivity: float,
    resource_factor: float = RESOURCE_FACTOR,
    **kw,
) -> Finding | None:
    """What the server alerts on: a change in the latency and error series (BARO), else a change
    in the other series alone (a CPU or memory anomaly users don't feel yet) that moved
    ``resource_factor`` times further. Each pass runs BOCPD over its own series: mixing many
    resource series into the SLIs blurs the change BOCPD has to find."""
    if sli.any():
        found = find_change(x, sli, sensitivity=sensitivity, **kw)
        if found is not None:
            return found
        sensitivity *= resource_factor
    # with no latency or error series at all, the others are all there is: no extra margin
    rest = find_change(x, ~sli, sensitivity=sensitivity, **kw)
    return replace(rest, kind="resource") if rest is not None else None
