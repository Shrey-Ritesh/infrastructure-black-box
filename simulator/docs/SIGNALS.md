# Signal catalogue

Generated from the code (`steelsim signals`). Every periodic signal the simulator publishes, grouped by unit. `sp` = the message also carries a setpoint.

Total: **287 signals**.

## utilities  (18 signals)

| equipment | signal | unit | rate [s] | sp |
|---|---|---|---|---|
| site | `ambient_temp_c` | degC | 60 |  |
| site | `ambient_rh_pct` | % | 60 |  |
| site | `cw_supply_temp_c` | degC | 5 |  |
| site | `cw_return_temp_c` | degC | 5 |  |
| site | `cw_flow_m3h` | m3/h | 5 |  |
| site | `cooling_tower_fans_running` | - | 10 |  |
| site | `cw_pump_1_pressure_bar` | bar | 2 |  |
| site | `cw_pump_1_current_a` | A | 2 |  |
| site | `cw_pump_2_pressure_bar` | bar | 2 |  |
| site | `cw_pump_2_current_a` | A | 2 |  |
| site | `cw_pump_3_pressure_bar` | bar | 2 |  |
| site | `cw_pump_3_current_a` | A | 2 |  |
| site | `compressed_air_bar` | bar | 5 |  |
| site | `o2_header_bar` | bar | 5 |  |
| site | `argon_header_bar` | bar | 5 |  |
| site | `plant_power_mw` | MW | 1 |  |
| site | `bus_voltage_kv` | kV | 1 |  |
| site | `power_factor` | - | 1 |  |

## eaf  (56 signals)

