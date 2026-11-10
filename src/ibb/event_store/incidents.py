"""Incident lifecycle and event relationships.

Trigger (configs/thresholds.yaml -> incidents):
  * >= min_distinct_event_types distinct machine-event types started within lookback_s, or
  * any 'critical' event, or
  * any data-quality event (a suspect sensor must be investigated before trusting the data).
Events from the lookback period are pulled into the incident so the timeline shows what
happened *before* the trigger. An incident closes when no event has been active for
close_after_quiet_s (or at end of run).

Relationships stored: PRECEDED_BY (temporal order) and CO_OCCURRED_WITH (start within
co_occur_s). These are temporal facts, not causal claims.
"""

from __future__ import annotations

from ..config import Config
from ..memory.db import Memory
from ..schema import Event, Incident

CO_OCCUR_S = 10.0
SUPPORTING_ONLY = {"multivariate_anomaly"}  # never triggers on its own


class IncidentManager:
    def __init__(self, cfg: Config, memory: Memory, experiment_id: str, asset_id: str,
                 ground_truth_label: str | None = None):
        c = cfg.thresholds["incidents"]
        self.min_distinct = int(c["min_distinct_event_types"])
        self.lookback = float(c["lookback_s"])
        self.quiet = float(c["close_after_quiet_s"])
        self.mem = memory
        self.experiment_id = experiment_id
        self.asset_id = asset_id
        self.gt = ground_truth_label
        self.recent: list[Event] = []
        self.open: Incident | None = None
        self.closed: list[Incident] = []

    def _should_trigger(self, now: float) -> str | None:
        window = [e for e in self.recent if e.start_time >= now - self.lookback]
        crit = [e for e in window if e.severity == "critical"]
        if crit:
            return f"critical event: {crit[0].event_type}"
        dq = [e for e in window if e.is_data_quality]
        if dq:
            return f"data-quality event: {dq[0].event_type} ({dq[0].sensor_name})"
        types = {e.event_type for e in window if e.event_type not in SUPPORTING_ONLY}
        if len(types) >= self.min_distinct:
            return f"{len(types)} distinct abnormal event types: {', '.join(sorted(types))}"
        return None

    def on_event(self, e: Event, is_new: bool, now: float) -> Incident | None:
        """Call for every created/updated event. Returns an incident when one is opened."""
        if is_new:
            self.recent.append(e)
            self.recent = [x for x in self.recent if x.start_time >= now - 2 * self.lookback or x.end_time is None]
        if self.open is not None:
            if e.event_id not in self.open.event_ids:
                self.open.event_ids.append(e.event_id)
            if e.severity == "critical":
                self.open.severity = "critical"
            return None
        if not is_new:
            return None
        trig = self._should_trigger(now)
        if trig is None:
            return None
        members = [x for x in self.recent if x.start_time >= now - self.lookback]
        self.open = Incident(
            incident_id=None, asset_id=self.asset_id, experiment_id=self.experiment_id,
            start_time=min(x.start_time for x in members), end_time=None,
            severity="critical" if any(x.severity == "critical" for x in members) else "warning",
            status="open", trigger=trig, event_ids=[x.event_id for x in members], ground_truth_label=self.gt,
        )
        self.mem.save_incident(self.open)
        return self.open

    def tick(self, now: float, active_events: list[Event]) -> Incident | None:
        """Call once per window. Closes the open incident after a quiet period."""
        if self.open is None:
            return None
        if active_events:
            return None
        evs = self.mem.events_by_ids(self.open.event_ids)
        last_end = max((e.end_time or now) for e in evs) if evs else now
        if now - last_end >= self.quiet:
            return self._close(last_end)
        return None

    def flush(self, end_ts: float) -> Incident | None:
        if self.open is None:
            return None
        return self._close(end_ts)

    def _close(self, end_ts: float) -> Incident:
        inc = self.open
        assert inc is not None
        evs = self.mem.events_by_ids(inc.event_ids)
        inc.end_time = max([end_ts, *[(e.end_time or end_ts) for e in evs]])
        inc.status = "awaiting_investigation"
        self.mem.save_incident(inc)
        link_incident_events(self.mem, evs)
        self.closed.append(inc)
        self.open = None
        return inc


def link_incident_events(mem: Memory, events: list[Event]) -> None:
    evs = sorted(events, key=lambda e: (e.start_time, e.event_id))
    for i, a in enumerate(evs):
        for b in evs[i + 1:]:
            dt = b.start_time - a.start_time
            if dt <= CO_OCCUR_S:
                mem.add_event_link(b.event_id, a.event_id, "CO_OCCURRED_WITH", 1.0,
                                   f"started {dt:.0f}s apart")
    # PRECEDED_BY chain between consecutive (non co-occurring) events
    for a, b in zip(evs, evs[1:]):
        dt = b.start_time - a.start_time
        if dt > CO_OCCUR_S:
            mem.add_event_link(b.event_id, a.event_id, "PRECEDED_BY", 1.0,
                               f"{a.event_type} began {dt:.0f}s earlier (temporal order only, not causation)")
