# Telemetry

What each plant unit sends to the server, and how each value is produced.

> **Implemented.** The tables below describe the signals and how they are generated. The exact,
> complete list (287 signals, with units and rates) is generated from the code in
> [SIGNALS.md](SIGNALS.md). Run `steelsim signals` to print it.

The simulator sends **measurements, setpoints, actuator outputs and process events**, which is what a
real plant's sensors and PLCs expose. It does not send alarms, anomaly scores or fault labels.

## 0. How every value is produced

```
Scenario conditions ──▶ Physics state ──▶ Controllers / actuators ──▶ Sensor layer ──▶ Publisher
(inputs, parameters)    (true temps,       (PID outputs, valve %,      (noise, lag,      (JSON envelope,
                         flows, levels)     power, speeds)              offset, dropout)   per-signal rate)
```

| Kind | Examples | How it is generated |
|---|---|---|
| **State** | bath, zone and strand temperatures; mould level; tundish weight | Differential equations integrated every physics step (dt = 0.5 s) |
| **Actuator** | valve %, fuel flow, arc power, stopper position, drive speed | PID or sequence logic output, clamped and rate-limited |
| **Setpoint** | casting speed SP, zone temperature SP, spray flow SP | From the production plan, recipe tables or commands |
| **Derived** | water ΔT, air/fuel ratio, energy per tonne, shell thickness | Calculated from other values, as a plant's DCS would |
| **Spot** | bath temperature dip, chemistry (C, Mn, Si, S, Al) | Discrete events; lab results arrive 3–5 min after sampling |
| **Condition** | bearing temperature, vibration RMS, motor current | Load-dependent base + slow wear progression + noise |
| **Event** | phase change, ladle arrived, slab cut, coil finished | Discrete messages when plant state changes |

All periodic values pass through the sensor layer (noise, lag, offset, quantisation, dropouts).
Sending **setpoints and actuator outputs next to measurements** matters for Phase 2: "temperature
rising with the cooling valve at 100%" and "temperature rising with the valve at 40%" mean different
things.

---

## 1. Electric Arc Furnace (EAF)

Heat cycle ~45–60 min. Phases: `charging → bore_in → melting → refining → tapping → idle`.

| Signal | Unit | Rate | Generated from |
|---|---|---|---|
| `active_power_mw` | MW | 1 s | Voltage tap × current × power factor; profile per phase |
| `arc_voltage_v` | V | 1 s | Transformer tap and arc length |
| `electrode_current_ka_{a,b,c}` | kA | 1 s | Electrode regulator; noisy during bore-in, steady at flat bath |
| `electrode_position_mm_{a,b,c}` | mm | 1 s | Regulator PID output; slow drift from consumption |
| `transformer_tap` | – | 5 s | Phase recipe |
| `transformer_oil_temp_c` | °C | 5 s | I²R heating vs oil cooler |
| `o2_lance_flow_nm3h` | Nm³/h | 1 s | Phase recipe setpoint |
| `carbon_injection_kgmin` | kg/min | 1 s | Phase recipe setpoint |
| `offgas_temp_c` | °C | 2 s | Reaction heat and post-combustion |
| `offgas_co_pct`, `offgas_co2_pct`, `offgas_o2_pct`, `offgas_h2_pct` | % | 2 s | Carbon–oxygen reaction rate, air ingress, moisture |
| `furnace_pressure_pa` | Pa | 1 s | Fan suction vs gas generation |
| `panel_water_in_c` (common header), `panel_{n}_water_out_c` (n = 1…10) | °C | 2 s | Panel heat load ∝ arc radiation exposure |
| `panel_{n}_flow_in_m3h`, `panel_{n}_flow_out_m3h` | m³/h | 2 s | Pump and circuit hydraulics |
| `shell_tc_{n}_c` | °C | 10 s | Conduction through refractory (depends on lining thickness) |
| `energy_kwh` (cumulative per heat) | kWh | 5 s | Integrated active power |
| Spot: `bath_temp_c` | °C | event (dip) | Bath energy balance incl. latent heat |
| Spot: `bath_c_pct` | % | event (lab) | Decarburisation rate |
| Events | – | – | `heat_start` (grade, scrap mix), `phase_change`, `bucket_charged`, `temp_dip`, `lab_result`, `tap_end` (tapped mass, temperature, kWh, kWh/t, tap-to-tap), `electrode_addition` |

## 2. Ladle Furnace (LF) and ladle fleet

| Signal | Unit | Rate | Generated from |
|---|---|---|---|
| `lf_arc_power_mw` | MW | 1 s | Reheating demand toward target temperature |
| `argon_flow_nlmin` | NL/min | 1 s | Stirring setpoint |
| `argon_pressure_bar` | bar | 1 s | Flow vs porous plug permeability |
| `ladle_shell_temp_c` (max, mean from scanner) | °C | 30 s | Shell conduction; depends on lining age |
| `lf_electrode_position_mm`, `lf_roof_water_dt_c`, `lf_energy_kwh` | – | 1–5 s | Arc on/off, roof heat load, integrated power |
| `ladle_wait_time_min` | min | 10 s | Orchestrator |
| Spot: `steel_temp_c` | °C | event (dip) | Heat loss vs arc reheating |
| Spot: `chem_{c,mn,si,s,al}_pct` | % | event (lab, delayed) | Additions and desulphurisation |
| Events | – | – | `ladle_arrived` (incl. ladle preheat temperature and lining age), `temp_dip`, `alloy_added` (material, kg), `lab_result`, `ladle_to_caster` |

