# RCAEval

[RCAEval](https://github.com/phamquiluan/RCAEval) (MIT) publishes 735 labelled failure cases
from real microservice testbeds (Online Boutique, Sock Shop, Train Ticket) and a scorer that
works with any method. It's the held-out test for logpipe's root-cause analysis: none of its
heuristics were tuned on these cases.

## What can be scored

The log RCA reads logs; [BARO](../architecture/metrics.md) reads metrics:

| Suite | Logs? | Log RCA | BARO (metrics) |
|---|---|---|---|
| RE1 (375 cases): cpu, mem, disk, delay, loss faults | no, metrics only | ✗ | ✓ |
| RE2 (270): cpu, mem, disk, delay, loss, socket faults | yes | ✓ but resource faults leave few log traces | ✓ |
| RE3 (90): code-level faults F1–F5 | OB and TT; not SS | ✓ the fair test | ✓ but code faults barely move metrics |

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

30 cases, Online Boutique, run 2026-11-12. Fault types: F1 9 cases, F2 3, F3/F4/F5 6 each. Root
cause services: `emailservice` 15, `adservice` 9, `cartservice` 3, `currencyservice` 3.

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

**Avg@5 by fault type:**

| setup | F1 | F2 | F3 | F4 | F5 |
|---|---|---|---|---|---|
| rules only | 0.51 | 0.20 | 0.67 | 0.67 | 0.60 |
| rules + Gemini | 0.78 | 0.93 | 0.73 | 0.73 | 0.97 |
| Claude Code + `ask` | 0.60 | 1.00 | 1.00 | 1.00 | 1.00 |
| Claude Code, raw | 0.67 | 1.00 | 1.00 | 1.00 | 1.00 |

## Findings

1. **The rules alone find the area but not the service.** The answer is always in the top 5
   (AC@5 = 1.0) but first only 40 % of the time. The miss is systematic: `emailservice` is the
   root cause in 15 cases, and the rules never rank it first. They lead with its caller
   `checkoutservice` (9 times) or with `frontend` (6), whose errors are louder and come from more
   lines. The `adservice` cases (9) are all right. F2 (3 cases) is at chance level.
2. **An LLM on top of the ranking nearly doubles AC@1** (0.40 → 0.70), with the same evidence
   bundle: Gemini names `emailservice` first in 9 cases where the rules named its caller. It
   reads a checkout error that *says* the email call failed as pointing at the email service,
   which the anomaly × rarity × proximity score, counting lines per service, can't.
3. **A strong agent with raw tools does best** (0.90), reading ~220k tokens per case against
   the ~6k-token evidence bundle the synthesizer gets. It reads the logs itself, writes its own SQL, and rarely used `ask` (8 calls over
   30 cases). On this set `ask` didn't change its accuracy; its value is cheaper context, which a
   harder or larger system may need more.
4. **LogBERT and semantic search make no difference here.** Each case has only ~10 minutes of
   normal logs to train LogBERT on, and the question names a time but no service, so the
   LogBERT surprise and neighbour factors rarely apply.
5. **F1 is the hard type for everyone**, the only one where Claude Code stays below 0.7.
6. **The component graph doesn't help here** (run 2026-11-25, rules only). No link is learnable:
   the logs never name a callee. Even with the 11 true links entered by hand (`--true-links`)
   AC@1 stays 0.40, factor on or off: the lift applies to errors, warnings and new templates on a
   dependency, and the faulty `emailservice` logs none of those.
7. **A graph from traces does help** (`--traces`, rules only): AC@1 0.40 → 0.70, Avg@5 0.56 →
   0.83. The lift comes from the calls on each link, not the links themselves: with the call
   factor off the score is unchanged. It fixes the 9 `emailservice` faults that stop its calls
   (F1, F2, F5); F3/F4 leave calls looking normal, and in the `currencyservice` faults every
   callee of checkout loses calls at once, so currency only reaches 3rd.
   With Gemini it doesn't help: 0.90 without the graph, 0.80 with it, and the gap is within
   run-to-run noise. The LLM reads the same faults from the error lines, and the lift sometimes
   ranks a callee (redis) above the caller that broke (cart).
   [Component graph results](results.md#component-graph).

!!! warning "Caveats"
    - Every run above predates `settle()` (`c615e33`): cases were enriched with a fixed 3 learner
      cycles. Rerun with `FRESH=1` for numbers on the current code.
    - RCAEval cases hold about 10 minutes of logs before the fault, while the RCA reads 30
      minutes back and builds a 24 h baseline by default. Fitting the window
      (`LOGPIPE_RCA_BEFORE_MINUTES` and the other `LOGPIPE_RCA_*` settings) hasn't been scored.
    - Web-chat Gemini picks its own model, so its runs aren't exactly reproducible; the recorded
      replies are.
    - One `mcp-raw` case failed and counts as a miss; `mcp+ask`'s AC@5 of 0.90 means 3 answers
      didn't include the right service at all.

## Metrics: BARO

`logpipe eval baro` (`make eval-baro DATASET=re1-ob`) answers each case from its `metrics.csv`
alone, the way RCAEval's `main.py` runs BARO: a 20-minute window around the injection, memory
in MB, the `_latency-50` columns dropped. No server, no log replay, a few seconds per suite.
The variants:

| variant | change point | scorer |
|---|---|---|
| `baro` | the injection time | max robust z (BARO as published) |
| `baro-median` | the injection time | **median** robust z after it (logpipe's default) |
| `baro-detect` | BOCPD on latency/error, as BARO's paper | max |
| `baro-online` | the **server's own path**: series fed into `MetricStore` row by row, `analyze()` every 30 s from 10 minutes in, at sensitivity 5; scored on its final ranking | median |
| `baro-online-first` | the same, scored on the *first* alert it raised (a false alarm before the injection counts as its answer) | median |
| `mmbaro` | multi-source BARO on metrics + log and trace time series (RE2/RE3) | max |

**Parity.** `baro` ranks the same top five as RCAEval's own `baro()` on every case scored:
375/375 on RE1 and 180/180 on RE2-OB and RE2-SS.

AC@1 / Avg@5, service level, run 2026-12-02 and 2026-12-03:

| | RE1-OB | RE1-SS | RE1-TT | RE2-OB | RE2-SS |
|---|---|---|---|---|---|
| cases | 125 | 125 | 125 | 90 | 90 |
| `baro` (= reference) | 0.74 / 0.90 | 0.85 / 0.96 | 0.56 / 0.78 | 0.14 / 0.74 | 0.07 / 0.76 |
| `baro-detect` | 0.70 / 0.88 | 0.86 / 0.95 | 0.51 / 0.75 | 0.33 / 0.78 | 0.22 / 0.79 |
| `mmbaro` | — | — | — | 0.17 / 0.76 | 0.07 / 0.76 |
| **`baro-median`** | **0.86 / 0.93** | **0.91 / 0.98** | **0.67 / 0.85** | **0.83 / 0.93** | **0.86 / 0.97** |
| **`baro-online`** | 0.82 / 0.90 | 0.90 / 0.96 | 0.60 / 0.77 | **0.86 / 0.94** | 0.82 / 0.95 |
| `baro-online-first` | 0.62 / 0.72 | 0.91 / 0.96 | 0.39 / 0.55 | 0.58 / 0.76 | 0.58 / 0.74 |

Online detection (`baro-online`): an alert after the injection in 90/125 (OB), 123/125 (SS),
100/125 (TT), 69/90 and 64/90 (RE2) cases, a median 53 s after it; a false alarm before it in
29, 0, 23, 21 and 26.

### Findings

1. **BARO as published is reproduced exactly** (same top five as RCAEval's code on every case).
2. **The median scorer is the one change that matters.** BARO's max picks the series with the
   single biggest spike after the change. On RE2 that's almost always `redis_diskio` (77 of 90
   OB cases), a series that sits near zero, so one burst is a huge z. The typical rise after the
   change ignores one burst. It was chosen on RE1 (+12, +6, +11 points of AC@1); on RE2, held
   out, it goes from 0.14 to 0.83 and 0.07 to 0.86.
3. **Detecting the change online costs a little.** The server, which has to find the change
   itself before ranking, ends within a few points of being told the injection time on OB and
   SS, and above it on RE2-OB. Train Ticket, with ~4× the series, is harder: 0.60 against 0.67,
   still above published BARO's 0.56.
4. **Most false alarms are real jumps.** In the OB and RE2 cases the latency series often jump
   minutes before the recorded injection; `baro-online-first` scores the alert raised on such a
   jump as a wrong answer. RE1's Sock Shop cases have none.

## Run it

```sh
make eval-rcaeval DATASET=re3-ob                                       # rules only
make eval-rcaeval DATASET=re3-ob LLM=llm:web:gemini BROWSER=chromium   # + Gemini
make eval-rcaeval DATASET=re3-ob VIA=mcp                               # Claude Code over /mcp
make eval-rcaeval DATASET=re3-ob VIA=mcp LIMIT=3 VARIANTS=mcp+ask      # a quick try
make eval-rcaeval DATASET=re3-ob FRESH=1                               # ignore the cache
```

The Gemini rows were run through a signed-in web chat. To set that up, see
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
