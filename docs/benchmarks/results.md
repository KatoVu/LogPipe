# Results

Component benchmarks rerun on 4–5 Dec 2026 on commit 3806bfd (`make eval` settings, offline LLM,
a 4-core i5-8250U laptop); detection repeated over LogBERT training seeds. Older single runs
(12 Nov) are superseded. The nightly gate's committed baseline (`eval/baseline.json`, reduced
settings) is at the end.

## Parsing: Loghub-2k

GA = grouping accuracy, PA = parsing accuracy (DeepParse's metrics). *DeepParse* is Drain with
DeepParse's offline masks; *logpipe* adds its own masks and bucket keys, Drain depth 5 and
similarity 0.4. *Split-half tuned* picks depth and similarity per system on one half of its
labelled lines and scores the other half (both ways, averaged), so it never sees the labels it
is scored on. Holdout coverage needs no labels: the share of the newest 20 % of lines a registry
mined from the older 80 % resolves without going PENDING.

| system | GA DeepParse | GA logpipe | GA split-half tuned | PA DeepParse | PA logpipe | holdout coverage |
|---|---|---|---|---|---|---|
| Apache | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| BGL | 0.964 | 0.964 | 0.962 | 0.958 | 0.961 | 0.490 |
| HDFS | 0.998 | 0.998 | 0.998 | 0.647 | 0.647 | 0.993 |
| HPC | 0.887 | 0.887 | 0.905 | 0.906 | 0.898 | 0.630 |
| Hadoop | 0.986 | 0.986 | 0.988 | 0.380 | 0.380 | 1.000 |
| HealthApp | 1.000 | 1.000 | 1.000 | 0.873 | 0.991 | 0.948 |
| Linux | 0.178 | 0.178 | 0.863 | 0.344 | 0.344 | 0.710 |
| Mac | 0.800 | 0.800 | 0.816 | 0.575 | 0.522 | 0.900 |
| OpenSSH | 0.488 | 0.488 | 0.877 | 0.706 | 0.706 | 0.998 |
| OpenStack | 0.979 | 0.979 | 0.978 | 0.432 | 0.432 | 1.000 |
| Proxifier | 0.025 | 0.025 | 0.265 | 0.015 | 0.015 | 0.932 |
| Spark | 1.000 | 1.000 | 1.000 | 0.899 | 0.899 | 1.000 |
| Thunderbird | 0.958 | 0.958 | 0.957 | 0.920 | 0.809 | 0.998 |
| Zookeeper | 0.989 | 0.989 | 0.988 | 0.989 | 0.989 | 0.995 |
| **macro** | **0.804** | **0.804** | **0.900** | **0.689** | **0.685** | **0.899** |

Other settings (macro GA): one depth/similarity pair chosen on the other 13 systems 0.823; tuned
on the scored labels themselves 0.909 (an upper bound only). Default parameters on the same
halves as split-half: 0.827, so per-system tuning adds 0.07.

**Reading it.** With default parameters logpipe's parser matches DeepParse; its extra masks are
neutral on Loghub. Tuning per system pays on Linux (0.18 → 0.86) and OpenSSH (0.49 → 0.88), and
one setting for all systems doesn't (0.823), which is why `calibrate --tune` tunes on each
deployment's own labelled sample. Proxifier stays unparsed.

Sources: `artifacts/eval/paper-2026-12-04/parsing.json` (`logpipe eval parsing --no-tune`), the
depth × similarity grid on split halves in the SCI-2027 paper's data folder. The earlier table here
(macro 0.669 / 0.703, run before the Loghub normalisation fix) did not reproduce.

## Alias decisions

28 hand-labelled pairs of templates: same event (should link) or opposite states (must not).

| decider | precision | recall | false merges | missed merges |
|---|---|---|---|---|
| **rules_offline** (shipping default) | **1.0** | 0.6 | **0** | 4 |
| rules + an always-yes LLM | 0.833 | 1.0 | 2 | 0 |
| token similarity only | 0.5 | 1.0 | 10 | 0 |

A missed merge leaves two ids that a person can link later; a false merge erases the
distinction anomaly detection depends on. Hence the asymmetric default.

## IoT fleet, end to end

Synthetic fleet (`logpipe gen-iot`) with a firmware rollout that changes formats mid-test and
injected anomalies of five kinds. 54,618 test events. Same fleet (seed 7) every run; F1 over five
LogBERT training seeds (1234, 1–4):

| variant | F1 mean ± s.d. | range | FP reasons | PENDING at end | LLM calls |
|---|---|---|---|---|---|
| **full** | **0.534 ± 0.031** | 0.485–0.561 | sequence 308–863, novelty 435 | 0 | 13 |
| no fleet suppression | 0.322 ± 0.003 | 0.318–0.325 | sequence 308–863, novelty 2,879 | 0 | 13 |
| LogBERT's own handling of unknowns | 0.239 ± 0.004 | 0.231–0.242 | sequence 2,792–2,880 | 0 | 13 |
| mask unknowns | 0.261 ± 0.011 | 0.248–0.276 | sequence only | 0 | 13 |
| no enrichment | 0.322 ± 0.003 | 0.318–0.325 | sequence 308–863, novelty 2,879 | 4,975 | 0 |

Recall by anomaly kind (full, every seed): new event **1.0**, reorder 0.73, missing 0.65, stuck
0.54–0.60, burst 0.25. Resolve lag p50 258 s. Parse latency on an otherwise idle laptop: p50
60 µs, p99 126 µs.

**Reading it.** Each component pays for itself: without online learning, 4,975 lines stay
PENDING and every firmware-2 event is "novel"; without fleet suppression, the rollout floods
novelty alerts. The two give exactly the same alerts, since both make every new-firmware event
novel. LogBERT's own handling takes
the rollout's new normal events for anomalies, and masking unknowns loses most real anomalies. Only LogBERT's
sequence false positives move with the seed; the seed used alone before (1234) was the worst of
five. Bursts are the weak spot, plausibly because a burst of *familiar* events changes rates
more than order.

Sources: `artifacts/eval/paper-2026-12-20/seed-*/iot/`: the models of 4–5 December scored again by
`eval/paper/rescore.py`, which adds the LogBERT row and reproduces the others exactly.

## LogBERT: HDFS and BGL

Thresholds tuned on a validation split. F1 on the test split, mean ± s.d. over three LogBERT
training seeds (1234, 1, 2), 30 epochs with early stopping.

| unknowns | novelty | BGL F1 | HDFS F1 |
|---|---|---|---|
| unk | on | **0.974 ± 0.008** | **0.851 ± 0.045** |
| original (LogBERT's own) | off | 0.900 ± 0.014 | 0.806 ± 0.048 |
| unk | off | 0.883 ± 0.010 | 0.730 ± 0.055 |
| mask | off | 0.383 ± 0.008 | 0.729 ± 0.054 |
| drop | off | 0.396 ± 0.003 | 0.671 ± 0.060 |

`original` is the rule of LogBERT's released code, applied to our trained models: an unseen key is
masked and scored like any other, and a masked one nearly always counts as a miss. In the other modes
unseen keys are never scored. With novelty on, every mode scores the same. BGL: 1,146 train / 1,425 normal
+ 578 abnormal test sequences, vocab 148; unknown templates are 69 % of an abnormal test sequence
and none of a normal one. HDFS: 8,000 train / 10,000 normal + 1,001 abnormal test sessions, vocab
20; unknown templates are 2 % of an abnormal session. The oracle protocol (thresholds tuned on
the test set, as LogBERT's paper does) differs by at most 0.011.

**Reading it.** On BGL most anomalies contain templates never seen in training, which is
why LogBERT's own handling already reaches 0.90; the novelty signal adds 0.06–0.09 with every seed
(0.97), and replacing unseen keys with `[MASK]` hides them (0.38). On HDFS novelty adds 0.04–0.05 to
LogBERT's own handling with every seed, while the seed alone moves HDFS F1 by up to 0.09: compare runs of the
same seed, or averages.

Sources: `artifacts/eval/paper-2026-12-20/seed-{1234,1,2}/{bgl,hdfs}/` (rescored, as above).

## RCA on injected faults (synthetic)

`logpipe eval rca`: a web shop's normal traffic for 2 h, then 15 fault modes
(SIGTERM, OOM, segfault, disk full, DB port blocked, pool exhausted, gateway timeout, DNS, TLS
expired, config reload, dependency 503, GC thrash, lock contention, clock skew, API hang) plus
a bad host, a cross-service trace hop and 2 no-fault controls, 19 in all. Each asks an on-call
question.

| variant | evidence recall | answer correct |
|---|---|---|
| naive (last 200 lines) | 0.733 | — |
| **full, rules only** | **1.0** | **0.947** (18/19) |
| full + Gemini (subset re-run) | 1.0 | `trace_hop` and `bad_host` both correct |

The one rules-only miss is `trace_hop` (the cause is a Postgres line linked by request id); the
LLM's typed `trace` move fixes it. **Caveat:** the heuristics were tuned on these scenarios, so
this is a fit, not a held-out score. That's why the RCAEval results below matter.

## RCA on RCAEval (real testbeds)

[Full page →](rcaeval.md). RE3-OB, 30 code-level faults on Online Boutique, all on code after
`settle()`:

| setup | AC@1 | AC@3 | Avg@5 | cost per case |
|---|---|---|---|---|
| rules only | 0.40 | 0.40 | 0.56 | — |
| rules + graph from traces (26 Nov) | 0.77 | 0.80 | 0.85 | — |
| rules + Gemini (web), 3 runs (25 Nov, 22 Dec ×2) | 0.84 (0.80–0.90) | 0.93 | 0.93 | ~13k prompt tokens |
| rules + graph from traces + Gemini (26 Nov) | 0.93 | **1.00** | 0.99 | ~13k prompt tokens |
| Gemini alone, no LogPipe (22 Dec) | **1.00** | **1.00** | **1.00** | ~7k prompt tokens |
| Claude Code over MCP, 3 runs (4–5 Dec) | 0.91 (0.87–0.97) | 0.93 | 0.94 | ~190k input tokens, $0.19, 10 tool calls |

The three Claude Code runs (`claude-opus-5-5`, medium effort, only logpipe's tools) scored 0.97,
0.90 and 0.87; one was also offered `ask` and never called it. The agent matches the synthesiser
at about 15 times its input. The older table (12 Nov: Gemini 0.70, Claude Code 0.87–0.90)
predates `settle()`.

**Held out**: RE3-TT, 30 code faults on Train Ticket, run 27 Nov, nothing tuned on it. Rules +
graph from traces + Gemini: AC@1 1.00, AC@3 1.00, AC@5 1.00, Avg@5 1.00; Gemini alone: AC@1 0.50
([details](rcaeval.md#results-re3-tt)). On the small shop the LLM alone suffices; on Train
Ticket's 68 services the logs don't fit in one prompt and the ranking is what finds the cause.

## Root cause from metrics: BARO on RCAEval

[Full page →](rcaeval.md#metrics-baro). AC@1, service level, metrics only:

| | RE1-OB | RE1-SS | RE1-TT | RE2-OB | RE2-SS | RE2-TT | RE3-OB | RE3-SS | RE3-TT |
|---|---|---|---|---|---|---|---|---|---|
| BARO (reference code, injection time given) | 0.74 | 0.85 | 0.56 | 0.14 | 0.07 | 0.67 | 0.00 | 0.00 | 0.77 |
| logpipe's scorer (injection time given) | **0.82** | **0.90** | **0.66** | **0.86** | **0.87** | **0.79** | **0.93** | **0.93** | **0.97** |
| logpipe server, detecting the change itself | 0.74 | 0.86 | 0.53 | **0.86** | 0.84 | 0.72 | 0.67 | 0.73 | 0.87 |

Averaged over the nine suites: 0.42 for BARO as published, 0.86 for logpipe's scorer, 0.76 for
the server finding the change on its own (rerun 4 Dec after 322ade5: the watcher keeps looking
while a warning is open).

## Component graph

`logpipe eval graph`, run 2026-11-25 ([how it works](../architecture/graph.md)). The shop with
`--topology` traffic (nginx logs its upstream, the API its connection pool), three faults
injected, 16 templates. Truth: nginx → shop-api → postgres.

**Links learned**

| labeller | precision | recall | LLM calls | prompt tokens | labelling time |
|---|---|---|---|---|---|
| rules (a template names a known service) | 1.0 | 1.0 | 0 | 0 | < 1 ms |
| Gemini (web chat, one call per stream) | 1.0 | 1.0 | 3 | ~1.9k | 54 s |

**Dependency questions**: "what breaks if X fails?" and "what does X depend on?" for each of
the 3 services (6 questions), set F1 against the true answer:

| | F1 |
|---|---|
| Ask without the graph | 0.33 (it can't answer; right only where the answer is "nothing") |
| Gemini alone, reading the last 200 lines | 0.44 |
| **Ask with the graph** (no LLM at question time) | **1.0** |

**RCA, synthetic** (`logpipe eval rca --topology`, 19 faults, rules only): graph on, off, or in
the bundle without the ranking factor all score evidence recall 1.0 and answer 0.947 (18/19), so
no regression, and no room: the miss (`trace_hop`) is an info-level Postgres line. With the
graph it moves from unranked to second lead, behind the shop-api error it explains.

**Cost**

| | |
|---|---|
| graph query (upstream + downstream, depth 6) | p50 0.003 ms in memory (Neo4j, since dropped, was 3–4 ms) |
| RCA prompt, graph slice | ~120 tokens (2 links), ~480 (15 links, Online Boutique) |
| per line at ingest | nothing: labels are per template |

**RCA on RE3-OB** (`logpipe eval rcaeval`, 30 cases, rules only):

| graph | links learned (of 11) | AC@1 | AC@3 | Avg@5 |
|---|---|---|---|---|
| off | — | 0.40 | 0.40 | 0.56 |
| learned from the logs (rules) | 0 | 0.40 | 0.40 | 0.56 |
| learned from the logs (Gemini, 1 case: 6 calls, ~2.2k tokens, 70 s) | 0 | — | — | — |
| true links entered by hand (`--true-links`), factor on | 11 | 0.40 | 0.40 | 0.56 |
| true links, factor off (in the bundle only) | 11 | 0.40 | 0.40 | 0.56 |

Online Boutique's services never name the one they call ("payment went through", "request
started"), so neither labeller finds a link; Gemini proposes none rather than guessing. Its
topology is in the traces, not the logs. With the true links entered by hand, the factor
reorders lower ranks in 15 cases but never changes the top answer: the root cause is
`emailservice` in 15 cases, and its lines during these faults are its usual info lines, not an
error, a warning or a new template, so there's nothing on it to lift.

**Links from traces** (`--traces`: the case's `traces.csv` fed through the same code as
`POST /v1/traces`). Each span whose parent belongs to another service is one call. RCA reads the
calls on each link in the window against the 10 minutes before. A link whose calls fell by
half, ≥ 20 % failed or doubled in time is broken, and its callee goes above its caller
(`LOGPIPE_RCA_CALL_WEIGHT`, 0.1).

A failing caller (≥ 20 % of the calls *to* it fail) that stops calling something altogether
never reached it, so that link lifts nothing.

| graph (rules only, 30 cases) | AC@1 | AC@3 | AC@5 | Avg@5 |
|---|---|---|---|---|
| off | 0.40 | 0.40 | 1.00 | 0.56 |
| from traces, factor off (in the bundle only) | 0.40 | 0.40 | 1.00 | 0.56 |
| **from traces, factor on** | **0.77** | **0.80** | 1.00 | **0.85** |

| fault | right first, factor off → on |
|---|---|
| emailservice F1, F2, F5 | 0/9 → 9/9: checkout's calls to email fall from ~160 to ~4 |
| emailservice F3, F4 | 0/6 → 0/6: calls keep flowing at the usual rate and time, nothing to see |
| currencyservice F1 | 0/3 → 2/3: frontend's calls to checkout all fail; checkout still calls currency (385 → 100) but never reaches payment and email (→ 0) |
| adservice, cartservice | 12/12 → 12/12 |

**The same with Gemini** (web chat, `--llm llm:web:gemini --label-with-rules`, 30 cases; per
case, from the recorded prompts: tokens ≈ characters / 4):

| graph | AC@1 | AC@3 | AC@5 | Avg@5 | tokens in / out | LLM time |
|---|---|---|---|---|---|---|
| off | 0.90 | 0.93 | 1.00 | 0.95 | 13.1k / 4.3k | 69 s |
| from traces, also in the prompt (first try) | 0.80 | 0.97 | 1.00 | 0.93 | 15.6k / 4.3k | 82 s |
| **from traces, ranking only** (now) | **0.93** | **1.00** | 1.00 | **0.99** | 13.0k / 4.6k | 38 s |

In the prompt, the graph slice cost ~2.2k tokens a case and Gemini sometimes followed a link to
the wrong service (`redis` above `cartservice` in 0007, from a link learned from the logs). Now
the graph only reorders the evidence, as without an LLM, and the prompt is the no-graph one's
size. The 3-case gain over no graph is within run-to-run noise: web Gemini picks its own model,
and an earlier no-graph run (12 Nov, older code, above) scored 0.70.

**Dependency questions on Online Boutique** (`--ob-questions re3-ob-0001`; 20 questions on
the 10 services the traces and the task share; truth is the 11 known links):

| | links found (precision / recall) | question F1 |
|---|---|---|
| Ask without the graph | — | 0.40 |
| Ask with the graph from logs | 0 links | 0.40 |
| **Ask with the graph from traces** | 1.0 / 0.64 | **0.83** |
| Gemini alone, last 200 lines | — | 0.86 |

The traces miss cart, shipping and ad, which send no spans of their own, so questions about
them come back short. Gemini alone likely knows Online Boutique: it's a public demo, so 0.86
is an upper bound, not a fair baseline.

**Caveats.** The shop is small and names its backends plainly, so the rule baseline is already
perfect there. On RE3-OB nothing is learnable from logs, but traces give the links and the
calls on them. Dependency questions and RCA improve; with Gemini the gain is small and within noise. The
call factor's thresholds and the failing-caller rule were set while looking at these 30 cases,
so treat 0.77 as an optimistic fit; the held-out sets are [above](#rca-on-rcaeval-real-testbeds). The LLM-only baseline's prompt carries
wall-clock timestamps, so it can't be replayed; it was recorded once.

## Nightly gate baseline

`eval/baseline.json`: reduced settings (`--no-tune`; IoT with 3 epochs, 3 devices, 2 h) so CI
fits in minutes. Not comparable with the full-run numbers above.

| check | baseline | tolerance |
|---|---|---|
| parsing mean GA (15 systems incl. IoT) | 0.8037 | −0.02 |
| alias false merges (offline) | 0 | hard limit |
| IoT F1 | 0.5147 | −0.05 |
