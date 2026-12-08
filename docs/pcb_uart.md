# Target PCB status output over UART: firmware requirement (version 1.1, draft)

For the MCU firmware of any board tested on this station. Part A is the same for every board.
Part B is filled in per board; the WLC (Nuvoton MS51) values are below.
Reference code: `docs/mcu/fct_uart.c` and `fct_uart.h`.

---

# Part A: common requirement (reuse for every board)

## A1. Link
| ID | Requirement |
|---|---|
| L-1 | UART, 115200 baud, 8 data bits, no parity, 1 stop bit (8N1). Baud error within 2 %: check this against the MCU clock (see B5). |
| L-2 | Transmit only: PCB TX and GND. The PCB never waits for, or depends on, anything received. |
| L-3 | Idle level high (normal UART). State whether TX is 3.3 V or 5 V. |
| L-4 | TX and GND reachable on a connector or test pads. |
| L-5 | Nothing else is sent on this UART: no debug text, menus or binary data. |

## A2. Frame
    $<text>*<hh><CR><LF>

| ID | Requirement |
|---|---|
| F-1 | Printable ASCII only. `<text>` contains no `$`, `*`, CR or LF, and no spaces. |
| F-2 | Fields are separated by commas. The first field is the message type (`ID` or `STAT`). |
| F-3 | `<hh>` is the XOR of every byte of `<text>` (not `$`, not `*`), as two upper-case hex digits. |
| F-4 | `<text>` is at most 120 characters. |
| F-5 | A line is sent complete; two messages are never mixed. |
| F-6 | Every field is always present, in the fixed order. A value the board does not have is 0. |
| F-7 | Numbers are decimal unless marked hex. Hex is upper case, without `0x`. |

## A3. Timing
| ID | Requirement |
|---|---|
| T-1 | `ID` within 2 s of power-up, then every 5 s. |
| T-2 | `STAT` every 1 s (within 0.1 s), starting within 2 s of power-up. |
| T-3 | Sent in every state, including fault states. The station treats 3 s without a valid `STAT` as a communication fault. |
| T-4 | Sending must not disturb the board's own work (LED timing, sensor reading, motor control). A full line takes about 5 ms at 115200 baud, so avoid long blocking delays and never send from a high-priority interrupt. |
| T-5 | Values in one line are taken at the same moment. |

## A4. `ID` message
    ID,<variant>,<fw>,<uid>

| Field | Meaning | Format |
|---|---|---|
| variant | board type | short name, letters and digits, e.g. `WLC` |
| fw | firmware version | e.g. `1.0`; **change it for every released build** |
| uid | unique ID of this chip | hex; for MS51 the 96-bit unique ID as 24 hex digits, same order every time |

The station uses `uid` as the board ID in history when no barcode was typed.

## A5. `STAT` message
    STAT,<seq>,<state>,<sump>,<tank>,<sin>,<flow>,<motor>,<rly>,<sw>,<leds>,<fault>

| # | Field | Meaning | Format and range |
|---|---|---|---|
| 1 | seq | line counter, +1 per `STAT`, 0 after reset | 0..255, wraps |
| 2 | state | firmware state machine, values in Part B | 1..10 |
| 3 | sump | debounced sump level | percent: 0 or a level listed in Part B |
| 4 | tank | debounced overhead tank level | percent: 0 or a level listed in Part B |
| 5 | sin | **raw** sensor inputs before debounce, 1 = wet | hex, 2 digits |
| 6 | flow | flow / dry-run probe, 1 = water | 0 / 1 |
| 7 | motor | firmware's motor decision | 0 / 1 |
| 8 | rly | actual level of the relay / output pins | hex, 1 digit |
| 9 | sw | switch, 1 = pressed now **or since the previous `STAT`** | 0 / 1 |
| 10 | leds | LED signals driven on, 1 = lit whatever the pin polarity; bits in Part B | hex, 4 digits |
| 11 | fault | fault and reset flags, 00 = none | hex, 2 digits |

## A6. Fault flags
| Bit | Value | Meaning |
|---|---|---|
| 0 | 01 | sensor anomaly |
| 1 | 02 | dry-run fault |
| 2 | 04 | AC voltage fault |
| 3 | 08 | watchdog reset |
| 4 | 10 | brown-out reset |

