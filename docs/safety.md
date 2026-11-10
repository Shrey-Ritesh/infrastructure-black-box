# Safety

The test bench is a rotating machine with electrical supply. Follow your lab's rules and get each fault
experiment approved before running it.

## Bench

* Low voltage only (≤ 12–24 V DC). Use a current-limited bench supply set just above normal running current.
* Add a fuse in the motor supply and an **easily reachable emergency stop / power switch**.
* Use a **guard** (polycarbonate or mesh cover) over every rotating part. Nobody's face or hands near the shaft while it runs.
* Clamp the motor base to the table. Tie back hair, no loose sleeves, wear eye protection.
* Keep the ESP32 and wiring away from the rotating parts and from water (pump configuration).

## Fault injection rules

| Scenario | Do | Don't |
|---|---|---|
| Imbalance | Use a purpose-made balanced disc with a **bolted** offset mass, inside the guard, at low speed first | Tape or glue loose weights. Exceed the motor's rated speed. |
| Loose mounting | Loosen a mounting screw by a defined number of turns on a fixture designed for it, at low speed | Remove fasteners completely. Let the motor walk off the bench. |
| Increased load | Use a controlled brake (friction pad with adjustment screw, or a second motor as a load) | Stall the motor or hold the shaft by hand. Exceed rated current. |
| Restricted flow (pump) | Partially close a valve within the pump's rated range | Dry-run the pump. Fully block the outlet. |
| Sensor fault | Disconnect a **sensor signal wire** with the motor **off**, or simulate it in software | Pull wires near rotating parts while running. |

* Stop immediately if there is smoke, smell, unusual noise, excessive heat (> 70 °C casing) or instability.
* Power off and wait for the shaft to stop before touching anything, including when "inspecting" after a diagnosis.

## Software boundary

The system **investigates and recommends**. It never actuates the motor. The firmware has no motor-control
code, and the AI has no tool that can affect equipment. Every recommended inspection is for a human to carry
out with the machine isolated.
