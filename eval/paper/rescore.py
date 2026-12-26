"""Score the detection benchmarks again with the LogBERT models already trained for the paper, so a
new scoring variant needs no retraining. Fails if a row the old run has comes out different.

    PYTHONPATH=. python eval/paper/rescore.py <old runs/logpipe-eval> <out_dir> bgl|hdfs|iot
"""

import json
import sys
from pathlib import Path

from logpipe.anomaly.logbert import TrainConfig
from logpipe.anomaly.logbert.trainer import TrainResult
from logpipe.anomaly.scorer import LogBERTScorer
from logpipe.enrich.llm import get_adapter
from logpipe.eval import iot_eval, logbert_eval
from logpipe.eval.datasets import load_bgl, load_hdfs

old_root, out, name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
runs = {"1234": old_root / "paper-2026-12-04"} | {
    p.name.split("-")[1]: p for p in sorted((old_root / "paper-2026-12-05").glob("seed-*"))
}
sessions = {
    "bgl": lambda: load_bgl(max_lines=1_000_000),
    "hdfs": lambda: load_hdfs(n_normal=20_000, n_abnormal=2_000),
    "iot": lambda: None,
}[name]()


def saved(run: Path, history: list):
    def train(_encoded, _valid, config, *_args, **_kwargs) -> TrainResult:
        s = LogBERTScorer.load(run / "model")
        assert s.model.config == config, "the saved model has another shape"
        return TrainResult(model=s.model, center=s.center, radius=s.radius, history=history)

    return train


for seed, root in runs.items():
    run = root / name
    if not (run / "results.json").exists():
        continue
    old = json.loads((run / "results.json").read_text())
    module = iot_eval if name == "iot" else logbert_eval
    module.train_logbert = saved(run, old["train"]["history"])
    cfg = TrainConfig(epochs=30, threads=3, seed=int(seed))
    dest = out / f"seed-{seed}" / name
    if name == "iot":
        new = iot_eval.run_iot_eval(
            get_adapter("offline"), iot_eval.IoTEvalConfig(train=cfg), out_dir=dest
        )
        before = {k: v["test"] for k, v in old["variants"].items()}
        after = {k: v["test"] for k, v in new["variants"].items()}
    else:
        extra = {"num_candidates": 15} if name == "bgl" else {}
        new = logbert_eval.run_logbert_eval(
            sessions,
            get_adapter("offline"),
            logbert_eval.LogBERTEvalConfig(train=cfg, **extra),
            out_dir=dest,
        )
        before, after = (
            {(r["unknown_mode"], r["novelty"]): r["test"] for r in d["results"]} for d in (old, new)
        )
    differ = {
        k: (v["F1"], after[k]["F1"])
        for k, v in before.items()
        if any(v[m] != after[k][m] for m in ("TP", "FP", "TN", "FN"))
    }
    assert not differ, f"{name} seed {seed}: old and new F1 differ: {differ}"
    print(f"{name} seed {seed}: {len(before)} old rows reproduced", flush=True)