## A7. Not wanted from the MCU
Supply voltages and current are measured by the station itself, so a faulty board cannot report
itself healthy. No pass / fail judgement is needed from the board.

## A8. What the station does with the data
- Ignores a line with a wrong checksum or field count.
- After changing a sensor input, waits for two lines in a row that agree.
- Does not judge the water-flow chase LEDs from `leds` (once a second is too slow); the camera does.
- Today the laptop only displays the data and flags LED disagreements. It does not yet change
  PASS / FAIL.

## A9. Reusing this for another board
Keep the frame, timing and field order. Send 0 for anything the board lacks, give a new
`variant` name, and fill in a new Part B. Adding or reordering fields needs a laptop software
change first.

---

# Part B: WLC_ECO (Water Level Controller, Nuvoton MS51)

## B1. Link
TX on **P0.3 (UART2)**, `STAT` about every 1.01 s. Still to be stated: TX voltage, and where TX and
GND are accessible.

## B2. `state`, `sin` and `rly`
`state`: 1 boot; 4 motor on, primary dry-run check; 5 motor on, secondary dry-run check; 7 motor
off, dry-run fault; 8 motor off, off delay; 9 motor off, idle; 10 motor off, voltage fault.

| `sin` bit | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| Input (pin) | sump 25 (P35) | sump 50 (P31) | always 0 | sump 100 (P32) | tank 25 (P12) | tank 50 (P11) | 0 on ECO | tank 100 (P10) |

`sump` and `tank` are 0, 25, 50 or 100 on WLC_ECO.

`rly`: bit 0 main relay (P36), bit 1 start pulse (P25), bit 2 stop pulse / buzzer (P04).

## B3. `leds` bits, and which LED on the PCB each one drives
**The PCB designators are needed** so the station can compare firmware and camera. Until they are
entered as `pcb_led_map` in the variant's `sequence.json`, no comparison is made.

| Bit | Value | Signal | PCB LED |
|---|---|---|---|
| 0 | 0001 | L_SUMP_25 (active-low) | |
| 1 | 0002 | L_SUMP_50 | |
| 2 | 0004 | L_SUMP_100 | |
| 3 | 0008 | L_TANK_25 | |
| 4 | 0010 | L_TANK_50 | |
| 5 | 0020 | L_TANK_75 | |
| 6 | 0040 | L_TANK_100 | |
| 7-12 | 0080..1000 | L_FLOW_1 .. L_FLOW_6 | |
| 13 | 2000 | L_DRY_RUN_FAULT | |
| 14 | 4000 | L_VOLT_FAULT | |

Fitted LEDs seen on the board: 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15, 16, 20.

## B4. Example lines
Captured from the board:

    $ID,WLC_ECO,1.0,02BC1400AC477B0437040000*36
    $STAT,32,9,0,0,00,0,0,0,0,0008,00*0E

## B5. MS51 clock and 115200 baud
With baud = clock / (16 x whole divider), the clock decides the error:

| UART clock | Divider | Actual baud | Error | Usable |
|---|---|---|---|---|
| 16 MHz | 9 | 111111 | -3.5 % | **No** |
| 16.6 MHz | 9 | 115278 | +0.07 % | Yes |
| 24 MHz | 13 | 115385 | +0.16 % | Yes |

Check in the data sheet which clock settings your MS51 part offers. If the clock is changed,
re-check delays, timers and the LED chase timing.

---

# Part C: acceptance checklist
Connect a USB-to-serial adapter (RX to PCB TX, GND to GND) and open a serial terminal at 115200 8N1.

- [ ] `ID` appears within 2 s of power-up and then every 5 s; `uid` is the same after every restart
      and different on another board
- [ ] `STAT` appears every second and `seq` increases by 1
- [ ] Nothing else appears on the line
- [ ] Each sensor input changes the right `sin` bit and, after filtering, `sump` / `tank`
- [ ] `motor`, `rly` and `state` follow the motor; motor goes off after tank 100 %
- [ ] `flow` reacts to the flow probe
- [ ] A short switch press shows `sw` = 1 in the next line
- [ ] `leds` matches the lit LEDs in every stage
- [ ] The water-flow LED chase looks the same as before UART was added
- [ ] In the laptop app (`--pcb COMx`) the panel shows "receiving" and "rejected lines: 0"
