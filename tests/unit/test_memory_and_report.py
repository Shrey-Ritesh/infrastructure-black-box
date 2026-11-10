from ibb.agent.report import validate_report
from ibb.memory.similarity import profile_similarity, sequence_similarity
from ibb.schema import Event, Incident


def _ev(mem, t, typ="vibration_rms_high", sensor="vibration"):
    e = Event(None, "motor-01", "exp", t, t + 30, typ, sensor, "vib_rms_mean", 0.5, 0.2, 9.0, "rules-v1", 9.0,
              "warning")
    mem.save_event(e)
    return e


def _setup(mem):
    mem.upsert_asset("motor-01")
    mem.create_experiment("exp", "motor-01", "test", "mechanical_imbalance")
    e1, e2 = _ev(mem, 100), _ev(mem, 150, "rpm_unstable", "rpm")
    inc = Incident(None, "motor-01", "exp", 100, 200, "warning", "awaiting_review", "test", [e1.event_id, e2.event_id],
                   ground_truth_label="mechanical_imbalance")
    mem.save_incident(inc)
    return inc, e1, e2


def _report(iid, ids, conf=(0.8, 0.2)):
    return {"incident_id": iid, "verdict": "diagnosed", "summary": "x", "timeline": [],
            "hypotheses": [{"cause": "mechanical_imbalance", "rank": 1, "confidence": conf[0], "supporting_event_ids": ids,
                            "contradicting_event_ids": [], "reasoning": ""},
                           {"cause": "loose_mounting", "rank": 2, "confidence": conf[1], "supporting_event_ids": [],
                            "contradicting_event_ids": [], "reasoning": ""}],
            "similar_incidents": [], "recommended_inspections": [], "missing_evidence": [], "caveats": []}


def test_review_sets_status_and_confirmed_cause(mem):
    inc, *_ = _setup(mem)
    mem.add_review(inc.incident_id, "confirm", "mechanical_imbalance", "tech", "")
    d = mem.incident(inc.incident_id)
    assert d["status"] == "confirmed" and d["confirmed_cause"] == "mechanical_imbalance"
    mem.add_review(inc.incident_id, "inconclusive", None, "tech", "")
    assert mem.incident(inc.incident_id)["confirmed_cause"] is None


def test_validation_rejects_invented_events(mem):
    inc, e1, e2 = _setup(mem)
    _, errors, _ = validate_report(_report(inc.incident_id, [e1.event_id, 9999]), mem, inc.incident_id, 0.45, 0.12)
    assert any("9999" in e for e in errors)
    _, errors, _ = validate_report(_report(inc.incident_id, [e1.event_id]), mem, inc.incident_id, 0.45, 0.12)
    assert errors == []


def test_validation_downgrades_overconfident_verdict(mem):
    inc, e1, _ = _setup(mem)
    rep, errors, warnings = validate_report(_report(inc.incident_id, [e1.event_id], (0.52, 0.48)), mem,
                                            inc.incident_id, 0.45, 0.12)
    assert not errors and rep["verdict"] == "inconclusive" and warnings


def test_tools_never_expose_ground_truth(mem, cfg):
    from ibb.investigation_tools.tools import InvestigationTools, ToolContext

    inc, *_ = _setup(mem)
    tools = InvestigationTools(ToolContext(mem, cfg, None))
    blob = str([tools.get_incident_overview(inc.incident_id), tools.get_incident_timeline(inc.incident_id)])
    assert "ground_truth" not in blob and "mechanical_imbalance" not in blob


def test_similarity_functions():
    assert sequence_similarity(["a", "b", "c"], ["a", "b", "c"]) == 1.0
    assert sequence_similarity(["a", "b"], ["b", "a"]) == 0.5
    assert profile_similarity({"x": 5, "y": 0}, {"x": 6, "y": 0}) > 0.99
    assert profile_similarity({"x": 5}, {"x": -5}) == 0.0
