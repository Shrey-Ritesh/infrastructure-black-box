from ibb.detection.baseline import Baseline
from ibb.detection.events import EventDetector
from ibb.features.extract import compute_features
from ibb.preprocessing.validate import Validator
from ibb.schema import FeatureWindow, Sample


def _samples(n=50, temp=35.0, cur=0.8, noise=True):
    import random

    r = random.Random(0)
    out = []
    for k in range(n):
        out.append(Sample(ts=k * 0.1, seq=k, asset_id="motor-01", values={
            "vib_rms": 0.2 + (r.gauss(0, 0.01) if noise else 0), "vib_peak": 0.29, "current_a": cur,
            "temp_c": temp if not noise else temp + r.gauss(0, 0.05), "rpm": 3000 + r.gauss(0, 5), "flow_lpm": None}))
    return out


def test_validator_flags_out_of_range(cfg):
    v = Validator(cfg)
    s = v.validate(Sample(0, 0, "motor-01", {"vib_rms": 0.2, "vib_peak": 0.3, "current_a": 99.0, "temp_c": None,
                                              "rpm": 3000, "flow_lpm": None}))
    assert s.values["current_a"] is None and "current_a" in s.channel_flags and "temp_c" in s.channel_flags
    assert "flow_lpm" not in s.channel_flags  # optional channel


def test_features_and_frozen_detection():
    smp = _samples(noise=False)
    feats, q = compute_features(smp, ["temp_c", "current_a"], 1e-9, 0.2, 0.8)
    assert abs(feats["vib_rms_mean"] - 0.2) < 1e-9
    assert "temp_c" in q["frozen"] and "current_a" in q["frozen"]
    assert abs(feats["vib_crest"] - 1.45) < 1e-6
    assert "flow_lpm_mean" not in feats


def test_features_dropout():
    smp = _samples()
    for s in smp[:20]:
        s.values["current_a"] = None
    _, q = compute_features(smp, [], 1e-9, 0.2, 0.8)
    assert "current_a" in q["dropout"] and q["low_quality"]


def _win(i, vib):
    return FeatureWindow(i, "e", "motor-01", i * 5.0, i * 5.0 + 5, {"vib_rms_mean": vib, "vib_crest": 1.45,
                         "current_a_mean": 0.8, "rpm_mean": 3000, "rpm_cv": 0.002, "temp_c_mean": 35.0},
                         {"frozen": [], "dropout": [], "valid_fraction": {}, "low_quality": False})


def test_persistence_filter_and_event_lifecycle(cfg):
    base = Baseline(stats={"vib_rms_mean": (0.2, 0.01), "vib_crest": (1.45, 0.03), "current_a_mean": (0.8, 0.02),
                           "rpm_mean": (3000, 20), "rpm_cv": (0.002, 0.0002), "temp_c_mean": (35, 0.5)})
    c = cfg.copy()
    c.thresholds["isolation_forest"]["enabled"] = False
    det = EventDetector(c, base, "e")
    seq = [0.2, 0.5, 0.2, 0.2] + [0.5] * 6 + [0.2] * 6   # single spike, then sustained deviation
    created, closed = [], []
    for i, v in enumerate(seq):
        for ev, new in det.process(_win(i, v)):
            if ev.event_type != "vibration_rms_high":
                continue
            if new:
                created.append(ev)
            elif ev.end_time is not None:
                closed.append(ev)
    assert len(created) == 1, "single-window spike must not create an event"
    ev = created[0]
    assert ev.start_time == 20.0 and ev.window_ids[:3] == [4, 5, 6]
    assert closed and closed[-1].end_time == 50.0
    assert ev.deviation == (0.5 - 0.2) / 0.01
