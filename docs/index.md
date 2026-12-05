---
hide:
  - navigation
---

# logpipe

**Streaming log parsing that learns new formats on its own, flags unusual sequences with
LogBERT, and answers "why did it break?" with an evidence report that cites real log lines.**

logpipe takes raw log lines from files, Go agents on your hosts or any OpenTelemetry sender. It
parses them on a sub-millisecond hot path, learns templates for lines it has never seen without
stopping ingestion, scores per-source sequences with LogBERT, and serves an operator UI, a SQL
and visual query layer, an approval-gated "Ask" box and an MCP endpoint for AI assistants.

<div class="grid cards" markdown>

-   :material-lightning-bolt: **Fast path that never waits**

    ---

    A frozen, match-only Drain tree parses each line in about 30 µs at the median. Lines it can't match are stored as `PENDING` right away, and nothing blocks on a model. [Parsing →](architecture/parsing.md)

-   :material-school: **Learns new log formats online**

    ---

    A background worker clusters the unknown lines, validates a template, names its fields, checks whether it's the same event as an old template, publishes registry vN+1, hot-swaps the parser and back-fills the stored rows. [Online learning →](architecture/enrichment.md)

-   :material-chart-bell-curve: **Sequence anomalies, not keyword alerts**

    ---

    LogBERT models per stream score sliding windows of template ids. Novel templates are a separate signal, and fleet suppression keeps a firmware rollout from paging you. [LogBERT →](architecture/anomaly.md)

-   :material-magnify-scan: **Root cause with citations**

    ---

    An anchor (when did it break) → a scored evidence bundle → an LLM that must cite every claim. Every read waits for approval, unless you switch approval off. [Ask & RCA →](architecture/ask-rca.md)

-   :material-robot: **MCP for Claude and friends**

    ---

    An allowlisted `/mcp` endpoint with per-person keys: search logs, triage incidents, pre-review templates, and `ask` the RCA engine. [MCP →](architecture/mcp.md)

-   :material-database: **Pluggable everywhere**

    ---

    Memory or ClickHouse storage; an in-process or Kafka queue; offline rules, a hosted API or a fine-tuned model as the LLM. [Replacing components →](guides/replace-components.md)

</div>

## How it fits together

```mermaid
flowchart LR
    subgraph hosts[Your hosts]
        A1[logpipe-agent<br/>Go: files, journald,<br/>docker, syslog]
        A2[OpenTelemetry<br/>Collector / SDK]
    end
    A1 -- OTLP/HTTP --> S
    A2 -- OTLP/HTTP --> S
    subgraph S[logpipe server]
        P[Frozen parser<br/>registry vN] -->|FINAL| ST[(Store<br/>memory · ClickHouse)]
        P -->|PENDING| ST
        P -->|PENDING| Q[[Unresolved queue<br/>memory · Kafka]]
        Q --> W[Enrichment worker<br/>shadow Drain → validate →<br/>name keys → alias → vN+1]
        W -->|hot-swap| P
        W -->|back-fill FINAL| ST
        P --> D[Detector<br/>reorder → windows → LogBERT]
        D -->|alerts| ST
        ST --> ASK[Ask / RCA engine]
    end
    S --> UI[Operator UI<br/>React]
    S --> MCP["/mcp<br/>Claude Code, other MCP clients"]
```

## Who it's for

The main user is an **on-call engineer or IoT/platform operator** who runs their own services
or device fleet. They read logs and SQL fluently and are under time pressure during an
outage. They want three things from their logs without hand-writing parsers:

1. **Structure**: every line turned into a template id and named fields, even after a firmware
   or service update changes the formats.
2. **Early warning**: unusual sequences flagged per device or stream, without alert storms when
   a rollout ships a new event type.
3. **Fast, trustworthy answers**: "why did checkout fail at 14:05?" answered from their own logs,
   with every claim pointing at a line they can open. The answer says "insufficient evidence"
   when that's the truth.

A person stays in charge: templates go live only after review (or through the online learner
for traffic that can't wait), every Ask query can require approval, and an AI assistant over
MCP can propose but never apply.

## Headline results

| what | benchmark | result |
|---|---|---|
| Parsing | Loghub-2k, 14 systems | GA **0.80** macro default (DeepParse masks 0.80), **0.90** tuned per system on held-out halves |
| Alias decisions | 28 labelled template pairs, offline rules | **0** false merges, recall 0.6 |
| Anomaly detection | BGL, LogBERT + novelty (3 seeds) | F1 **0.97** |
| Anomaly detection | HDFS, LogBERT + novelty (3 seeds) | F1 **0.85** |
| Root cause, synthetic | 19 injected faults on a web shop | evidence recall **1.0**, top lead correct **0.95** |
| Root cause, real testbed | RCAEval RE3-OB (30 code-level faults), rules + traces + Gemini | AC@1 **0.93**, Avg@5 0.99 |
| Root cause, real testbed | RCAEval RE3-OB, Claude Code over MCP (3 runs) | AC@1 **0.91** (0.87–0.97) |
| Root cause from metrics | RCAEval, 9 suites, BARO with the q70 scorer | mean AC@1 **0.86** (published BARO 0.42) |
| Hot path | IoT fleet replay | parse p50 **60 µs**, p99 126 µs |

Methods, caveats and full tables: [Benchmarks](benchmarks/index.md).