| equipment | signal | unit | rate [s] | sp |
|---|---|---|---|---|
| eaf1 | `active_power_mw` | MW | 1 |  |
| eaf1 | `arc_voltage_v` | V | 1 |  |
| eaf1 | `transformer_tap` | - | 5 |  |
| eaf1 | `electrode_current_ka_a` | kA | 1 |  |
| eaf1 | `electrode_position_mm_a` | mm | 1 |  |
| eaf1 | `electrode_current_ka_b` | kA | 1 |  |
| eaf1 | `electrode_position_mm_b` | mm | 1 |  |
| eaf1 | `electrode_current_ka_c` | kA | 1 |  |
| eaf1 | `electrode_position_mm_c` | mm | 1 |  |
| eaf1 | `transformer_oil_temp_c` | degC | 5 |  |
| eaf1 | `o2_lance_flow_nm3h` | Nm3/h | 1 | yes |
| eaf1 | `carbon_injection_kgmin` | kg/min | 1 | yes |
| eaf1 | `offgas_temp_c` | degC | 2 |  |
| eaf1 | `offgas_co_pct` | % | 2 |  |
| eaf1 | `offgas_co2_pct` | % | 2 |  |
| eaf1 | `offgas_o2_pct` | % | 2 |  |
| eaf1 | `offgas_h2_pct` | % | 2 |  |
| eaf1 | `furnace_pressure_pa` | Pa | 1 |  |
| eaf1 | `panel_water_in_c` | degC | 2 |  |
| eaf1 | `panel_1_water_out_c` | degC | 2 |  |
| eaf1 | `panel_1_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_1_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_2_water_out_c` | degC | 2 |  |
| eaf1 | `panel_2_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_2_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_3_water_out_c` | degC | 2 |  |
| eaf1 | `panel_3_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_3_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_4_water_out_c` | degC | 2 |  |
| eaf1 | `panel_4_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_4_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_5_water_out_c` | degC | 2 |  |
| eaf1 | `panel_5_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_5_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_6_water_out_c` | degC | 2 |  |
| eaf1 | `panel_6_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_6_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_7_water_out_c` | degC | 2 |  |
| eaf1 | `panel_7_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_7_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_8_water_out_c` | degC | 2 |  |
| eaf1 | `panel_8_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_8_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_9_water_out_c` | degC | 2 |  |
| eaf1 | `panel_9_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_9_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `panel_10_water_out_c` | degC | 2 |  |
| eaf1 | `panel_10_flow_in_m3h` | m3/h | 2 |  |
| eaf1 | `panel_10_flow_out_m3h` | m3/h | 2 |  |
| eaf1 | `shell_tc_1_c` | degC | 10 |  |
| eaf1 | `shell_tc_2_c` | degC | 10 |  |
| eaf1 | `shell_tc_3_c` | degC | 10 |  |
| eaf1 | `shell_tc_4_c` | degC | 10 |  |
| eaf1 | `shell_tc_5_c` | degC | 10 |  |
| eaf1 | `shell_tc_6_c` | degC | 10 |  |
| eaf1 | `energy_kwh` | kWh | 5 |  |

## lf  (9 signals)

| equipment | signal | unit | rate [s] | sp |
|---|---|---|---|---|
| lf1 | `lf_arc_power_mw` | MW | 1 |  |
| lf1 | `lf_electrode_position_mm` | mm | 1 |  |
| lf1 | `argon_flow_nlmin` | NL/min | 1 | yes |
| lf1 | `argon_pressure_bar` | bar | 1 |  |
| lf1 | `ladle_shell_temp_c_max` | degC | 30 |  |
| lf1 | `ladle_shell_temp_c_mean` | degC | 30 |  |
| lf1 | `lf_roof_water_dt_c` | degC | 2 |  |
| lf1 | `ladle_wait_time_min` | min | 10 |  |
| lf1 | `lf_energy_kwh` | kWh | 5 |  |

## caster  (107 signals)

| equipment | signal | unit | rate [s] | sp |
|---|---|---|---|---|
| strand1 | `tundish_weight_t` | t | 2 | yes |
| strand1 | `tundish_temp_c` | degC | 2 |  |
| strand1 | `superheat_c` | degC | 2 |  |
| strand1 | `ladle_gate_pct` | % | 1 |  |
| strand1 | `ladle_weight_t` | t | 2 |  |
| strand1 | `stopper_position_pct` | % | 1 |  |
| strand1 | `stopper_argon_nlmin` | NL/min | 2 |  |
| strand1 | `mould_level_mm` | mm | 0.5 | yes |
| strand1 | `casting_speed_mpm` | m/min | 1 | yes |
| strand1 | `mould_water_flow_m3h_fixed` | m3/h | 1 |  |
| strand1 | `mould_water_dt_c_fixed` | degC | 1 |  |
| strand1 | `mould_water_flow_m3h_loose` | m3/h | 1 |  |
| strand1 | `mould_water_dt_c_loose` | degC | 1 |  |
| strand1 | `mould_water_flow_m3h_left` | m3/h | 1 |  |
| strand1 | `mould_water_dt_c_left` | degC | 1 |  |
| strand1 | `mould_water_flow_m3h_right` | m3/h | 1 |  |
| strand1 | `mould_water_dt_c_right` | degC | 1 |  |
| strand1 | `mould_water_in_c` | degC | 2 |  |
| strand1 | `mould_tc_fixed_1_1_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_1_2_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_1_3_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_1_4_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_1_5_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_1_6_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_2_1_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_2_2_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_2_3_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_2_4_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_2_5_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_2_6_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_3_1_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_3_2_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_3_3_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_3_4_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_3_5_c` | degC | 1 |  |
| strand1 | `mould_tc_fixed_3_6_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_1_1_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_1_2_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_1_3_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_1_4_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_1_5_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_1_6_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_2_1_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_2_2_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_2_3_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_2_4_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_2_5_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_2_6_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_3_1_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_3_2_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_3_3_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_3_4_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_3_5_c` | degC | 1 |  |
| strand1 | `mould_tc_loose_3_6_c` | degC | 1 |  |
| strand1 | `mould_tc_left_1_1_c` | degC | 1 |  |
| strand1 | `mould_tc_left_1_2_c` | degC | 1 |  |
| strand1 | `mould_tc_left_2_1_c` | degC | 1 |  |
| strand1 | `mould_tc_left_2_2_c` | degC | 1 |  |
| strand1 | `mould_tc_left_3_1_c` | degC | 1 |  |
| strand1 | `mould_tc_left_3_2_c` | degC | 1 |  |
| strand1 | `mould_tc_right_1_1_c` | degC | 1 |  |
| strand1 | `mould_tc_right_1_2_c` | degC | 1 |  |
| strand1 | `mould_tc_right_2_1_c` | degC | 1 |  |
| strand1 | `mould_tc_right_2_2_c` | degC | 1 |  |
| strand1 | `mould_tc_right_3_1_c` | degC | 1 |  |
| strand1 | `mould_tc_right_3_2_c` | degC | 1 |  |
| strand1 | `osc_freq_hz` | Hz | 1 |  |
| strand1 | `osc_stroke_mm` | mm | 1 |  |
| strand1 | `mould_friction_kn` | kN | 1 |  |
| strand1 | `spray_flow_lmin_z1` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z1` | % | 2 |  |
| strand1 | `spray_pressure_bar_z1` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z2` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z2` | % | 2 |  |
| strand1 | `spray_pressure_bar_z2` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z3` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z3` | % | 2 |  |
| strand1 | `spray_pressure_bar_z3` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z4` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z4` | % | 2 |  |
| strand1 | `spray_pressure_bar_z4` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z5` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z5` | % | 2 |  |
| strand1 | `spray_pressure_bar_z5` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z6` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z6` | % | 2 |  |
| strand1 | `spray_pressure_bar_z6` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z7` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z7` | % | 2 |  |
| strand1 | `spray_pressure_bar_z7` | bar | 2 |  |
| strand1 | `spray_flow_lmin_z8` | L/min | 2 | yes |
| strand1 | `spray_valve_pct_z8` | % | 2 |  |
| strand1 | `spray_pressure_bar_z8` | bar | 2 |  |
| strand1 | `strand_surface_temp_c_z3` | degC | 2 |  |
| strand1 | `strand_surface_temp_c_z4` | degC | 2 |  |
| strand1 | `strand_surface_temp_c_z5` | degC | 2 |  |
| strand1 | `strand_surface_temp_c_z6` | degC | 2 |  |
| strand1 | `strand_surface_temp_c_z7` | degC | 2 |  |
| strand1 | `strand_surface_temp_c_z8` | degC | 2 |  |
| strand1 | `strand_surface_temp_c_unbending` | degC | 2 |  |
| strand1 | `shell_thickness_mm_exit` | mm | 5 |  |
| strand1 | `metallurgical_length_m` | m | 5 |  |
| strand1 | `withdrawal_torque_knm_1` | kNm | 2 |  |
| strand1 | `withdrawal_torque_knm_2` | kNm | 2 |  |
| strand1 | `withdrawal_torque_knm_3` | kNm | 2 |  |
| strand1 | `withdrawal_torque_knm_4` | kNm | 2 |  |
| strand1 | `cast_length_m` | m | 5 |  |

