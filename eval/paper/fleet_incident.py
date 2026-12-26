"""Fleet suppression under a correlated incident (review, point 3.1): the IoT benchmark with one
fault that hits five thermostats, 5 minutes apart, 30 minutes each, before the rollout
(``synth_iot.with_incident``). Compare ``recall_by_kind["incident_d<i>"]`` of ``full`` and
``no_fleet_suppression``.

    PYTHONPATH=. python eval/paper/fleet_incident.py <out_dir> [seed]
"""

import sys
from dataclasses import replace
from pathlib import Path

from logpipe.anomaly.logbert import TrainConfig
from logpipe.enrich.llm import get_adapter
from logpipe.eval.iot_eval import IoTEvalConfig, run_iot_eval

out, seed = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 1234
train = replace(TrainConfig(epochs=30, threads=2, seed=seed), patience=6)
run_iot_eval(get_adapter("offline"), IoTEvalConfig(train=train, incident=True), out_dir=out / "iot")
