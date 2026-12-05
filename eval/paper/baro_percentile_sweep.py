"""BARO scorer percentile sweep over all nine RCAEval suites (service level, injection time given),
for a sensitivity figure and leave-one-suite-out selection of the percentile."""

import json
import sys
from pathlib import Path

from logpipe.anomaly import baro
from logpipe.eval.baro_bench import ROWS, metrics, window

T = Path(sys.argv[1])
STATS = ["median", *[f"q{p}" for p in range(55, 100, 5)], "max"]
out = {}
for ds in ["re1-ob", "re1-ss", "re1-tt", "re2-ob", "re2-ss", "re2-tt", "re3-ob", "re3-ss", "re3-tt"]:
    answers = {
        json.loads(l)["case_id"]: json.loads(l)["service"]
        for l in (T / f"{ds}.answers.jsonl").read_text().splitlines()
        if l.strip()
    }
    per = {s: [] for s in STATS}
    for case in sorted((T / ds / "cases").iterdir()):
        task = json.loads((case / "task.json").read_text())
        names, times, values = metrics(case)
        before, after = window(times, float(task["inject_time"]), ROWS)
        for s in STATS:
            svc = []
            for r in baro.rank(names, values[before], values[after], "one", s):
                m = r.name.split("_")[0].replace("-db", "")  # RCAEval's scoring.to_service
                if m not in svc:
                    svc.append(m)
            truth = answers[case.name]
            pos = svc.index(truth) + 1 if truth in svc else 99
            per[s].append(pos)
    out[ds] = {
        s: {
            "n": len(p),
            **{f"AC@{k}": sum(x <= k for x in p) / len(p) for k in (1, 3, 5)},
            "Avg@5": sum(sum(x <= k for x in p) / len(p) for k in range(1, 6)) / 5,
        }
        for s, p in per.items()
    }
    print(ds, {s: round(v["AC@1"], 2) for s, v in out[ds].items()}, flush=True)
Path(sys.argv[2]).write_text(json.dumps(out, indent=1))