## reheat  (31 signals)

| equipment | signal | unit | rate [s] | sp |
|---|---|---|---|---|
| furnace1 | `zone_temp_c_preheat_top` | degC | 2 | yes |
| furnace1 | `zone_temp_c_preheat_bottom` | degC | 2 | yes |
| furnace1 | `fuel_flow_nm3h_preheat` | Nm3/h | 1 |  |
| furnace1 | `air_flow_nm3h_preheat` | Nm3/h | 1 |  |
| furnace1 | `air_fuel_ratio_preheat` | - | 2 |  |
| furnace1 | `fuel_valve_pct_preheat` | % | 1 |  |
| furnace1 | `zone_temp_c_heating_top` | degC | 2 | yes |
| furnace1 | `zone_temp_c_heating_bottom` | degC | 2 | yes |
| furnace1 | `fuel_flow_nm3h_heating` | Nm3/h | 1 |  |
| furnace1 | `air_flow_nm3h_heating` | Nm3/h | 1 |  |
| furnace1 | `air_fuel_ratio_heating` | - | 2 |  |
| furnace1 | `fuel_valve_pct_heating` | % | 1 |  |
| furnace1 | `zone_temp_c_soak_top` | degC | 2 | yes |
| furnace1 | `zone_temp_c_soak_bottom` | degC | 2 | yes |
| furnace1 | `fuel_flow_nm3h_soak` | Nm3/h | 1 |  |
| furnace1 | `air_flow_nm3h_soak` | Nm3/h | 1 |  |
| furnace1 | `air_fuel_ratio_soak` | - | 2 |  |
| furnace1 | `fuel_valve_pct_soak` | % | 1 |  |
| furnace1 | `flue_o2_pct` | % | 2 |  |
| furnace1 | `flue_co_ppm` | ppm | 2 |  |
| furnace1 | `flue_temp_c` | degC | 2 |  |
| furnace1 | `stack_temp_c` | degC | 5 |  |
| furnace1 | `furnace_pressure_pa` | Pa | 1 | yes |
| furnace1 | `damper_position_pct` | % | 1 |  |
| furnace1 | `recuperator_air_out_c` | degC | 5 |  |
| furnace1 | `recuperator_flue_in_c` | degC | 5 |  |
| furnace1 | `walking_beam_water_in_c` | degC | 5 |  |
| furnace1 | `walking_beam_water_out_c` | degC | 5 |  |
| furnace1 | `walking_beam_water_flow_m3h` | m3/h | 5 |  |
| furnace1 | `furnace_fill_count` | - | 10 |  |
| furnace1 | `pace_tph` | t/h | 10 | yes |

## mill  (66 signals)

