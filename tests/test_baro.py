import math

import numpy as np
import pytest
from numpy.linalg import inv
from scipy import stats

from logpipe.anomaly.baro import bocpd, change_points, detect, minmax, rank, robust_scores


def reference_bocpd(x, lam=50):
    """BARO's online_changepoint_detection + MultivariateT, in probability space."""
    n, d = x.shape
    mu, kappa, dof, scale = np.zeros((1, d)), np.array([1.0]), np.array([d + 1.0]), np.eye(d)[None]
    r = np.zeros((n + 1, n + 1))
    r[0, 0] = 1
    maxes = np.zeros(n + 1)
    for t, xt in enumerate(x):
        nu = dof - d + 1
        expanded = kappa * nu / (kappa + 1)
        pred = np.array(
            [
                stats.multivariate_t.pdf(xt, loc=mu[i], shape=inv(expanded[i] * scale[i]), df=nu[i])  # pyright: ignore[reportArgumentType]
                for i in range(t + 1)
            ]
        )
        h = 1 / lam
        r[1 : t + 2, t + 1] = r[: t + 1, t] * pred * (1 - h)
        r[0, t + 1] = np.sum(r[: t + 1, t] * pred * h)
        r[:, t + 1] /= r[:, t + 1].sum()
        c = xt - mu
        scale = np.concatenate(
            [
                np.eye(d)[None],
                inv(
                    inv(scale)
                    + (kappa / (kappa + 1))[:, None, None] * np.einsum("ri,rj->rij", c, c)
                ),
            ]
        )
        mu = np.concatenate([np.zeros((1, d)), (kappa[:, None] * mu + xt) / (kappa + 1)[:, None]])
        dof = np.concatenate([[d + 1.0], dof + 1])
        kappa = np.concatenate([[1.0], kappa + 1])
        maxes[t + 1] = r[:, t + 1].argmax()
    return maxes


def shifted(n=120, at=70, d=3, seed=0, by=0.6):
    rng = np.random.default_rng(seed)
    x = rng.normal(0.3, 0.03, (n, d))
    x[at:, 0] += by
    return x


def test_bocpd_matches_the_reference():
    x = minmax(shifted(n=80, at=50))
    np.testing.assert_array_equal(bocpd(x), reference_bocpd(x))


def test_detects_a_level_shift_where_it_starts():
    changes = detect(shifted(n=200, at=120, d=4))
    assert changes
    best = max(changes, key=lambda c: c.jump)
    assert abs(best.at - 120) <= 2


def test_no_change_in_stationary_noise_finds_no_big_jump():
    rng = np.random.default_rng(3)
    x = rng.normal(0, 1, (200, 3))
    assert all(c.jump < 60 for c in detect(x))


def test_change_points_reads_jumps():
    assert change_points([0, 1, 2, 3, 1, 2, 3, 4, 0]) == [(4, 2), (8, 4)]


def test_robust_scores_match_sklearn_robust_scaler():
    rng = np.random.default_rng(1)
    normal, anomal = rng.normal(5, 2, (60, 3)), rng.normal(5, 2, (60, 3))
    normal[:, 2] = 7  # zero IQR: scale 1, as RobustScaler does
    anomal[10, 1] = 50
    med = np.median(normal, axis=0)
    iqr = np.percentile(normal, 75, axis=0) - np.percentile(normal, 25, axis=0)
    iqr[2] = 1
    np.testing.assert_allclose(robust_scores(normal, anomal), ((anomal - med) / iqr).max(axis=0))


def test_q70_blames_an_intermittent_fault_over_a_spike_and_a_drift():
    rng = np.random.default_rng(3)
    normal, anomal = rng.normal(10, 1, (100, 3)), rng.normal(10, 1, (100, 3))
    anomal[np.arange(100) % 5 < 2, 0] += 6  # fails 40 % of the time: the median barely moves
    anomal[50, 1] = 60  # one spike: the max's pick
    anomal[:, 2] += np.linspace(0, 5, 100)  # slow creep
    names = ["svc_err", "noisy_lat", "cache_mem"]
    assert rank(names, normal, anomal)[0].name == "noisy_lat"
    assert rank(names, normal, anomal, stat="median")[0].name == "cache_mem"
    assert rank(names, normal, anomal, stat="q70")[0].name == "svc_err"


def test_spread_floor_uses_the_past_variation():
    normal = np.array([[0.0], [0.0], [0.0], [0.0], [10.0]])  # IQR 0, std 4
    assert robust_scores(normal, np.array([[8.0]]), "spread")[0] == pytest.approx(2.0)
    assert robust_scores(normal, np.array([[8.0]]), "one")[0] == pytest.approx(8.0)


def test_rank_puts_the_changed_metric_first_and_drops_constant_ones():
    rng = np.random.default_rng(2)
    normal = rng.normal(10, 1, (100, 3))
    anomal = rng.normal(10, 1, (100, 3))
    anomal[:, 1] += 8
    normal[:, 2] = anomal[:, 2] = 4
    ranked = rank(["a_cpu", "b_cpu", "c_mem"], normal, anomal)
    assert [r.name for r in ranked] == ["b_cpu", "a_cpu"]
    assert ranked[0].score > 5 > ranked[1].score
    assert not math.isnan(ranked[0].score)
