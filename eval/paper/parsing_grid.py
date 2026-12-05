"""Drain grid on Loghub-2k with offline masks: GA/PA per (depth, sim) on the full 2k lines and on each half.
Lets us report default, oracle-tuned, leave-one-system-out and split-half tuned GA without test-label tuning."""

import json
import sys
from pathlib import Path

from deepparse.tools.fetch_loghub import DEFAULT_SYSTEMS

from logpipe.calibrate import DEFAULT_GRID, GroundTruth, _accuracy, with_predefined_masks
from logpipe.enrich.llm import OfflineAdapter
from logpipe.enrich.validate import safe_masks
from logpipe.eval.datasets import fetch_loghub2k

root = fetch_loghub2k(root=Path(sys.argv[1]))
adapter, out = OfflineAdapter(), {}
for system in DEFAULT_SYSTEMS:
    lines, truth = GroundTruth.from_deepparse_dir(root / system)
    base = safe_masks(adapter.synth_masks(lines, 50))
    masks = with_predefined_masks(base)
    h = len(lines) // 2
    halves = {
        "A": (lines[:h], GroundTruth(truth.templates[:h], truth.cluster_ids[:h])),
        "B": (lines[h:], GroundTruth(truth.templates[h:], truth.cluster_ids[h:])),
    }
    grid = {}
    for d, s in DEFAULT_GRID:
        row = {"full": _accuracy(lines, masks, d, s, truth)[:2]}
        for k, (ls, gt) in halves.items():
            row[k] = _accuracy(ls, masks, d, s, gt)[:2]
        grid[f"{d},{s}"] = row
    out[system] = {
        "grid": grid,
        "baseline": _accuracy(lines, base, 5, 0.4, truth, deepparse_default=True)[:2],
        "gold_templates": len(set(truth.cluster_ids)),
    }
    print(system, grid["5,0.4"]["full"], out[system]["baseline"], flush=True)
Path(sys.argv[2]).write_text(json.dumps(out, indent=1))
