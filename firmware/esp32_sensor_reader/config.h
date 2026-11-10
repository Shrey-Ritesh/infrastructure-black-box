// ---------------------------------------------------------------------------
// Infrastructure Black Box - ESP32 sensor reader configuration
// Edit pins/calibration here once the hardware is wired (see docs/wiring.md).
// ---------------------------------------------------------------------------
#pragma once

#define ASSET_ID            "motor-01"
#define SERIAL_BAUD         115200
#define PACKET_PERIOD_MS    100        // 10 Hz packets (must match configs/sensors.yaml sample_rate_hz)

// Set to 1 to emit synthetic readings with NO sensors attached (tests USB/serial -> pipeline path).
#define SIMULATE_SENSORS    0

// ---------------- Vibration: MPU6050 (or ADXL345 - see docs) on I2C ----------------
#define I2C_SDA_PIN         21
#define I2C_SCL_PIN         22
#define MPU_ADDR            0x68
#define ACCEL_BURST_SAMPLES 80         // samples per packet
#define ACCEL_BURST_US      1000       // 1 kHz burst sampling
#define ACCEL_LSB_PER_G     8192.0f    // +-4 g range

// ---------------- Current: ACS712-05B via voltage divider, or INA219 ----------------
#define CURRENT_SENSOR_ACS712 1        // 1 = ACS712 analog, 0 = INA219 (I2C 0x40)
#define CURRENT_ADC_PIN     34         // ADC1 pin (ADC2 is unusable with Wi-Fi)
#define CURRENT_SAMPLES     32
#define ACS712_MV_PER_A     185.0f     // 5 A version
#define DIVIDER_RATIO       (2.0f/3.0f)// 5 V sensor output scaled to <= 3.3 V (e.g. 10k/20k divider)
#define INA219_SHUNT_OHMS   0.1f

// ---------------- Temperature: DS18B20 on OneWire (4.7k pull-up) ----------------
#define ONEWIRE_PIN         4
#define TEMP_PERIOD_MS      1000       // 12-bit conversion takes ~750 ms

// ---------------- RPM: hall/optical sensor, open-collector output (pull-up) ----------------
#define RPM_PIN             27
#define PULSES_PER_REV      1          // magnets / slots per revolution
#define RPM_TIMEOUT_MS      500        // no pulse for this long -> rpm = 0

// ---------------- Flow (pump only): YF-S201 style hall flow meter ----------------
#define USE_FLOW_SENSOR     0
#define FLOW_PIN            26
#define FLOW_PULSES_PER_LPM 7.5f       // Hz per L/min (check your sensor's datasheet)

// ---------------- Optional Wi-Fi + MQTT transport ----------------
#define USE_MQTT            0
#define WIFI_SSID           "your-ssid"
#define WIFI_PASS           "your-password"
#define MQTT_HOST           "192.168.1.10"
#define MQTT_PORT           1883
#define MQTT_TOPIC          "ibb/motor-01/telemetry"

// Quality flag bits (must match src/ibb/schema.py)
#define Q_OUT_OF_RANGE  (1 << 0)
#define Q_MISSING       (1 << 1)
#define Q_SENSOR_ERROR  (1 << 2)
