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
