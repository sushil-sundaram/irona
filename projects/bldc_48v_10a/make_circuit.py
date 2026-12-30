#!/usr/bin/env python3
"""Writes circuit.toml for the 48 V / 10 A BLDC controller. Edit here, then run: python3 make_circuit.py"""
from pathlib import Path

R = "Resistor_SMD:R_0603_1608Metric"
C6 = "Capacitor_SMD:C_0603_1608Metric"
C8 = "Capacitor_SMD:C_0805_2012Metric"
C12 = "Capacitor_SMD:C_1210_3225Metric"
parts = []


def part(ref, symbol, value, footprint, pins, sheet, **fields):
    parts.append((ref, symbol, value, footprint, pins, sheet, fields))


def r(ref, value, a, b, sheet, footprint=R):
    part(ref, "Device:R", value, footprint, {1: a, 2: b}, sheet)


def c(ref, value, a, b, sheet, footprint=C6, symbol="Device:C"):
    part(ref, symbol, value, footprint, {1: a, 2: b}, sheet)


def conn(ref, value, footprint, nets, sheet):
    part(ref, f"Connector_Generic:Conn_01x{len(nets):02d}", value, footprint, dict(enumerate(nets, 1)), sheet)


HDR = "Connector_PinHeader_2.54mm:PinHeader_1x{:02d}_P2.54mm_Vertical"
TI = "Texas Instruments"

# --- 48 V input ---
conn("J1", "48V_In", "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-3-2-5.08_1x02_P5.08mm_Horizontal",
     ["VBUS", "GND"], "power")
part("D1", "Device:D_TVS", "SMCJ60A", "Diode_SMD:D_SMC", {1: "VBUS", 2: "GND"}, "power",
     MPN="SMCJ60A", Manufacturer="Vishay")
for ref in ("C1", "C2", "C3"):
    c(ref, "220uF/100V low ESR", "VBUS", "GND", "power", "Capacitor_SMD:CP_Elec_16x22", "Device:C_Polarized")

# --- 5 V buck (LM5164) and 3.3 V LDO ---
part("U1", "Regulator_Switching:LM5164DDA", "LM5164", "Package_SO:HSOP-8-1EP_3.9x4.9mm_P1.27mm_EP2.41x3.1mm_ThermalVias",
     {1: "GND", 2: "VBUS", 3: "VBUS", 4: "BUCK_RON", 5: "BUCK_FB", 6: "NC", 7: "BUCK_BST", 8: "BUCK_SW", 9: "GND"},
     "power", MPN="LM5164DDAR", Manufacturer=TI, Datasheet="https://www.ti.com/lit/ds/symlink/lm5164.pdf")
c("C4", "2.2uF/100V", "VBUS", "GND", "power", C12)
c("C5", "2.2nF/50V", "BUCK_BST", "BUCK_SW", "power")
part("L1", "Device:L", "47uH >=1.5A", "Inductor_SMD:L_Bourns_SRR1260", {1: "BUCK_SW", 2: "+5V"}, "power")
r("R1", "41.2k 1%", "BUCK_RON", "GND", "power")
r("R2", "158k 1%", "+5V", "BUCK_FB", "power")
r("R3", "49.9k 1%", "BUCK_FB", "GND", "power")
r("R4", "453k 1%", "BUCK_SW", "BUCK_RIPPLE", "power")
c("C6", "1nF", "BUCK_RIPPLE", "+5V", "power")
c("C7", "180pF", "BUCK_RIPPLE", "BUCK_FB", "power")
c("C8", "22uF/10V", "+5V", "GND", "power", C8)
c("C9", "22uF/10V", "+5V", "GND", "power", C8)
part("U2", "Regulator_Linear:TLV75533PDBV", "TLV75533", "Package_TO_SOT_SMD:SOT-23-5",
     {1: "+5V", 2: "GND", 3: "+5V", 4: "NC", 5: "+3V3"}, "power", MPN="TLV75533PDBVR", Manufacturer=TI,
     Datasheet="https://www.ti.com/lit/ds/symlink/tlv755p.pdf")
