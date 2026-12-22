"""Same-input RCA baseline without the ranking or an LLM (review 2.5): rank the candidate services
by how many error-like lines they log in the engine's window, [anchor - 30 min, anchor + 2 min],
with the injection time as the anchor. Ties go to the service with more lines overall.

    python eval/paper/error_count_baseline.py <tasks dir> <dataset> > preds.<dataset>.errcount.jsonl
"""

import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

ERROR = re.compile(r"error|exception|fail|fatal|panic|refused|timeout|timed out|warn", re.I)
csv.field_size_limit(sys.maxsize)


def rank(case: Path) -> list[str]:
    task = json.loads((case / "task.json").read_text())
    t0 = task["inject_time"]
    lo, hi = (t0 - 30 * 60) * 10**9, (t0 + 2 * 60) * 10**9
    cands = task["candidate_services"]
    errors, lines = Counter(), Counter()
    with (case / "logs.csv").open(encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            if not lo <= int(row["timestamp"]) <= hi or row["container_name"] not in cands:
                continue
            lines[row["container_name"]] += 1
            if ERROR.search(row["message"] or ""):
                errors[row["container_name"]] += 1
    return sorted(cands, key=lambda s: (-errors[s], -lines[s], s))


if __name__ == "__main__":
    tasks, ds = Path(sys.argv[1]), sys.argv[2]
    for case in sorted((tasks / ds / "cases").iterdir()):
        print(json.dumps({"case_id": case.name, "ranks": rank(case), "model": "errcount"}), flush=True)
