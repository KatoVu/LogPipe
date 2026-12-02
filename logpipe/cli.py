"""``logpipe`` command line.

* ``calibrate``: build registry v1 from historical logs (+ evaluation report).
* ``replay``: parse files with the frozen registry only.
* ``run``: full pipeline (store, enrichment loop, LogBERT detector).
* ``worker``: learning worker consuming the unresolved queue (Kafka consumer group).
* ``train``: train the LogBERT detector on per-device windows of parsed logs.
* ``gen-iot``: write the synthetic IoT fleet to disk.
* ``server``: agent intake, operator UI, learning lifecycle, MCP.
* ``showcase``: guided tour of the product.
* ``start``: ask what to run, start Docker services, run it.
* ``eval``: benchmarks (``parsing`` ``alias`` ``iot`` ``logbert`` ``rca`` ``rcaeval``
  ``throughput``), ``report``, the CI ``gate`` and ``fetch`` for the datasets.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

from .calibrate import GroundTruth, calibrate
from .enrich.llm import get_adapter
from .observability import Datadog
from .parsing.frozen_parser import FrozenParser, ParserHandle
from .registry import SchemaRegistry
from .settings import get_settings
from .sources.file_replay import replay


def _calibrate(args: argparse.Namespace) -> None:
    truth = None
    if args.dataset:
        lines, truth = GroundTruth.from_deepparse_dir(args.dataset)
    else:
        lines = [event.line for event in replay(args.logs)]
    result = calibrate(
        lines,
        get_adapter(args.llm),
        sample_size=args.sample,
        ground_truth=truth,
        tune=args.tune,
        depth=args.depth,
        similarity_threshold=args.similarity,
    )
    SchemaRegistry(result.snapshot).save(args.registry)
    report_path = args.registry.with_suffix(".report.json")
    report_path.write_text(json.dumps(result.report.to_json(), indent=2), encoding="utf-8")
    r = result.report
    print(
        f"registry v{result.snapshot.version}: {r.templates} templates, {len(r.masks)} masks "
        f"from {r.lines} lines -> {args.registry}"
    )
    print(
        f"holdout coverage {r.holdout_coverage:.1%} (extraction {r.holdout_extraction_rate:.1%}) "
        f"on {r.holdout_lines} held-out lines; depth={r.depth} similarity={r.similarity_threshold}"
    )
    if r.ga is not None:
        print(f"GA={r.ga} PA={r.pa} (DeepParse baseline GA={r.baseline_ga} PA={r.baseline_pa})")
    print(f"report -> {report_path}")


def _replay(args: argparse.Namespace) -> None:
    handle = ParserHandle(SchemaRegistry.load(args.registry).current)
    statuses: Counter[str] = Counter()
    for event in replay(args.logs):
        result = handle.parse(event.line)
        statuses[result.status] += 1
        if not args.quiet:
            print(
                json.dumps(
                    {
                        "device_id": event.device_id,
                        "template_id": result.template_id,
                        "status": result.status,
                        "payload": result.payload,
                    }
                )
            )
    total = sum(statuses.values()) or 1
    print(
        f"parsed {total} lines with registry v{handle.version}: "
        f"{statuses['FINAL']} FINAL, {statuses['PENDING']} PENDING "
        f"({statuses['PENDING'] / total:.1%} pending)"
    )


def _datadog(args: argparse.Namespace) -> Datadog:
    """Off unless the user passed ``--datadog``. One per process (DogStatsD can't cross them)."""
    if not args.datadog:
        return Datadog()
    dd = Datadog(get_settings().datadog)
    if not dd.enabled:
        print(
            "[datadog] could not start (`datadog` extra not installed or DD_AGENT_HOST "
            "unresolvable); running without it",
            file=sys.stderr,
        )
    return dd


def _run(args: argparse.Namespace) -> None:
    from .anomaly.detector import DetectorConfig
    from .anomaly.scorer import LogBERTScorer
    from .pipeline import Pipeline
    from .storage import open_store
    from .unresolved import open_queue

    store = open_store(args.store)
    queue = open_queue(args.queue)
    has_model = args.model and (args.model / "config.json").exists()
    dd = _datadog(args)
    pipeline = Pipeline.assemble(
        SchemaRegistry.load(args.registry),
        store,
        adapter=None if args.no_enrich else dd.traced(get_adapter(args.llm), args.llm),
        scorer=LogBERTScorer.load(args.model) if has_model else None,
        detector_config=DetectorConfig(window=args.window, stride=args.stride),
        registry_path=args.registry,
        enrich_every=args.enrich_every,
        queue=queue,
        datadog=dd,
    )
    if pipeline.worker is not None and args.rehydrate:
        print(f"rehydrated {pipeline.worker.rehydrate()} pending rows from the store")
    stats = pipeline.run(replay(args.logs))
    queue.close()
    store.close()
    print(json.dumps(stats.summary(), indent=2, default=str))
    for alert in stats.alerts[: args.show_alerts]:
        print(
            f"ALERT {alert.device_id} {alert.window_start:%H:%M:%S}-{alert.window_end:%H:%M:%S} "
            f"reasons={','.join(alert.reasons)} miss={alert.miss_ratio:.2f} "
            f"novelty={alert.novelty_ratio:.2f}"
        )


def _worker(args: argparse.Namespace) -> None:
    """Consume the unresolved queue until ``--max-cycles`` or Stop."""
    import time

    from .enrich.worker import EnrichmentWorker
    from .storage import open_store
    from .unresolved import open_queue

    registry = SchemaRegistry.load(args.registry)
    handle = ParserHandle(registry.current)
    store = open_store(args.store)
    queue = open_queue("kafka")  # a memory queue lives in another process
    worker = EnrichmentWorker(
        registry,
        handle,
        store,
        _datadog(args).traced(get_adapter(args.llm), args.llm),
        registry_path=args.registry,
        queue=queue,
        max_buffer=args.batch,
        max_attempts=args.max_attempts,
        consume_timeout=args.poll,
    )
    print(f"worker: registry v{handle.version}, queue {args.queue}, store {args.store}")

    cycles = 0
    try:
        while args.max_cycles is None or cycles < args.max_cycles:
            report = worker.run_cycle()
            cycles += 1
            if report.buffered:
                print(
                    json.dumps(
                        {
                            "cycle": cycles,
                            "buffered": report.buffered,
                            "clusters": report.clusters,
                            "published": report.published,
                            "aliased": report.aliased,
                            "rejected": len(report.rejected),
                            "resolved": report.resolved,
                            "still_pending": report.still_pending,
                            "dead_lettered": report.dead_lettered,
                            "registry_version": report.registry_version,
                            "queue_lag": report.queue_lag,
                            "llm_calls": report.llm_calls,
                            "seconds": round(report.seconds, 2),
                        }
                    )
                )
            elif args.interval:
                time.sleep(args.interval)

    except KeyboardInterrupt:
        print("worker: stopping")
    finally:
        queue.close()
        store.close()
    print(json.dumps({"cycles": cycles, "queue": worker.queue.stats().to_json()}))


def _train_logbert(args: argparse.Namespace) -> None:
    from .anomaly.detector import sliding_windows
    from .anomaly.logbert import LogBERTConfig, TrainConfig, train_logbert
    from .anomaly.scorer import LogBERTScorer
    from .anomaly.vocab import TemplateVocab

    parser = FrozenParser(SchemaRegistry.load(args.registry).current)
    per_device: dict[str, list[int]] = defaultdict(list)
    for event in replay(args.logs):
        per_device[event.device_id].append(int(parser.parse(event.line).template_id))
    windows = [
        w for seq in per_device.values() for w in sliding_windows(seq, args.window, args.stride)
    ]
    if not windows:
        raise SystemExit("no windows to train on")
    vocab = TemplateVocab.build(windows)
    encoded = [vocab.encode(w) for w in windows]
    random.Random(0).shuffle(encoded)
    n_valid = max(1, len(encoded) // 10)
    trained = train_logbert(
        encoded[n_valid:],
        encoded[:n_valid],
        LogBERTConfig(len(vocab), args.hidden, args.layers, args.heads, max_len=args.window + 1),
        TrainConfig(epochs=args.epochs),
    )
    scorer = LogBERTScorer.from_training(trained, vocab, version=args.out.name)
    scorer.save(args.out)
    print(
        f"trained on {len(windows)} windows from {len(per_device)} devices, "
        f"vocab {len(vocab)} -> {args.out}"
    )
    print("thresholds are defaults; tune them with labelled data (see `logpipe eval iot`)")


def _gen_iot(args: argparse.Namespace) -> None:
    from .eval.synth_iot import generate

    fleet = generate(
        devices_per_kind=args.devices,
        history_hours=args.history_hours,
        test_hours=args.test_hours,
        seed=args.seed,
    )
    fleet.write(args.out)
    print(f"wrote history/validation/test logs and labels.tsv to {args.out}")


def _showcase(args: argparse.Namespace) -> None:
    from .showcase import run

    run(
        port=args.port,
        auto=args.auto,
        ask=not args.no_ask,
        datadog=args.datadog,
        fresh_templates=args.fresh_templates,
    )


def _bench(args: argparse.Namespace) -> None:
    from datetime import UTC, datetime

    from .bench import main

    main(
        args.store,
        args.max_rate,
        args.step_seconds,
        args.out or Path("artifacts/bench") / f"{datetime.now(UTC):%Y%m%dT%H%M%S}.json",
    )


def _server(args: argparse.Namespace) -> None:
    from .server import run

    run(
        host=args.host,
        port=args.port,
        store=args.store,
        queue=args.queue,
        llm=args.llm,
        data_dir=args.data_dir,
        epochs=args.epochs,
        datadog=_datadog(args),
        datadog_pull=args.datadog_pull,
    )


def _dataplane(args: argparse.Namespace) -> None:
    from .server.dataplane import serve
    from .storage import open_store

    key = get_settings().server.dataplane_key
    if not args.server or not key:
        raise SystemExit("set --server (or LOGPIPE_DATAPLANE_URL) and LOGPIPE_DATAPLANE_KEY")
    serve(args.server, key, open_store(args.store))


def _deploy_render(args: argparse.Namespace) -> None:
    from .deploy import load, render

    try:
        topo = load(args.topology)
    except ValueError as error:
        raise SystemExit(f"{args.topology}: {error}") from error
    for path in render(topo, args.out):
        print(path)


def _start(args: argparse.Namespace) -> None:
    from .start import start

    start()


def _fetch_data(args: argparse.Namespace) -> None:
    from .eval.datasets import fetch_archive, fetch_loghub2k

    for name in args.datasets:
        path = fetch_loghub2k() if name == "loghub2k" else fetch_archive(name)
        print(f"{name} -> {path}")


def _eval_module(name: str, argv: list[str]) -> None:
    if name == "rca":
        from .eval.rca_eval import main as run
    elif name == "graph":
        from .eval.graph_eval import main as run
    elif name == "baro":
        from .eval.baro_bench import main as run
    else:
        from .eval.rcaeval_bench import main as run
    run(argv)


def _eval(args: argparse.Namespace) -> None:
    out = args.out
    if args.benchmark == "gate":
        from .eval.gate import collect, run_gate, write_baseline

        if args.write_baseline:
            path = write_baseline(
                collect(out),
                args.baseline,
                params={"parsing": "--no-tune", "iot": "--epochs 3 --devices 3 --test-hours 2"},
            )
            print(f"[gate] baseline written -> {path}")
            return
        raise SystemExit(run_gate(out, args.baseline))
    if args.benchmark == "report":
        from .eval.report import write_report

        print(f"report -> {write_report(out)}")
    elif args.benchmark == "parsing":
        from .eval.parsing_eval import run_parsing_eval

        run_parsing_eval(get_adapter(args.llm), tune=not args.no_tune, out_dir=out)
    elif args.benchmark == "alias":
        from .eval.alias_eval import run_alias_eval

        result = run_alias_eval()
        out.mkdir(parents=True, exist_ok=True)
        (out / "alias.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        for name, r in result["deciders"].items():
            print(
                f"[alias] {name}: precision={r['precision']} recall={r['recall']} "
                f"(TP={r['TP']} FP={r['FP']} FN={r['FN']})"
            )
    elif args.benchmark == "logbert":
        from .anomaly.logbert import TrainConfig
        from .eval.datasets import load_bgl, load_hdfs
        from .eval.logbert_eval import LogBERTEvalConfig, run_logbert_eval

        cfg = LogBERTEvalConfig(train=TrainConfig(epochs=args.epochs, threads=args.threads))
        if args.dataset == "HDFS":
            sessions = load_hdfs(n_normal=args.normal, n_abnormal=args.abnormal)
        else:
            sessions = load_bgl(max_lines=args.max_lines)
            cfg = replace(cfg, num_candidates=15)  # LogBERT's BGL setting
        run_logbert_eval(sessions, get_adapter(args.llm), cfg, out_dir=out / args.dataset.lower())
    elif args.benchmark == "iot":
        from .anomaly.logbert import TrainConfig
        from .eval.iot_eval import IoTEvalConfig, run_iot_eval

        run_iot_eval(
            get_adapter(args.llm),
            IoTEvalConfig(
                devices_per_kind=args.devices,
                test_hours=args.test_hours,
                train=TrainConfig(epochs=args.epochs, threads=args.threads, patience=6),
            ),
            out_dir=out / "iot",
        )


def main(argv: list[str] | None = None) -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="logpipe")
    sub = parser.add_subparsers(dest="command")

    st = sub.add_parser("start", help="interactive: pick what to run, set up services, run it")
    st.set_defaults(func=_start)

    cal = sub.add_parser("calibrate", help="build registry v1 from historical logs")
    cal.add_argument("--logs", type=Path, default=settings.app.logs_path)
    cal.add_argument(
        "--dataset", type=Path, help="DeepParse dataset dir (raw.log + templates.json)"
    )
    cal.add_argument("--registry", type=Path, default=settings.app.registry_path)
    cal.add_argument("--llm", default=settings.llm.llm_backend)
    cal.add_argument("--sample", type=int, default=200)
    cal.add_argument("--depth", type=int, default=5)
    cal.add_argument("--similarity", type=float, default=0.4)
    cal.add_argument(
        "--tune", action="store_true", help="grid-search Drain params (needs --dataset)"
    )
    cal.set_defaults(func=_calibrate)

    rep = sub.add_parser("replay", help="parse log files with the frozen registry")
    rep.add_argument("--logs", type=Path, default=settings.app.logs_path)
    rep.add_argument("--registry", type=Path, default=settings.app.registry_path)
    rep.add_argument("--quiet", action="store_true", help="print only the summary")
    rep.set_defaults(func=_replay)

    run = sub.add_parser("run", help="full pipeline: parse, store, enrich, detect")
    run.add_argument("--logs", type=Path, default=settings.app.logs_path)
    run.add_argument("--registry", type=Path, default=settings.app.registry_path)
    run.add_argument(
        "--store", choices=["memory", "clickhouse", "mongodb"], default=settings.app.store
    )
    run.add_argument(
        "--queue",
        choices=["memory", "kafka"],
        default=settings.app.queue,
        help="unresolved queue; kafka + --no-enrich is the publish-only fast path",
    )
    run.add_argument("--llm", default=settings.llm.llm_backend)
    run.add_argument("--model", type=Path, default=settings.app.model_path)
    run.add_argument("--enrich-every", type=int, default=5_000)
    run.add_argument(
        "--no-enrich",
        action="store_true",
        help="no learning in this process (use `logpipe worker`)",
    )
    run.add_argument("--rehydrate", action="store_true", help="reload PENDING rows from the store")
    run.add_argument("--window", type=int, default=20)
    run.add_argument("--stride", type=int, default=5)
    run.add_argument("--show-alerts", type=int, default=20)
    run.set_defaults(func=_run)

    wk = sub.add_parser("worker", help="learning worker: consume the Kafka unresolved queue")
    wk.add_argument("--registry", type=Path, default=settings.app.registry_path)
    wk.add_argument(
        "--store", choices=["memory", "clickhouse", "mongodb"], default=settings.app.store
    )
    wk.add_argument("--llm", default=settings.llm.llm_backend)
    wk.add_argument("--batch", type=int, default=10_000, help="rows per cycle")
    wk.add_argument("--poll", type=float, default=1.0, help="seconds to wait for a batch")
    wk.add_argument("--interval", type=float, default=2.0, help="sleep after an empty cycle")
    wk.add_argument(
        "--max-attempts",
        type=int,
        default=3,
        help="failed validations before a row goes to the dead-letter topic",
    )
    wk.add_argument(
        "--max-cycles", type=int, default=None, help="stop after N cycles (default: run forever)"
    )
    wk.set_defaults(func=_worker)

    tl = sub.add_parser("train", help="train LogBERT on per-device windows")
    tl.add_argument("--logs", type=Path, default=settings.app.logs_path)
    tl.add_argument("--registry", type=Path, default=settings.app.registry_path)
    tl.add_argument("--out", type=Path, default=settings.app.model_path)
    tl.add_argument("--window", type=int, default=20)
    tl.add_argument("--stride", type=int, default=5)
    tl.add_argument("--hidden", type=int, default=64)
    tl.add_argument("--layers", type=int, default=2)
    tl.add_argument("--heads", type=int, default=4)
    tl.add_argument("--epochs", type=int, default=30)
    tl.set_defaults(func=_train_logbert)

    gen = sub.add_parser("gen-iot", help="write the synthetic IoT fleet")
    gen.add_argument("--out", type=Path, default=Path("artifacts/iot_fleet"))
    gen.add_argument("--devices", type=int, default=5, help="devices per kind")
    gen.add_argument("--history-hours", type=float, default=12)
    gen.add_argument("--test-hours", type=float, default=6)
    gen.add_argument("--seed", type=int, default=7)
    gen.set_defaults(func=_gen_iot)

    sv = sub.add_parser("server", help="agent intake + operator UI (React) + learning lifecycle")
    sv.add_argument("--host", default="0.0.0.0")
    sv.add_argument("--port", type=int, default=8080)
    sv.add_argument(
        "--datadog-pull",
        default="",
        metavar="QUERY",
        help="ingest your Datadog logs matching this Logs query, e.g. 'service:shop*' (DD_API_KEY + DD_APP_KEY)",
    )
    sv.add_argument(
        "--store",
        choices=["memory", "clickhouse", "mongodb", "remote"],
        default=settings.app.store,
        help="remote: the rows live on the client's `logpipe dataplane`, which connects in",
    )
    sv.add_argument("--queue", choices=["memory", "kafka"], default=settings.app.queue)
    sv.add_argument(
        "--llm", default=settings.llm.llm_backend, help="masks, key names and alias checks"
    )
    sv.add_argument(
        "--data-dir",
        type=Path,
        default=Path("artifacts/server"),
        help="registry and per-stream LogBERT models",
    )
    sv.add_argument("--epochs", type=int, default=8, help="LogBERT epochs per stream")
    sv.set_defaults(func=_server)

    dp = sub.add_parser(
        "dataplane",
        help="client side of `server --store remote`: keep the rows here, dial out to the server",
    )
    dp.add_argument(
        "--server",
        default=os.environ.get("LOGPIPE_DATAPLANE_URL", ""),
        help="the hosted server's dataplane address, e.g. wss://acme.logpipe.example/dataplane "
        "(LOGPIPE_DATAPLANE_URL); the key is read from LOGPIPE_DATAPLANE_KEY",
    )
    dp.add_argument(
        "--store",
        choices=["memory", "clickhouse", "mongodb"],
        default=settings.app.store if settings.app.store != "remote" else "clickhouse",
    )
    dp.set_defaults(func=_dataplane)

    dep = sub.add_parser("deploy", help="render each host's compose files from a topology")
    deps = dep.add_subparsers(dest="deploy_cmd", required=True)
    rnd = deps.add_parser("render", help="topology.yaml -> hosted/ and client-<tenant>/ dirs")
    rnd.add_argument("topology", type=Path)
    rnd.add_argument("--out", type=Path, default=Path("deploy/out"))
    rnd.set_defaults(func=_deploy_render)

    sc = sub.add_parser(
        "showcase", help="guided tour: server, a web shop's logs, an agent, every feature"
    )
    sc.add_argument("--port", type=int, help="default: your last answer, else 8080")
    sc.add_argument("--no-ask", action="store_true", help="memory store, offline LLM, no questions")
    sc.add_argument(
        "--auto",
        action="store_true",
        help="do every act without waiting for you (implies --no-ask)",
    )
    sc.add_argument(
        "--datadog",
        action="store_true",
        help="also the Datadog integration: Agent, events, RCA, grok pipeline, webhook (DD_API_KEY + DD_APP_KEY)",
    )
    sc.add_argument(
        "--fresh-templates",
        action="store_true",
        help="draft the first templates again instead of reusing the last showcase's (artifacts/showcase-drafts-*.json)",
    )
    sc.set_defaults(func=_showcase)

    ev = sub.add_parser("eval", help="benchmarks, their datasets, the report and the CI gate")
    evs = ev.add_subparsers(dest="benchmark", required=True, metavar="benchmark")

    def benchmark(name: str, help: str, *, llm: bool = False) -> argparse.ArgumentParser:
        p = evs.add_parser(name, help=help)
        p.add_argument("--out", type=Path, default=Path("artifacts/eval"))
        if llm:
            p.add_argument("--llm", default=settings.llm.llm_backend)
        p.set_defaults(func=_eval)
        return p

    def training(p: argparse.ArgumentParser, epochs: int = 30) -> None:
        p.add_argument("--epochs", type=int, default=epochs)
        p.add_argument("--threads", type=int, default=None)

    benchmark("parsing", "GA/PA on Loghub-2k vs. DeepParse", llm=True).add_argument(
        "--no-tune", action="store_true", help="fixed Drain depth/similarity"
    )
    benchmark("alias", "alias decisions on labelled template pairs")
    e = benchmark("iot", "synthetic fleet end to end, with ablations", llm=True)
    e.add_argument("--devices", type=int, default=5)
    e.add_argument("--test-hours", type=float, default=6)
    training(e)
    e = benchmark("logbert", "LogBERT on an HDFS or BGL subset", llm=True)
    e.add_argument("--dataset", choices=["HDFS", "BGL"], default="HDFS")
    e.add_argument("--normal", type=int, default=20_000, help="HDFS normal sessions")
    e.add_argument("--abnormal", type=int, default=2_000, help="HDFS abnormal sessions")
    e.add_argument("--max-lines", type=int, default=1_000_000, help="BGL lines")
    training(e)
    benchmark("report", "summarise --out into REPORT.md")
    e = benchmark("gate", "compare --out with the committed baseline (the nightly CI check)")
    e.add_argument("--baseline", type=Path, default=Path("eval/baseline.json"))
    e.add_argument(
        "--write-baseline",
        action="store_true",
        help="record the current results as the new baseline instead of checking",
    )
    # Their own parsers; everything after the name is passed through (`-h` too).
    for name, help in (
        ("rca", "root cause on 15 faults injected into a generated web shop"),
        ("rcaeval", "root cause on RCAEval cases (TASKS_DIR from rcaeval-agent export)"),
        ("graph", "the component graph: links learned, dependency questions, cost"),
        ("baro", "BARO root cause from metrics on RCAEval cases (fast: no log replay)"),
    ):
        evs.add_parser(name, help=help, add_help=False).set_defaults(func=_eval_module)

    bn = evs.add_parser(
        "throughput", help="how many lines/s one server keeps up with, its CPU and memory"
    )
    bn.add_argument(
        "--store",
        choices=["memory", "clickhouse", "mongodb"],
        default="memory",
        help="clickhouse uses a throwaway database, dropped afterwards",
    )
    bn.add_argument(
        "--max-rate", type=int, default=None, help="highest step in lines/s (default 100k)"
    )
    bn.add_argument("--step-seconds", type=float, default=10)
    bn.add_argument(
        "--out", type=Path, default=None, help="result JSON (default artifacts/bench/<time>.json)"
    )
    bn.set_defaults(func=_bench)

    fd = evs.add_parser("fetch", help="download the evaluation datasets up front")
    fd.add_argument(
        "datasets",
        nargs="*",
        choices=["loghub2k", "HDFS", "BGL"],
        default=["loghub2k", "HDFS", "BGL"],
    )
    fd.set_defaults(func=_fetch_data)

    for p in (run, wk, sv):
        p.add_argument(
            "--datadog",
            action="store_true",
            help="send metrics, logs and LLM spans to a Datadog Agent (needs the `datadog` extra)",
        )

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["train-logbert"]:  # the old name, kept working but not listed
        argv[0] = "train"
    args, extra = parser.parse_known_args(argv)
    if args.command is None:
        parser.print_help()
        print("\nNew here? `logpipe start` asks what to run and sets it up.")
        return
    if getattr(args, "func", None) is _eval_module:
        return _eval_module(args.benchmark, extra)
    if extra:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    args.func(args)


if __name__ == "__main__":
    main()
