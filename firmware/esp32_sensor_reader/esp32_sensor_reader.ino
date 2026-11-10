// ---------------------------------------------------------------------------
// Infrastructure Black Box - ESP32 sensor acquisition firmware
//
// Reads vibration (MPU6050 burst -> RMS & peak), current (ACS712/INA219), temperature
// (DS18B20, non-blocking), RPM (hall/optical interrupt) and optional flow, then sends one
// JSON line per PACKET_PERIOD_MS over USB serial (and optionally MQTT):
//
// {"asset":"motor-01","seq":12,"t_ms":12345,"vib_rms":0.21,"vib_peak":0.30,"current_a":0.81,
//  "temp_c":36.2,"rpm":2994,"flow_lpm":null,"flags":0}
//
// The ESP32 only acquires, timestamps and validates. All processing, storage and AI run on
// the Raspberry Pi / laptop. The firmware never actuates the motor.
//
// Libraries (Arduino Library Manager): OneWire, DallasTemperature,
//   [INA219 only] Adafruit INA219, [MQTT only] PubSubClient
// Board: "ESP32 Dev Module" (esp32 core >= 2.0)
// ---------------------------------------------------------------------------
#include <Arduino.h>
#include <Wire.h>
#include <math.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include "config.h"

#if !CURRENT_SENSOR_ACS712
#include <Adafruit_INA219.h>
Adafruit_INA219 ina219;
#endif

#if USE_MQTT
#include <WiFi.h>
#include <PubSubClient.h>
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);
#endif

OneWire oneWire(ONEWIRE_PIN);
DallasTemperature ds18b20(&oneWire);

static uint32_t seq = 0;
static float currentZeroV = 0.0f;        // ACS712 output at 0 A, calibrated at boot (motor OFF!)
static float lastTempC = NAN;
static bool tempError = false;
static uint32_t lastTempRequest = 0;
static bool mpuOk = false;

// ---- RPM interrupt state ----
volatile uint32_t rpmLastPulseUs = 0;
volatile uint32_t rpmPeriodSumUs = 0;
volatile uint16_t rpmPeriodCount = 0;

void IRAM_ATTR onRpmPulse() {
  uint32_t now = micros();
  uint32_t dt = now - rpmLastPulseUs;
  if (rpmLastPulseUs != 0 && dt > 200) {   // debounce: ignore < 200 us (> 300k rpm)
    rpmPeriodSumUs += dt;
    rpmPeriodCount++;
  }
  rpmLastPulseUs = now;
}

#if USE_FLOW_SENSOR
volatile uint32_t flowPulses = 0;
void IRAM_ATTR onFlowPulse() { flowPulses++; }
#endif

// ---------------------------------------------------------------- MPU6050 (raw registers)
bool mpuWrite(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

bool mpuInit() {
  if (!mpuWrite(0x6B, 0x00)) return false;   // wake up
  mpuWrite(0x1C, 0x08);                       // accel +-4 g
  mpuWrite(0x1A, 0x02);                       // DLPF ~94 Hz bandwidth (anti-alias for 1 kHz)
  mpuWrite(0x19, 0x00);                       // sample rate divider
  return true;
}

bool mpuReadAccel(float &ax, float &ay, float &az) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)MPU_ADDR, (uint8_t)6) != 6) return false;
  int16_t x = (Wire.read() << 8) | Wire.read();
  int16_t y = (Wire.read() << 8) | Wire.read();
  int16_t z = (Wire.read() << 8) | Wire.read();
  ax = x / ACCEL_LSB_PER_G; ay = y / ACCEL_LSB_PER_G; az = z / ACCEL_LSB_PER_G;
  return true;
}

// Burst-sample acceleration magnitude; remove the mean (gravity + static tilt) and return the
// RMS and peak of the dynamic part. Returns false on I2C failure.
bool readVibration(float &rms, float &peak) {
  static float mag[ACCEL_BURST_SAMPLES];
  uint32_t t = micros();
  int n = 0;
  for (int i = 0; i < ACCEL_BURST_SAMPLES; i++) {
    while ((int32_t)(micros() - t) < 0) { }
    t += ACCEL_BURST_US;
    float ax, ay, az;
    if (!mpuReadAccel(ax, ay, az)) return false;
    mag[n++] = sqrtf(ax * ax + ay * ay + az * az);
  }
  float mean = 0;
  for (int i = 0; i < n; i++) mean += mag[i];
  mean /= n;
  float ss = 0, pk = 0;
  for (int i = 0; i < n; i++) {
    float d = mag[i] - mean;
    ss += d * d;
    if (fabsf(d) > pk) pk = fabsf(d);
  }
  rms = sqrtf(ss / n);
  peak = pk;
  return true;
}

// ---------------------------------------------------------------- current
float readAdcVolts() {
  uint32_t sum = 0;
  for (int i = 0; i < CURRENT_SAMPLES; i++) sum += analogReadMilliVolts(CURRENT_ADC_PIN);
  return (sum / (float)CURRENT_SAMPLES) / 1000.0f;
}

float readCurrentA(bool &ok) {
  ok = true;
#if CURRENT_SENSOR_ACS712
  float vSensor = readAdcVolts() / DIVIDER_RATIO;
  float amps = (vSensor - currentZeroV) * 1000.0f / ACS712_MV_PER_A;
  return fabsf(amps);   // DC motor: direction not needed
#else
  float ma = ina219.getCurrent_mA();
  if (isnan(ma)) { ok = false; return NAN; }
  return fabsf(ma) / 1000.0f;
#endif
}

