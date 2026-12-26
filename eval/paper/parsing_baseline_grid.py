"""The parsing baseline (Drain with DeepParse's offline masks, DeepParse's own engine) tuned the
same way as LogPipe in parsing_tables.py (review 2.5): per system, choose (depth, sim) on one half
of the labelled lines, test on the other, both ways round.

    PYTHONPATH=. python eval/paper/parsing_baseline_grid.py <data root> <out.json>
"""

import json
import sys
from pathlib import Path

from deepparse.tools.fetch_loghub import DEFAULT_SYSTEMS

from logpipe.calibrate import DEFAULT_GRID, GroundTruth, _accuracy
from logpipe.enrich.llm import OfflineAdapter
from logpipe.enrich.validate import safe_masks
from logpipe.eval.datasets import fetch_loghub2k

root = fetch_loghub2k(root=Path(sys.argv[1]))
adapter, out = OfflineAdapter(), {}
tg, tp, dg, dp = [], [], [], []
for system in DEFAULT_SYSTEMS:
    lines, truth = GroundTruth.from_deepparse_dir(root / system)
    base = safe_masks(adapter.synth_masks(lines, 50))
    h = len(lines) // 2
    halves = {
        "A": (lines[:h], GroundTruth(truth.templates[:h], truth.cluster_ids[:h])),
        "B": (lines[h:], GroundTruth(truth.templates[h:], truth.cluster_ids[h:])),
    }
    grid = {
        (d, s): {k: _accuracy(ls, base, d, s, gt, deepparse_default=True)[:2] for k, (ls, gt) in halves.items()}
        for d, s in DEFAULT_GRID
    }
    out[system] = {f"{d},{s}": v for (d, s), v in grid.items()}
    for tr, te in (("A", "B"), ("B", "A")):
        best = max(grid, key=lambda c: grid[c][tr])
        tg.append(grid[best][te][0]); tp.append(grid[best][te][1])
        dg.append(grid[(5, 0.4)][te][0]); dp.append(grid[(5, 0.4)][te][1])
    print(system, flush=True)
mean = lambda xs: round(sum(xs) / len(xs), 3)
out["summary"] = {"split_half_tuned": [mean(tg), mean(tp)], "default_same_halves": [mean(dg), mean(dp)]}
print(out["summary"])
Path(sys.argv[2]).write_text(json.dumps(out, indent=1))
