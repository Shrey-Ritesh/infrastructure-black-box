# Scenarios

18 scenarios: 8 equipment problems and 10 kinds of normal running.

## How to run one

Open two terminals. In both:

```bash
cd ~/Desktop/EL/infrastructure-black-box
source .venv/bin/activate
```

Terminal 1, leave it running:

```bash
ibb dashboard
```

Terminal 2: paste any command below.

- Run **one scenario at a time**. It stops by itself; press Ctrl+C to stop early.
- The dashboard's Plant page always shows the newest run.
- `--speed` is how many plant seconds pass per real second. Use a smaller number for more time to talk.
- Approve the fix before the "Repaired by itself" time. After that the scenario does the repair for you.

## Equipment problems

Times are real minutes after the plant starts, at the speed shown. The alert comes some time after the fault
starts, because the fault has to show in the readings and the cause has to be worked out.

| Scenario | What goes wrong | Fault starts | Repaired by itself | Run lasts |
|---|---|---|---|---|
| Blocked spray nozzles | Caster zone 3 slowly blocks | 0:45 | 3:15 | 4 min |
| Furnace water leak | Arc furnace wall panel 7 leaks | 2:00 | 3:00 | 4 min |
| Burners out | 3 of 8 heating-zone burners fail in the reheating furnace | 1:00 | 2:30 | 4 min |
| Wrong air meter | Reheating furnace gets less air than it thinks | 1:00 | 3:30 | 4 min |
| Blocked argon plug | Argon stirring in the ladle slowly gets harder | 0:20 | 3:40 | 4 min |
| Cooling water trouble | Two cooling fans off and a worn pump on a hot day | 0:40 | never | 4 min |
| Faulty sensors | Four instruments go wrong while the plant is fine | 0:30 | one of four, at 3:30 | 4 min |
| A week of wear | Bearing, furnace lining, nozzle and recuperator wear | from the start | nozzle only, every 12 plant hours | about 17 min |

```bash
# Blocked spray nozzles (best one for presenting)
ibb live --scenario caster_spray_restriction --speed 120

# Furnace water leak
ibb live --scenario eaf_panel_water --speed 90

# Burners out
ibb live --scenario reheat_burner_outage --speed 120

# Wrong air meter
ibb live --scenario reheat_air_meter_error --speed 120

# Blocked argon plug
ibb live --scenario lf_porous_plug_wear --speed 180

# Cooling water trouble
ibb live --scenario utilities_constrained --speed 180

# Faulty sensors
ibb live --scenario instrument_conditions --speed 120

# A week of wear
ibb live --scenario equipment_wear_week --speed 600
```

## Normal running

The plant has no fault here, so `ibb` should stay quiet. Each run lasts about 4 minutes, except the quick check
(30 seconds).

```bash
# Quick check: half an hour of normal running
ibb live --scenario quick_check --speed 60

# Normal day, mild weather
ibb live --scenario normal_day --speed 360

# Monsoon day: high humidity, wet scrap
ibb live --scenario normal_monsoon --speed 360

# Winter day: cool, dry air and cold nights
ibb live --scenario normal_winter --speed 360

# Summer, high output: hot day, faster casting and rolling
ibb live --scenario summer_high_output --speed 180

# Night shift, low output: slower casting, thicker products
ibb live --scenario low_output_night --speed 180

# Grade changes: a different steel grade every 6 hours
ibb live --scenario grade_change_day --speed 360

# Hot charging: most slabs go straight from caster to furnace
ibb live --scenario hot_charge_day --speed 360

# Cold charging: all slabs cool in the yard first
ibb live --scenario cold_charge_day --speed 360

# Scrap shortage: more sponge iron (DRI) and pig iron
ibb live --scenario high_dri_scrap --speed 180
```

## After a run

```bash
ibb incidents              # list incidents and their numbers
ibb investigate 16         # print the report for incident 16
ibb approve 16             # approve its fix (only while the plant is running)
```

## Checked so far

- All 18 passed the simulator's own checks (`simulator/docs/SCENARIO_RESULTS.md`).
- `ibb` found the main fault in all 8 problem scenarios, and raised no alarm in the 10 normal ones. Other random seeds
  can give a false alarm now and then.
- All 8 problem scenarios were run live, approving each proposed fix. Two to know about:
  - **A week of wear** raises more than 20 alerts, and a few are vague ML "sensor fault" alerts with no fix to approve.
    Not a good one to present.
  - **Faulty sensors:** three of the four are found and repaired. The noisy mould level sensor is not named, so the
    caster incident stays on "Fix applied, checking".
