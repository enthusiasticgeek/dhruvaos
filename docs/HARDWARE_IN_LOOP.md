# Hardware-in-Loop Testing: Real Raspberry Pi 1 Model B + SD Card

This project's default test method is QEMU (`qemu-system-arm -M
raspi1ap`), and that stays the default — see `docs/TODO.md`'s own
"Hardware-in-loop testing" section for why: everything QEMU can catch
should be caught there first, with real hardware as an *additive*
final pass, not a replacement. This document is that additive pass:
concrete, verified steps for connecting a real Pi 1 Model B and SD
card to this PC, written from this project's own source code, not
copied from a generic Raspberry Pi tutorial. Two details below
(§3.2's UART clock, §4.2's SD partition layout) are things a generic
tutorial would get wrong for THIS specific kernel — read those before
doing anything else.

**Confirmed target hardware (2026-09-04)**: a real Raspberry Pi 1
Model B, **revision 2.0, 512MB RAM** (the 26-pin-header board, GPU
firmware/BCM2835 identical to revision 1.0 — the only hardware change
between revisions is the I2C ID pins, GPIO0/1 → GPIO2/3 plus the added
P5 header, neither of which this project's UART wiring in §3 touches).
Everything below applies to it as written.

## 1. What you need

- A real Raspberry Pi 1 Model B (BCM2835, the board `raspi1ap` in
  QEMU emulates — **not** a B+, Zero, or Pi 2/3/4/5; those need a
  different boot firmware set and, for anything past Pi 1, a
  different SoC this project doesn't target). Revision 1.0 or 2.0
  both work identically for everything in this document.
- A microSD card (SDSC or SDHC both work — `sd_state_get_is_sdhc()`
  in `kernel/kernel_main.vani` handles both addressing modes). A
  small, reputable card (2-8GB) is plenty; this project's own log
  region is a bounded 1MB (see §4.2).
- An SD card reader for this PC (to write the card from here, then
  move it to the Pi).
- **A 3.3V USB-to-TTL-serial (UART) adapter.** This is how you'll see
  boot output and interact with the shell — the interactive console
  itself is UART-only by design (matches `-nographic`/`-serial stdio`
  under QEMU). Round 71 added a real HDMI framebuffer driver (the `fb`
  shell command), but it's a raw pixel-buffer write path, not a text
  console — the UART remains the only way to type commands or read
  their output either way. **Must be 3.3V logic level, not 5V** — see
  the safety warning in §3.1; a 5V adapter can permanently damage the
  Pi's GPIO.
- 3 male-to-female jumper wires (TX, RX, GND).
- A separate 5V/microUSB power supply for the Pi (the USB-serial
  adapter's own 5V line is not a reliable way to power the whole
  board — power it properly and separately).
- Optional, only if you want to exercise the real NIC/network paths:
  a USB Ethernet or Bluetooth/WiFi dongle matching what
  `DHRUVAOS_MANUAL.md` §1 already documents as write-to-spec
  (CDC-ECM, the real SMSC LAN9512 onboard port, USB Bluetooth HCI,
  Realtek RTL8188CU/RTL8192CU).
- Optional, only if you want to exercise round 71's new peripherals:
  an HDMI cable + monitor (to actually SEE the framebuffer's pixel
  writes — QEMU can verify the mailbox protocol and pixel-buffer
  arithmetic but has no way to show you a real picture), a USB
  keyboard/mouse (already live-verified under QEMU's own `usb-kbd`/
  `usb-mouse` devices, including a real decoded keypress — real
  hardware mainly confirms genuine device timing/quirks here, not
  unverified logic), and/or an LED+resistor or pushbutton wired to a
  free GPIO pin (`gpio` shell command) if you want to exercise pull-up/
  down control specifically, which QEMU's own GPIO model doesn't
  implement at all (see §6).

## 2. Safety notes (read before connecting anything)

- **UART voltage: 3.3V only.** The Pi 1's GPIO header is not 5V
  tolerant. Double-check your USB-serial adapter has a 3.3V (not 5V)
  I/O jumper/setting before ever connecting it to the GPIO pins.
- **Never connect the adapter's own 5V or 3.3V power pin to the Pi.**
  Power the Pi from its own separate microUSB supply; the serial
  adapter should carry TX/RX/GND only. Powering two sources into the
  same rail at once is how boards get damaged.
- **Cross TX/RX**: adapter TX → Pi RX (GPIO15), adapter RX → Pi TX
  (GPIO14), adapter GND → Pi GND. Get this backwards and you'll just
  see no output (harmless, but confusing) rather than damage anything
  — it's a receive/transmit swap, not a voltage issue.
- **SD card write-cycle awareness**: this filesystem is log-structured
  and append-only (`DHARAFS_MANUAL.md` §1) — every write goes to a
  *new* location, never in-place. A card that already has real data
  on it you care about should not be reused here without a backup;
  §4.2 below has you repartition it.
- **Power the Pi down (unplug) before ever removing/reinserting the SD
  card.** Never hot-swap it.

## 3. Wiring the UART console

### 3.1 GPIO pins

Raspberry Pi 1 Model B's 26-pin header, UART0 (PL011) pins — confirmed
directly from `gpio_uart_alt_init()`/`uart_init()` in
`kernel/kernel_main.vani`, which mux GPIO14/15 onto UART0's TX/RX:

| Pi GPIO pin | Header pin # | Function | Connect to |
|---|---|---|---|
| GPIO14 | Pin 8 | UART0 TXD (Pi transmits) | Adapter's RX |
| GPIO15 | Pin 10 | UART0 RXD (Pi receives) | Adapter's TX |
| GND | Pin 6 (or any GND pin) | Ground | Adapter's GND |

Do **not** connect the adapter's 5V or 3.3V pin to anything on the Pi.

### 3.2 The UART clock — critical, and easy to get silently wrong

`uart_init()`'s own comment in `kernel/kernel_main.vani` says it
plainly: *"115200 baud @ **assumed** 3MHz UART clock: IBRD=1,
FBRD=40."* That word "assumed" matters. The PL011's baud-rate divisor
only produces 115200 baud if the UART's reference clock genuinely *is*
3MHz — and on real Raspberry Pi hardware, the GPU firmware does not
guarantee that by default; the core clock (which UART0 derives from)
can vary for power management unless pinned. **If the real clock
differs from 3MHz, every byte this kernel sends will decode as
garbage on your terminal — not silence, garbage** — which looks like a
dead/miswired board even though the Pi is booting and running
correctly underneath.

**Fix**: your SD card's `config.txt` (§4.3) must include
`init_uart_clock=3000000` to pin the UART reference clock to exactly
what this kernel assumes. This is the single most likely reason a
first bring-up attempt would appear completely dead — check this
before suspecting wiring or the board itself.

### 3.3 Terminal settings

115200 baud, 8 data bits, no parity, 1 stop bit (8N1), no flow
control — matches `uart_init()`'s own `UART_LCRH` programming (`0x70`
= 8 bits, FIFOs enabled, no parity). Any of `screen`, `minicom`, or
`picocom` work:

```sh
# find the device first (usually /dev/ttyUSB0 or /dev/ttyACM0)
ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null

