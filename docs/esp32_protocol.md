# ESP32 station <-> laptop messages (DRAFT 0.1, not yet implemented)

## Roles
| Part | Job |
|---|---|
| ESP32-S3 station | Runs the test: drives the sensor inputs (sump, overhead tank, flow), reads the target PCB over UART, measures voltages / current / relay feedback, judges the electrical results |
| Laptop app | Judges the LEDs with the camera, shows the live page, stores history |

A board passes only if **both** the electrical and the LED results pass.

## Two separate serial links
1. **ESP32 <-> target PCB (UART).** Defined by the target PCB's firmware. TBD, see open points.
2. **ESP32 <-> laptop (USB serial).** This document. 115200 8N1, UTF-8 JSON, one object per
   line ending in `\n`, at most 8192 bytes.

Every message has `op`, `run` (unique per board test), `step` (number that only increases) and
`variant`. The laptop answers every message with the same `op`, `run` and `step`.

## Test flow
```
ESP32  -> BEGIN                      new board, sensor inputs at "all off"
laptop <- READY | FAIL | FIXTURE_FAULT
for each stage:
  ESP32 drives the sensor inputs, waits to settle, reads the PCB
  ESP32 -> READING                   electrical values and its verdict
  ESP32 -> CHECK   (LED stage)       or TRACE_START ... TRACE_END (water flow)
  laptop <- PASS | FAIL | FIXTURE_FAULT
ESP32  -> END
laptop <- final verdict, saved to history
```

## Messages
```json
{"op":"BEGIN","run":"ST1-000123","step":0,"variant":"WLC","board_id":"WLC-001","fw":"0.1.0"}

{"op":"READING","run":"ST1-000123","step":1,"variant":"WLC","stage":"tank_25",
 "inputs":{"sump_pct":100,"tank_pct":25,"flow":true},
 "pcb":{"sump_pct":100,"tank_pct":25,"motor":"ON"},
 "measured":{"v5":4.98,"v3v3":3.31,"current_ma":142,"relay_feedback":true},
 "ok":true,"faults":[]}

{"op":"CHECK","run":"ST1-000123","step":2,"variant":"WLC","stage":"tank_25"}

{"op":"END","run":"ST1-000123","step":20,"variant":"WLC","electrical_ok":true}
```
`inputs` is what the ESP32 drove, `pcb` is what the target reported, `measured` is what the
ESP32 measured itself. Field names and values are proposals.

Reply:
```json
{"op":"CHECK","run":"ST1-000123","step":2,"variant":"WLC","status":"FAIL",
 "reason":"LED15 should be green but is off","vision_rev":"<sha256>"}
```

Stage names are those in `variants/wlc/sequence.json`: `all_sensors_off`, `sump_25`, `sump_50`,
`sump_100`, `water_flow`, `tank_25`, `tank_50`, `tank_100_motor_off`.

## Rules
- No reply within the timeout, a bad line, or an unclear camera picture is `FIXTURE_FAULT`.
  It is never a PASS.
- The ESP32 names the stage; the expected LEDs stay on the laptop.
- `tank_100_motor_off`: the motor goes off some seconds after the tank is full, so allow 35 s.
- Water flow: keep the flow input active for at least 8 s between `TRACE_START` and `TRACE_END`.
- The ESP32 must return all driven inputs to a safe "off" state on `END`, on error, and on reset.

## Changes needed in the existing laptop code
- `BEGIN` currently requires every LED off. The WLC board has LEDs lit in its start state, so it
  must compare with the `all_sensors_off` stage instead.
- `CHECK` currently takes an LED map; it must also accept `stage`.
- `READING` and `END` are new, and readings need a database table.

## Open points
1. Target PCB UART: baud rate, message format, and what it reports. Is there firmware for it?
2. Sensor inputs: what are they electrically (contact to ground, voltage level, probe through
   water), and at what voltage? How is the flow sensor pulsed (frequency)?
3. Voltages on the PCB. ESP32 pins are 3.3 V only; anything higher needs level shifting, and
   mains on a motor relay needs isolation.
4. Limits for each voltage and current reading.
5. Does the board ID come from a barcode, or can the ESP32 read it from the PCB?
6. Who writes the ESP32 firmware?
