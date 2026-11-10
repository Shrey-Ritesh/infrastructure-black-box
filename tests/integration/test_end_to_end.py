from pathlib import Path
from types import SimpleNamespace

from ibb.acquisition.simulator import ScenarioSpec, simulate_run
from ibb.agent.coordinator import investigate
from ibb.pipeline import ingest_run


def _run(cfg, world, label, seed, eid):
    s, tr = simulate_run(ScenarioSpec(label, seed=seed, start_ts=world["t"] + seed * 1000))
    return ingest_run(cfg, world["mem"], s, eid, "simulator", tr, "test")


def test_normal_run_has_no_incident(cfg, world):
    assert _run(cfg, world, "normal", 901, "t-normal") == []


def test_imbalance_detected_investigated_and_evidence_linked(cfg, world):
    incs = _run(cfg, world, "mechanical_imbalance", 902, "t-imb")
    assert len(incs) == 1
    mem = world["mem"]
    res = investigate(cfg, mem, incs[0].incident_id, world["baseline"], mode="full")
    rep = res["report"]
    inc = mem.incident(incs[0].incident_id)
    assert rep["hypotheses"][0]["cause"] == "mechanical_imbalance"
    cited = {e for h in rep["hypotheses"] for e in h["supporting_event_ids"] + h["contradicting_event_ids"]}
    assert cited <= set(inc["event_ids"])
    assert rep["similar_incidents"] and rep["similar_incidents"][0]["confirmed_cause"]
    assert Path(res["markdown_path"]).exists()
    assert mem.incident(inc["incident_id"])["status"] == "awaiting_review"
    # first machine event in the timeline is vibration (temporal reconstruction)
    first = next(e for e in mem.events_by_ids(inc["event_ids"]) if e.event_type != "multivariate_anomaly")
    assert first.sensor_name == "vibration"


def test_sensor_fault_is_not_blamed_on_machine(cfg, world):
    incs = _run(cfg, world, "sensor_fault", 903, "t-sf")
    res = investigate(cfg, world["mem"], incs[0].incident_id, world["baseline"], mode="current_incident",
                      write_markdown=False)
    assert res["report"]["hypotheses"][0]["cause"] == "sensor_fault"


# ------------------------------------------------------------------ LLM coordinator with a fake client
def _block(**kw):
    return SimpleNamespace(**kw)


class FakeClient:
    """Scripted stand-in for anthropic.Anthropic(): timeline -> bad report -> fixed report."""

    def __init__(self, incident_id, good_ids):
        self.calls = 0
        self.iid, self.ids = incident_id, good_ids
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def _report(self, ids):
        return {"incident_id": self.iid, "verdict": "diagnosed", "summary": f"Vibration rose first [E{ids[0]}].",
                "timeline": [], "hypotheses": [
                    {"cause": "mechanical_imbalance", "rank": 1, "confidence": 0.8, "supporting_event_ids": ids,
                     "contradicting_event_ids": [], "reasoning": "smooth vibration rise first"},
                    {"cause": "loose_mounting", "rank": 2, "confidence": 0.2, "supporting_event_ids": [],
                     "contradicting_event_ids": [], "reasoning": "no impulsive pattern"}],
                "similar_incidents": [], "recommended_inspections": ["check rotor"], "missing_evidence": [],
                "caveats": []}

    def create(self, **kw):
        self.calls += 1
        usage = SimpleNamespace(input_tokens=10, output_tokens=10)
        assert kw["thinking"] == {"type": "adaptive"} and all(t.get("strict") for t in kw["tools"])
        if self.calls == 1:
            content = [_block(type="tool_use", id="t1", name="get_incident_timeline", input={"incident_id": self.iid})]
        elif self.calls == 2:
            content = [_block(type="tool_use", id="t2", name="submit_report", input=self._report([424242]))]
        else:
            last = kw["messages"][-1]["content"][0]
            assert last.get("is_error") and "424242" in last["content"]
            content = [_block(type="tool_use", id="t3", name="submit_report", input=self._report(self.ids[:1]))]
        return SimpleNamespace(stop_reason="tool_use", content=content, usage=usage)


def test_llm_coordinator_validation_loop(cfg, world):
    incs = _run(cfg, world, "mechanical_imbalance", 904, "t-llm")
    iid = incs[0].incident_id
    ids = world["mem"].incident(iid)["event_ids"]
    fake = FakeClient(iid, ids)
    res = investigate(cfg, world["mem"], iid, world["baseline"], mode="llm", llm_client=fake, write_markdown=False)
    assert fake.calls == 3 and res["mode"] == "llm"
    assert res["report"]["hypotheses"][0]["supporting_event_ids"] == ids[:1]


def test_llm_failure_falls_back_to_deterministic(cfg, world):
    incs = _run(cfg, world, "increased_load", 905, "t-llm-fb")

    class Broken:
        beta = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
            stop_reason="refusal", content=[], usage=SimpleNamespace(input_tokens=0, output_tokens=0))))

    res = investigate(cfg, world["mem"], incs[0].incident_id, world["baseline"], mode="llm", llm_client=Broken(),
                      write_markdown=False)
    assert res["mode"] == "full" and "fell back" in " ".join(res["report"]["caveats"])
