# Three-phase BLDC controller, 48 V / 10 A

Status: third layout built (see "State of the board"). Not ready to order.
Approved scope: the low-voltage side only (48 V input, 60 V theoretical maximum, 10 A motor stage, step-down
supply, microcontroller, current, voltage and temperature sensing, CAN). The mains supply is not on this board.

## Choices (each can be changed)

| Block | Choice | Why |
|---|---|---|
| Microcontroller | STM32G431CBT6 | Motor timers, fast ADCs and CAN FD in one part. ESP32 not chosen. |
| Gate driver | TI DRV8353S (SPI, three current amplifiers) | 100 V class, so 60 V has margin. DRV8323 is too close to 60 V. |
| MOSFETs | six 100 V N-channel, 5x6 mm package | Part to be picked from manufacturer datasheets. |
| Current sense | three low-side shunts into the driver's amplifiers | Needed for field-oriented control. |
| 48 V step-down | TI LM5164 to 5 V, then a 3.3 V regulator | 100 V input rating. 5 V feeds CAN and Hall sensors. |
| CAN | 5 V transceiver with 3.3 V logic pin and high bus fault rating | A 48 V system can short onto the bus. |
| Sensors | bus voltage, three phase voltages, board NTC, motor NTC input, SHT4x humidity | Humidity was requested. |
| Position | Hall or encoder connector | |
| Stack-up | 4 layers, 2 oz outer copper | 1 oz failed the 10 A check on the ODrive comparison. |

## Assumptions

- 10 A is continuous motor phase current (RMS).
- CAN only; EtherCAT later.

## Not on this board

Brake resistor switch, reverse-polarity protection, fuse, EtherCAT. Braking a motor can raise the 48 V rail
above 60 V, so firmware or an external brake unit must limit it.

## Approaches considered

1. Gate driver with built-in amplifiers and discrete MOSFETs (chosen): handles 60 V and 10 A with margin.
2. All-in-one driver with internal MOSFETs: fewer parts, but the ratings are too low for this input and current.
3. Three half-bridge drivers and separate amplifiers: parts are in KiCad's libraries, but many more of them.

## Not verified

An engineer must review the board before it is ordered. Nothing has been built or powered.

## Microcontroller pins (STM32G431CBT6, LQFP-48)

Checked against the alternate functions in KiCad 10's `STM32G431CBTx` symbol.

| Signal | Pins |
|---|---|
| PWM high side A, B, C (TIM1_CH1-3) | PA8, PA9, PA10 |
| PWM low side A, B, C (TIM1_CH1N-3N) | PB13, PB14, PB15 |
| Phase current A, B, C (ADC) | PA0, PA1, PA2 |
| Bus voltage, board NTC, motor NTC (ADC) | PA3, PA4, PA5 |
| Gate driver SPI3 SCK, MISO, MOSI, chip select | PB3, PB4, PB5, PA6 |
| Gate driver enable, fault (TIM1_BKIN) | PB0, PB12 |
| CAN RX, TX (FDCAN1) | PA11, PA12 |
| Humidity sensor I2C1 SCL, SDA | PA15, PB9 |
| Hall / encoder A, B, Z | PB6, PB7, PB10 |
| Status LED | PB2 |
| SWD | PA13, PA14 |
| 8 MHz crystal | PF0, PF1 |
| BOOT0, pulled low | PB8 |

Phase-voltage sensing for sensorless start-up is left out to keep the part count down.

## State of the board

The schematic passes KiCad's electrical rule check. The board (116 x 100 mm, 4 layers, 2 oz outer copper):

- All 15 current paths pass `irona sim current` at 10 A (the first layout failed 3).
- KiCad's DRC with Irona's 2 oz rules (PCBPower India, 0.2 mm gaps) reports no errors (the first layout had
  332 clearance and 92 track-width errors under them).
- Every connection is routed. `fanout.py` draws and locks the gate driver's pin exits before the routers run;
  without it a neighbouring pin's via closed in `GH_B`.
- Left over as warnings: 4 short dangling track ends and vias, and silkscreen overlaps.

What changed from the first layout:

- One motor terminal block per phase (J2, J7, J8), both poles on the phase, instead of one 3-pole block.
- The routers are kept off the high-current copper with keep-outs, removed after routing.
- Signals may use In2.Cu, the 48 V plane, because two layers could not reach all the gate driver's pins. The
  48 V current is carried by the F.Cu pour, so the current checks do not depend on that plane. In1.Cu stays
  a whole ground plane.

Still open before ordering:

- Shunt sense traces are not Kelvin-routed (SNA-SNC are on the ground net).
- Gate drive traces are wherever the router found room. Their lengths and return paths are unchecked.
- Some ground pads and the driver's thermal vias were set to solid zone connection, which makes them harder to solder.
- Capacitors, inductor, crystal and connectors have no chosen part numbers. Ripple current, inductor saturation
  and crystal load capacitance are unchecked. Footprints were not compared with datasheet land patterns.
- No thermal or EMI analysis. The TVS clamps above the gate driver's 80 V absolute maximum, so it does not
  protect against a large surge, and nothing here limits voltage rise from motor braking.

Build: `python3 make_circuit.py`, then `irona sch build`, `irona circuit export`, and `route_board.py OUTPUT`.
The router does not give the same result twice. The committed board is one run of `route_board.py` followed by
further passes of `finish_routes.py`.
