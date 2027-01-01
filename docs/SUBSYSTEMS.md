# DhruvaOS subsystems: the taxonomy, what exists, what to build (2027-01-01)

Prompted by a proposed 14-subsystem taxonomy (core, I/O and multimedia,
platform services) for a portable, hardware-agnostic RTOS that could later
run on ARMv7, ARMv8 (AArch64) or RISC-V. This records which parts DhruvaOS
already has, what is worth adopting, what is not, and in what order.

## Decision summary

1. **Adopt the taxonomy as a map, not as a directory move.** Almost every
   proposed subsystem already exists under another name (table below).
   Renaming and moving directories would cost history, links and every open
   branch, and make nothing more portable. What makes code portable here
   is the rule `tools/layer_deps.py --check` already enforces in every
   build: portable layers reach hardware only through `kernel/hal/`
   contracts.
2. **Adopt the key rule: Audio, Display, Input and Networking are
   independent of their transports.** Bluetooth is an audio backend, not
   the owner of audio; a TFT panel is a display backend. Today audio output
   is split (the jack through `hal/audio.vani`, Bluetooth A2DP on its own
   path), which is why volume works on one and not the other. Fixing that
   is the first concrete item.
3. **Do not build a dynamic driver framework.** A Linux-style device model
   (probing, hot binding, driver objects behind function tables) adds
   run-time paths whose worst case is hard to bound. For an RTOS, static
   composition is the better fit: `board/<board>/modules.vani` picks the
   drivers at build time, and the HAL contracts bind them at link time. What
   "device management" should mean here is **resource ownership**: every
   pin, DMA channel, IRQ line and clock has one named owner and can be
   listed. DMA channels (`drivers/dma/dmaeng.vani`) and driver-held GPIO pins
   (`gpio_driver_hold`) already work this way. Extend that to IRQs and clocks.
4. **For ARMv7 / ARMv8 / RISC-V, the real blockers are not on the list.**
   The proposal names subsystems. What actually stops a port is:
   - 65 assembly functions behind `hal/sched_prims` and `hal/cpu`, all
     ARMv6. They hold the scheduler's state tables and every supervisor
     call. The portable scheduler should own those tables, leaving each
     architecture only context switch, exception entry, barriers and cache
     operations.
   - Pointer width. There are 89 explicit pointer to 32-bit conversions
     (`ptr_to_u32`, `u32_to_ptr`), and many state blocks store addresses in
     4-byte fields. An AArch64 or RV64 build needs an address type and an
     audit first. ARMv7 and RV32 do not.

   These come before any new subsystem for the portability goal.

## The taxonomy against what exists

| Proposed subsystem | DhruvaOS today | Gap worth closing |
|---|---|---|
| 1 Process & task management | `core/` scheduler (RMS/EDF bands, budgets, overrun supervisor), `task_spawn_usr`, per-task address spaces | state tables still in ARMv6 assembly (`hal/sched_prims`) |
| 2 Memory management | `hal/memory.vani` (cacheable ranges, device-shared pool, streaming DMA sync), page tables, guard pages, arenas, never-free heap | pointer-width audit for 64-bit |
| 3 Interrupt & timer | `hal/timer.vani`, IRQ dispatch with WCET budgets, hrtimer, FIQ | IRQ lines as owned resources |
| 4 IPC & synchronization | message queues, event flags, priority-ceiling mutexes, event waits (`docs/IPC.md`) | none urgent |
| 5 Device management | static composition (`modules.vani`) + HAL contracts + claims (DMA, pins) | claims for IRQs and clocks; one `devices` listing |
| 6 Audio | `hal/audio.vani` out (PWM jack) and in (I2S mic); `audio` service; A2DP source/sink in `bt/` | one audio endpoint layer: volume, routing, jack / I2S codec / Bluetooth / USB audio as backends |
| 6b Camera | nothing (deferred 2027-01-01) | deferred to more capable hardware: CSI-2 on the Pi 1 B is possible but hard (undocumented Unicam, firmware power/clock, no QEMU model, software ISP); an SPI JPEG camera is the easy option if ever wanted here (`docs/MEDIA_HAL_DESIGN.md`) |
| 7 Display & graphics | `hal/display.vani`, framebuffer console, `ui` | the present/surface contract (`docs/MEDIA_HAL_DESIGN.md` step 3) |
| 8 Input | USB HID boot protocol (hidq), console, BLE keyboard (the board as a keyboard) | an input contract: events from HID, GPIO buttons, touch, one queue with subscribers |
| 9 Networking | `hal/netdev`, `hal/wifi_radio`, IPv4/IPv6, TCP, TLS 1.3, SSH, MQTT, CoAP, SNMP, WireGuard, mDNS | a socket-style API for applications (today services call the stack directly) |
| 10 Storage & filesystem | DharaFS, `hal/blockdev`, bulk store, streams, A/B kernel slots | none urgent |
| 11 USB & peripherals | DWC2 host, hubs, HID, MSD, CDC-ECM, WiFi and BT dongles | **SPI and I2C contracts** (today bit-banged in `busdemo`): TFT panels, sensors and SPI cameras need them |
| 12 Power & thermal | `hal/power.vani` (governor, throttle), thermal read-out | sleep states |
| 13 Security & crypto | capabilities, users, signed kernels, OTP device key, critical config, seclog, kosh crypto packages | none urgent |
| 14 Diagnostics | kernlog, seclog, crash log, black box, tracing, rtprobe, watchdog health gate, DHDL (`/dev/<name>`) | none urgent |
| Time, config, update, shell | NTP/RTC, critical config + `/config`, A/B updates over UART/SSH/HTTPS, shell | none urgent |

## Order of work

Decision 2027-01-01: on the Pi 1 B the focus is **voice and audio**. The
camera (MIPI CSI-2 or any other) is deferred to more capable hardware.

1. **Audio endpoint layer.** One volume and routing path for every output:
   the jack, Bluetooth A2DP, and later an I2S codec. This closes the
   Bluetooth volume gap (software volume first, AVRCP Absolute Volume
   after). **Done 2027-01-01** (services/audio_ep.vani, c21592c); AVRCP
   still open.
2. **The rest of the voice path** on this hardware: voice activity
   detection on the microphone, and the assistant loop (microphone ->
   PC -> answer -> speaker) end to end on the board. **Done in QEMU
   2027-01-01**: kosh package vad (vendor/vad) in `audio stream ... vad`,
   test/voice_loop.py on the PC; open: the real microphone (wiring
   Sunday), the recognizer / language model / speech synthesis behind
   `voice_loop.py --cmd` (the user's choice).
3. **I2C and SPI contracts**, with the BCM2835 BSC and SPI0 drivers, for
   sensors and small displays.
4. **Portable scheduler state.** Move the tables out of assembly so each
   architecture keeps only the minimal contract.
5. **Address type and pointer-width audit.** The prerequisite for AArch64
   and RV64.
6. **Input contract.**
7. **Display present path** (`docs/MEDIA_HAL_DESIGN.md` step 3).
8. **Resource claims for IRQs and clocks**, and a `devices` listing.
9. **Socket-style network API** for applications.

Each step ships the usual way: QEMU test, full suite, tutorial, and the real
board wherever hardware is involved.