## 3. Continuous Caster

| Signal | Unit | Rate | Generated from |
|---|---|---|---|
| `tundish_weight_t` | t | 2 s | Mass balance |
| `tundish_temp_c` | °C | 2 s | Ladle temperature, heat loss |
| `superheat_c` | °C | 2 s | Tundish temperature − liquidus of the steel in the tundish (mixes gradually after a grade change) |
| `ladle_gate_pct`, `ladle_weight_t` | %, t | 1–2 s | Slide-gate PID holding tundish weight; steel left in the ladle |
| `stopper_position_pct`, `stopper_argon_nlmin` | %, NL/min | 1–2 s | Mould level PID output |
| `mould_level_mm` | mm | 0.5 s | Inflow − outflow, plus turbulence noise |
| `casting_speed_mpm` and `casting_speed_sp_mpm` | m/min | 1 s | Drive, setpoint from plan or command |
| `mould_water_flow_m3h_{face}` | m³/h | 1 s | Pump and valve |
| `mould_water_dt_c_{face}` | °C | 1 s | Heat flux ÷ (flow × cp) |
| `mould_water_in_c` | °C | 2 s | Closed mould circuit, follows plant cooling water |
| `mould_tc_{face}_{row}_{col}_c` (broad faces 3 × 6, narrow faces 3 × 2 = 48) | °C | 1 s | Local heat flux from shell |
| `osc_freq_hz`, `osc_stroke_mm`, `mould_friction_kn` | – | 1 s | Tied to casting speed; lubrication |
| `spray_flow_lmin_z{1..8}` and setpoints, `spray_valve_pct_z{n}`, `spray_pressure_bar_z{n}` | L/min, %, bar | 2 s | Spray table vs speed; flow PID → valve; nozzle capacity sets the pressure needed |
| `strand_surface_temp_c_z{3..8}`, `strand_surface_temp_c_unbending` (pyrometers) | °C | 2 s | 1D strand thermal model |
| `metallurgical_length_m` (model value), `cast_length_m` | m | 5 s | Solidification model; length since last cut |
| `shell_thickness_mm_exit` (model value) | mm | 5 s | Solidification model |
| `withdrawal_torque_knm_{n}` | kNm | 2 s | Strand resistance |
| Events | – | – | `cast_start`, `ladle_open`, `ladle_close`, `slab_cut` (ID, length, weight, surface temperature), `cast_end` |

## 4. Reheating furnace

| Signal | Unit | Rate | Generated from |
|---|---|---|---|
| `zone_temp_c_{zone}_{top,bottom}` and setpoints | °C | 2 s | Zone heat balance |
| `fuel_flow_nm3h_{zone}`, `fuel_valve_pct_{zone}` | Nm³/h, % | 1 s | Zone temperature PID → valve |
| `air_flow_nm3h_{zone}` | Nm³/h | 1 s | Air/fuel ratio controller |
| `air_fuel_ratio_{zone}` | – | 2 s | Derived |
| `flue_o2_pct`, `flue_co_ppm`, `flue_temp_c`, `stack_temp_c` | – | 2–5 s | Combustion stoichiometry; stack = after recuperator |
| `damper_position_pct` | % | 1 s | Furnace pressure PID |
| `furnace_pressure_pa` | Pa | 1 s | Damper vs flue gas volume |
| `recuperator_air_out_c`, `recuperator_flue_in_c` | °C | 5 s | Heat exchanger effectiveness |
| `walking_beam_water_in_c`, `_out_c`, `_flow_m3h` | °C, m³/h | 5 s | Skid cooling heat load |
| `furnace_fill_count`, `pace_tph` | –, t/h | 10 s | Orchestrator |
| Events | – | – | `slab_charged` (ID, entry temp), `slab_discharged` (ID, surface temp, est. core temp, residence time) |

## 5. Hot rolling mill

Per finishing stand F1–F6 unless noted. Roughing adds `rougher_force_mn` and `transfer_bar_temp_c`.

