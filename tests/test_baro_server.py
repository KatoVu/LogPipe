"""Service metrics on the server: OTLP decoding, the ring store, the BARO watcher and the API."""

from __future__ import annotations

import time

import numpy as np
import pytest

from logpipe.server import otlp
from logpipe.server.baro import MetricStore, MetricWatch, Params, analyze, normalize
from logpipe.server.control import ControlStore
from tests.test_server import env  # noqa: F401 - a fixture

NOW = 1_800_000_000.0


def gauge(service, name, value, ts, unit="", attrs=None):
    point = {"timeUnixNano": str(int(ts * 1e9)), "asDouble": value}
    if attrs:
        point["attributes"] = [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items()]
    return {
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
        "scopeMetrics": [
            {"metrics": [{"name": name, "unit": unit, "gauge": {"dataPoints": [point]}}]}
        ],
    }


def test_points_from_gauges_counters_and_histograms():
    start = int((NOW - 100) * 1e9)
    request = {
        "resourceMetrics": [
            gauge("api", "cpu", 12.5, NOW, "%", {"core": "0"}),
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "db"}},
                        {"key": "host.name", "value": {"stringValue": "h1"}},
                    ]
                },
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "process.cpu.time",
                                "unit": "s",
                                "sum": {
                                    "aggregationTemporality": 2,
                                    "isMonotonic": True,
                                    "dataPoints": [
                                        {
                                            "startTimeUnixNano": str(start),
                                            "timeUnixNano": str(int(NOW * 1e9)),
                                            "asInt": "40",
                                        }
                                    ],
                                },
                            },
                            {
                                "name": "http.server.duration",
                                "unit": "s",
                                "histogram": {
                                    "aggregationTemporality": "AGGREGATION_TEMPORALITY_DELTA",
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": str(int(NOW * 1e9)),
                                            "sum": 3.0,
                                            "count": "6",
                                        }
                                    ],
                                },
                            },
                        ]
                    }
                ],
            },
        ]
    }
    points = otlp.metric_points(request)
    assert [(p["service"], p["host"], p["name"], p["kind"]) for p in points] == [
        ("api", "", "cpu{core=0}", "gauge"),
        ("db", "h1", "process.cpu.time", "total"),
        ("db", "h1", "http.server.duration", "hist_delta"),
    ]
    with pytest.raises(ValueError, match="resourceMetrics"):
        otlp.decode_metrics(b'{"resourceMetrics": 3}', "application/json")


def test_units_are_made_comparable():
    assert normalize("container.memory.usage", "By", 5e8, False) == (500.0, "MB")
    assert normalize("http.server.duration", "s", 0.25, False) == (250.0, "ms")
    assert normalize("system.cpu.utilization", "1", 0.4, False) == (40.0, "%")
    assert normalize("process.cpu.time", "s", 0.5, True) == (50.0, "%")
    assert normalize("http.requests", "{count}", 3, True) == (3, "/s")


def test_counters_become_rates_and_a_restart_is_skipped():
    store = MetricStore(step=10, keep_hours=1)

    def point(v, ts, start=NOW - 1000):
        return {
            "ts": ts,
            "start": start,
            "service": "a",
            "host": "",
            "name": "reqs",
            "unit": "1",
            "kind": "total",
            "value": v,
            "count": None,
        }

    assert store.add([point(100, NOW)]) == 0  # nothing to diff yet
    assert store.add([point(160, NOW + 10)]) == 1  # 6/s
    assert store.add([point(5, NOW + 20, start=NOW + 15)]) == 0  # restarted
    _, _, x = store.matrix(NOW, NOW + 20)
    assert x[1, 0] == pytest.approx(6.0)


def test_ring_keeps_the_last_hours_and_caps_series():
    store = MetricStore(step=10, keep_hours=0.1, cap=2)  # 36 slots minimum 60
    pts = [
        {
            "ts": NOW + i * 10,
            "service": s,
            "host": "",
            "name": "m",
            "unit": "",
            "kind": "gauge",
            "value": float(i),
            "count": None,
        }
        for i in range(100)
        for s in ("a", "b", "c")
    ]
    store.add(pts)
    assert len(store.series) == 2 and store.dropped == {"c|m|"}
    _, times, x = store.matrix(NOW, NOW + 990)
    assert np.isnan(x[:40, 0]).all()  # overwritten by newer buckets
    assert x[-1, 0] == 99.0 and len(times) == 100


