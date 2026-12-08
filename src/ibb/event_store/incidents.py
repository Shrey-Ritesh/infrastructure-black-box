"""Incident lifecycle for one plant unit.

Any non-supporting event opens an incident; recent earlier events are pulled in so the timeline shows what
came first. It is investigated while still open (so a fix can be approved) and closes once the unit has been
quiet for close_after_quiet_s. Links between events are temporal facts, not causal claims.
"""

from __future__ import annotations

from ..investigation_tools.knowledge import ML_PREFIX
from ..memory.db import Memory
from ..schema import Event, Incident

CO_OCCUR_S = 180.0


class IncidentManager:
    def __init__(self, cfg: dict, mem: Memory, experiment_id: str, asset: str, ground_truth_label: str | None = None):
        self.lookback = float(cfg["lookback_s"])
        self.quiet = float(cfg["close_after_quiet_s"])
        self.investigate_after = float(cfg["investigate_after_s"])
        self.mem, self.experiment_id, self.asset, self.gt = mem, experiment_id, asset, ground_truth_label
        self.recent: list[Event] = []
        self.open: Incident | None = None
        self.opened_at = 0.0
        self.closed: list[Incident] = []
        self._types_investigated: set[str] | None = None

    def _types(self) -> set[str]:
        return {e.event_type for e in self.mem.events_by_ids(self.open.event_ids)} if self.open else set()

    def ml_may_raise(self) -> bool:
        """ML alerts open or extend their own incidents, never one the rules are already handling."""
        return self.open is None or self._repaired() or all(t.startswith(ML_PREFIX) for t in self._types())

    def _repaired(self) -> bool:
        """The approved fix was applied and the main readings recovered, so anything new is a new problem.

        ML alerts are ignored: they need half an hour of new readings to clear."""
        cmds = [c for c in self.mem.commands(incident_id=self.open.incident_id) if c["status"] != "rejected"]
        return (bool(cmds) and all(c["status"] == "applied" for c in cmds)
                and all(e.end_time is not None for e in self.mem.events_by_ids(self.open.event_ids)
                        if not e.details.get("supporting") and not e.event_type.startswith(ML_PREFIX)))

    def _evidence_after_ml(self) -> bool:
        """Investigated on an ML alert alone, and now an alarm limit has been passed too."""
        return (bool(self._types_investigated) and all(t.startswith(ML_PREFIX) for t in self._types_investigated)
                and any(not t.startswith(ML_PREFIX) for t in self._types())
                and not self.mem.commands(incident_id=self.open.incident_id)
                and self.mem.incident(self.open.incident_id)["status"] in ("open", "awaiting_review"))

    def on_event(self, e: Event, is_new: bool, now: float) -> None:
        if not is_new:
            return
        self.recent = [x for x in self.recent if x.end_time is None or x.end_time >= now - self.lookback] + [e]
        if self.open is not None and not e.details.get("supporting") and self._repaired():
            self.close(max(x.end_time or now for x in self.mem.events_by_ids(self.open.event_ids)))
        if self.open is not None:
            self.open.event_ids.append(e.event_id)
            if e.severity == "critical":
                self.open.severity = "critical"
            self.mem.save_incident(self.open)
            return
        if e.details.get("supporting"):
            return
        taken = {i for inc in self.closed for i in inc.event_ids}
        members = [x for x in self.recent if x.event_id not in taken]
        self.open = Incident(None, self.asset, self.experiment_id, min(x.start_time for x in members), None,
                             "critical" if any(x.severity == "critical" for x in members) else "warning", "open",
                             f"{e.event_type}{f' ({e.component})' if e.component else ''}",
                             [x.event_id for x in members], self.gt)
        self.opened_at, self._types_investigated = now, None
        self.mem.save_incident(self.open)

    def tick(self, now: float, active: list[Event]) -> tuple[Incident | None, bool]:
        """Call once per window. Returns (incident that needs investigating now, whether it just closed)."""
        if self.open is None:
            return None, False
        if not active:
            last = max((e.end_time or now) for e in self.mem.events_by_ids(self.open.event_ids))
            if now - last >= self.quiet:
                return self.close(last)
        # an ML alert has already been watched for a while before it is raised
        wait = 0.0 if self.open.trigger.startswith(ML_PREFIX) else self.investigate_after
        if (self._types_investigated is None and now - self.opened_at >= wait) or self._evidence_after_ml():
            self._types_investigated = self._types()
            link_incident_events(self.mem, self.mem.events_by_ids(self.open.event_ids))
            return self.open, False
        return None, False

    def close(self, end: float) -> tuple[Incident | None, bool]:
        """Close the open incident. It is (re)investigated if it never was, or if new kinds of evidence appeared."""
        if self.open is None:
            return None, False
        inc = self.open
        inc.end_time = end
        link_incident_events(self.mem, self.mem.events_by_ids(inc.event_ids))
        self.mem.save_incident(inc)
        needs = self._types_investigated is None or self._types() != self._types_investigated
        reviewed = self.mem.incident(inc.incident_id)["status"] in ("confirmed", "corrected", "inconclusive")
        self.closed.append(inc)
        self.open = None
        return (inc if needs and not reviewed else None), True


def link_incident_events(mem: Memory, events: list[Event]) -> None:
    evs = sorted(events, key=lambda e: (e.start_time, e.event_id))
    for a, b in zip(evs, evs[1:]):
        gap = b.start_time - a.start_time
        rel = "CO_OCCURRED_WITH" if gap <= CO_OCCUR_S else "PRECEDED_BY"
        mem.add_event_link(b.event_id, a.event_id, rel, 1.0,
                           f"{a.event_type} began {gap / 60:.0f} min earlier (temporal order only, not causation)")
