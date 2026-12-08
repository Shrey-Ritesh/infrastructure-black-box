import pytest

from ibb.event_store.incidents import IncidentManager
from ibb.memory.db import Memory
from ibb.pipeline import register_run
from ibb.schema import Event


@pytest.mark.parametrize("trigger, ended, status, incidents", [
    ("pump_head_low", 600, "applied", 2),
    ("ml_cooling_pump_wear", None, "applied", 2),      # ML alerts clear slowly after a repair
    ("pump_head_low", None, "applied", 1),             # the repair has not worked yet
    ("pump_head_low", 600, "approved", 1),
])
def test_new_fault_after_a_repair_is_a_new_incident(trigger, ended, status, incidents):
    """It must get its own investigation, not be hidden in the incident that was already fixed."""
    mem = Memory(":memory:")
    register_run(mem, "steel01", "run", "simulator")
    mgr = IncidentManager({"lookback_s": 3600, "close_after_quiet_s": 3600, "investigate_after_s": 0}, mem, "run", "steel01.utilities")

    def event(kind, start, end):
        e = Event(None, "steel01.utilities", "run", start, end, kind, "", kind, 1.0, 1.0, 1.0, "rule", 1.5, "warning", details={"supporting": False})
        e.event_id = mem.save_event(e) or e.event_id
        return e

    mgr.on_event(event(trigger, 0, ended), True, 600)
    first = mgr.tick(600, [])[0]
    mem.set_command_status(mem.add_command("run", first.incident_id, {"target": "pump"}, "test"), status)
    fan = event("cooling_fans_down", 1200, None)
    mgr.on_event(fan, True, 1200)
    due, _ = mgr.tick(1200, [fan])
    assert len(mem.incidents()) == incidents
    assert (due is not None and due.event_ids == [fan.event_id]) == (incidents == 2)
