<p align="center">
  <img src="docs/images/dhruvaos-logo.png" alt="DhruvaOS" width="280">
</p>

# DhruvaOS

**Tutorials:** [https://enthusiasticgeek.github.io/dhruvaos/](https://enthusiasticgeek.github.io/dhruvaos/) — step-by-step guides from beginner to advanced, with an FAQ.

A small real-time operating system for the Raspberry Pi 1 Model B, written in
[vāṇी](https://github.com/enthusiasticgeek/vani-compiler). It is a hobby
project held to an RTOS bar: lost data, missed deadlines and remote lock-outs
count as defects. The kernel can always be updated over UART or WiFi.

*Dhruva* (ध्रुव, ध + ् + र + ु + व) is the pole star: fixed and dependable.

## Bottom line

**DhruvaOS turns an old Raspberry Pi 1 Model B into a networked, real-time
appliance you can always update remotely (SSH, TLS, WiFi, Bluetooth,
signed A/B updates with rollback, a crash-safe file system), written in a
memory-safe language whose compiler checks stack depth and timing budgets
at build time.** It is a hobby project, not a certified product.

- **Use it for:** a sensor node or Home Assistant device, a GPIO
  controller with microsecond timing, a Bluetooth keyboard or audio
  receiver, a small network appliance, or learning how an RTOS works, on
  hardware that would otherwise be e-waste.
- **Why not FreeRTOS or Zephyr?** FreeRTOS is a kernel you build a system
  around; Zephyr is a full RTOS for hundreds of (mostly microcontroller)
  boards. Both are C, far more mature and widely deployed. DhruvaOS is one
  integrated system for one board: post-quantum SSH and TLS, signed A/B
  updates with automatic rollback, WiFi and Bluetooth, DharaFS, all built
  in, with bounds, stack depth and timing checked by the compiler.
- **Don't use it for** products or safety-critical work, other boards or
  microcontrollers, Linux software, or video. Full comparison with
  examples, and the reasons not to choose it:
  [Why DhruvaOS, and when not to use it](tutorials/src/why.md).

## What it has

- **Kernel:** preemptive priority scheduler with an O(1) picker, 1 kHz tick,
  priority ceiling and inheritance, per-task CPU budgets, per-task page tables,
  fault containment for user tasks, and a hardware watchdog fed only while no
  task is hung.
- **Storage:** [DharaFS](https://github.com/enthusiasticgeek/dharafs), a
  log-structured, power-loss-safe filesystem on the SD card. It has
  permissions, snapshots, BCH ECC, sequential writes with rotating
  metadata (no hot spots) and optional ChaCha20-Poly1305 encryption at
  rest.
- **Updates:** A/B kernel slots, Ed25519 + SLH-DSA signed images, rollback if
  a new kernel fails to boot, and upload over the UART or TLS (resumable).
- **Networking:** USB Ethernet and USB WiFi (RTL8188CU, WPA2). WiFi can be
  configured from a phone over BLE, and an access-point mode is in testing.
  The TCP/IP stack has DHCP, DNS, NTP, TLS 1.3 and SSH, plus a packet filter.
- **Bluetooth:** a BLE host stack (GATT, pairing, bonds, HID keyboard, Nordic
  UART) and Classic A2DP audio out; sound out of the 3.5 mm jack (`audio`).
- **Other:** HDMI console and desktop, USB keyboard/mouse, GPIO with timed
  bit-banging, users and capabilities, a security log and a crash black box.

## Why a Raspberry Pi 1 Model B?

The Pi 1 Model B came out in 2012 and is long obsolete. It was chosen
because it was there: a board already on hand, not needed by any other
project, and free to test on, crash and reflash as often as needed.

That choice turned into a goal. Millions of these boards (and the USB WiFi
and Bluetooth dongles from the same era) sit in drawers or head for
landfill. Modern operating systems have outgrown them, but a 700 MHz ARM
with 512 MB of RAM is plenty for a real-time OS. DhruvaOS aims to turn that
hardware back into something useful for DIY projects: a sensor node, a
GPIO controller, a Bluetooth keyboard, an audio streamer or a small network
appliance, updated over WiFi like any current device. Reusing what already
exists means less e-waste and a cheaper way in.

Old hardware is also a good teacher. Its limits keep the design small,
bounded and predictable, which is what an RTOS should be anyway. The
hardware-specific parts sit behind HAL contracts, so the same kernel can
move to newer boards later.

## Hardware

- Raspberry Pi 1 Model B (BCM2835, ARM1176JZF-S).
- An SD card.
- Optional: an RTL8188CU USB WiFi dongle and a Broadcom USB Bluetooth dongle.
- A 3.3 V USB-serial adapter on the UART pins for the console.

Everything also runs under QEMU (`-M raspi1ap`), and the regression suite
uses it.

## Storage limits

DharaFS, the filesystem, keeps critical data crash-safe: configuration, keys,
logs, crash records, small data files. It is not meant for large media.

| Size | Where it goes | Example |
|---|---|---|
| up to 20 KB | an ordinary DharaFS file | a setting, a key, a small script |
| 20 KB to about 1.5 MB | a DharaFS **stream** (automatic for `scp` to a normal path) | a log export, a short WAV clip |
| MBs to 2 TiB | the **bulk store**, `/bulk/<name>` (its own partition, not DharaFS) | recordings, music, video files, datasets |

Media of any format (.mp4 with H.264 / H.265, .wav, .mp3) can be *stored*
in the bulk store; DhruvaOS *plays* only uncompressed PCM WAV and has no
video player.

- One ordinary file: **20 KB**. Bigger data goes in a *stream*
  (`stream write`, SCP uploads): 4 KB segments behind a manifest, format
  limit 16 MB.
- The whole filesystem: a fixed region of 7,599 blocks, about **3.3 MB** of
  file data, whatever the card size. Replacing a stream needs room for both
  versions until it commits, so the largest stream you can replace is about
  half of the free space.
- Files of tens of MB or more (video, audio libraries, datasets, backups)
  go in the **bulk store**: its own partition on the same card, up to 2 TiB
  (the largest SDXC card). It is reached as `/bulk/<name>`:
  `scp -O big.mp4 user@board:/bulk/big.mp4`, then `bulk ls` or `bulk verify`.
  A file is written once and replaced whole. A power cut never leaves a
  half-written file. Every block is CRC-checked on read, and `bulk ls` shows
  each file's SHA-256. The limit is 128 files. Cards flashed before
  2026-12-21 need the partition added once (`tools/sd_add_bulk_partition.sh`
  on a PC). See [docs/BULK_STORE.md](docs/BULK_STORE.md).

## Quick start

```sh
./build.sh                                     # kernel for QEMU -> build/dhruva.elf (+ checks)
python3 test/run_qemu_suite.py --quick         # smoke tests (~5 min)
python3 test/run_qemu_suite.py                 # full suite
./build_real_hw.sh                             # real-hardware image -> build/dhruva_real_hw.img
```

You need `vanic` (the vāṇी compiler), the `arm-none-eabi` toolchain, LLVM
and `qemu-system-arm`. See `docs/HARDWARE_IN_LOOP.md` to prepare a card and
connect a board, and `docs/PI1B_BOOT_SEQUENCE.md` for how it boots.

## Documentation

| Document | Contents |
|---|---|
| [tutorials/](tutorials/README.md) | Step-by-step tutorials, beginner to advanced, and an FAQ — [read online](https://enthusiasticgeek.github.io/dhruvaos/) or `mdbook serve` in `tutorials/` |
| [docs/COMMANDS.md](docs/COMMANDS.md) | Every shell command |
| [docs/DHRUVAOS_MANUAL.md](docs/DHRUVAOS_MANUAL.md) | How the system works |
| [docs/DHARAFS_MANUAL.md](docs/DHARAFS_MANUAL.md) | The filesystem |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Layers and HAL contracts |
| [docs/BLE.md](docs/BLE.md) | Bluetooth |
| [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) | Security review |
| [docs/TODO.md](docs/TODO.md) | Open work |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to contribute |

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
