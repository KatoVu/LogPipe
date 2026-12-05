"""Repeat the detection benchmarks with other LogBERT training seeds (same data, same settings as
`logpipe eval logbert|iot --llm offline --epochs 30 --threads 3`). The 2026-12-04 runs used the
default training seed 1234; this adds the others so the paper can report mean and spread.

Run from the LogPipe worktree with PYTHONPATH=. :
    python seeds.py <out_dir> <seed> [bgl hdfs iot]
"""

import sys
from dataclasses import replace
from pathlib import Path

from logpipe.anomaly.logbert import TrainConfig
from logpipe.enrich.llm import get_adapter
from logpipe.eval.datasets import load_bgl, load_hdfs
from logpipe.eval.iot_eval import IoTEvalConfig, run_iot_eval
from logpipe.eval.logbert_eval import LogBERTEvalConfig, run_logbert_eval

out, seed, which = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3:] or ["bgl", "hdfs", "iot"]
train = TrainConfig(epochs=30, threads=3, seed=seed)
for name in which:
    if name == "iot":
        cfg = IoTEvalConfig(train=replace(train, patience=6))
        run_iot_eval(get_adapter("offline"), cfg, out_dir=out / "iot")
    elif name == "hdfs":
        sessions = load_hdfs(n_normal=20_000, n_abnormal=2_000)
        run_logbert_eval(
            sessions, get_adapter("offline"), LogBERTEvalConfig(train=train), out_dir=out / "hdfs"
        )
    elif name == "bgl":
        cfg = LogBERTEvalConfig(train=train, num_candidates=15)
        run_logbert_eval(
            load_bgl(max_lines=1_000_000), get_adapter("offline"), cfg, out_dir=out / "bgl"
        )
