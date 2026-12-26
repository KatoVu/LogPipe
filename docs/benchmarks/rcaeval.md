# RCAEval

[RCAEval](https://github.com/phamquiluan/RCAEval) (MIT) publishes 735 labelled failure cases
from real microservice testbeds (Online Boutique, Sock Shop, Train Ticket) and a scorer that
works with any method. It's the held-out test for logpipe's root-cause analysis: none of its
heuristics were tuned on these cases, except RE3-OB's, which the graph's call factor was set
against.

## What can be scored

The log RCA reads logs; [BARO](../architecture/metrics.md) reads metrics:

| Suite | Logs? | Log RCA | BARO (metrics) |
|---|---|---|---|
| RE1 (375 cases): cpu, mem, disk, delay, loss faults | no, metrics only | ✗ | ✓ |
| RE2 (270): cpu, mem, disk, delay, loss, socket faults | yes | ✓ but resource faults leave few log traces | ✓ |
| RE3 (90): code-level faults F1–F5 | OB and TT; not SS | ✓ the fair test | ✓ |

Only the **service level** is scored.

## How a case is answered

```mermaid
flowchart TD
    EX["rcaeval-agent export --dataset re3-ob<br/>blind task view: task.json + logs.csv per case,<br/>answers kept outside"] --> C[for each case]
    C --> SV[fresh memory-store server]
    SV --> PRE[send the logs before inject_time<br/>~10 min of normal traffic]
    PRE --> CAL[calibrate: draft templates,<br/>approve all, apply, train LogBERT]
    CAL --> POST[send the rest]
    POST --> SET["settle(): learner cycles until<br/>one creates no template"]
    SET --> V{--via}
    V -->|direct| RCA["ask the RCA:<br/>'what caused the failure around HH:MM:SS?'<br/>(+ --llm for routing and synthesis)"]
    V -->|mcp| AG["serve the case on localhost,<br/>mint an MCP key, run<br/>claude -p --mcp-config … with the<br/>task's time and candidate services"]
    RCA --> RK[ranks: services the LLM cited,<br/>then ranked candidates, anchor, evidence]
    AG --> RK2[ranks: the agent's JSON reply]
    RK & RK2 --> PR[preds.dataset.variant.jsonl]
    PR --> EV[rcaeval-agent evaluate<br/>AC@k, Avg@k, by fault]
```

- The question carries the injection time, the same signal RCAEval's classic methods get.
  `--no-anchor` asks "what caused the failure in the last 20 minutes?" instead.
- Each log row's `container_name` is the service and `pod_name` the host; both match RCAEval's
  candidate list.
- RCAEval isn't a dependency: it runs through `uvx --from 'RCAEval[core]'` (the `core` extra,
  because the base package doesn't declare everything it imports).

## Results: RE3-OB

30 cases, Online Boutique. Fault types: F1 9 cases, F2 3, F3/F4/F5 6 each. Root
cause services: `emailservice` 15, `adservice` 9, `cartservice` 3, `currencyservice` 3.

**Current code** (after `settle()`, 25 Nov – 5 Dec):

| setup | AC@1 | AC@3 | Avg@5 | mean time / case | mean cost / case |
|---|---|---|---|---|---|
| rules only | 0.40 | 0.40 | 0.56 | 52 s | — |
| rules + graph from traces | 0.77 | 0.80 | 0.85 | 67 s | — |
| error count (no LogPipe) | 0.10 | 0.70 | 0.59 | — | — |
| Gemini alone (no LogPipe, 22 Dec) | **1.00** | **1.00** | **1.00** | 15 s | web chat, ~7k prompt tokens, 1 call |
| rules + Gemini, 3 runs (25 Nov, 22 Dec ×2) | 0.84 (0.90, 0.80, 0.83) | 0.93 | 0.93 | 137 s | web chat, ~13k prompt tokens |
| rules + graph from traces + Gemini | 0.93 | **1.00** | 0.99 | 107 s | web chat, ~13k prompt tokens |
| Claude Code + MCP, raw tools (4 Dec) | **0.97** | 0.97 | 0.97 | 113 s | $0.19 (200k in / 1.5k out, 10 tool calls) |
| Claude Code + MCP, with `ask` (4 Dec) | 0.90 | 0.97 | 0.95 | 115 s | $0.17 (172k in / 1.5k out, 10 tool calls) |
| Claude Code + MCP, raw tools (5 Dec) | 0.87 | 0.87 | 0.88 | 71 s | $0.19 (187k in / 1.5k out, 10 tool calls) |

Claude Code (`claude-opus-5-5`, medium effort, only logpipe's tools) averages 0.91 over its
three runs, the synthesiser's level at about 15 times the input. Offered `ask`, it never called
it. The spread (0.87–0.97) is run-to-run variation on the same code; rules + Gemini varies as
much (0.80–0.90 over three runs, each gaining 12–15 cases on the rules and losing none).

*Error count* ranks the candidates by their lines matching
`error|exception|fail|fatal|panic|refused|timeout|timed out|warn` in the RCA's window
(`eval/paper/error_count_baseline.py`).
*Gemini alone* gets the same window in one prompt and nothing else from LogPipe
(`eval/paper/llm_alone.py`):
repeated lines collapsed per service, separately before and after the fault, ids and numbers
masked, at most 26,000 characters of lines (the web chat silently cuts a paste at about
32,000). Here that holds about two thirds of the window's distinct lines.

**Before `settle()`** (12 Nov, enriched with a fixed 3 learner cycles; don't compare with the
table above):

| setup | AC@1 | AC@3 | AC@5 | Avg@5 | Lift@5 | mean time / case | mean cost / case |
|---|---|---|---|---|---|---|---|
| rules only (`full`) | 0.40 | 0.40 | 1.00 | 0.56 | 0.32 | 65 s | — |
| rules, no LogBERT | 0.40 | 0.40 | 1.00 | 0.56 | 0.32 | 63 s | — |
| rules, no semantic | 0.40 | 0.40 | 1.00 | 0.56 | 0.32 | 63 s | — |
| **rules + Gemini** (`full+llm`) | **0.70** | **0.77** | 1.00 | **0.81** | 0.57 | 128 s | web chat |
| rules + Gemini, no LogBERT | 0.67 | 0.73 | 1.00 | 0.79 | 0.54 | 95 s | web chat |
| rules + Gemini, no semantic | 0.67 | 0.73 | 1.00 | 0.79 | 0.54 | 95 s | web chat |
| **Claude Code + MCP, with `ask`** | **0.87** | 0.87 | 0.90 | **0.88** | 0.64 | 122 s | $0.23 (235k in / 1.4k out tokens, 9 tool calls) |
| **Claude Code + MCP, raw tools** | **0.90** | 0.90 | 0.90 | **0.90** | 0.66 | 118 s | $0.22 (221k in / 1.4k out, 8.7 tool calls) |

Chance@5 is 0.24 for every setup. The Claude Code cost is the API-price figure Claude Code
reports. The runs used a Claude Code login, not an API key.

**Avg@5 by fault type** (12 Nov runs):

| setup | F1 | F2 | F3 | F4 | F5 |
|---|---|---|---|---|---|
| rules only | 0.51 | 0.20 | 0.67 | 0.67 | 0.60 |
| rules + Gemini | 0.78 | 0.93 | 0.73 | 0.73 | 0.97 |
| Claude Code + `ask` | 0.60 | 1.00 | 1.00 | 1.00 | 1.00 |
| Claude Code, raw | 0.67 | 1.00 | 1.00 | 1.00 | 1.00 |

## Results: RE3-TT

30 code faults (F1–F4) on Train Ticket, run 27 Nov on the current code; no setting was tuned
on them. Rules + graph from traces (`--traces`) + Gemini (web chat,
`--label-with-rules --llm llm:web:gemini`):

| AC@1 | AC@3 | AC@5 | Avg@5 | time / case | tokens in / out |
|---|---|---|---|---|---|
| **1.00** | 1.00 | 1.00 | **1.00** | 275 s | ~18k / 5.9k |

Every case is right first, with or without the graph, and so do the rules alone (1.00).

| baseline (no LogPipe) | AC@1 | AC@3 | AC@5 | Avg@5 |
|---|---|---|---|---|
| error count | 0.33 | 0.67 | 1.00 | 0.67 |
| Gemini alone (22 Dec) | 0.50 | 0.60 | 0.67 | 0.57 |

With 68 candidates and verbose Java logs, the collapsed window is about 112,000 characters, so
Gemini alone sees only about a quarter of its distinct lines.

## Results: RE2-OB and RE2-SS (logs)

90 resource and network faults per system (CPU, memory, disk, socket exhaustion, delay, packet
loss), run 26–27 Nov after `settle()`; nothing was tuned on them. MM-BARO is RCAEval's own
multi-source baseline, which ranks metric, log-count and trace series together
(`make eval-baro DATASET=re2-ob VARIANTS=mmbaro`), for reference.

| setup | RE2-OB AC@1 | AC@3 | AC@5 | Avg@5 | RE2-SS AC@1 | AC@3 | AC@5 | Avg@5 |
|---|---|---|---|---|---|---|---|---|
| rules only | 0.00 | 0.00 | 0.39 | 0.13 | 0.09 | 0.42 | 0.44 | 0.34 |
| rules + graph from traces | 0.01 | 0.01 | 0.39 | 0.14 | 0.09 | 0.42 | 0.44 | 0.34 |
| rules + Gemini | 0.04 | 0.14 | 0.41 | 0.20 | 0.16 | 0.43 | 0.50 | 0.37 |
| rules + graph + Gemini | 0.06 | 0.13 | 0.41 | 0.20 | 0.16 | 0.43 | 0.50 | 0.37 |
| error count (no LogPipe) | 0.00 | 0.23 | 0.41 | 0.26 | 0.00 | 0.23 | 0.66 | 0.31 |
| Gemini alone (no LogPipe, 23 Dec) | 0.19 | 0.31 | 0.40 | 0.31 | 0.03 | 0.19 | 0.40 | 0.18 |
| MM-BARO (metrics, logs, traces) | 0.17 | 0.88 | 0.97 | 0.76 | 0.07 | 0.96 | 0.98 | 0.76 |

Logs don't localise resource faults: a CPU hog or a full disk rarely logs anything that names
the faulty service. Only packet loss, which produces connection errors, gets Avg@5 0.63–0.84
with Gemini. Gemini mostly answers "insufficient evidence" instead of guessing. These faults
are answered from metrics (see [Metrics: BARO](#metrics-baro), q70 0.86 / 0.87).

```sh
make eval-rcaeval DATASET=re2-ob                                     # rules
make eval-rcaeval DATASET=re2-ob LLM=llm:web:gemini BROWSER=chromium # + Gemini
```

Gemini alone does little better: on RE2-OB 10 of its 17 right answers are packet-loss faults,
and on RE2-TT it gets AC@1 0.04 (Avg@5 0.18). RE2-TT's rules + Gemini run stopped at 10 of
90 cases and is not reported; its error-count baseline gets AC@1 0.01, Avg@5 0.10. Scores of every prediction
file (RCAEval's scorer) are in `eval/paper/rcaeval_scores/`. The prediction files and
transcripts are attached to the `v1.1-paper` release.

## Findings

1. **The rules alone find the area but not the service.** The answer is always in the top 5
   (AC@5 = 1.0) but first only 40 % of the time. The miss is systematic: `emailservice` is the
   root cause in 15 cases, and the rules never rank it first. They lead with its caller
   `checkoutservice` (9 times) or with `frontend` (6), whose errors are louder and come from more
   lines. The `adservice` cases (9) are all right. F2 (3 cases) is at chance level.
2. **An LLM on top of the ranking more than doubles AC@1** (0.40 → 0.84, mean of three runs),
   with the same evidence bundle: Gemini names `emailservice` first in 9 cases where the rules named its caller. It
   reads a checkout error that *says* the email call failed as pointing at the email service,
   which the anomaly × rarity × proximity score, counting lines per service, can't.
3. **But on a small system Gemini doesn't need the ranking.** Given the whole window,
   collapsed, in one ~7k-token prompt, it ranks the root cause first in all 30 RE3-OB cases: the
   faulty service restarts after the injection and then logs errors, and there are only a dozen
   services to look at (Gemini may also know Online Boutique, a popular demo). On Train Ticket
   the same prompt gets 0.50, where the rules get 1.00. The ranking earns its keep when the logs
   don't fit in one prompt.
4. **A strong agent reads far more for no gain.** Over three runs Claude Code averages 0.91,
   the synthesiser's level, reading ~190k tokens per case against the ~13k the synthesiser's
   five calls read. It reads the logs itself and writes its own SQL; in the current runs it never
   called `ask` (the 12 Nov run called it 8 times over 30 cases). The ranking matters for the
   cheap synthesiser, which can't search, more than for a capable agent.
5. **LogBERT and semantic search make no difference here.** Each case has only ~10 minutes of
   normal logs to train LogBERT on, and the question names a time but no service, so the
   LogBERT surprise and neighbour factors rarely apply.
6. **F1 is the hard type for everyone**, the only one where Claude Code stays below 0.7.
7. **The component graph doesn't help here** (run 2026-11-25, rules only). No link is learnable:
   the logs never name a callee. Even with the 11 true links entered by hand (`--true-links`)
   AC@1 stays 0.40, factor on or off: the lift applies to errors, warnings and new templates on a
   dependency, and the faulty `emailservice` logs none of those.
8. **A graph from traces does help** (`--traces`): rules only, AC@1 0.40 → 0.77 and Avg@5
   0.56 → 0.85. The lift comes from the calls on each link, not the links themselves: with the
   call factor off the score is unchanged. It fixes the 9 `emailservice` faults that stop its
   calls (F1, F2, F5) and 2 of 3 `currencyservice` faults; F3/F4 leave calls looking normal.
   With Gemini, AC@1 0.90 → 0.93 (within noise) at the same token count, because the graph
   reorders the evidence but isn't put in the prompt: in the prompt it cost ~2.2k tokens a case
   and scored 0.80.
   [Component graph results](results.md#component-graph).

!!! warning "Caveats"
    - The 12 Nov table predates `settle()` (`c615e33`): cases were enriched with a fixed 3
      learner cycles.
    - RCAEval cases hold about 10 minutes of logs before the fault, while the RCA reads 30
      minutes back and builds a 24 h baseline by default. The baseline is therefore empty in every
      RCAEval case: the rarity factor is 0.5 for every candidate (`no baseline` in each
      `reasoning`), and the ranking rests on anomaly, proximity and the graph factors. Fitting the
      window (`LOGPIPE_RCA_BEFORE_MINUTES` and the other `LOGPIPE_RCA_*` settings) hasn't been
      scored.
    - Web-chat Gemini picks its own model, so its runs aren't exactly reproducible; the recorded
      replies are. It was used signed out in its default "Auto" mode, which picks Helium or a
      lighter model per request and shows no version. It also cuts a paste at about 32,000 characters without saying so; logpipe's
      largest synthesiser prompt on these suites is 26,600, under that.
    - In the 12 Nov runs one `mcp-raw` case failed and counts as a miss; `mcp+ask`'s AC@5 of
      0.90 means 3 answers didn't include the right service at all. None of the 90 agent cases
      of 4–5 Dec failed.

## Metrics: BARO

`logpipe eval baro` (`make eval-baro DATASET=re1-ob`) answers each case from its `metrics.csv`
alone, the way RCAEval's `main.py` runs BARO: a 20-minute window around the injection, memory
in MB, the `_latency-50` columns dropped. No server, no log replay: seconds per suite, a few
minutes for `baro-online`.
The variants:

| variant | change point | scorer |
|---|---|---|
| `baro` | the injection time | max robust z (BARO as published) |
| `baro-median` | the injection time | median robust z after it |
| **`baro-q70`** | the injection time | **70th percentile** of the robust z after it (logpipe's default) |
| `baro-detect` | BOCPD on latency/error, as BARO's paper | max |
| `baro-online` | the **server's own watcher** (`MetricWatch`, default settings) checking every 30 s, opening, following and resolving warnings; scored on the causes of the first warning opened after the injection (else one still open at it), once the case's data is in | q70 |
| `baro-online-first` | the same warning's causes when it opened | q70 |
| `mmbaro` | multi-source BARO on metrics + log and trace time series (RE2/RE3) | max |
| `mmbaro-q70` | the same, with logpipe's score | q70 |

**Parity.** `baro` ranks the same top five as RCAEval's own `baro()` on every case: 375/375 on
RE1, 270/270 on RE2 and 90/90 on RE3.

AC@1 / Avg@5, service level, run 2026-12-03 (`baro-online` and `baro-online-first` rerun
2026-12-04 on 322ade5, where the watcher keeps looking while a warning is open):

| | RE1-OB | RE1-SS | RE1-TT | RE2-OB | RE2-SS | RE2-TT | RE3-OB | RE3-SS | RE3-TT |
|---|---|---|---|---|---|---|---|---|---|
| cases | 125 | 125 | 125 | 90 | 90 | 90 | 30 | 30 | 30 |
| `baro` (= reference) | 0.74 / 0.90 | 0.85 / 0.96 | 0.56 / 0.78 | 0.14 / 0.74 | 0.07 / 0.76 | 0.67 / 0.80 | 0.00 / 0.77 | 0.00 / 0.74 | 0.77 / 0.95 |
| `baro-detect` | 0.70 / 0.88 | 0.86 / 0.95 | 0.51 / 0.75 | 0.33 / 0.78 | 0.22 / 0.79 | 0.63 / 0.75 | 0.30 / 0.75 | 0.20 / 0.71 | 0.63 / 0.92 |
| `mmbaro` | — | — | — | 0.17 / 0.76 | 0.07 / 0.76 | 0.70 / 0.81 | 0.00 / 0.77 | 0.00 / 0.74 | 0.77 / 0.95 |
| `mmbaro-q70` (22 Dec) | — | — | — | 0.86 / 0.95 | 0.86 / 0.96 | 0.79 / 0.84 | 0.93 / 0.93 | 0.93 / 0.99 | 0.97 / 0.99 |
| `baro-median` | 0.86 / 0.93 | 0.91 / 0.98 | 0.67 / 0.85 | 0.83 / 0.93 | 0.86 / 0.97 | 0.79 / 0.86 | 0.47 / 0.53 | 0.70 / 0.89 | 0.50 / 0.64 |
| **`baro-q70`** | **0.82 / 0.92** | **0.90 / 0.98** | **0.66 / 0.84** | **0.86 / 0.93** | **0.87 / 0.97** | **0.79 / 0.84** | **0.93 / 0.93** | **0.93 / 0.99** | **0.97 / 0.99** |
| **`baro-online`** | 0.74 / 0.84 | 0.86 / 0.94 | 0.53 / 0.68 | 0.86 / 0.93 | 0.84 / 0.95 | 0.72 / 0.79 | 0.67 / 0.67 | 0.73 / 0.81 | 0.87 / 0.92 |
| `baro-online-first` | 0.74 / 0.84 | 0.88 / 0.94 | 0.47 / 0.65 | 0.61 / 0.88 | 0.64 / 0.91 | 0.76 / 0.80 | 0.40 / 0.53 | 0.50 / 0.74 | 0.77 / 0.85 |

AC@1 averaged over the nine suites: `baro` 0.42, `baro-median` 0.73, **`baro-q70` 0.86**,
`baro-online` 0.76. On the six RE2/RE3 suites, q70 lifts `mmbaro` from 0.28 to 0.89, the same as
`baro-q70` there (0.89): the gain is the score, not the extra inputs.

The watcher (`baro-online`) at the server's defaults (sensitivity 5, a change must hold 2
minutes):

| | RE1-OB | RE1-SS | RE1-TT | RE2-OB | RE2-SS | RE2-TT | RE3-OB | RE3-SS | RE3-TT |
|---|---|---|---|---|---|---|---|---|---|
| warning opened after the injection | 116 | 120 | 102 | 90 | 89 | 80 | 22 | 25 | 28 |
| a false alarm still open at the injection | 0 | 0 | 1 | 0 | 0 | 2 | 0 | 0 | 1 |
| cases with any false alarm before it | 8 | 0 | 3 | 1 | 3 | 13 | 0 | 0 | 5 |
| cases with a further warning after the first | 23 | 16 | 51 | 36 | 43 | 52 | 5 | 13 | 18 |
| nothing reported | 9 | 5 | 22 | 0 | 1 | 8 | 8 | 5 | 1 |

A warning opens a median 143 s after the injection (171 s on RE3-TT): the change must hold
`baro_min_minutes` (2) first.

### Findings

1. **BARO as published is reproduced exactly**: the same top five as RCAEval's code on all 735
   cases. RE2-TT is the one suite with results in the RCAEval paper (its Table 6): BARO's 0.67
   there is ours too. The best of its eight methods is multi-source BARO at 0.69. q70 gets
   0.79 from metrics alone.
2. **The scorer is the change that matters.** BARO's max picks the series with the single
   biggest spike after the change. On RE2 that's almost always `redis_diskio` (77 of 90 OB
   cases), a series that sits near zero, so one burst is a huge z. The median ignores the burst
   and was chosen first, on RE1; RE2 confirmed it (0.14 → 0.83, 0.07 → 0.86), but RE3 broke it.
   Code-level faults are intermittent: the root cause is abnormal for part of the time only, so
   its median barely moves, and RE3-TT fell to 0.50 against the max's 0.77. The 70th percentile
   (the level a series held for at least 30 % of the time after the change) catches both: a
   lasting or intermittent fault reaches it, a single spike doesn't. It was picked on all nine
   suites, so none is held out; anywhere from the 60th to the 80th percentile scores within
   0.02 of it on every suite, and the median (50th) is where RE3 falls off, so it isn't tuned to
   one point.
3. **Rank on 10 minutes either side of the change**, as BARO and RCAEval do, not the whole
   window. Some RE3 cases start with the previous experiment's fault still showing (carts at
   630 MB in its first four minutes, the same level the new fault reaches), and with that in the
   baseline the new fault looks normal; in production an hour-long window can hold an earlier
   incident the same way. Ranking on the whole window took the watcher's RE3-SS AC@1 to 0.43;
   this takes it to 0.73.
4. **Detecting the change costs some accuracy, mostly where faults barely move latency or
   errors.** The watcher ends within 0.05 of being told the injection time on RE1-SS, RE2-OB and
   RE2-SS, and stays 0.26 behind on RE3-OB, where code faults left 8 of 30 cases with no change
   to report. The ranking sharpens while the warning is open: `baro-online-first`, the causes
   when it opened two minutes in, is up to 0.27 lower than the same warning's final causes.
5. **False alarms are few at the server's defaults, except on Train Ticket.** RE2-TT opens one
   before the injection in 13 of 90 cases. Since 322ade5 the watcher keeps looking while a
   warning is open, leaving out the series it reports, so the fault gets a warning of its own in
   all but 2 of them (RE2-TT AC@1 0.71 → 0.72, RE3-TT 0.77 → 0.87). The price is more warnings:
   a further one after the first in up to 58 % of cases (RE2-TT), which the eval counts but
   doesn't score. A looser setting (sensitivity 3, 30 s hold) raised one before the
   injection in 70 of the 90 RE2-TT cases.

## Run it

```sh
make eval-rcaeval DATASET=re3-ob                                       # rules only
make eval-rcaeval DATASET=re3-ob LLM=llm:web:gemini BROWSER=chromium   # + Gemini
make eval-rcaeval DATASET=re3-ob VIA=mcp                               # Claude Code over /mcp
make eval-rcaeval DATASET=re3-ob VIA=mcp LIMIT=3 VARIANTS=mcp+ask      # a quick try
make eval-rcaeval DATASET=re3-ob FRESH=1                               # ignore the cache
```

The Gemini rows were run through Gemini's web chat, signed out: no account is needed. To set that up, see
[Web chat as the LLM](../getting-started/web-chat.md). Any `LLM=llm:<provider>` works instead.

The first run exports the dataset (downloads ~4 GB into `artifacts/eval/rcaeval/data`). Each
line of output is one answer, with a block progress bar:

```
re3-ob: 30 cases x 3 variants, 9 cached, 81 to run
[█░░░░░░░░░░░░░░░░░░░░░░░░░░░░░] 3/81  4m elapsed, eta 104m  re3-ob-0004 full+llm: emailservice, checkoutservice, frontend (68 s)
```

## Caching and transcripts

Everything is in `artifacts/eval/rcaeval/`:

| Path | What |
|---|---|
| `tasks/<dataset>/cases/*/` | the blind task view (`task.json`, `logs.csv`, …) |
| `tasks/<dataset>.answers.jsonl` | labels; never read by the bench |
| `preds.<dataset>.<variant>.jsonl` | one answer per case, scored by RCAEval |
| `llm-replies.<dataset>.json` | every LLM reply by prompt hash, reused on reruns |
| `transcripts/<dataset>.<variant>.reports.jsonl` | the full RCA report per case |
| `transcripts/<dataset>.<variant>+llm.llm.jsonl` | every prompt sent to the LLM, the reply or error, timing |
| `transcripts/<dataset>.mcp+ask/<case>.jsonl` | Claude Code's full stream: prompt, each tool call and result, final answer |

- An answered case is skipped on the next run; a failed one is retried and replaced.
- A saved LLM reply is reused for the same prompt, so variants that send identical prompts share
  one call.
- `FRESH=1` (`--fresh`) ignores saved answers and replies.
- Loading a case (replay + calibration, ~60–75 s) isn't cached.

## How the code is laid out

`logpipe/eval/rcaeval_bench.py`: `load_case` (replay + calibrate + settle), `answer_direct`,
`answer_mcp` (uvicorn on a free port, the server's job loop while the agent runs, an MCP key,
`claude -p --output-format stream-json`), `ranks`, `Transcript` (logs every LLM call), and the
cache (`load_preds` / `save_preds`, written atomically per case). Tests:
`tests/test_rcaeval_bench.py` (a hand-made case, ranking from LLM citations, resume/retry/fresh,
transcripts, reply reuse).
