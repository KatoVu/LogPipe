"""Leave-one-suite-out choice of the BARO scorer percentile (Sect. 5.4), from baro_percentile_sweep.json."""

import json
from pathlib import Path

d = json.loads((Path(__file__).parent / "baro_percentile_sweep.json").read_text())
S, mean = list(d), lambda xs: sum(xs) / len(xs)
stats = list(d[S[0]])
print("mean AC@1 per percentile:", {s: round(mean([d[x][s]["AC@1"] for x in S]), 3) for s in stats})
picks = {x: max(stats, key=lambda s: mean([d[y][s]["AC@1"] for y in S if y != x])) for x in S}
print("LOSO picks:", picks, "mean AC@1:", round(mean([d[x][picks[x]]["AC@1"] for x in S]), 3))
r1 = [x for x in S if x.startswith("re1")]
rest = [x for x in S if x not in r1]
b = max(stats, key=lambda s: mean([d[y][s]["AC@1"] for y in r1]))
print(
    f"chosen on RE1 only: {b} -> RE2/RE3 {mean([d[y][b]['AC@1'] for y in rest]):.3f}; q70 -> {mean([d[y]['q70']['AC@1'] for y in rest]):.3f}"
)
