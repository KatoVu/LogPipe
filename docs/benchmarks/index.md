# Benchmarks

Each stage has its own benchmark, so a regression points at the component that caused it.

| Benchmark | Measures | Data | Command |
|---|---|---|---|
| **Parsing** | grouping / parsing accuracy (GA / PA), holdout coverage | Loghub-2k, 14 systems + the IoT fleet | `make eval-parsing` |
| **Alias** | wrong and missed merges of reworded templates | 28 hand-labelled template pairs | `make eval-alias` |
| **IoT end to end** | P / R / F1 of alerts, resolve lag, PENDING left, LLM calls | synthetic fleet with a firmware rollout and injected anomalies | `make eval-iot` |
| **LogBERT** | F1 per unknown-template mode, novelty on/off | HDFS, BGL (CPU-sized subsets) | `make eval-hdfs`, `make eval-bgl` |
| **RCA, synthetic** | evidence recall, answer correctness, ablations | 15 injected faults + 2 controls (+2) on a generated web shop | `logpipe eval rca` |
| **RCA, RCAEval** | AC@1/3/5, Avg@5 by fault type | real microservice testbeds (RCAEval RE2/RE3) | `make eval-rcaeval` |
| **Throughput** | lines/s one server sustains, CPU, RSS, latency | IoT fleet replayed at rising rates | `logpipe eval throughput` |

## How they're run

```mermaid
flowchart LR
    D[make data<br/>Loghub-2k, HDFS, BGL] --> E[make eval]
    E --> P[parsing.json] & A[alias.json] & I[iot/] & H[hdfs/ bgl/]
    P & A & I & H --> R[make eval-report<br/>REPORT.md]
    R --> G{make eval-gate<br/>vs eval/baseline.json}
    G -->|GA −0.02, IoT F1 −0.05,<br/>or any false merge| FAIL[CI fails]
```

- Everything in CI runs with `LLM_BACKEND=offline`: deterministic, no paid calls. The nightly
  workflow runs reduced parsing, alias and IoT evals and the gate ([CI](../ci.md)).
- LLM evals record replies (`--record`) so a run can be replayed and re-scored without the
  model (`--replay`, `tests/test_rca_replay.py`).
- RCAEval runs cache every answer and LLM reply and keep full transcripts
  ([RCAEval](rcaeval.md#caching-and-transcripts)).

## Headline numbers

| | Result | vs |
|---|---|---|
| Parsing GA (macro over 14) | **0.804** default, **0.900** tuned per system on held-out halves | Drain + DeepParse masks 0.804 |
| Alias false merges (offline rules) | **0** / 28 | always-yes LLM: 2, token similarity: 10 |
| IoT fleet F1 (full, 5 seeds) | **0.53 ± 0.03** | no fleet suppression 0.32, LogBERT's own handling 0.24 |
| BGL F1 (LogBERT + novelty, 3 seeds) | **0.97 ± 0.01** | LogBERT's own handling 0.90 |
| HDFS F1 (LogBERT + novelty, 3 seeds) | **0.85 ± 0.05** | LogBERT's own handling 0.81 |
| RCA synthetic, top lead correct | **0.95** (18/19) | evidence recall 1.0 vs naive 0.73 |
| RCAEval RE3-OB AC@1, rules + graph from traces + Gemini | **0.93** | rules 0.40, rules + Gemini 0.90, Claude Code + MCP 0.91 (3 runs) |
| RCAEval, metrics (BARO q70), mean AC@1 over 9 suites | **0.86** | BARO as published 0.42; watcher finding the change 0.76 |
| Hot-path parse latency | p50 **60 µs**, p99 126 µs | — |
| One server, memory store | **5k** lines/s sustained, ~7.6k peak, one core | — |

Full tables and caveats: [Results](results.md) · [RCAEval](rcaeval.md) · [Throughput](../benchmark.md)