// ---------------------------------------------------------------- temperature (non-blocking)
void serviceTemperature() {
  uint32_t now = millis();
  if (now - lastTempRequest >= TEMP_PERIOD_MS) {
    float t = ds18b20.getTempCByIndex(0);       // result of the previous request
    if (t == DEVICE_DISCONNECTED_C || t == 85.0f) { tempError = true; }  // 85.0 = power-on reset value
    else { lastTempC = t; tempError = false; }
    ds18b20.requestTemperatures();               // start next conversion (returns immediately)
    lastTempRequest = now;
  }
}

// ---------------------------------------------------------------- RPM
float readRpm() {
  noInterrupts();
  uint32_t sum = rpmPeriodSumUs, cnt = rpmPeriodCount, last = rpmLastPulseUs;
  rpmPeriodSumUs = 0; rpmPeriodCount = 0;
  interrupts();
  if ((micros() - last) > RPM_TIMEOUT_MS * 1000UL) return 0.0f;
  if (cnt == 0) return NAN;   // no complete period in this packet (very low speed)
  float periodUs = sum / (float)cnt;
  return 60.0e6f / (periodUs * PULSES_PER_REV);
}

// ---------------------------------------------------------------- output
void appendNum(String &s, const char *key, float v, int digits) {
  s += ",\""; s += key; s += "\":";
  if (isnan(v)) s += "null"; else s += String(v, digits);
}

void publish(const String &line) {
  Serial.println(line);
#if USE_MQTT
  if (mqtt.connected()) mqtt.publish(MQTT_TOPIC, line.c_str());
#endif
}

#if USE_MQTT
void ensureMqtt() {
  if (WiFi.status() != WL_CONNECTED) return;
  if (!mqtt.connected()) mqtt.connect(ASSET_ID);
  mqtt.loop();
}
#endif

// ---------------------------------------------------------------- setup / loop
void setup() {
  Serial.begin(SERIAL_BAUD);
  delay(300);
  Serial.println("# Infrastructure Black Box sensor reader starting");   // lines starting '#' are ignored by host

#if !SIMULATE_SENSORS
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN, 400000);
  mpuOk = mpuInit();
  if (!mpuOk) Serial.println("# WARNING: MPU6050 not found");

#if CURRENT_SENSOR_ACS712
  analogReadResolution(12);
  analogSetPinAttenuation(CURRENT_ADC_PIN, ADC_11db);
  // Zero-current calibration: MOTOR MUST BE OFF during boot.
  float acc = 0;
  for (int i = 0; i < 20; i++) { acc += readAdcVolts() / DIVIDER_RATIO; delay(5); }
  currentZeroV = acc / 20.0f;
  Serial.printf("# ACS712 zero offset: %.4f V\n", currentZeroV);
#else
  if (!ina219.begin()) Serial.println("# WARNING: INA219 not found");
#endif

  ds18b20.begin();
  ds18b20.setResolution(12);
  ds18b20.setWaitForConversion(false);
  ds18b20.requestTemperatures();
  lastTempRequest = millis();

  pinMode(RPM_PIN, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(RPM_PIN), onRpmPulse, FALLING);
#if USE_FLOW_SENSOR
  pinMode(FLOW_PIN, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(FLOW_PIN), onFlowPulse, FALLING);
#endif
#endif

#if USE_MQTT
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(512);
#endif
}

void loop() {
  static uint32_t nextPacket = millis();
  while ((int32_t)(millis() - nextPacket) < 0) { }
  nextPacket += PACKET_PERIOD_MS;
  uint32_t tMs = millis();
  int flags = 0;
  bool err = false;
  float vibRms = NAN, vibPeak = NAN, amps = NAN, tempC = NAN, rpm = NAN, flow = NAN;

#if SIMULATE_SENSORS
  float t = tMs / 1000.0f;
  vibRms = 0.20f + 0.008f * (random(-100, 100) / 100.0f);
  vibPeak = vibRms * (1.45f + 0.05f * (random(-100, 100) / 100.0f));
  amps = 0.80f + 0.01f * (random(-100, 100) / 100.0f);
  tempC = 35.5f + 0.2f * sinf(t / 60.0f);
  rpm = 3000.0f + 6.0f * (random(-100, 100) / 100.0f);
#else
  if (mpuOk && readVibration(vibRms, vibPeak)) {
    // ok
  } else {
    err = true; flags |= Q_SENSOR_ERROR;
    mpuOk = mpuInit();     // try to recover the I2C device
  }
  bool okI;
  amps = readCurrentA(okI);
  if (!okI) { err = true; flags |= Q_SENSOR_ERROR; }
  serviceTemperature();
  tempC = tempError ? NAN : lastTempC;
  if (tempError) { err = true; flags |= Q_SENSOR_ERROR; }
  rpm = readRpm();
#if USE_FLOW_SENSOR
  noInterrupts(); uint32_t p = flowPulses; flowPulses = 0; interrupts();
  flow = (p * (1000.0f / PACKET_PERIOD_MS)) / FLOW_PULSES_PER_LPM;
#endif
#endif

  if (isnan(vibRms) || isnan(amps) || isnan(tempC) || isnan(rpm)) flags |= Q_MISSING;

  String line;
  line.reserve(220);
  line += "{\"asset\":\"" ASSET_ID "\",\"seq\":"; line += seq++;
  line += ",\"t_ms\":"; line += tMs;
  appendNum(line, "vib_rms", vibRms, 4);
  appendNum(line, "vib_peak", vibPeak, 4);
  appendNum(line, "current_a", amps, 4);
  appendNum(line, "temp_c", tempC, 3);
  appendNum(line, "rpm", rpm, 1);
  appendNum(line, "flow_lpm", flow, 2);
  line += ",\"flags\":"; line += flags;
  if (err) line += ",\"err\":1";
  line += "}";
  publish(line);

#if USE_MQTT
  ensureMqtt();
#endif
}
