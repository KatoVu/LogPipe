"""Detection F1 per LogBERT training seed, and mean / sample sd, from the results.json files of
`paper-2026-12-20/seed-*`: the models of 2026-12-04 (seed 1234) and 2026-12-05 (seeds 1..4) scored
again by `rescore.py`, which adds LogBERT's own handling of unseen keys and reproduces the rest.

    python3 seeds_summary.py <runs/logpipe-eval> > seeds_summary.json
"""

import json
import statistics as st
import sys
from pathlib import Path

root = Path(sys.argv[1])
seeds = ("1234", "1", "2", "3", "4")
runs = {x: root / "paper-2026-12-20" / f"seed-{x}" for x in seeds}
LOGBERT = {
    ("unk", True): "unseen kept + novelty",
    ("unk", False): "unseen kept, no novelty",
    ("original", False): "original LogBERT",
    ("original", True): "original LogBERT + novelty",
    ("mask", False): "unseen masked",
    ("drop", False): "unseen dropped",
    ("mask", True): "unseen masked + novelty",
    ("drop", True): "unseen dropped + novelty",
}

table: dict = {}
for seed, d in runs.items():
    for ds in ("bgl", "hdfs"):
        f = d / ds / "results.json"
        if f.exists():
            for r in json.loads(f.read_text())["results"]:
                row = LOGBERT.get((r["unknown_mode"], r["novelty"]))
                if row:
                    table.setdefault(f"{ds}: {row}", {})[seed] = r["test"]["F1"]
    f = d / "iot" / "results.json"
    if f.exists():
        res = json.loads(f.read_text())
        for name, v in res["variants"].items():
            table.setdefault(f"iot: {name}", {})[seed] = v["test"]["F1"]
            if name == "full":
                table.setdefault("iot: full novelty FP", {})[seed] = v["test"][
                    "false_positive_reasons"
                ].get("novelty")
                table.setdefault("iot: full sequence FP", {})[seed] = v["test"][
                    "false_positive_reasons"
                ].get("sequence")

out = {}
for k, by_seed in table.items():
    xs = [x for x in by_seed.values() if x is not None]
    out[k] = {
        "by_seed": by_seed,
        "n": len(xs),
        "mean": round(st.mean(xs), 4),
        "sd": round(st.stdev(xs), 4) if len(xs) > 1 else None,
        "min": min(xs),
        "max": max(xs),
    }
print(json.dumps(out, indent=1))
