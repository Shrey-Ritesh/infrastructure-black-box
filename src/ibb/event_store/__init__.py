"""Event store: groups events into incidents and records temporal relationships."""

from .incidents import IncidentManager, link_incident_events

__all__ = ["IncidentManager", "link_incident_events"]
