# Wiring (ESP32 DevKit V1)

Default pins are set in `firmware/esp32_sensor_reader/config.h`. Change them there if your board differs.

| Sensor | Part (suggested) | ESP32 pin | Notes |
|---|---|---|---|
| Vibration | MPU6050 (GY-521) | SDA 21, SCL 22, 3V3, GND | Rigidly screw/epoxy to the motor body or mount, always in the **same place and orientation**. Double-sided tape damps the signal. |
| Current | ACS712-05B (5 A) | OUT -> divider -> GPIO 34 | ACS712 runs on 5 V and outputs up to 5 V. Use a divider (e.g. 10 k top / 20 k bottom, ratio 2/3) so the ADC sees ≤ 3.3 V. Wire it **in series with the motor supply**. Pick a sensor rated above stall current. |
| Current (alternative) | INA219 | SDA 21, SCL 22 | Set `CURRENT_SENSOR_ACS712 0`. Better resolution at small currents, high-side, shares the I2C bus. |
| Temperature | DS18B20 (TO-92 or probe) | DATA GPIO 4, 4.7 kΩ pull-up to 3V3 | Clamp to the motor casing with thermal paste. Record the exact location. |
| RPM | A3144 hall + magnet, or TCRT5000/slot opto | GPIO 27 (input pull-up) | One magnet = `PULSES_PER_REV 1`. Keep the magnet balanced (or use two opposite magnets, `PULSES_PER_REV 2`). |
| Flow (pump only) | YF-S201 | GPIO 26 | Set `USE_FLOW_SENSOR 1` and check pulses per L/min. |
| Motor power | Correctly rated driver/MOSFET + separate PSU | - | The ESP32 does **not** switch the motor in this firmware. Common ground between ESP32 and sensor supplies, not through the motor's return path. |

## Bring-up checklist

1. Flash with `SIMULATE_SENSORS 1` and run `ibb record --duration 30 --no-detect` to prove the USB/serial path.
2. Add sensors one at a time. Watch `Serial Monitor` (115200) for `# WARNING` lines.
3. **Boot with the motor OFF.** The ACS712 zero-current offset is calibrated at startup.
4. Check each reading against a reference: clamp meter (current), thermometer (temp), phone tachometer app or strobe (RPM).
5. Record the sensor locations, mounting method and photos in `data/experiment_log.csv` notes.

## Arduino setup

* Board package: *esp32 by Espressif* (≥ 2.0). Board: *ESP32 Dev Module*.
* Libraries: `OneWire`, `DallasTemperature`. Optional: `Adafruit INA219` (INA219), `PubSubClient` (MQTT).
* macOS serial port: `/dev/cu.usbserial-*` or `/dev/cu.SLAB_USBtoUART`. Set it in `configs/sensors.yaml` or pass `--port`.

## MQTT instead of USB (optional)

Set `USE_MQTT 1` plus the Wi-Fi/broker settings, run a broker (`brew install mosquitto && mosquitto`), then
`ibb record --source mqtt`. USB serial stays active as well.
