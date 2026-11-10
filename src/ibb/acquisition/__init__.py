"""Layer 2 - sensor acquisition: ESP32 serial/MQTT sources, CSV replay, and a physics-style simulator."""

from .packet import PacketParser, parse_packet_line
from .simulator import SCENARIOS, ScenarioSpec, simulate_run

__all__ = ["PacketParser", "parse_packet_line", "SCENARIOS", "ScenarioSpec", "simulate_run"]