screen /dev/ttyUSB0 115200
# or: picocom -b 115200 /dev/ttyUSB0
# or: minicom -D /dev/ttyUSB0 -b 115200
```

## 4. Preparing the SD card

**A helper script (`flash_sd_card.sh`, repo root) automates §4.2-§4.4
below** — partitioning at the safe offset, formatting, building
`kernel.img`, writing `config.txt`, and copying everything onto the
card — once you have the firmware files from §4.1:

```sh
./flash_sd_card.sh /dev/sdX /path/to/firmware/dir
```

It requires the device path explicitly (never auto-detects), prints
`lsblk` output and requires you to type the device path back plus a
separate `YES` before touching anything, since a wrong-device mistake
here is real, hard-to-reverse data loss. Read §4.2-§4.4 below at least
once anyway, even if you use the script — knowing *why* the partition
offset and `config.txt` setting matter is what lets you diagnose a
first-boot failure instead of just re-running a script that already
worked correctly on the wrong assumption.

### 4.1 Get the Pi 1 boot firmware

The Pi's own GPU boot ROM needs three firmware files it loads before
ever touching Dhruva's own code: `bootcode.bin`, `start.elf`,
`fixup.dat`. These are **Broadcom/Raspberry Pi (Trading) Ltd
proprietary binary blobs — closed-source, not DhruvaOS code, and
deliberately never committed to this repo.** Their license
(`boot/LICENCE.broadcom` in the upstream `raspberrypi/firmware` repo)
permits unmodified binary redistribution for the purpose of running a
Raspberry Pi, but this project keeps its own tree free of
non-DhruvaOS-authored binaries regardless — fetch them yourself into a
persistent local directory OUTSIDE this repo (e.g. `~/pi1-firmware/`)
and point the scripts below at that path.

Use the **original-generation** files (not the `_x`/`4` variants built
for later boards) — the ones named exactly `bootcode.bin`/`start.elf`/
`fixup.dat` with no suffix, from the `boot/` directory of
`raspberrypi/firmware`. `bootcode.bin` and `fixup.dat` are small enough
for the GitHub Contents API; `start.elf` (~3MB) exceeds that API's
size limit and needs the raw content endpoint instead:

```sh
mkdir -p ~/pi1-firmware && cd ~/pi1-firmware

