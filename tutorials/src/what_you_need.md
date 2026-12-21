# What you need

## To try it without hardware

- A Linux PC with `qemu-system-arm` (QEMU 8 or newer; it provides the
  `raspi1ap` machine).
- A built kernel (`build/dhruva.elf`). Building needs the vāṇī compiler
  `vanic`, the `arm-none-eabi` binutils and LLVM — see
  [Building from source](advanced/01_build_profiles.md).

## For the real board

| Part | Notes |
|---|---|
| Raspberry Pi 1 Model B | BCM2835, 512 MB. Any revision. |
| SD card | 4 GB or more. DhruvaOS uses only a small region at the start (see the FAQ). |
| 5 V power supply | 1 A or more; 2 A with WiFi and Bluetooth dongles. |
| USB-to-serial adapter, **3.3 V** | On the GPIO header UART pins: board TX (pin 8) to adapter RX, board RX (pin 10) to adapter TX, GND (pin 6) to GND. Never 5 V logic. |
| Optional: RTL8188CU USB WiFi dongle | e.g. Edimax EW-7811Un. For WiFi, SSH and network updates. |
| Optional: Broadcom USB Bluetooth dongle | For BLE and classic Bluetooth audio. |

The serial console is the one connection that always works: keep it
connected while you experiment. Kernel updates and recovery go through it
when nothing else does.
