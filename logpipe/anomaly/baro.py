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
  deviation would not, so a metric with a noisy but stable past is not blamed.

The reference computes the run-length posterior in probability space and inverts a matrix per run
length per step. This keeps it in log space (no underflow when there are many series) and updates
each run length's precision with a rank-one (Sherman-Morrison) step, so a step costs O(r·d²)
instead of O(r·d³); the posterior is the same.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy.special import gammaln

HAZARD = 50  # the reference's constant hazard: a change every 50 steps a priori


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
    # Prior, as the reference's MultivariateT(dims=d): mean 0, kappa 1, dof d + 1, scale I.
    # ``prec`` is the reference's ``scale`` (a precision-like matrix); ``logdet`` is log|prec⁻¹|.
    mu0, kappa0, dof0 = np.zeros(d), 1.0, d + 1.0
    mu, kappa, dof = mu0[None, :].copy(), np.array([kappa0]), np.array([dof0])
    prec, logdet = np.eye(d)[None, :, :].copy(), np.zeros(1)
    log_r = np.zeros(1)  # log P(run length = r | data so far), r = 0..t
    for t in range(n):
        c = x[t] - mu
        u = np.einsum("rij,rj->ri", prec, c)
        q = np.einsum("ri,ri->r", c, u)  # cᵀ·prec·c
        nu = dof - d + 1
        expanded = kappa * nu / (kappa + 1)
        # multivariate t: loc mu, shape inv(expanded · prec), nu degrees of freedom
        log_pred = (
            gammaln((nu + d) / 2)
            - gammaln(nu / 2)
            - d / 2 * np.log(nu * math.pi)
            - (logdet - d * np.log(expanded)) / 2
            - (nu + d) / 2 * np.log1p(expanded * q / nu)
        )
        joint = log_r + log_pred
        log_r = np.concatenate(([np.logaddexp.reduce(joint + log_h)], joint + log_1mh))
        log_r -= np.logaddexp.reduce(log_r)
        maxes[t + 1] = int(np.argmax(log_r))

        a = kappa / (kappa + 1)
        prec_new = prec - (a / (1 + a * q))[:, None, None] * np.einsum("ri,rj->rij", u, u)
        logdet_new = logdet + np.log1p(a * q)
        mu_new = (kappa[:, None] * mu + x[t]) / (kappa + 1)[:, None]
        mu = np.concatenate((mu0[None, :], mu_new))
        kappa = np.concatenate(([kappa0], kappa + 1))
        dof = np.concatenate(([dof0], dof + 1))
        prec = np.concatenate((np.eye(d)[None, :, :], prec_new))
        logdet = np.concatenate(([0.0], logdet_new))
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


def robust_scores(normal: np.ndarray, anomal: np.ndarray, floor: str = "one") -> np.ndarray:
    """BARO's RobustScorer: per column, the largest ``(value - median) / IQR`` after the change,
    with median and IQR from before it. Higher means the metric rose further past its usual
    range; columns are (n, d)."""
    anomal = np.asarray(anomal, dtype=float)
    if len(anomal) == 0:
        return np.zeros(anomal.shape[1] if anomal.ndim == 2 else 0)
    median, scale = iqr_scale(normal, floor)
    return np.nanmax((anomal - median) / scale, axis=0)


def varies(x: np.ndarray) -> np.ndarray:
    """Columns not equal to their first row everywhere (the reference's ``drop_constant``)."""
    return (x != x[:1]).any(axis=0) if len(x) else np.zeros(x.shape[1], dtype=bool)


@dataclass(frozen=True)
class Ranked:
    name: str
    score: float


def rank(
    names: Sequence[str], normal: np.ndarray, anomal: np.ndarray, floor: str = "one"
) -> list[Ranked]:
    """Every metric that varies both before and after the change, highest score first.
    A metric constant on one side has no usable baseline or no change, and is left out."""
    normal, anomal = np.asarray(normal, dtype=float), np.asarray(anomal, dtype=float)
    keep = varies(normal) & varies(anomal)
    if not keep.any():
        return []
    scores = robust_scores(normal[:, keep], anomal[:, keep], floor)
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