gh api repos/raspberrypi/firmware/contents/boot/bootcode.bin \
    --jq '.content' | base64 -d > bootcode.bin

gh api repos/raspberrypi/firmware/contents/boot/fixup.dat \
    --jq '.content' | base64 -d > fixup.dat

curl -sL -o start.elf \
    "https://raw.githubusercontent.com/raspberrypi/firmware/master/boot/start.elf"

ls -la bootcode.bin start.elf fixup.dat   # sanity check: none should be 0 bytes
```

(No `gh`/GitHub account handy? Any source you trust works — this
project has no opinion on firmware provenance beyond "must be the Pi
1/Zero-generation files, fetched fresh, never committed here.")

### 4.2 Partition layout — critical, avoids real data corruption

**Do not simply format the whole card as one FAT32 filesystem.**
DharaFS (`dharafs_init` in `kernel/kernel_main.vani`) talks to the SD
card via raw block numbers with **zero partition-table awareness** —
confirmed directly from `sdhost_card_addr(block_num)`, which maps a
block number straight to a card address with no offset applied at
all. `dharafs_init` scans (and later writes into) blocks **1 through
2048** (a bounded ~1MB region, `kernel_main.vani`'s own comment) —
starting from the *very front* of the physical device. If a FAT32
boot partition's own filesystem metadata occupies that same physical
region, DharaFS writing there will corrupt the boot partition (and
vice versa) — silently, since neither side has any idea the other
exists.

Round 69's media-encryption AEAD upgrade also added a second raw
region, blocks **4000 onward** (~128 blocks, one 32-byte metadata
entry per tracked data block — `dharafs_crypto_meta_sector_for` in
`kernel_main.vani`), only ever touched once `crypto on` is actually
run. Still comfortably inside the same 8MiB margin §4.2 recommends
below (block 4128 vs. the partition starting at block 16384) — no
change to the recommended offset, just worth knowing this second
region exists if you're ever auditing what physical blocks this
project's own code can legitimately touch.

**The fix is the same convention standard Raspberry Pi OS images
already use, which is not a coincidence** — create a real MBR
partition table with the FAT32 boot partition starting well clear of
the first 1MB. Recommended: start it at sector 16384 (8MiB) for a
comfortable safety margin beyond DharaFS's own 1MB ceiling, not the
bare minimum:

```sh
# CAUTION: this WILL ERASE the target device. Triple-check the
# device path (e.g. /dev/sdX or /dev/mmcblkX) before running anything
# here — an SD card reader can enumerate differently machine to
# machine and session to session. Run `lsblk` first and confirm size/
# mountpoints match what you expect. NEVER guess.
lsblk

# Replace /dev/sdX with your card's actual device (not a partition,
# the whole device).
sudo parted /dev/sdX --script mklabel msdos
sudo parted /dev/sdX --script mkpart primary fat32 16384s 100%
sudo mkfs.vfat -F 32 /dev/sdX1
```

This leaves sectors 0-16383 (8MiB) entirely unpartitioned — DharaFS's
own 1MB (blocks 1-2048, i.e. sectors 2-4096 at 512 bytes/sector) sits
safely inside that gap, and the FAT32 partition never touches it.

### 4.3 config.txt

Mount the new FAT32 partition and create `config.txt` at its root:

```
kernel=kernel.img
init_uart_clock=3000000
enable_uart=1
disable_splash=1
uart_2ndstage=1
```

(`init_uart_clock` is the critical one — see §3.2. `enable_uart=1` and
`disable_splash=1` are harmless, standard hygiene — `disable_splash`
only suppresses the GPU firmware's own rainbow-screen splash before
this kernel ever runs; it has no effect on round 71's own framebuffer
driver, which doesn't touch the display until the `fb init` shell
command is actually run. `uart_2ndstage=1` (added 2026-09-14, during
the real-hardware UART-delay investigation) makes `start.elf` itself
emit its own diagnostic text over UART0 during the bootloader stage —
i.e. genuinely before `kernel.img` is even loaded, let alone running —
the one gap none of this project's own boot-time diagnostics (LED
checkpoints, self-test output) can ever see into, since they only run
once this kernel is already executing. Official, documented Raspberry
Pi firmware option, not project-specific.)

### 4.4 Building and copying the kernel image

```sh
cd /path/to/dhruvaos
./build.sh                                      # produces build/dhruva.elf

