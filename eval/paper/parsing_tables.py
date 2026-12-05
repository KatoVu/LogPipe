"""Table 2 numbers from parsing_grid.json: default, oracle, leave-one-system-out and split-half tuned GA/PA."""

import json
from pathlib import Path

g = json.loads((Path(__file__).parent / "parsing_grid.json").read_text())
S, mean = list(g), lambda xs: sum(xs) / len(xs)
cfgs = list(g[S[0]]["grid"])
ga = lambda s, c, k="full": g[s]["grid"][c][k][0]
pa = lambda s, c, k="full": g[s]["grid"][c][k][1]
print(
    "baseline GA/PA",
    round(mean([g[s]["baseline"][0] for s in S]), 3),
    round(mean([g[s]["baseline"][1] for s in S]), 3),
)
print(
    "default  GA/PA",
    round(mean([ga(s, "5,0.4") for s in S]), 3),
    round(mean([pa(s, "5,0.4") for s in S]), 3),
)
print("oracle   GA   ", round(mean([max(ga(s, c) for c in cfgs) for s in S]), 3))
loso = [ga(s, max(cfgs, key=lambda c: mean([ga(t, c) for t in S if t != s]))) for s in S]
print("LOSO     GA   ", round(mean(loso), 3))
tg, tp, dg, dp = [], [], [], []
for s in S:
    for tr, te in (("A", "B"), ("B", "A")):
        best = max(cfgs, key=lambda c: (ga(s, c, tr), pa(s, c, tr)))
        tg.append(ga(s, best, te))
        tp.append(pa(s, best, te))
        dg.append(ga(s, "5,0.4", te))
        dp.append(pa(s, "5,0.4", te))
print(
    "split-half tuned GA/PA",
    round(mean(tg), 3),
    round(mean(tp), 3),
    "| untuned on same halves",
    round(mean(dg), 3),
    round(mean(dp), 3),
)