c("C10", "1uF/16V", "+5V", "GND", "power")
c("C11", "1uF/16V", "+3V3", "GND", "power")

# --- gate driver (DRV8353S, 40-pin RTA) ---
NAMES = ("CPL CPH VM VDRAIN VCP GHA SHA GLA SPA SNA SNB SPB GLB SHB GHB GHC SHC GLC SPC SNC SOC SOB SOA VREF AGND "
         "nFAULT SDO SDI SCLK nSCS ENABLE INHA INLA INHB INLB INHC INLC DVDD GND VGLS PAD").split()
NETS = ("CPL CPH VBUS VBUS VCP GH_A PHASE_A GL_A SL_A GND GND SL_B GL_B PHASE_B GH_B GH_C PHASE_C GL_C SL_C GND "
        "ISENSE_C ISENSE_B ISENSE_A +3V3 GND nFAULT DRV_MISO DRV_MOSI DRV_SCK DRV_CS DRV_EN PWM_AH PWM_AL PWM_BH "
        "PWM_BL PWM_CH PWM_CL DVDD GND VGLS GND").split()
assert len(NAMES) == len(NETS) == 41
part("U3", "drv8353s", "DRV8353S", "Package_DFN_QFN:Texas_RHA0040B_VQFN-40-1EP_6x6mm_P0.5mm_EP4.15x4.15mm_ThermalVias",
     {n: net for n, net in enumerate(NETS, 1)}, "driver", MPN="DRV8353SRTAR", Manufacturer=TI,
     Datasheet="https://www.ti.com/lit/ds/symlink/drv8353.pdf")
c("C12", "47nF/100V", "CPH", "CPL", "driver")
c("C13", "1uF/16V", "VCP", "VBUS", "driver")
c("C14", "1uF/16V", "VGLS", "GND", "driver")
c("C15", "1uF/10V", "DVDD", "GND", "driver")
c("C16", "100nF/100V", "VBUS", "GND", "driver")
c("C17", "10uF/100V", "VBUS", "GND", "driver", C12)
c("C18", "100nF", "+3V3", "GND", "driver")
r("R5", "10k", "+3V3", "nFAULT", "driver")
r("R6", "4.7k", "+3V3", "DRV_MISO", "driver")
r("R7", "10k", "DRV_EN", "GND", "driver")

# --- three half bridges with low-side shunts ---
FET = "Package_TO_SOT_SMD:TDSON-8-1"
for i, ph in enumerate("ABC"):
    hi, lo, shunt = f"Q{2 * i + 1}", f"Q{2 * i + 2}", f"R{10 + i}"
    for ref, pins in ((hi, {1: f"PHASE_{ph}", 2: f"PHASE_{ph}", 3: f"PHASE_{ph}", 4: f"GH_{ph}", 5: "VBUS"}),
                      (lo, {1: f"SL_{ph}", 2: f"SL_{ph}", 3: f"SL_{ph}", 4: f"GL_{ph}", 5: f"PHASE_{ph}"})):
        part(ref, "Transistor_FET:CSD19532Q5B", "CSD19532Q5B", FET, pins, "bridge", MPN="CSD19532Q5B",
             Manufacturer=TI, Datasheet="https://www.ti.com/lit/ds/symlink/csd19532q5b.pdf")
    part(shunt, "Device:R", "5mR 1% 3W", "Resistor_SMD:R_2512_6332Metric", {1: f"SL_{ph}", 2: "GND"}, "bridge",
         MPN="WSLP25125L000FEA", Manufacturer="Vishay", Datasheet="https://www.vishay.com/docs/30122/wslp.pdf")
    c(f"C{20 + 3 * i}", "4.7uF/100V", "VBUS", "GND", "bridge", C12)
    c(f"C{21 + 3 * i}", "4.7uF/100V", "VBUS", "GND", "bridge", C12)
    c(f"C{22 + 3 * i}", "100nF/100V", "VBUS", "GND", "bridge")
