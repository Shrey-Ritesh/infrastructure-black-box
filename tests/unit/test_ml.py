import numpy as np

from ibb.evaluation.faults import FAULTS
from ibb.investigation_tools.knowledge import causes_for
from ibb.ml.classifier import UnitModel, summarise
from ibb.ml.dataset import specs
from ibb.schema import FeatureWindow


def _hour(rng, zone=None, missing=None):
    """Healthy readings on 8 zones, with one zone's pressure up or its signal missing."""
    wins = []
    for i in range(40):
        sig = {f"spray_pressure_bar_z{z}": rng.normal(6.0 if z == zone else 3.0, 0.05) for z in range(1, 9)}
        wins.append(FeatureWindow(i, "x", "steel01/caster", i * 60.0, i * 60.0 + 60, sig, {},
                                  {"frozen": [], "missing": {f"spray_pressure_bar_z{missing}": 0.5} if missing else {}}))
    return summarise(wins)


def test_fault_learned_on_some_zones_is_recognised_on_another():
    rng = np.random.default_rng(0)
    rows = [_hour(rng) for _ in range(40)]
    labels = [set() for _ in rows]
    for z in (1, 2, 3, 4) * 6:
        rows += [_hour(rng, zone=z), _hour(rng, missing=z)]
        labels += [{"spray_nozzle_blockage"}, {"sensor_fault"}]
    m = UnitModel(causes_for("caster"))
    m.fit(rows, labels)
    healthy, blocked, sensor = m.predict([_hour(rng), _hour(rng, zone=8), _hour(rng, missing=7)])
    assert max(healthy.values()) < 0.3
    assert max(blocked, key=blocked.get) == "spray_nozzle_blockage" and blocked["spray_nozzle_blockage"] > 0.5
    assert max(sensor, key=sensor.get) == "sensor_fault" and sensor["sensor_fault"] > 0.5


def test_train_and_test_runs_are_separate():
    train, test = specs("train"), specs("test")
    assert not {s.seed for s in train} & {s.seed for s in test}
    assert {s.names[0] for s in train if s.group == "varied"} == set(FAULTS)
    assert not {s.names for s in train} & {s.names for s in test if s.group == "unseen"}


class FakeModel:
    causes = ["spray_nozzle_blockage"]
    prob = 0.1

    def predict(self, rows):
        return [{"spray_nozzle_blockage": self.prob} for _ in rows]


def test_ml_alert_is_raised_located_cleared_and_held_back(cfg):
    from ibb.detection.baseline import Baseline
    from ibb.investigation_tools.knowledge import propose_fix
    from ibb.ml.monitor import MLMonitor

    normal = {f"spray_capacity.z{z}": 100.0 for z in range(1, 9)}
    model = FakeModel()
    mon = MLMonitor(model, cfg.thresholds["rules"]["caster"], Baseline(normal=normal), "x", "steel01/caster")
    clock = iter(range(10_000))

    def run(minutes, may_raise=True):
        out = []
        for _ in range(minutes):
            i = next(clock)
            out += mon.process(FeatureWindow(i, "x", "steel01/caster", i * 60.0, i * 60.0 + 60, {}, {**normal, "spray_capacity.z6": 92.0},
                                             {"frozen": [], "missing": {}}), may_raise)
        return out

    run(40)
    model.prob = 0.8
    assert not run(60, may_raise=False)                 # the rules already have an incident here
    assert not run(20)                                  # likely twice: not enough
    (ev, new), = run(10)
    assert new and ev.event_type == "ml_spray_nozzle_blockage" and ev.component == "z6"
    assert propose_fix("spray_nozzle_blockage", "caster", [ev])["commands"][0]["target"] == "caster.spray_zone6"
    mon.after_repair()
    model.prob = 0.1
    run(40)
    assert ev.end_time is not None and not mon.active_events()
