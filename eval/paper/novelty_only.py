"""Novelty-only baseline (review 2.2): flag a window only when its share of unseen templates is over
the threshold; LogBERT's sequence score never fires. Same saved models, splits and validation
tuning as rescore.py, so only the decision rule changes.

    PYTHONPATH=. python eval/paper/novelty_only.py <old runs/logpipe-eval> <out_dir> bgl|hdfs|iot
"""

import sys
from pathlib import Path

from logpipe.anomaly import scorer as sc
from logpipe.eval import iot_eval, logbert_eval


def novelty_only(scorer, normal, abnormal, *, use_novelty=True, use_distance=(False,)):
    # miss_ratio 1.0 can never be exceeded, so only the novelty reason is left
    grid = [0.0, 0.05, 0.1, 0.2, 0.3] if use_novelty else [float("inf")]
    best = None
    for nov in grid:
        t = sc.Thresholds(1.0, nov, False)
        m = sc.evaluate(scorer, normal, abnormal, t)
        if best is None or m.f1 > best[1].f1:
            best = (t, m)
    return best


logbert_eval.tune_thresholds = iot_eval.tune_thresholds = novelty_only
# rescore.py compares against the old rows; those differ by design here, so skip its assert
src = Path(__file__).with_name("rescore.py").read_text().replace(
    "assert not differ,", "pass  # novelty-only differs by design:"
)
sys.argv = [sys.argv[0], *sys.argv[1:]]
exec(compile(src, "rescore.py", "exec"), {"__name__": "__main__"})