| Signal | Unit | Rate | Generated from |
|---|---|---|---|
| `roll_force_mn_f{n}` | MN | 0.5 s | Flow stress × contact area (temperature- and grade-dependent) |
| `motor_torque_knm_f{n}`, `motor_current_a_f{n}` | – | 0.5 s | From force, speed and reduction |
| `roll_speed_mps_f{n}`, `roll_gap_mm_f{n}` | – | 0.5 s | Mass flow and schedule |
| `strip_temp_c_after_f{n}` | °C | 1 s | Radiation, contact cooling, deformation heat |
| `looper_tension_kn_{n}` | kN | 0.5 s | Speed mismatch between stands |
| `bearing_temp_c_f{n}`, `stand_vibration_mms_f{n}` | – | 2 s | Load + hours run + wear progression |
| `hydraulic_pressure_bar` | bar | 1 s | AGC system |
| `isc_water_pct` | % | 1 s | Interstand cooling, PID on finishing temperature |
| `rot_water_flow_lmin_bank{n}` | L/min | 1 s | Coiling temperature control |
| `finish_temp_c`, `coil_temp_c` | °C | 1 s | Pyrometers |
| `exit_thickness_mm`, `exit_width_mm`, `flatness_iu` | – | 1 s | Gauges |
| Events | – | – | `bar_entry`, `coil_complete` (coil ID, slab ID, product, weight) |

## 6. Utilities and environment

| Signal | Unit | Rate | Generated from |
|---|---|---|---|
| `ambient_temp_c`, `ambient_rh_pct` | – | 60 s | Daily and seasonal profile |
| `cw_supply_temp_c`, `cw_return_temp_c`, `cw_flow_m3h`, `cooling_tower_fans_running` | – | 5–10 s | Cooling tower model vs plant heat load and ambient |
| Events | – | – | `shift_change` |
| `cw_pump_{n}_pressure_bar`, `cw_pump_{n}_current_a` | – | 2 s | Pump curve |
| `compressed_air_bar`, `o2_header_bar`, `argon_header_bar` | bar | 5 s | Supply vs demand |
| `plant_power_mw`, `bus_voltage_kv`, `power_factor` | – | 1 s | Sum of loads |

---

## 7. Message format

### Topics

```
plant/{plant_id}/{unit}/{equipment}/telemetry   periodic signals
plant/{plant_id}/{unit}/{equipment}/events      phase changes, spot measurements, material events
plant/{plant_id}/commands                       inbound: setpoint and mode changes (M10)
plant/{plant_id}/commands/ack                   outbound: command_applied / command_rejected
sim/{plant_id}/scenario                         conditions the scenario applied (evaluation only;
                                                not for the server's live pipeline)
```

`unit` ∈ `eaf`, `lf`, `caster`, `reheat`, `mill`, `utilities`.

### Telemetry message

Signals that share a rate on the same equipment are batched into one message.

```json
{
  "schema": "steelsim.telemetry/1",
  "ts": "2026-12-05T11:30:01.000Z",
  "seq": 48213,
  "plant": "steel01",
  "unit": "caster",
  "equipment": "strand1",
  "material": {"heat_id": "H26-0815", "ladle_id": "L07"},
  "signals": {
    "mould_level_mm":       {"v": -2.4,  "q": "good"},
    "stopper_position_pct": {"v": 61.8,  "q": "good"},
    "casting_speed_mpm":    {"v": 1.20,  "sp": 1.20, "q": "good"},
    "tundish_temp_c":       {"v": 1548.3, "q": "good"},
    "spray_flow_lmin_z3":   {"v": 112.0, "sp": 140.0, "q": "good"},
    "strand_surface_temp_c_z3": {"v": null, "q": "missing"}
  }
}
```

- `ts` is simulated time; `seq` increases per equipment stream so receivers can spot gaps.
- `v` value, `sp` setpoint where one exists, `q` transport quality only: `good`, `stale` (not updated), `bad` (out of the instrument's range), `missing`.
- Units are in the signal name suffix and listed in `configs/plant.yaml`.

### Command acknowledgement (on `plant/{plant_id}/commands/ack`)

```json
{"schema": "steelsim.command_ack/1", "ts": "2026-12-05T11:32:05.000Z", "plant": "steel01",
 "cmd_id": "c-001", "target": "caster.casting_speed_sp_mpm", "value": 0.85, "status": "accepted", "detail": "applies in 4 s"}
```
`status` is `accepted`, `applied` or `rejected` (with the reason in `detail`).

### Event message

```json
{
  "schema": "steelsim.event/1",
  "ts": "2026-12-05T11:31:40.000Z",
  "plant": "steel01",
  "unit": "lf",
  "equipment": "lf1",
  "material": {"heat_id": "H26-0815", "ladle_id": "L07"},
  "event": "lab_result",
  "data": {"sampled_at": "2026-12-05T11:27:10Z", "c_pct": 0.071, "mn_pct": 0.42, "s_pct": 0.009}
}
```

### Scenario log entry (not part of the telemetry stream)

```json
{"ts": "2026-12-05T04:30:00Z", "scenario": "summer_high_output",
 "action": "ramp", "target": "caster.spray_zone3.nozzle_capacity", "to": 0.7, "over_s": 7200}
```

It records what was applied to the plant, with no interpretation. The server's live pipeline must
not read it; Phase 2 evaluation may.

## 8. Data volume (rough)

287 periodic signals across the plant, most at 0.5–2 s. Batched per equipment, that is roughly
15 messages per simulated second: about 50 MB of JSONL per simulated hour (~8 GB per simulated week).
At high time-scale factors, prefer JSONL output to a local MQTT broker if throughput becomes a problem.
