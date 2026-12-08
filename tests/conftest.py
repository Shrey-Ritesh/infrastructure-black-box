import pytest

from ibb.config import load_config
from ibb.evaluation.faults import RunSpec, simulate
from ibb.evaluation.runner import confirm_truth, ingest
from ibb.memory.db import Memory
from ibb.pipeline import build_baselines

T0 = 1_767_200_000.0


@pytest.fixture(scope="session")
def cfg(tmp_path_factory):
    c = load_config()
    c.settings["reports"]["incident_dir"] = str(tmp_path_factory.mktemp("reports"))
    return c


@pytest.fixture(scope="session")
def world(cfg, tmp_path_factory):
    """A database on disk with learned normal behaviour and one confirmed past incident."""
    mem = Memory(tmp_path_factory.mktemp("db") / "steel.db")
    ingest(cfg, mem, simulate(RunSpec("n0", "normal", "baseline", 1, T0, 6.0, climate="india_mild")), detect=False)
    build_baselines(mem, cfg.plant_id, ["n0"])
    run = simulate(RunSpec("h0", "spray_nozzle_blockage", "train", 2, T0 + 86400, 2.5, 0.25, climate="india_mild"))
    confirm_truth(cfg, mem, run, ingest(cfg, mem, run))
    return mem
