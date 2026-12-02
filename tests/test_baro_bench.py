import json

import numpy as np

from logpipe.eval import baro_bench


def make_case(root, case_id="re1-ob-0001", inject=1000, fault_col="b_cpu"):
    case = root / "cases" / case_id
    case.mkdir(parents=True)
    rng = np.random.default_rng(0)
    cols = ["a_cpu", "b_cpu", "a_mem", "a_latency-50", "a_latency-90", "b_error"]
    rows = []
    for t in range(inject - 700, inject + 700):
        v = dict(zip(cols, rng.normal(10, 1, len(cols)), strict=True))
        v["a_mem"] = 5e8 + rng.normal(0, 1e6)
        v["b_error"] = 0.0
        if t >= inject:
            v[fault_col] += 30
            v["a_latency-90"] += 3
        rows.append([t, *[v[c] for c in cols]])
    lines = [",".join(["time", *cols])] + [",".join(map(str, r)) for r in rows]
    (case / "metrics.csv").write_text("\n".join(lines) + "\n")
    (case / "task.json").write_text(json.dumps({"inject_time": inject, "dataset": "re1-ob"}))
    return case


def test_read_as_main_py_does(tmp_path):
    case = make_case(tmp_path)
    names, times, values = baro_bench.metrics(case)
    assert names == ["a_cpu", "b_cpu", "a_mem", "a_latency", "b_error"]
    assert values[:, 2].max() < 1000  # memory in MB
    assert len(times) == 1400


def test_every_variant_ranks_the_faulty_metric_first(tmp_path):
    case = make_case(tmp_path)
    for variant in ("baro", "baro-spread", "baro-detect"):
        ranks, info = baro_bench.rank_case(case, variant)
        assert ranks[0] == "b_cpu", variant
        assert "b_error" not in ranks  # constant: no baseline, no change
    _, info = baro_bench.rank_case(case, "baro-detect")
    assert abs(info["detected_offset_s"]) <= 5


def test_run_writes_preds(tmp_path):
    make_case(tmp_path / "re1-ob")
    path = baro_bench.run(tmp_path / "re1-ob", "baro", tmp_path)
    pred = json.loads(path.read_text().splitlines()[0])
    assert pred["case_id"] == "re1-ob-0001" and pred["ranks"][0] == "b_cpu"


def test_ffill_carries_values_and_zero_fills_the_start():
    x = np.array([[np.nan, 1.0], [2.0, np.nan], [np.nan, np.nan]])
    np.testing.assert_array_equal(baro_bench.ffill(x), [[0, 1], [2, 1], [2, 1]])