# One two-pole terminal per phase, both poles in parallel, straight above its half bridge.
for ref, ph in (("J2", "A"), ("J7", "B"), ("J8", "C")):
    conn(ref, f"Motor_{ph}", "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-3-2-5.08_1x02_P5.08mm_Horizontal",
         [f"PHASE_{ph}", f"PHASE_{ph}"], "bridge")

# --- microcontroller ---
USED = {8: "ISENSE_A", 9: "ISENSE_B", 10: "ISENSE_C", 11: "VBUS_SENSE", 12: "TEMP_BOARD", 13: "TEMP_MOTOR",
        14: "DRV_CS", 16: "DRV_EN", 18: "LED", 22: "HALL_Z", 26: "nFAULT", 27: "PWM_AL", 28: "PWM_BL", 29: "PWM_CL",
        30: "PWM_AH", 31: "PWM_BH", 32: "PWM_CH", 33: "CAN_RX", 34: "CAN_TX", 37: "SWDIO", 38: "SWCLK",
        39: "I2C_SCL", 40: "DRV_SCK", 41: "DRV_MISO", 42: "DRV_MOSI", 43: "HALL_A", 44: "HALL_B", 45: "BOOT0",
        46: "I2C_SDA", 5: "OSC_IN", 6: "OSC_OUT", 7: "NRST", 1: "+3V3", 24: "+3V3", 36: "+3V3", 48: "+3V3",
        20: "+3V3", 21: "+3V3", 19: "GND", 23: "GND", 35: "GND", 47: "GND"}
part("U4", "MCU_ST_STM32G4:STM32G431CBTx", "STM32G431CBT6", "Package_QFP:LQFP-48_7x7mm_P0.5mm",
     {n: USED.get(n, "NC") for n in range(1, 49)}, "mcu", MPN="STM32G431CBT6", Manufacturer="STMicroelectronics",
     Datasheet="https://www.st.com/resource/en/datasheet/stm32g431cb.pdf")
for ref in ("C30", "C31", "C32", "C33"):  # VBAT and the three VDD pins
    c(ref, "100nF", "+3V3", "GND", "mcu")
c("C34", "4.7uF", "+3V3", "GND", "mcu", C8)
c("C35", "100nF", "+3V3", "GND", "mcu")  # VDDA, VREF+
c("C36", "1uF", "+3V3", "GND", "mcu")
c("C37", "100nF", "NRST", "GND", "mcu")
r("R15", "10k", "BOOT0", "GND", "mcu")
part("Y1", "Device:Crystal_GND24", "8MHz", "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm",
     {1: "OSC_IN", 2: "GND", 3: "OSC_OUT", 4: "GND"}, "mcu")
c("C38", "12pF", "OSC_IN", "GND", "mcu")
c("C39", "12pF", "OSC_OUT", "GND", "mcu")
r("R16", "1k", "LED", "LED_A", "mcu")
part("D2", "Device:LED", "Status", "LED_SMD:LED_0603_1608Metric", {1: "GND", 2: "LED_A"}, "mcu")
conn("J3", "SWD", HDR.format(5), ["+3V3", "SWDIO", "SWCLK", "NRST", "GND"], "mcu")

# --- sensors ---
r("R20", "200k 1%", "VBUS", "VBUS_SENSE", "sensors", "Resistor_SMD:R_0805_2012Metric")
r("R21", "10k 1%", "VBUS_SENSE", "GND", "sensors")
c("C40", "1nF", "VBUS_SENSE", "GND", "sensors")
r("R22", "10k 1%", "+3V3", "TEMP_BOARD", "sensors")
part("TH1", "Device:Thermistor_NTC", "10k NTC", "Resistor_SMD:R_0603_1608Metric", {1: "TEMP_BOARD", 2: "GND"},
     "sensors", MPN="NTCS0603E3103FMT", Manufacturer="Vishay")