# Convert to a raw binary at the Pi's own real load address, 0x8000
# -- kernel/board/rpi1/link.ld's own comment explicitly chose that address
# "so this script doesn't need to change when this eventually runs
# on the real board", i.e. this project was already built expecting
# this exact step.
arm-none-eabi-objcopy -O binary build/dhruva.elf kernel.img
```

Copy `bootcode.bin`, `start.elf`, `fixup.dat` (§4.1), `config.txt`
(§4.3), and the newly-built `kernel.img` (§4.4) to the FAT32
partition's root. Unmount cleanly, remove the card, insert it in the
Pi (powered off).

### 4.5 Updating stage0 on an already-flashed card (rare)

**This is NOT how routine `kernel_main.vani` changes get deployed.**
Once a card has been through §4.2-§4.4 once, the A/B kernel-slot
system means ordinary kernel changes go over UART instead
(`kernelupload`/`kernelslot`, see `test/kernel_upload.py`) — never
through a card-reader step at all. The only thing that still lives on
the FAT32 boot partition, and therefore still needs the physical
card-swap dance to update, is **stage0** — the tiny A/B loader the
GPU firmware loads at the fixed address 0x8000 before the real kernel
ever runs. The file is still literally named `kernel.img` on the card
(a GPU-firmware naming requirement, not a choice this project made),
which is exactly why the script that updates it used to be named
`update_kernel.sh` — renamed to `update_stage0.sh` (2026-11-09) once
that name collision caused a real mix-up (see `build_real_hw.sh`'s
own header for the incident this fixed).

Don't re-run `flash_sd_card.sh` to update stage0 — it reformats the
whole card from scratch. Use `update_stage0.sh` (repo root) instead:
it rebuilds stage0 as `kernel.img`, mounts the existing boot
partition, verifies `bootcode.bin`/`start.elf`/`fixup.dat`/
`config.txt` are already present (aborting without writing anything
if not — it never fetches or writes firmware itself), and overwrites
only `kernel.img`.

```sh
cd /path/to/dhruvaos
./build_stage0.sh
./update_stage0.sh /dev/sdX   # whole device, not a partition
```

It requires the device path explicitly (same convention as
`flash_sd_card.sh`, no auto-detection) and checks the device size
against the known card before touching anything, but this is
non-destructive by construction — worst case is overwriting the wrong
device's own `kernel.img`, not data loss on an unrelated disk.

Still requires physically moving the card between the Pi and this machine's own reader for every update.
`docs/KERNEL_UPDATE_ROADMAP.md` scopes (not yet implemented, task #308) a way to push a new `kernel.img`
over the already-connected UART instead, with an explicit fallback/rollback design for when the new image
doesn't boot cleanly.

### 4.6 Updating just config.txt on an already-flashed card

Same idea as §4.5, but for `config.txt` instead of `kernel.img` — use
`update_config.sh` when only a `config.txt` setting changed (e.g.
toggling `uart_2ndstage`) and a kernel rebuild isn't needed. Same
safety checks, same non-destructive contract.

```sh
cd /path/to/dhruvaos
./update_config.sh /dev/sdX   # whole device, not a partition
```

## 5. First boot

Power on the Pi with the serial terminal (§3.3) already connected and
listening. You should see the exact same boot self-test sequence this
project's own QEMU runs already produce — `Dhruva Phase 2:
fixed-priority scheduling + priority ceiling`, the SD/DharaFS
self-tests, the full crypto suite, and eventually `PASS` followed by
live multitasking output (`HIGH:`/`MEDIUM:`/`LOW:`/`idle` etc.).

**If you see nothing at all**: check §3.2 (`init_uart_clock`) first,
then wiring (§3.1 — TX/RX swapped is the next most common cause),
then that `kernel.img` and `config.txt` are actually present at the
FAT32 partition's root (not in a subdirectory).

**If you see garbage/mojibake instead of text**: this is the §3.2
UART clock issue almost certainly — the board is booting and sending
real bytes, just at a rate your terminal isn't decoding correctly at
115200 relative to what the Pi is actually outputting.

## 6. What to specifically verify (the actual point of hardware-in-loop)

Everything QEMU already covers doesn't need re-verifying here — that
would defeat the point of a fast local loop. Focus on what `docs/
TODO.md`'s own "Hardware-in-loop testing" section names as QEMU's
real fidelity gaps:

- **USB mass storage real-device timing/quirks** — the driver is
  QEMU-verified against `usb-storage`; real flash drives have real
  quirks QEMU's model doesn't reproduce.
- **The real SMSC LAN9512** (this board's actual onboard wired Ethernet
  chip) — written to spec (`DHRUVAOS_MANUAL.md` §1), never live-tested;
  no QEMU model of this chip exists at all.
- **USB Bluetooth HCI transport** — same situation: written to spec,
  the QEMU device that once modeled this (`usb-bt-dongle`) was removed
  from modern QEMU years ago.
- **USB WiFi (RTL8188CU/RTL8192CU) enumeration + vendor register I/O +
  MCU firmware download/start** — task #164 (2026-09-14) implemented
  the real firmware-download sequence beyond round 58's own original
  enumeration-only stopping point (see §6.1 below for how to actually
  load the firmware file). Real hardware is still the only way to
  confirm ANY of this against a genuine chip — completely untestable
  under QEMU (no USB WiFi device model exists). 802.11 MAC-layer
  association/WPA2 remain genuinely new, not-yet-started work beyond
  this.
- **The real hardware watchdog** (`watchdog_arm`/`_init`/`_kick`,
  `DHRUVAOS_MANUAL.md` §1) — confirmed that QEMU's `raspi1ap` model
  doesn't honor `PM_WDOG`'s timeout at all (an armed reset fires
  immediately regardless of the configured value). Real silicon may
  honor it correctly — this is the one item on this list actually
  worth *wiring in and testing* here, not just observing, since it's
  been deliberately left unwired specifically because it was untestable
  under QEMU (see `TODO.md`'s "Incident/flight-recorder capture on
  watchdog reset" entry for the follow-on feature this would unblock).
- **Memory-ordering barriers and governor/wattage behavior** — named in
  `docs/TODO.md`'s own hardware-in-loop section as real-hardware-only
  concerns; that section doesn't elaborate further (a referenced
  "Feature Ledger" document with more detail no longer exists in this
  repo), so real-hardware testing is genuinely the first place these
  get characterized at all, not just re-confirmed.
- **The MMU's XN (execute-never) enforcement** — `kernel/arch/armv6/mmu_init.S`'s
  own header comment documents that write-protection (W^X's other
  half) was live-verified under QEMU, but a deliberate XN-enforcement
  test never faulted under QEMU. Round 70 (2026-09-04) confirmed why,
  by reading QEMU's own source directly (both the currently-installed
  version and the older one an earlier round had partial access to):
  QEMU's ARM emulation unconditionally discards the XN bit for any
  32-bit core without `ARM_FEATURE_V7` (ARMv6 and earlier, including
  ARM1176JZF-S — this project's exact CPU model), consistently across
  at least six years of QEMU history. **Not an open question anymore
  — this is a confirmed QEMU emulation scope limitation, not a bug in
  this project's own MMU table.** Still worth confirming on real
  hardware once connected, not to settle whether it's QEMU-specific
  (it is), but because real ARM1176 silicon's own enforcement is the
  actual feature this project cares about.
- **GPIO pull-up/down control** (`gpio <pin> pull none|up|down`,
  round 71) — confirmed directly from QEMU 10.0.0's own
  `hw/gpio/bcm2835_gpio.c` source that GPPUD/GPPUDCLK are stubbed
  "Not implemented" there; this is real, spec-correct code whose
  actual effect (does a pull resistor genuinely engage?) has never
  been confirmed against anything. A pushbutton wired to a spare GPIO
  pin is the concrete test: `gpio <pin> in`, `gpio <pin> pull up`,
  then `gpio <pin> read` should read 1 with the button open and 0
  when pressed to ground.
- **A real picture on a real HDMI display** (`fb init`/`fb fill`,
  round 71) — the mailbox property-tag protocol and pixel-buffer
  arithmetic are already live-verified under QEMU (real pitch/size
  computed from the requested resolution, a real pixel write+readback
  round trip), but QEMU has no way to render an actual image; this is
  the one part of that feature only real hardware can show you at all.
  `fb init 640 480 32` then a few `fb fill <x> <y> <r> <g> <b>` calls
  should produce visibly colored pixels in the top-left region of a
  connected monitor.
- **EDID query** (asking a connected monitor what modes it actually
  supports) — confirmed NOT implemented in QEMU's own
  `hw/misc/bcm2835_property.c` at all (no case for any EDID-related
  mailbox tag), and not yet built in this project either (see
  `docs/TODO.md`'s own HDMI entry) — real hardware would be required
  for this from the very first line of code, not just for final
  confirmation.
- **Real USB keyboard/mouse device timing/quirks** (`hid poll`/
  `status`, round 71) — already live-verified further than most other
  USB features here: QEMU's own `usb-kbd`/`usb-mouse` devices
  enumerate correctly and a real injected keypress was received and
  correctly decoded end-to-end. Real hardware mainly confirms genuine
  device-specific timing/quirks at this point, same lower-priority
  role USB mass storage's own real-device testing already has above,
  not unverified core logic.

### 6.1 Loading the RTL8188CU/RTL8188CUS WiFi firmware

**Automated path (2026-10-10)**: pass `--with-wifi-firmware /dev/ttyUSB0`
to either `flash_sd_card.sh` or `update_stage0.sh` -- after that
script's own card-prep work finishes, it fetches the firmware below
via `fetch_wifi_firmware.sh` (if not already cached in `~/wifi-
firmware/`, never committed to this repo either way), prompts you to
power on the board, and uploads it automatically once the board
answers on the given serial device. The manual steps below are what
that automates, and remain the reference if you want to run any piece
by hand (e.g. re-verifying the fetched file, or uploading without
re-flashing).

Add `--with-wifi-creds <ssid-file> <pwd-file>` alongside
`--with-wifi-firmware` to also write your own SSID/password right
after the firmware upload, reusing that same already-booted board --
this just drives `test/wifi_creds_upload.py` (its own docstring has
the full story: `write`s into `/config/wifi_ssid`/`/config/
wifi_password`, boot-time-only, contents never printed). Deliberately
NOT auto-detected from any default/conventional path -- SSID/password
are per-user secrets, unlike the firmware itself (one fixed binary,
same for every user of this chip), so you always name the files
explicitly.

Same licensing posture as §4.1's own GPU boot firmware: this is a
**proprietary Realtek binary blob, never committed to this repo**.
Fetch it yourself from `linux-firmware` (the same legally-
redistributable collection the real Linux kernel's own driver uses):

```sh
mkdir -p ~/wifi-firmware && cd ~/wifi-firmware
curl -sL -o rtl8192cufw_TMSC.bin \
    "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/main/rtlwifi/rtl8192cufw_TMSC.bin"