def feed(store, minutes, fault_at, *, seed=0, recover_at=None, earlier=None):
    """Three services every 10 s; from ``fault_at`` (minutes) cart's CPU saturates and the
    frontend's latency follows (and in the ``earlier`` (start, end) minutes too)."""
    rng = np.random.default_rng(seed)
    pts = []
    for i in range(minutes * 6):
        ts = NOW + i * 10
        bad = i >= fault_at * 6 and (recover_at is None or i < recover_at * 6)
        bad = bad or (earlier is not None and earlier[0] * 6 <= i < earlier[1] * 6)
        vals = {
            ("frontend", "http.server.duration", "ms"): rng.normal(120, 8) + (120 if bad else 0),
            ("frontend", "cpu", "%"): rng.normal(30, 3),
            ("cart", "cpu", "%"): rng.normal(20, 2) + (75 if bad else 0),
            ("cart", "http.server.duration", "ms"): rng.normal(40, 4) + (30 if bad else 0),
            ("email", "cpu", "%"): rng.normal(10, 1),
            ("email", "memory", "MB"): rng.normal(300, 5),
        }
        pts += [
            {
                "ts": ts,
                "service": s,
                "host": "h",
                "name": n,
                "unit": u,
                "kind": "gauge",
                "value": float(v),
                "count": None,
            }
            for (s, n, u), v in vals.items()
        ]
    store.add(pts)
    return NOW + minutes * 60


class FakeServer:
    def __init__(self, control):
        self.control = control
        self.settings = type(
            "S",
            (),
            {
                "baro_enabled": True,
                "baro_window_minutes": 60,
                "baro_sensitivity": 5,
                "baro_min_minutes": 2,
                "baro_resolve_minutes": 5,
                "baro_hazard": 50,
            },
        )()

    def _warn(self, kind, subject, title, detail, streams):
        wid = f"{kind}:{subject}"
        doc = {
            "id": wid,
            "kind": kind,
            "subject": subject,
            "title": title,
            "detail": detail,
            "first_seen": "x",
            "status": "open",
            "streams": streams,
        }
        return self.control.put("warning", wid, doc)


def test_analyze_finds_the_change_and_blames_the_right_service():
    store = MetricStore(step=10, keep_hours=2)
    end = feed(store, 50, fault_at=40)
    found = analyze(store, end - 3600, end, Params())
    assert found is not None and found["trigger"] == "sli"
    assert (
        abs(
            time.mktime(time.strptime(found["change_at"][:19], "%Y-%m-%dT%H:%M:%S"))
            - time.mktime(time.gmtime(NOW + 40 * 60))
        )
        <= 30
    )
    assert found["services"][0] == "cart"
    assert found["causes"][0]["indicator"] == "cpu"
    assert found["signals"][0]["service"] == "frontend"
    # with the time given, the split is there
    at = analyze(store, end - 3600, end, Params(), at=NOW + 40 * 60)
    assert at is not None and at["services"][0] == "cart"


def test_an_earlier_incident_in_the_window_does_not_hide_the_cause():
    store = MetricStore(step=10, keep_hours=2)
    end = feed(store, 60, fault_at=50, earlier=(0, 35))
    found = analyze(store, end - 3600, end, Params(), at=NOW + 50 * 60)
    assert found is not None and found["services"][0] == "cart"


def test_quiet_metrics_raise_nothing():
    store = MetricStore(step=10, keep_hours=2)
    end = feed(store, 60, fault_at=10_000)
    assert analyze(store, end - 3600, end, Params()) is None


def test_a_cpu_anomaly_users_dont_feel_is_still_reported():
    store = MetricStore(step=10, keep_hours=2)
    rng = np.random.default_rng(4)
    pts = []
    for i in range(50 * 6):
        for s, base in (("a", 20), ("b", 40)):
            v = rng.normal(base, 2) + (60 if s == "b" and i >= 40 * 6 else 0)
            pts.append(
                {
                    "ts": NOW + i * 10,
                    "service": s,
                    "host": "",
                    "name": "cpu",
                    "unit": "%",
                    "kind": "gauge",
                    "value": float(v),
                    "count": None,
                }
            )
        pts.append(
            {
                "ts": NOW + i * 10,
                "service": "a",
                "host": "",
                "name": "latency",
                "unit": "ms",
                "kind": "gauge",
                "value": float(rng.normal(50, 3)),
                "count": None,
            }
        )
    store.add(pts)
    found = analyze(store, NOW, NOW + 50 * 60, Params())
    assert found is not None and found["trigger"] == "resource"
    assert found["services"][0] == "b"


def test_watch_opens_follows_and_resolves_a_warning():
    control = ControlStore()
    store = MetricStore(step=10, keep_hours=3, control=control)
    server = FakeServer(control)
    watch = MetricWatch(store, control, check_seconds=30)
    end = feed(store, 50, fault_at=40, recover_at=70)
    doc = watch.check(server, Params(), end)
    assert doc is not None and doc["kind"] == "metrics" and doc["status"] == "open"
    assert doc["services"][0] == "cart" and "cart" in doc["title"]
    again = watch.check(server, Params(), end + 30)
    assert again is not None and again["id"] == doc["id"]  # followed, not reopened
    # back to normal at minute 70, quiet for 5 minutes: resolved
    feed_more = feed(store, 90, fault_at=40, recover_at=70)
    watch.check(server, Params(), NOW + 78 * 60)
    doc = watch.check(server, Params(), feed_more)
    assert doc is not None and doc["status"] == "resolved"
    assert doc["resolution"] == "metrics back to normal"
    # the same change isn't reported again
    assert watch.check(server, Params(), feed_more + 30) is None


