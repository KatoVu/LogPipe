# Service metrics and BARO

Logs say *what* broke; metrics often say *where* first. A slow database query shows up as latency
on every service that calls it, but only the database's own latency, CPU or disk moved before
the others. logpipe takes your services' metrics over OTLP and runs **BARO** (Pham et al.,
FSE 2024) on them: Bayesian change point detection finds *when* things changed, and a robust
scorer ranks every series by how far it left its own normal, which points at *where*.

```mermaid
flowchart LR
    SDK[OTel SDKs / Collector] -->|/v1/metrics| IN[decode: gauges, counters → rates,<br/>histograms → means, units → MB / ms / %]
    AG[logpipe-agent<br/>host + containers] -->|/v1/metrics| IN
    IN --> RING[ring per series<br/>10 s buckets, 6 h]
    RING -->|flush closed buckets| ST[(store: service_metrics)]
    RING --> W{every 30 s:<br/>BARO watch}
    W -->|latency/error SLIs changed| WARN[metrics warning:<br/>ranked causes]
    W -->|else resources moved 2× as far| WARN
    WARN --> UI[Metrics page · toast · sidebar]
    RING --> ASK[Ask RCA: lifts the log<br/>candidates of BARO's top services]
    RING --> MCP[MCP: metrics_root_cause]
```

## Sending metrics

Any OpenTelemetry SDK or Collector: point an OTLP/HTTP exporter at `/v1/metrics` with an
intake API key (JSON or protobuf, gzip or not). Every series needs a `service.name`; `host.name`
is kept as the host. logpipe-agent sends the host's and every Docker container's CPU, memory,
network and disk on its own (`metrics: false` in `agent.yaml` turns it off).

| OTLP | Kept as |
|---|---|
| gauge | its value |
| monotonic sum, cumulative | the rate per second between two points; a lower value or a new start time is a restart and is skipped |
| sum, delta | value / interval |
| histogram, exponential histogram, summary | the mean (sum / count) per bucket |
| unit `By` | MB |
| unit `s` on a latency (duration, latency…) | ms |
| unit `1` on a utilization or ratio | % |
| CPU seconds as a rate | % (100 = one core) |

Point attributes go into the name (`http.server.request.duration{route=/cart}`), so each
combination is its own series. Past `LOGPIPE_METRICS_MAX_SERIES` (2000) new series are refused
and counted on the page.

A series' **indicator** comes from its name: `error`, `latency`, `cpu`, `mem`, `disk`, `net`,
`traffic` or `other` (`logpipe/anomaly/baro.py:indicator`).

## Storage

`logpipe/server/baro.py:MetricStore` keeps each series as a ring of 10 s buckets (sum and count,
so late points average in) for `LOGPIPE_METRICS_KEEP_HOURS` (6). Once a bucket is two steps old
it is written to the store's `service_metrics` table (ClickHouse, MongoDB, or across the dataplane
tunnel); a range older than the ring reads from there at a coarser step. After a restart the
ring is refilled from the store, so detection keeps its baseline. The memory store keeps only
the ring.

## Detecting a change: multivariate BOCPD

`logpipe/anomaly/baro.py:bocpd` is Adams & MacKay's online change point detection with a
multivariate Student-t predictive (prior: `dof = D + 1`, `κ = 1`, `μ = 0`, scale `I`) and a
constant hazard of 1/50, on min-max scaled series, exactly as BARO's reference code. A change
point is where the most likely run length drops instead of growing by one. It runs in log space,
updates the posterior with Sherman-Morrison instead of inverting, and drops runs more than
e^30 less likely than the best, which keeps it 20–30× faster with the same answer.

BARO feeds BOCPD the latency and error series only: they are what users feel, and resource
series move all the time without anything being wrong. The watch adds three guards against
false alarms, chosen on RE1 (below):

- **Strength.** The change must hold: the typical robust z (`shift`) of the watched series after
  it, against the five minutes or more before it, must reach the **sensitivity** (5). The scale
  is the interquartile range, floored at 10% of the level so a flat, quantised latency doesn't
  turn a 1 ms wobble into a huge z.
- **Duration.** It must last `baro_min_minutes` (2).
- **Baseline.** At least five minutes of history before the change.

