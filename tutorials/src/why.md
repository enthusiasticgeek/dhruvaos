# Why DhruvaOS, and when not to use it

## Bottom line

**DhruvaOS turns an old Raspberry Pi 1 Model B into a networked, real-time
appliance that you can always update remotely: SSH, TLS, WiFi, Bluetooth,
signed A/B updates with rollback, a crash-safe file system. It is written
in a memory-safe language whose compiler checks stack depth and timing
budgets at build time.** It is a hobby project held to an RTOS bar, not a
certified or commercially supported product.

| Choose DhruvaOS if you want | Choose something else if you need |
|---|---|
| a Pi 1 B from a drawer working as a sensor node, GPIO controller, Bluetooth keyboard or audio receiver, MQTT / Home Assistant device or small network appliance | a microcontroller (Cortex-M, ESP32, RISC-V MCU): FreeRTOS or Zephyr |
| updates over WiFi or SSH that cannot brick the board (signed, A/B, automatic rollback) | many boards and vendor drivers: Zephyr |
| post-quantum crypto in SSH and TLS today | Linux software (Python, Docker, apt): Raspberry Pi OS |
| to read and learn from an OS where bounds, stacks and timing are checked by the compiler | certification (IEC 61508, ISO 26262, DO-178C) or commercial support |

## The name

**ध्रुव** (*dhruva*) is Sanskrit for fixed, firm, constant, and is the name
of the pole star, the one point in the night sky that does not move. In
Devanagari: **ध** (*dha*) + **्** (virama, no vowel) + **र** (*ra*) + **ु**
(*u*) + **व** (*va*). An RTOS should be that kind of fixed point: the same
behaviour every time, on time.

