"""Fig. 2: BARO scorer percentile vs service-level AC@1 on RCAEval (data/baro_percentile_sweep.json)."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("pdf")
import matplotlib.pyplot as plt

here = Path(__file__).resolve().parent
d = json.loads((here.parent / "baro_percentile_sweep.json").read_text())
stats = list(next(iter(d.values())))
x = [50 if s == "median" else 100 if s == "max" else int(s[1:]) for s in stats]
fam = {"RE1 (resource, metrics only)": "re1", "RE2 (resource)": "re2", "RE3 (code-level)": "re3"}
# grayscale-safe: three lightness levels, distinct line styles and markers
colors = ["#1f3b73", "#d9822b", "#3a9e86"]
markers = ["o", "s", "^"]
styles = ["-", "--", "-."]
plt.rcParams.update(
    {
        "font.size": 8,
        "font.family": "serif",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "pdf.fonttype": 42,
    }
)
fig, ax = plt.subplots(figsize=(4.6, 2.1))
ax.axvspan(60, 80, color="#efefef", zorder=0)
ax.axvline(70, color="#666666", lw=0.8, ls=":", zorder=1)
for (name, pre), c, m, ls, dy in zip(fam.items(), colors, markers, styles, (0, 5, -5)):
    suites = [k for k in d if k.startswith(pre)]
    y = [sum(d[k][s]["AC@1"] for k in suites) / len(suites) for s in stats]
    ax.plot(
        x, y, color=c, lw=1.5, ls=ls, marker=m, ms=4, mfc="white", mew=1.1, label=name, zorder=3
    )
    ax.annotate(
        name.split(" (")[0],
        (x[-1], y[-1]),
        xytext=(5, dy),
        textcoords="offset points",
        va="center",
        fontsize=7,
        color="#191919",
    )
allm = [sum(d[k][s]["AC@1"] for k in d) / len(d) for s in stats]
ax.plot(x, allm, color="#191919", lw=1.0, ls=":", label="mean of nine suites", zorder=2)
ax.set_xticks(x, ["50\n(median)" if v == 50 else "100\n(max)" if v == 100 else str(v) for v in x])
ax.set_xlabel("percentile $q$ of the robust z-score after the change (evenly spaced)")
ax.set_ylabel("AC@1 (service level)")
ax.set_ylim(0, 1.0)
ax.set_xlim(48, 106)
ax.grid(axis="y", color="#dddddd", lw=0.5)
ax.text(71, 0.03, "$q_{70}$ (default)", ha="left", fontsize=7, color="#666666")
ax.legend(loc="lower left", frameon=False, fontsize=7)
fig.tight_layout(pad=0.3)
fig.savefig(here / "baro_sweep.pdf")
