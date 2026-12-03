# WLC PCB (Nuvoton MS51) <-> ESP32 UART (DRAFT 0.2, transmit only)

9600 8N1. ASCII lines. **The PCB sends its status by itself once every second.**

    frame:  $<text>*<hh>   followed by CR LF
    hh = XOR of every byte of <text>, two upper-case hex digits

## Sent by the PCB
| Line | When |
|---|---|
| `ID,<variant>,<fw>,<uid24hex>` | at power-up, then every 5 s (MS51 96-bit unique ID) |
| `STAT,<seq>,<sump>,<tank>,<sin>,<flow>,<pulses>,<motor>,<relay>,<fb>,<sw>,<leds>,<fault>` | every 1 s |

    $ID,WLC,1.0,0123456789ABCDEF01234567*50
    $STAT,57,100,25,00,0,0,1,1,-,0,8401E,0*43

## Rules for the receiver (ESP32)
- A line with a wrong checksum or field count is ignored.
- No valid `STAT` for 3 s: communication fault, the test cannot pass.
- After changing a sensor input, ignore lines until two in a row agree, so an old value is
  never judged.
- `seq` counts 0..255 and wraps; a repeated or jumping value shows a stuck or restarting board.
- `leds` is a snapshot once a second: do not judge the six water-flow chase LEDs from it.
  The camera checks the chase.

## One way only
The PCB has no free pin for UART input, so it **accepts no commands**: wire PCB TX and ground
to the ESP32. The ESP32 can influence the board only through the sensor inputs it drives, and by
switching the board's power (to restart it and get a fresh `ID` line).

## STAT fields
| Field | Meaning | Values |
|---|---|---|
| seq | line counter | 0..255 |
| sump | sump level the firmware decided | 0, 25, 50, 75, 100 |
| tank | overhead tank level it decided | 0, 25, 50, 75, 100 |
| sin | raw sensor input pins, before filtering | hex bit mask; document the bit order |
| flow | water flow detected | 0 / 1 |
| pulses | flow pulses counted in the last second | 0..65535 |
| motor | firmware wants the motor on | 0 / 1 |
| relay | level on the relay drive pin | 0 / 1 |
| fb | relay feedback input, `-` if the board has none | 0 / 1 / - |
| sw | switch pressed | 0 / 1 |
| leds | LEDs the firmware is driving; bit (n-1) = LEDn | 5 hex digits |
| fault | firmware fault flags, 0 = none | hex |

## Not requested from the PCB
Supply voltages and current are measured by the ESP32 itself, so a faulty board cannot
report itself healthy.