The file system is [DharaFS](https://github.com/enthusiasticgeek/dharafs):
**धारा** (*dhārā*), a steady stream, the log of records that only flows
forward.

## Compared with FreeRTOS, Zephyr and Linux

| | FreeRTOS | Zephyr | Raspberry Pi OS (Linux) | **DhruvaOS** |
|---|---|---|---|---|
| What it is | a kernel: tasks, queues, timers, semaphores; networking, MQTT, OTA as separate libraries you add | a full RTOS: kernel, drivers, networking, Bluetooth, file systems, MCUboot updates | a general-purpose OS | a complete appliance OS: kernel, drivers, network and Bluetooth stacks, file systems, updater, shell |
| Hardware | hundreds of microcontrollers, a few KB of RAM and up | hundreds of boards, mostly microcontrollers | Raspberry Pi boards | one board: Raspberry Pi 1 Model B (and QEMU) |
| Language | C | C (plus Kconfig and devicetree) | C, and everything on top | vāṇī: bounds-checked, ownership and aliasing rules, no C anywhere |
| Build-time checks | your static analysis | your static analysis | none for timing | the compiler proves each task's worst-case stack and checks per-function time budgets; the build fails otherwise |
| Real time | yes | yes | no (better with PREEMPT_RT) | yes: O(1) scheduler, priority ceiling and inheritance, CPU budgets, latency measurement |
| Memory protection | optional MPU port | userspace on MPU / MMU | full | per-task page tables, faults in user tasks contained |
| Remote update | libraries + your integration | MCUboot + your integration | apt, reimaging | built in: signed (Ed25519 + SLH-DSA) A/B slots, trial boot with automatic rollback, over UART, TLS or SSH |
| Network security | add-on libraries | mbedTLS and friends | OpenSSH, OpenSSL | built in: SSH and TLS 1.3 with hybrid post-quantum key exchange (ML-KEM), firewall, users and capabilities, security audit log |
| Storage | add-on (FAT, LittleFS) | LittleFS, FAT, NVS | ext4 | DharaFS (crash-safe, ECC, encryption) and a bulk store up to 2 TiB |
| Maturity | 20 years, billions of devices; SAFERTOS certified derivative | Linux Foundation project, LTS releases, large community, safety certification effort | very mature | young, one developer with an AI assistant, tested in QEMU (a suite of about 60 tests before every push) and on one real board |
| Licence | MIT | Apache 2.0 | GPL and others | Apache 2.0 |

## What sets it apart

1. **The compiler checks what certification would ask.** Each task's
   worst-case stack is computed at build time and has a budget, and so do
   per-function timing budgets; going over is a build error, not a field
   failure. While remote syslog was being added (2026-12-25), the build
   refused it:

   ```text
   error: 'task_e' exceeds its `#[bounded_stack(bytes=7168)]` budget —
   worst-case stack depth is 8396 bytes via chain `task_e (+208) ->
   syslog_service (+217) -> slg_resolve (+180) -> net_dns_resolve (+76) -> ...`
   ```

   On a C RTOS that overflow would have been found, if at all, by a crash
   on someone's desk.
2. **Updates can't strand the board.** Every image is signed. It goes to
   the inactive slot and boots on trial; if it does not reach the network
   in time, the board goes back to the old one by itself. The kernel can
   always be replaced over the UART, WiFi or wired Ethernet.
3. **Everything for a connected appliance is in one tree** and tested
   together: WiFi (client and access point), IPv4 and IPv6, DHCP with
   address conflict detection, DNS, mDNS, NTP, TCP with congestion
   control, TLS 1.3, SSH and SCP, MQTT and Home Assistant discovery,
   remote syslog, Bluetooth LE (keyboard, Nordic UART, WiFi setup from a
   phone) and Classic audio.
4. **Post-quantum now:** ML-KEM hybrids in SSH (`mlkem768x25519-sha256`)
   and TLS, SLH-DSA alongside Ed25519 on kernel images.
5. **Old hardware, new life.** Millions of Pi 1 boards sit unused; 512 MB
   and 700 MHz are plenty for an RTOS.

## Examples

- **A WiFi sensor node for Home Assistant.** DhruvaOS: `mqtt ha <broker>
  mtls`, done: discovery, availability, mutual TLS, over IPv4 or IPv6,
  updated later over SSH. FreeRTOS: choose an MCU, add a TCP stack, TLS,
  MQTT and an OTA library, and write the glue. Zephyr: choose a supported
  board, enable the subsystems in Kconfig, set up MCUboot. Raspberry Pi
  OS: works, with a minute of boot, no real-time guarantees, and an SD
  card that needs a clean shutdown.
- **A Bluetooth keyboard or audio receiver** from a drawer board:
  `ble service on`, pair the phone, `ble typeln Hello`; or `bt sink on` and
  the phone's audio comes out of the 3.5 mm jack.
- **A GPIO controller with microsecond timing** that is also on the
  network: timed bit-banging (`gpio bb`) with a 500 µs cap per program,
  while SSH sessions run.
- **Learning how an OS works**: scheduler, page tables, TCP, TLS, Bluetooth,
  a file system, all in one readable language, with the tutorials walking
  through real transcripts.

## When not to use DhruvaOS

- **Products, safety or anything people depend on.** It is not certified,
  has no vendor support and no long-term-support releases. Use a
  certified RTOS (SAFERTOS, a certified Zephyr or QNX release) and do
  your own validation.
- **Other hardware.** It runs on the Pi 1 Model B and in QEMU. A Pi 4 port
  is on hold. Microcontrollers are not a target.
- **Linux software.** No POSIX, no Python, no package manager, no
  containers.
- **Performance.** A 700 MHz ARM11 doing all cryptography in software:
  uploads of a few hundred KB/s, and USB 1.1-class WiFi dongles.
- **A large ecosystem.** Drivers exist for the hardware it was built on:
  one WiFi chip (RTL8188CU), Broadcom Bluetooth dongles, the board's own
  Ethernet (LAN9512) and CDC-ECM USB adapters.
- **A stable API.** It changes as it grows, and the vāṇī compiler is young
  too.
- **Video.** There is no video decoder or player. See the
  [FAQ](faq.md#can-it-play-youtube-or-other-videos).
