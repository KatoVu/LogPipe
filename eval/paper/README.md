# Reproducing the SCI-2027 paper

*LogPipe: Drift-Tolerant Log Anomaly Detection and Root Cause Analysis from Logs and Metrics.*
This folder holds the scripts and scored results behind
each table. The raw prediction files and the LLM / agent transcripts are attached
to the GitHub release `v1.1-paper` as `logpipe-paper-runs.tar.gz`.

Run Python scripts from the repository root with `PYTHONPATH=.`, using the project's
virtual environment (`uv run`). Scores use RCAEval's own scorer
(`uvx --from 'RCAEval[core]' rcaeval-agent evaluate`).

All runs used a 4-core Intel i5-8250U laptop without a GPU, in November and December 2026.

`review/` holds the scores and predictions of the runs added on 22-23 December. `v1.0-paper` is the
earlier version of the paper (old title, old table numbers) and lacks those runs.

| Paper | What | Command | Result here |
|---|---|---|---|
| Table 2 | parsing on Loghub-2k, 14 systems, IoT fleet excluded, DeepParse offline masks | `logpipe eval parsing --no-tune --llm offline` (default GA/PA, coverage); `python eval/paper/parsing_grid.py <data> parsing_grid.json` then `python eval/paper/parsing_tables.py` (split-half, oracle, leave-one-system-out) | `parsing_grid.json` |
| Table 2, Drain rows tuned | the baseline tuned the same way | `python eval/paper/parsing_baseline_grid.py <data> <out.json>` | `parsing_baseline_grid.json` |
| Alias result | 28 labelled template pairs; the 6 undecided ones asked to Gemini | `make eval-alias`; `python eval/paper/alias_gemini.py` | `alias_gemini.jsonl` |
| Table 3 | LogBERT on BGL and HDFS (seeds 1234, 1, 2), IoT fleet (seeds 1234, 1–4) | `make eval-bgl eval-hdfs eval-iot` (seed 1234); `python eval/paper/seeds.py <out> <seed> [bgl hdfs iot]`; `python eval/paper/rescore.py <runs> <runs>/paper-2026-12-20 bgl\|hdfs\|iot` (adds LogBERT's own handling of unseen keys, from the saved models); `python eval/paper/seeds_summary.py <runs>` | `seeds_summary.json` |
| Table 3, novelty only | no LogBERT score | `python eval/paper/novelty_only.py <runs> <out> bgl\|hdfs\|iot` | `novelty_only.json` |
| Sect. 5.2, chronological split | BGL and HDFS, seeds 1234, 1, 2 | `python eval/paper/chrono.py <out> <seed> [bgl hdfs]` | `review/chrono.json` |
| Sect. 5.1, Gemini as the learner; Sect. 5.2, spreading fault | IoT fleet | IoT benchmark with `llm:web:gemini`; `python eval/paper/fleet_incident.py <out> [seed]` | `review/iot_runs.json` |
| Table 4 | log RCA on RE3-OB, RE3-TT, RE2-OB, RE2-SS, RE2-TT (its +LLM run was not completed) | `make eval-rcaeval DATASET=<ds>` (rules), `… LLM=llm:web:gemini` (+LLM), `--traces` for +calls; `eval/paper/score_logs_rca.sh` | `rcaeval_scores/rcaeval*.json` |
| Table 4, Rules+LLM on RE3-OB | mean of three runs | same command, three output folders | `review/score.re3-ob.rules+llm.rep{1,2,3}.json` |
| Table 4, Error count | error-like lines per service | `python eval/paper/error_count_baseline.py <tasks> <ds>` | `review/score.<ds>.errcount.json` |
| Table 4, LLM alone | the log window in one Gemini prompt | `python eval/paper/llm_alone.py <tasks> <ds> <out.jsonl>` | `review/{preds,score}.<ds>.llm-alone.*` |
| Table 4, MM-BARO row | RCAEval's multi-source BARO | `make eval-baro DATASET=<ds> VARIANTS=mmbaro` | `rcaeval_scores/<ds>.mmbaro.json` |
| Sect. 5.3, citation check | 45 hypotheses of one RE3-OB run, judged by Claude | — | `review/cite_check.json` |
| Sect. 5.4, MM-BARO with q = 70 | six RE2 and RE3 suites | `make eval-baro DATASET=<ds> VARIANTS=mmbaro-q70` | `review/score.<ds>.mmbaro-q70.json` |
| Table 5 | BARO max (reference), detect, median, q70, online watcher, all 735 cases | `make eval-baro DATASET=<ds>` for the nine suites | `rcaeval_scores/<ds>.<variant>.json` |
| Fig. 2, leave-one-suite-out | percentile sweep | `python eval/paper/baro_percentile_sweep.py <tasks> baro_percentile_sweep.json`; `python eval/paper/baro_loso.py`; `uv run --with matplotlib python eval/paper/figures/baro_sweep.py` | `baro_percentile_sweep.json` |
| Sect. 5.3–5.4 | Wilson intervals, McNemar tests | `python3 eval/paper/significance.py <eval dir> <baro preds dir> <answers dir>` | `significance.json` |
| Fig. 1 | architecture | `tectonic eval/paper/figures/arch.tex` | — |

Notes:

- `eval/baseline.json` is the nightly gate's own baseline (`--no-tune`, smaller IoT setting). Its
  parsing mean is the same 14-system mean as Table 2. It used to show `"systems": 15` because
  the `MacroAvg` row was counted; that row does not change the mean.
- In RCAEval each case holds only about 10 minutes of logs before the fault, all inside the
  RCA window, so the 24-hour baseline is empty and the rarity factor is 0.5 for every
  candidate (`no baseline` in every `reasoning`).
- The Gemini rows went through Gemini's web chat (`llm:web:gemini`), signed out: no account is
  needed. It does not show the model version, so a rerun may differ. The replies are in the
  transcripts, except LLM alone on RE3-OB and RE3-TT (60 cases): there only the parsed ranking and
  reasoning were kept, in `review/preds.re3-*.llm-alone.jsonl`.
- In the LLM rows, the services cited by the LLM's hypotheses rank first and the rules' ranking
  fills the remaining places, also when the answer is "insufficient evidence" (`ranks()` in
  `logpipe/eval/rcaeval_bench.py`).
- LLM alone gets at most 26,000 characters of log lines, because the web chat cuts a paste at
  about 32,000. On Train Ticket that is about a quarter of the distinct lines.