| equipment | signal | unit | rate [s] | sp |
|---|---|---|---|---|
| hsm1 | `rougher_force_mn` | MN | 0.5 |  |
| hsm1 | `transfer_bar_temp_c` | degC | 1 |  |
| hsm1 | `roll_force_mn_f1` | MN | 0.5 |  |
| hsm1 | `motor_torque_knm_f1` | kNm | 0.5 |  |
| hsm1 | `motor_current_a_f1` | A | 0.5 |  |
| hsm1 | `roll_speed_mps_f1` | m/s | 0.5 |  |
| hsm1 | `roll_gap_mm_f1` | mm | 0.5 |  |
| hsm1 | `strip_temp_c_after_f1` | degC | 1 |  |
| hsm1 | `bearing_temp_c_f1` | degC | 2 |  |
| hsm1 | `stand_vibration_mms_f1` | mm/s | 2 |  |
| hsm1 | `roll_force_mn_f2` | MN | 0.5 |  |
| hsm1 | `motor_torque_knm_f2` | kNm | 0.5 |  |
| hsm1 | `motor_current_a_f2` | A | 0.5 |  |
| hsm1 | `roll_speed_mps_f2` | m/s | 0.5 |  |
| hsm1 | `roll_gap_mm_f2` | mm | 0.5 |  |
| hsm1 | `strip_temp_c_after_f2` | degC | 1 |  |
| hsm1 | `bearing_temp_c_f2` | degC | 2 |  |
| hsm1 | `stand_vibration_mms_f2` | mm/s | 2 |  |
| hsm1 | `roll_force_mn_f3` | MN | 0.5 |  |
| hsm1 | `motor_torque_knm_f3` | kNm | 0.5 |  |
| hsm1 | `motor_current_a_f3` | A | 0.5 |  |
| hsm1 | `roll_speed_mps_f3` | m/s | 0.5 |  |
| hsm1 | `roll_gap_mm_f3` | mm | 0.5 |  |
| hsm1 | `strip_temp_c_after_f3` | degC | 1 |  |
| hsm1 | `bearing_temp_c_f3` | degC | 2 |  |
| hsm1 | `stand_vibration_mms_f3` | mm/s | 2 |  |
| hsm1 | `roll_force_mn_f4` | MN | 0.5 |  |
| hsm1 | `motor_torque_knm_f4` | kNm | 0.5 |  |
| hsm1 | `motor_current_a_f4` | A | 0.5 |  |
| hsm1 | `roll_speed_mps_f4` | m/s | 0.5 |  |
| hsm1 | `roll_gap_mm_f4` | mm | 0.5 |  |
| hsm1 | `strip_temp_c_after_f4` | degC | 1 |  |
| hsm1 | `bearing_temp_c_f4` | degC | 2 |  |
| hsm1 | `stand_vibration_mms_f4` | mm/s | 2 |  |
| hsm1 | `roll_force_mn_f5` | MN | 0.5 |  |
| hsm1 | `motor_torque_knm_f5` | kNm | 0.5 |  |
| hsm1 | `motor_current_a_f5` | A | 0.5 |  |
| hsm1 | `roll_speed_mps_f5` | m/s | 0.5 |  |
| hsm1 | `roll_gap_mm_f5` | mm | 0.5 |  |
| hsm1 | `strip_temp_c_after_f5` | degC | 1 |  |
| hsm1 | `bearing_temp_c_f5` | degC | 2 |  |
| hsm1 | `stand_vibration_mms_f5` | mm/s | 2 |  |
| hsm1 | `roll_force_mn_f6` | MN | 0.5 |  |
| hsm1 | `motor_torque_knm_f6` | kNm | 0.5 |  |
| hsm1 | `motor_current_a_f6` | A | 0.5 |  |
| hsm1 | `roll_speed_mps_f6` | m/s | 0.5 |  |
| hsm1 | `roll_gap_mm_f6` | mm | 0.5 |  |
| hsm1 | `strip_temp_c_after_f6` | degC | 1 |  |
| hsm1 | `bearing_temp_c_f6` | degC | 2 |  |
| hsm1 | `stand_vibration_mms_f6` | mm/s | 2 |  |
| hsm1 | `looper_tension_kn_1` | kN | 0.5 | yes |
| hsm1 | `looper_tension_kn_2` | kN | 0.5 | yes |
| hsm1 | `looper_tension_kn_3` | kN | 0.5 | yes |
| hsm1 | `looper_tension_kn_4` | kN | 0.5 | yes |
| hsm1 | `looper_tension_kn_5` | kN | 0.5 | yes |
| hsm1 | `isc_water_pct` | % | 1 |  |
| hsm1 | `hydraulic_pressure_bar` | bar | 1 |  |
| hsm1 | `rot_water_flow_lmin_bank1` | L/min | 1 |  |
| hsm1 | `rot_water_flow_lmin_bank2` | L/min | 1 |  |
| hsm1 | `rot_water_flow_lmin_bank3` | L/min | 1 |  |
| hsm1 | `rot_water_flow_lmin_bank4` | L/min | 1 |  |
| hsm1 | `finish_temp_c` | degC | 1 | yes |
| hsm1 | `coil_temp_c` | degC | 1 | yes |
| hsm1 | `exit_thickness_mm` | mm | 1 | yes |
| hsm1 | `exit_width_mm` | mm | 1 | yes |
| hsm1 | `flatness_iu` | I-units | 1 |  |
