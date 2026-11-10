import pytest

from ibb.acquisition.simulator import ScenarioSpec, simulate_run
from ibb.agent.coordinator import investigate
from ibb.config import load_config
from ibb.memory.db import Memory
from ibb.pipeline import build_asset_baseline, ingest_run, load_detectors


@pytest.fixture(scope="session")
def cfg(tmp_path_factory):
    c = load_config()
    out = tmp_path_factory.mktemp("reports")
    c.settings["reports"]["incident_dir"] = str(out / "incidents")
    c.settings["reports"]["evaluation_dir"] = str(out / "evaluation")
    return c


@pytest.fixture()
def mem():
    m = Memory(":memory:")
    yield m
    m.close()


@pytest.fixture(scope="session")
def world(cfg):
    """Memory with a baseline and a small confirmed incident history."""
    m = Memory(":memory:")
    t = 1_790_000_000.0
    normals = []
    for i in range(4):
        s, tr = simulate_run(ScenarioSpec("normal", seed=500 + i, start_ts=t, duration_s=400))
        ingest_run(cfg, m, s, f"n{i}", "simulator", tr, "baseline", run_detection=False)
        normals.append(f"n{i}")
        t += 43200
    build_asset_baseline(cfg, m, "motor-01", normals)
    baseline, _ = load_detectors(cfg, m, "motor-01")
    for i, lab in enumerate(["mechanical_imbalance", "loose_mounting", "increased_load", "sensor_fault"]):
        s, tr = simulate_run(ScenarioSpec(lab, seed=600 + i, start_ts=t))
        for inc in ingest_run(cfg, m, s, f"h{i}", "simulator", tr, "train"):
            res = investigate(cfg, m, inc.incident_id, baseline, mode="full", write_markdown=False)
            m.add_review(inc.incident_id, "confirm", lab, "test", "", res["investigation_id"])
        t += 43200
    m.commit()
    return {"mem": m, "baseline": baseline, "t": t}
