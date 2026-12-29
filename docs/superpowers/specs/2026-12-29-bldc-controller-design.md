# Three-phase BLDC controller, 48 V / 10 A

Status: draft. Datasheet values are not checked yet.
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
