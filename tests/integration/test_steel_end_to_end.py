from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ibb.acquisition.sources import SimSource, send_approved
from ibb.agent.coordinator import investigate
from ibb.evaluation.faults import RunSpec, simulate
from ibb.evaluation.runner import ingest
from ibb.memory.db import Memory
from ibb.pipeline import PlantPipeline, approve_fix, load_baseline, register_run

from ..conftest import T0


def test_normal_run_is_quiet(cfg, world):
    assert ingest(cfg, world, simulate(RunSpec("t-normal", "normal", "test", 50, T0 + 2 * 86400, 3.0, climate="india_mild"))) == []


@pytest.fixture(scope="module")
def live(cfg, world):
    """Closed loop: fault appears -> investigated while active -> human approves -> plant is fixed -> unit recovers."""
    eid = "live-test"
    register_run(world, cfg.plant_id, eid, "simulator")
    investigated = []

    def on_investigate(inc):
        res = investigate(cfg, world, inc.incident_id, load_baseline(world, inc.asset_id), mode="full")
        investigated.append((inc, inc.end_time, res))
        # the "human", working through a separate database connection like the dashboard does
        other = Memory(world.path)
        approve_fix(other, inc.incident_id, "test-engineer")
        with pytest.raises(ValueError, match="already approved"):
            approve_fix(other, inc.incident_id, "test-engineer")
        other.add_review(inc.incident_id, "confirm", res["report"]["hypotheses"][0]["cause"], "test-engineer", "")
        other.commit()
        other.close()

    pipe = PlantPipeline(cfg, world, eid, on_investigate=on_investigate)
    sc = {"scenario": "t", "duration": "4h", "conditions": [
        {"at": "00:15", "ramp": "caster.spray_zone5.nozzle_capacity", "to": 0.45, "over": "3h"}]}
    src = None

    def on_message(m):
        if pipe.push(m):
            send_approved(world, eid, src.send)

    src = SimSource(sc, on_message, seed=60, start=T0 + 3 * 86400)
    src.run()
    return SimpleNamespace(plant=src.plant, incidents=pipe.finish(), investigated=investigated, eid=eid)


def test_closed_loop_fix_restores_the_plant(world, live):
    assert len(live.incidents) == len(live.investigated) == 1
    inc, end_when_investigated, res = live.investigated[0]
    assert end_when_investigated is None                       # diagnosed while still active
    assert res["report"]["hypotheses"][0]["cause"] == "spray_nozzle_blockage" and res["verdict"] == "diagnosed"
    assert res["report"]["similar_incidents"][0]["confirmed_cause"] == "spray_nozzle_blockage"
    cmd, = world.commands(incident_id=inc.incident_id)
    assert cmd["command"]["target"] == "caster.spray_zone5" and cmd["status"] == "applied"
    assert live.plant.get_param("caster.spray_zone5.nozzle_capacity") == 1.0
    last = world.windows(live.eid, "steel01/caster", limit=1)[0]
    assert last.features["spray_capacity.z5"] == pytest.approx(load_baseline(world, "steel01/caster").normal["spray_capacity.z5"], rel=0.05)
    after = world.incident(inc.incident_id)
    assert after["end_time"] < last.start and after["status"] == "confirmed"      # recovery did not undo the review


def test_process_context_and_material_trace(cfg, world, live):
    from ibb.investigation_tools.tools import InvestigationTools, ToolContext

    iid = live.incidents[0].incident_id
    tools = InvestigationTools(ToolContext(world, cfg, load_baseline(world, "steel01/caster")))
    ctx = tools.call("get_process_context", {"incident_id": iid})
    heat = next(e["heat_id"] for e in ctx["process_events"] if e["heat_id"])
    assert "caster" in {s["unit"] for s in tools.call("trace_material", {"incident_id": iid, "material_id": heat})["steps"]}
    assert tools.call("get_signal_trend", {"incident_id": iid, "name": "spray_capacity.z5"})["points"]
    with pytest.raises(ValueError, match="Available"):
        tools.call("get_signal_trend", {"incident_id": iid, "name": "nope"})


def test_api_hides_truth_and_refuses_fix_after_run_ended(cfg, world, live):
    from ibb.api import app as appmod

    appmod._state.update(cfg=cfg, mem=world)
    c = TestClient(appmod.app)
    iid = live.incidents[0].incident_id
    assert all(c.get("/health").json()["baseline"].values())
    assert "ground_truth_label" not in c.get(f"/incidents/{iid}").json()["incident"]
    assert "spray" in c.get(f"/incidents/{iid}/report.md").text
    assert c.post(f"/incidents/{iid}/review", json={"decision": "correct", "confirmed_cause": "burner_outage"}).status_code == 422
    assert c.post(f"/incidents/{iid}/approve-fix", json={"approved_by": "x"}).status_code == 409
    assert c.get("/incidents/99999").status_code == 404
    assert c.get(f"/runs/{live.eid}/latest").json()["caster"]["signals"]


def test_report_citing_unknown_evidence_is_rejected(cfg, world, live):
    from ibb.agent.report import validate_report

    inc = live.incidents[0]
    good = world.latest_investigation(inc.incident_id)["report"]
    assert validate_report(good, world, inc.incident_id, 0.45, 0.12)[1] == []
    good["hypotheses"][0]["supporting_event_ids"] = [424242]
    assert "424242" in validate_report(good, world, inc.incident_id, 0.45, 0.12)[1][0]


def test_dashboard_renders_every_view(world, live, monkeypatch):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    import ibb

    monkeypatch.setenv("IBB_DB_PATH", world.path)
    at = AppTest.from_file(str(Path(ibb.__file__).parent / "dashboard" / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception and at.title[0].value == "Steel Plant"
    for view in ("Incidents", "History"):
        at.session_state["view"] = view
        at.run()
        assert not at.exception, view


def test_every_cause_has_plain_wording(cfg):
    """No code names such as spray_capacity.z3 may reach the dashboard."""
    from ibb.dashboard.wording import INDICATORS

    used = {r["feature"].removesuffix(".*") for rules in cfg.thresholds["rules"].values() for r in rules.values()}
    assert used == set(INDICATORS)