c("C41", "100nF", "TEMP_BOARD", "GND", "sensors")
r("R23", "10k 1%", "+3V3", "TEMP_MOTOR", "sensors")
c("C42", "100nF", "TEMP_MOTOR", "GND", "sensors")
conn("J4", "Motor_NTC", HDR.format(2), ["TEMP_MOTOR", "GND"], "sensors")
part("U5", "Sensor_Humidity:SHT4x", "SHT40", "Sensor_Humidity:Sensirion_DFN-4_1.5x1.5mm_P0.8mm_SHT4x_NoCentralPad",
     {1: "I2C_SDA", 2: "I2C_SCL", 3: "+3V3", 4: "GND"}, "sensors", MPN="SHT40-AD1B", Manufacturer="Sensirion",
     Datasheet="https://sensirion.com/resource/datasheet/sht4x")
c("C43", "100nF", "+3V3", "GND", "sensors")
r("R24", "4.7k", "+3V3", "I2C_SDA", "sensors")
r("R25", "4.7k", "+3V3", "I2C_SCL", "sensors")

# --- Hall sensors / encoder ---
conn("J5", "Hall", HDR.format(5), ["+5V", "HALL_IN_A", "HALL_IN_B", "HALL_IN_Z", "GND"], "sensors")
for i, ph in enumerate("ABZ"):
    r(f"R{26 + i}", "1k", f"HALL_IN_{ph}", f"HALL_{ph}", "sensors")
    r(f"R{29 + i}", "10k", "+3V3", f"HALL_{ph}", "sensors")
    c(f"C{44 + i}", "1nF", f"HALL_{ph}", "GND", "sensors")

# --- CAN ---
part("U6", "Interface_CAN_LIN:TJA1051T-3", "TCAN1051HGV", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
     {1: "CAN_TX", 2: "GND", 3: "+5V", 4: "CAN_RX", 5: "+3V3", 6: "CANL", 7: "CANH", 8: "GND"}, "can",
     MPN="TCAN1051HGVDR", Manufacturer=TI, Datasheet="https://www.ti.com/lit/ds/symlink/tcan1051hgv-q1.pdf")
c("C50", "100nF", "+5V", "GND", "can")
c("C51", "100nF", "+3V3", "GND", "can")
conn("J6", "CAN", HDR.format(3), ["CANH", "CANL", "GND"], "can")
conn("JP1", "CAN_Term", HDR.format(2), ["CANH", "CAN_TERM"], "can")
r("R32", "120R", "CAN_TERM", "CANL", "can", "Resistor_SMD:R_1206_3216Metric")


def toml(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def main():
    out = ["# Written by make_circuit.py. Three-phase BLDC controller, 48 V / 10 A. See",
           "# docs/superpowers/specs/2026-12-29-bldc-controller-design.md.", "schema = 1",
           'power = ["VBUS", "GND", "+5V"]', ""]
    pins = []
    for n, name in enumerate(NAMES, 1):
        side = "left" if n <= 20 else "right"
        pins.append(f'{{ number = "{n}", name = "{name}", side = "{side}" }}')
    out += ["[symbol.drv8353s]", "pins = [" + ", ".join(pins) + "]", ""]
    for ref, symbol, value, footprint, nets, sheet, fields in parts:
        out += ["[[part]]", f"ref = {toml(ref)}", f"symbol = {toml(symbol)}", f"value = {toml(value)}",
                f"footprint = {toml(footprint)}", f"sheet = {toml(sheet)}",
                "pins = { " + ", ".join(f"{k} = {toml(v)}" for k, v in nets.items()) + " }"]
        if fields:
            out.append("fields = { " + ", ".join(f"{k} = {toml(v)}" for k, v in fields.items()) + " }")
        out.append("")
    Path(__file__).with_name("circuit.toml").write_text("\n".join(out), encoding="utf-8")
    print(len(parts), "parts")


if __name__ == "__main__":
    main()
