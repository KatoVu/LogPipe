"""Wilson intervals and paired McNemar tests behind Sect. 5.3-5.4 (service-level top-1 hits).

    python3 significance.py <logpipe-eval dir> <baro-metrics dir> <answers dir> > significance.json

Log RCA predictions rank services; BARO predictions rank `service_metric` indicators, mapped to the
service before the last `_`, as RCAEval's scorer does (its AC@1 per suite is reproduced exactly).
"""

import json
import math
import sys
from pathlib import Path

logs, baro, answers = map(Path, sys.argv[1:4])


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p, d = k / n, 1 + z * z / n
    c, h = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(c - h, 2), round(c + h, 2)


def mcnemar(a: dict, b: dict) -> dict:
    """Exact two-sided binomial test on the discordant pairs (normal approximation above 100)."""
    keys = a.keys() & b.keys()
    only_a, only_b = sum(a[k] and not b[k] for k in keys), sum(b[k] and not a[k] for k in keys)
    n = only_a + only_b
    if n == 0:
        p = 1.0
    elif n <= 100:
        p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(only_a, only_b) + 1)) / 2**n)
    else:
        p = math.erfc((abs(only_a - only_b) - 1) / math.sqrt(n) / math.sqrt(2))
    return {"cases": len(keys), "only_first": only_a, "only_second": only_b, "p": float(f"{p:.2g}")}


def truth(ds: str) -> dict:
    rows = [
        json.loads(line)
        for line in (answers / f"{ds}.answers.jsonl").read_text().splitlines()
        if line.strip()
    ]
    return {r["case_id"]: r["service"] for r in rows}


def hits(path: Path, ds: str, indicator: bool = False) -> dict:
    t, out = truth(ds), {}
    for line in path.read_text().splitlines():
        d = json.loads(line)
        top = (d.get("ranks") or [None])[0]
        if indicator and top:
            top = top.rsplit("_", 1)[0]
        out[f"{ds}/{d['case_id']}"] = top == t[d["case_id"]]
    return out


assert wilson(12, 30) == (0.25, 0.58) and wilson(27, 30) == (0.74, 0.97)
assert mcnemar({1: True, 2: False}, {1: True, 2: True})["only_second"] == 1

ob = "re3-ob"
rules = hits(logs / "rcaeval/preds.re3-ob.no_graph.jsonl", ob)
llm = hits(logs / "rcaeval-traces-gemini/preds.re3-ob.no_graph+llm.jsonl", ob)
calls = hits(logs / "rcaeval-traces/preds.re3-ob.full.jsonl", ob)
calls_llm = hits(logs / "rcaeval-traces-gemini/preds.re3-ob.full+llm.jsonl", ob)
out = {
    "wilson_95": {f"{k}/30": wilson(k, 30) for k in (12, 23, 26, 27, 28, 29, 30)},
    "re3-ob rules vs rules+LLM": mcnemar(rules, llm),
    "re3-ob rules vs rules+calls": mcnemar(rules, calls),
    "re3-ob rules+LLM vs calls+LLM": mcnemar(llm, calls_llm),
}
suites = [f"re{i}-{s}" for i in (1, 2, 3) for s in ("ob", "ss", "tt")]
pooled = {v: {} for v in ("baro", "baro-detect", "baro-median", "baro-q70")}
for v in pooled:
    for ds in suites:
        pooled[v] |= hits(baro / f"preds.{ds}.{v}.jsonl", ds, indicator=True)
for v in ("baro", "baro-detect", "baro-median"):
    out[f"735 cases {v} vs baro-q70"] = mcnemar(pooled[v], pooled["baro-q70"])
print(json.dumps(out, indent=1))
