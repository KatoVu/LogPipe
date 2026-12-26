"""Detection with a chronological split (review 2.2): train on the earliest normal sessions,
tune on the next, test on the latest; abnormal sessions split by time too. Otherwise the same
settings as seeds.py.

    PYTHONPATH=. python eval/paper/chrono.py <out_dir> <seed> [bgl hdfs]
"""

import sys
from pathlib import Path

from logpipe.anomaly.logbert import TrainConfig
from logpipe.enrich.llm import get_adapter
from logpipe.eval.datasets import load_bgl, load_hdfs
from logpipe.eval.logbert_eval import LogBERTEvalConfig, run_logbert_eval

out, seed, which = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3:] or ["bgl", "hdfs"]
train = TrainConfig(epochs=30, threads=3, seed=seed)
for name in which:
    if name == "hdfs":
        sessions = load_hdfs(n_normal=20_000, n_abnormal=2_000)
        cfg = LogBERTEvalConfig(train=train, chronological=True)
    else:
        sessions = load_bgl(max_lines=1_000_000)
        cfg = LogBERTEvalConfig(train=train, num_candidates=15, chronological=True)
    run_logbert_eval(sessions, get_adapter("offline"), cfg, out_dir=out / name)
