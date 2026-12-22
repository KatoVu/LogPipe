# Reproducing the SCI-2027 paper

*LogPipe: Online Log Template Learning, Anomaly Detection and Evidence-Grounded Root Cause
Analysis with Validated LLM Proposals.* This folder holds the scripts and scored results behind
each table. The raw prediction files and the LLM / agent transcripts (about 150 MB) are attached
to the GitHub release `v1.0-paper` as `logpipe-paper-runs.tar.gz`.

Run Python scripts from the repository root with `PYTHONPATH=.`, using the project's
virtual environment (`uv run`). Scores use RCAEval's own scorer
(`uvx --from 'RCAEval[core]' rcaeval-agent evaluate`).

All runs used a 4-core Intel i5-8250U laptop without a GPU, in November and early December 2026.

| Paper | What | Command | Result here |
|---|---|---|---|
| Table 2 | summary: rows taken from Tables 3–6 | — | — |
| Table 3 | parsing on Loghub-2k, 14 systems, IoT fleet excluded, DeepParse offline masks | `logpipe eval parsing --no-tune --llm offline` (default GA/PA, coverage); `python eval/paper/parsing_grid.py <data> parsing_grid.json` then `python eval/paper/parsing_tables.py` (split-half, oracle, leave-one-system-out) | `parsing_grid.json` |
| Alias result | 28 labelled template pairs | `make eval-alias` | — |
| Table 4 | LogBERT on BGL and HDFS (seeds 1234, 1, 2), IoT fleet (seeds 1234, 1–4) | `make eval-bgl eval-hdfs eval-iot` (seed 1234); `python eval/paper/seeds.py <out> <seed> [bgl hdfs iot]`; `python eval/paper/rescore.py <runs> <runs>/paper-2026-12-20 bgl\|hdfs\|iot` (adds LogBERT's own handling of unseen keys, from the saved models); `python eval/paper/seeds_summary.py <runs>` | `seeds_summary.json` |
| Table 5 | log RCA on RE3-OB, RE3-TT, RE2-OB, RE2-SS | `make eval-rcaeval DATASET=<ds>` (rules), `… LLM=llm:web:gemini` (+LLM), `… VIA=mcp` (agent), `--traces` for +calls; `eval/paper/score_logs_rca.sh` | `rcaeval_scores/rcaeval*.json` |
| Table 5, MM-BARO row | RCAEval's multi-source BARO | `make eval-baro DATASET=<ds> VARIANTS=mmbaro` | `rcaeval_scores/<ds>.mmbaro.json` |
| Table 6 | BARO max (reference), detect, median, q70, online watcher, all 735 cases | `make eval-baro DATASET=<ds>` for the nine suites | `rcaeval_scores/<ds>.<variant>.json` |
| Fig. 3, leave-one-suite-out | percentile sweep | `python eval/paper/baro_percentile_sweep.py <tasks> baro_percentile_sweep.json`; `python eval/paper/baro_loso.py`; `uv run --with matplotlib python eval/paper/figures/baro_sweep.py` | `baro_percentile_sweep.json` |
| Sect. 5.3–5.4 | Wilson intervals, McNemar tests | `python3 eval/paper/significance.py <eval dir> <baro preds dir> <answers dir>` | `significance.json` |
| Fig. 1, Fig. 2 | architecture; one line through the parser | `tectonic eval/paper/figures/arch.tex`, `… parse.tex` | — |

Notes:

- `eval/baseline.json` is the nightly gate's own baseline (`--no-tune`, smaller IoT setting). Its
  parsing mean is the same 14-system mean as Table 3. It used to show `"systems": 15` because
  the `MacroAvg` row was counted; that row does not change the mean.
- In RCAEval each case holds only about 10 minutes of logs before the fault, all inside the
  RCA window, so the 24-hour baseline is empty and the rarity factor is 0.5 for every
  candidate (`no baseline` in every `reasoning`).
- The Gemini rows went through a signed-in web chat (`llm:web:gemini`), which cannot run
  unattended and does not expose the model version. The replies are in the transcripts.