ls -la rtl8192cufw_TMSC.bin   # sanity check: exactly 16126 bytes, not 0
```

(GitLab's own canonical mirror, not GitHub — a `raw.githubusercontent.
com/kernel-firmware/linux-firmware/...` URL looks plausible but 404s;
verified 2026-09-14 by actually fetching from the URL above, checking
it byte-for-byte against round 58's own findings — 16126 bytes total,
signature 0x88C1, ramcodesize 16094 at bytes 12-13 — then deleting the
file immediately after, same "fetch temporarily to verify, never
commit" pattern as every other proprietary binary this project
touches.)

(This is the file this project's own `rtl_fw_header_parse` and round
58's own live verification were checked against — see
`kernel_main.vani`'s own `rtl8188cu_download_firmware` comment for the
exact byte-level details. Any source you trust works, per §4.1's own
"no opinion on firmware provenance" note — the point is fetched fresh,
never committed here.)

This project has no SCP/SFTP or FAT-write-from-kernel capability yet,
so the file has to go over the same UART/SSH shell connection you're
already using, as hex-encoded chunks via the `wifikey` command (root
only):

```
wifikey begin <total_len_bytes>
wifikey chunk <96 hex chars, i.e. 48 bytes, per line>
wifikey chunk <next 48 bytes>
... (~337 lines for the real 16126-byte file)
wifikey commit <total_len_bytes> <sha256_hex>
```

(`begin` is a fast, optional-but-recommended pre-flight check --
fails immediately if DharaFS obviously doesn't have room for
`total_len_bytes` right now, instead of discovering that only after
sending all ~337 chunks. See `dharafs_space_available_check`'s own
header comment in `kernel_main.vani` for the full "why" and its
limits -- it's a fast estimate, not a guarantee; the real,
authoritative check still happens at `commit`.)

If `begin`/`commit` report DharaFS genuinely doesn't have room (found
live, 2026-11-09: the log was at its real 7600-block ceiling, and
even an aggressive multi-pass `catchup` run didn't free enough in a
reasonable time), use `wifikey commitraw <total_len_bytes>
<sha256_hex>` instead of `commit` as the final step -- writes the
SAME already-accumulated chunks to `rtl8188cu_fw_raw_sd_base_block()`'s
own fixed 32-block raw region instead of DharaFS, with the same
integrity check. This is this project's own pre-existing, deliberately
-reserved fallback for exactly this file (previously only reachable by
writing the SD card directly, offline), now reachable over this same
live chunked-upload protocol. `test/wifikey_upload.py`'s own `--raw`
flag drives this.

(`commit` takes the real total length and a sha256 of the whole
reconstructed file, checked against the accumulated buffer BEFORE
anything is written to DharaFS -- see `uart_upload_verify_sha256`'s
own header comment in `kernel_main.vani` for why this exists and why
it's written as a reusable, protocol-agnostic function rather than
wifikey-specific logic. Not idempotent: a failed commit for ANY
reason clears the accumulated upload, so don't retry the bare command
blind -- `test/wifikey_upload.py` sends it exactly once and reports
the board's own real response text on a mismatch.)

(48 bytes/96 hex chars per chunk, not a rounder-looking 64 -- the
`"wifikey chunk "` prefix plus the hex data both have to fit inside
`shell_line_scratch`'s own 128-byte line buffer; 64 bytes was tried
first and found, live, to silently overflow that buffer -- see
`shell_dispatch_wifikey`'s own comment in `kernel_main.vani` for the
full story.)

Genuinely tedious to type by hand — driven instead by
`test/wifikey_upload.py`, which hex-encodes the file and sends one
`wifikey chunk <hex>` line at a time over the same serial connection,
waiting for each chunk's own confirmation before sending the next
(same event-driven read-until-a-marker approach as
`test/shell_interactive_check.py`, not a blind fixed delay — a fixed
delay was tried first for this project's own ad-hoc testing and found,
live, to silently drop bytes and permanently wedge the shell when
sent too fast):

```
python3 test/wifikey_upload.py /dev/ttyUSB0 rtl8192cufw_TMSC.bin
```

No `pyserial` dependency — opens the tty device directly via the
stdlib `termios` module (matching this project's own no-extra-Python-
deps convention everywhere else under `test/`). Validated against a
real kernel-level PTY pair (not just QEMU's own stdio shortcut) with a
stub shell standing in for the real kernel's `wifikey` responses, at
both small scale and the real file's full 336-chunk scale — the actual
on-device protocol behavior was separately verified end to end against
the real firmware file under QEMU (see the task #164 round summary).
Not yet run against a genuine `/dev/ttyUSB0` + real Pi 1B, since that
needs the physical hardware in hand. `wifikey abort` discards an
in-progress upload without committing if you make a mistake partway
through; the script itself doesn't retry past a failed chunk --rerun
it (or use `wifikey abort` then restart) if a run fails partway.

Once committed, the firmware lives at `/wifi/fw.bin` in DharaFS and is
loaded automatically the next time `rtl8188cu_probe` runs (i.e., the
next boot with the WiFi dongle attached) — no separate "install"
step.

## 7. See also

- `docs/DHRUVAOS_MANUAL.md` — the system this hardware runs.
- `docs/DHARAFS_MANUAL.md` — the filesystem whose SD-card block layout
  §4.2 above is about.
- `docs/TODO.md` — the "Hardware-in-loop testing" section (philosophy)
  and every "written to spec, not live-verified" item this document's
  §6 checklist draws from.