def test_a_second_incident_while_a_warning_is_open_gets_its_own_warning():
    control = ControlStore()
    store = MetricStore(step=10, keep_hours=3, control=control)
    rng = np.random.default_rng(0)
    faults = {"frontend": (30, 40), "cart": (36, 10_000)}  # a frontend blip, then cart breaks
    store.add(
        [
            {
                "ts": NOW + i * 10,
                "service": svc,
                "host": "h",
                "name": "http.server.duration",
                "unit": "ms",
                "kind": "gauge",
                "value": float(rng.normal(100, 6) + (70 if a * 6 <= i < b * 6 else 0)),
                "count": None,
            }
            for i in range(70 * 6)
            for svc, (a, b) in (faults | {"email": (0, 0)}).items()
        ]
    )
    server, watch = FakeServer(control), MetricWatch(store, control, check_seconds=30)
    for k in range(40, 140):
        watch.check(server, Params(), NOW + k * 30)
    blip, cart = sorted(control.all("warning"), key=lambda w: w["change_at"])
    assert blip["services"][0] == "frontend" and blip["resolution"] == "metrics back to normal"
    assert cart["services"][0] == "cart" and cart["change_at"] > blip["change_at"]
    assert cart["resolution"] == "metrics settled at a new level"  # cart never recovered


def test_metrics_api(env):  # noqa: F811
    _, client, headers = env
    assert client.get("/api/metrics?minutes=1440").json()["services"] == []  # nothing sent yet
    now = time.time()
    body = {}
    for i in range(30):
        body = {"resourceMetrics": [gauge("api", "cpu", 10.0 + i % 3, now - 300 + i * 10, "%")]}
        assert client.post("/v1/metrics", json=body, headers=headers).status_code == 200
    assert client.post("/v1/metrics", json=body).status_code == 401
    bad = client.post(
        "/v1/metrics", content=b"x", headers=headers | {"content-type": "application/json"}
    )
    assert bad.status_code == 400
    r = client.get("/api/metrics?minutes=10").json()
    [svc] = r["services"]
    assert svc["service"] == "api" and svc["series"][0]["unit"] == "%"
    assert r["watch"]["enabled"] is True
    sid = svc["series"][0]["id"]
    detail = client.get("/api/metrics/series", params={"ids": sid, "minutes": 10}).json()
    assert len(detail["series"][0]["points"]) >= 25
    assert client.post("/api/metrics/analyze", json={"minutes": 10}).json() == {"found": False}
    assert client.put("/api/settings", json={"baro_sensitivity": 8}).json()["baro_sensitivity"] == 8
    assert client.put("/api/settings", json={"baro_enabled": "yes"}).status_code == 400


def test_ranges_older_than_the_ring_come_from_the_sink():
    from logpipe.server.metrics import MemorySeries

    sink = MemorySeries()
    store = MetricStore(sink, step=10, keep_hours=0.2)  # 72 slots: 12 minutes
    now = time.time()
    written = 0
    for i in range(360):  # as the housekeeping loop flushes every few seconds
        ts = now - 3600 + i * 10
        store.add(
            [
                {
                    "ts": ts,
                    "service": "a",
                    "host": "",
                    "name": "cpu",
                    "unit": "%",
                    "kind": "gauge",
                    "value": float(i % 7),
                    "count": None,
                }
            ]
        )
        written += store.flush(ts)
    written += store.flush(now + 30)
    assert written == 360
    series, _, x = store.window(now - 3600, now)
    assert [s.id for s in series] == ["a|cpu|"]
    assert np.isfinite(x[:, 0]).sum() > 300  # an hour, though the ring holds 12 minutes
    series, _, x = store.matrix(now - 3600, now)
    assert np.isfinite(x[:, 0]).sum() <= 72


def test_ask_lifts_the_service_whose_metrics_changed_most(env):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from logpipe.ask.models import Anchor, Candidate
    from logpipe.ask.rca import lift_metrics

    server, _, _ = env
    feed(server.metric_store, 50, fault_at=40)
    at = datetime.fromtimestamp(NOW + 42 * 60, UTC)

    def cand(service, score):
        return Candidate(
            template_id=1,
            service=service,
            count=1,
            first=at,
            last=at,
            example="",
            template="",
            new=False,
            baseline_median=0,
            anomaly=1,
            rarity=1,
            proximity=1,
            score=score,
            why="",
        )

    # BARO ranks cart, frontend, email: x1.5, x1.25, x1.17
    cands = [cand("frontend", 0.5), cand("cart", 0.45), cand("db", 0.55)]
    notes = lift_metrics(cands, Anchor(kind="user", at=at, why="asked"), server.ask.ctx())
    assert [c.service for c in cands] == ["cart", "frontend", "db"]
    assert "BARO" in cands[0].why and notes[0].startswith("metrics: cart")
    # a day earlier no metrics were sent: nothing changes
    quiet, before = [cand("frontend", 0.5)], at - timedelta(days=1)
    assert lift_metrics(quiet, Anchor(kind="user", at=before, why="asked"), server.ask.ctx()) == []
    assert quiet[0].score == 0.5