With no latency or error series, or when they didn't move, a **second pass** watches every
other series at twice the sensitivity: a CPU or memory fault users don't feel yet is still
reported.

## Ranking causes: the RobustScorer

For every series, `(x − median_before) / IQR_before` over the 10 minutes after the change,
against the 10 minutes before it (`RANK_SECONDS`), as BARO and RCAEval cut a case: an older past
can hold an earlier incident, which makes the same fault look normal. BARO takes the maximum;
logpipe takes the **70th percentile** (`baro.STAT`), the level the series held for at least 30 %
of the time. A lasting fault reaches it, and so does an intermittent one (a code fault that
fails every other request), but a single spike doesn't. The maximum is fooled by spikes on
near-zero series (RE2), the median by intermittent faults (RE3); the 70th percentile wins on
both, and anywhere from the 60th to the 80th scores the same. Series that are constant on either
side are dropped. The services, in the order of their best series, are the answer.

## The watch

`MetricWatch` runs in the housekeeping loop every `LOGPIPE_METRICS_CHECK_SECONDS` (30):

1. Follow every open metrics warning: re-rank from its change point as more data arrives (the
   causes sharpen over its first 10 minutes), and resolve it once the series it reported have
   stopped moving (under half the sensitivity next to the rest of the window) for
   `baro_resolve_minutes` (5). It resolves as *metrics back to normal* when they are also back
   near their level in the 10 minutes before the change, else as *metrics settled at a new
   level*.
2. Look for a new change in the last `baro_window_minutes` (60), after the last reported one,
   leaving out the series the open warnings report (they are still ranked). Found: open a
   warning of kind `metrics`, titled with what rose and the most likely cause (*"postgres
   latency, shop-api latency rose; most likely cause: postgres (latency)"*). So a second incident
   while a warning is open gets its own warning, while the first incident spreading to the
   series it already reports does not open another.

Dismissing it on the page resolves it too; the same change is not reported again.

## In the UI

**Metrics** (sidebar, with the open count): every service's series as sparklines, unusual ones
in red; the changes BARO found with the ranked causes, a chart of the top three around the
change, and *Investigate the logs*, which opens Ask with the time and services. *Find the cause*
runs BARO on the shown range now; clicking any chart ranks causes from the moment clicked. Each
new change raises a toast and a desktop notification. Settings → *Service metrics (BARO)* holds
the knobs.

## In Ask and MCP

The RCA asks BARO about `baro_window_minutes` before its anchor and ten minutes after. Log candidates of the services BARO ranks
first, second and third are multiplied by `1 + RCA_METRICS_WEIGHT / rank` (0.5), with the reason
in their *why*, and the LLM's bundle gets a line saying what rose. MCP adds `service_metrics` and
`metrics_root_cause`, and `investigate_incident` calls the latter.

## API

| Route | |
|---|---|
| `POST /v1/metrics` | OTLP/HTTP metrics, intake key |
| `GET /api/metrics?minutes=` | services and their series (sparklines, last value, z), the watch, the changes |
| `GET /api/metrics/series?ids=&minutes=` | chosen series in full (up to 24) |
| `POST /api/metrics/analyze` `{minutes, at?, end?}` | BARO now; `at` splits there instead of detecting |

## How well it works

On [RCAEval](../benchmarks/rcaeval.md#metrics-baro), from metrics alone:

| | RE1-OB | RE1-SS | RE1-TT | RE2-OB | RE2-SS | RE2-TT | RE3-OB | RE3-SS | RE3-TT |
|---|---|---|---|---|---|---|---|---|---|
| BARO (reference code, injection time given) | 0.74 | 0.85 | 0.56 | 0.14 | 0.07 | 0.67 | 0.00 | 0.00 | 0.77 |
| logpipe's scorer (injection time given) | **0.82** | **0.90** | **0.66** | **0.86** | **0.87** | **0.79** | **0.93** | **0.93** | **0.97** |
| logpipe server, detecting the change itself | 0.74 | 0.86 | 0.53 | **0.86** | 0.83 | 0.71 | 0.67 | 0.73 | 0.77 |

AC@1, service level. logpipe's plain BARO ranks the same top five as the reference on all 735
cases. The server's row is `MetricWatch` itself replayed at its default settings; where it
falls behind, the fault mostly moved no latency or error series enough to report.
