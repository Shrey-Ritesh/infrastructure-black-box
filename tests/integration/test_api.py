from fastapi.testclient import TestClient

from ibb.acquisition.simulator import ScenarioSpec, simulate_run


def test_api_ingest_investigate_review(tmp_path, monkeypatch):
    monkeypatch.setenv("IBB_DB_PATH", str(tmp_path / "api.db"))
    from ibb.api import app as appmod

    appmod._state.clear()
    cfg, _ = appmod.get_ctx()
    cfg.settings["reports"]["incident_dir"] = str(tmp_path / "reports")
    c = TestClient(appmod.app)
    assert c.get("/health").json()["ok"]

    samples, _ = simulate_run(ScenarioSpec("increased_load", seed=11, duration_s=600))
    assert c.post("/ingest/start", json={"experiment_id": "api-run", "label": "increased_load"}).status_code == 200
    batch = []
    for s in samples:
        batch.append({"ts": s.ts, "seq": s.seq, "flags": s.flags, **s.values})
        if len(batch) == 500:
            c.post("/ingest/packets", json=batch)
            batch = []
    c.post("/ingest/packets", json=batch)
    incs = c.post("/ingest/stop").json()["incidents"]
    assert incs, "in-run calibration should still detect the load fault"

    iid = incs[0]
    detail = c.get(f"/incidents/{iid}").json()
    assert "ground_truth_label" not in detail["incident"]
    assert detail["investigation"]["report"]["hypotheses"]
    assert c.get(f"/incidents/{iid}/report.md").status_code == 200
    r = c.post(f"/incidents/{iid}/review", json={"decision": "correct"})
    assert r.status_code == 422  # correct requires a cause
    r = c.post(f"/incidents/{iid}/review", json={"decision": "confirm", "confirmed_cause": "increased_load"})
    assert r.status_code == 200
    assert c.get(f"/incidents/{iid}").json()["incident"]["status"] == "confirmed"
