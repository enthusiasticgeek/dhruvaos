# DhruvaOS User Manual

DhruvaOS is a bare-metal, fixed-priority preemptive RTOS written in
the vāṇी language, currently targeting the Raspberry Pi 1 family
(BCM2835 / ARM1176JZF-S) under QEMU's `raspi1ap` machine model, with
an early boot-only port started for Pi 4 (see `PORTING.md`).

This manual describes what DhruvaOS actually does today, including
its current limitations — it is written to be accurate, not
aspirational. Where something is a known gap rather than a design
choice, it says so explicitly, with a pointer to `TODO.md`.

## 1. What kind of RTOS this is (and isn't) today

*Rewritten 2026-12-22. The round-by-round history that used to fill this
section is in `docs/TODO.md` and the git log; several of its statements had
become wrong (a 500 ms tick, 16 tasks, the watchdog not wired in, WiFi
stopping at enumeration).*

**Target.** Raspberry Pi 1 Model B (ARM1176JZF-S, 700 MHz, 512 MB) as the
real board, and QEMU's `raspi1ap` model for development and the regression
suite. A Pi 4 port exists only at boot level and is on hold.

**Scheduling.** Fixed-priority preemptive: priorities 0 (most urgent) to 3,
an O(1) ready queue, a 1 kHz timer tick (FIQ), round-robin between tasks of
equal priority. Mutexes use the priority ceiling and priority inheritance
protocols, with contention and worst-hold accounting (`tasks`, `latency
show`). Per-task CPU budgets demote a task that overruns (`budget`).
`latency` measures wake-up lateness under load. A watchdog supervisor feeds
the hardware watchdog only while no task is stuck, so a hung system resets.

**Tasks.** 64 task slots: the built-in tasks (shell, housekeeping, WiFi
receive, SSH, Bluetooth, the watchdog supervisor, ...) and free slots for
your own. `task_spawn_usr` starts a user-mode task with its own stacks and
guard pages; a task that faults is stopped and the system keeps running.
Tasks do not exit (a slot is used for the rest of the boot). See the
tutorial *Your own tasks*.

**Communication between tasks.** Message queues (fixed-size copies, never
blocking on send, receive with a timeout) and event flags, both statically
allocated, plus the mutexes above (`docs/IPC.md`).

**Memory.** MMU with W^X, kernel memory protection, optional per-task page
tables, stack guard pages, instruction and data caches on. The kernel heap
is never freed: buffers are allocated once at start-up (static allocation is
the rule for anything that runs repeatedly).

**Storage.** DharaFS, a log-structured file system that survives power loss
at any moment (torn-write sweeps in the suite), with permissions,
attributes, rotating logs, a bulk store for large files and optional media
encryption. Kernel images live in A/B slots outside the file system.

**Network.** WiFi (RTL8188CU USB dongle: WPA2 station, automatic join,
access point), wired Ethernet (the on-board LAN9512), DHCP, DNS, NTP, TCP,
a stateful firewall. TLS 1.3 as server and client with the post-quantum
hybrid X25519MLKEM768; an SSH server (`mlkem768x25519-sha256`); an MQTT
client (plain, TLS, mutual TLS); internet sharing for access-point clients
(NAT); a network log.

**Bluetooth.** A BLE host (GATT, pairing with bonds kept across reboots, a
UART-like service, keyboard) and classic Bluetooth audio out (A2DP, SBC).

**Updates.** The kernel updates over the serial line or the network, signed
(Ed25519, optionally plus SLH-DSA), anti-rollback, into the inactive slot. A
new kernel boots on trial: if it crashes, or cannot reach the network within
the trial window, the board returns to the previous kernel by itself. No
serial console is needed (`kernelupload net reboot` over SSH).

**Static guarantees.** The compiler checks every function's worst-case stack
(`#[bounded_stack]`) and timing annotations (`#[wcet]`); build gates check
layer boundaries (portable code reaches hardware only through HAL
contracts), the per-task stack budgets and the assembly safety rules.

**Known limits.**

- No loadable programs: applications are compiled into the kernel image
  (deliberately -- the checks above cover them).
- Tasks cannot exit or be deleted.
- One TCP stream at a time for the stream-based services (SSH session, TLS
  upload, MQTT): a command that needs it takes the network for its run.
- Throughput is the Pi 1's: about 270 KiB/s for a TLS upload over WiFi.
- No IPv6 and no IPsec (scoped and deferred: see `docs/TODO.md`).
- QEMU cannot model the WiFi dongle, the LAN9512 or Bluetooth; those paths
  are tested on the real board.

## 2. Boot process

See `docs/PI1B_BOOT_SEQUENCE.md` for the detail. In short:

1. The GPU firmware loads **stage0** (`STAGE0A.IMG`, a fallback `STAGE0B`)
   from the FAT partition. Stage0 reads the A/B slot record, verifies the
   chosen kernel slot's SHA-256, counts the boot attempt and falls back to
   the other slot after too many failed boots (or at once if the image does
   not verify), then jumps to the kernel.
2. `kernel/board/rpi1/boot.S`: reset entry, stacks, BSS, MMU
   (`kernel/arch/armv6/mmu_init.S`: Normal/Device memory, W^X), caches.
3. `kernel_main.vani` brings up the console, the DharaFS index (Tier 1 after
   a clean shutdown: no scan; otherwise a background recovery scan, during
   which writes are refused), the task stacks and persistent buffers, then
   starts multitasking. The kernel is ready in about 1.6 s; USB devices
   (WiFi, Bluetooth, wired Ethernet) are probed in the background by task E.
   The early-boot self-tests (about 90) run only with `bootdebug on`.
4. After 90 s of healthy multitasking the boot is confirmed (a new kernel's
   first boot must also reach the network: the trial boot, section 1);
   `/config/startup` runs once the file system is ready.

A hardware fault or a failed integrity check halts with a diagnostic (and the
watchdog resets the board) rather than continuing in a possibly corrupt
state.

## 3. The shell (task_f)

An interactive command line over the UART console (visible under QEMU
via `-serial stdio`/`-nographic`). Type a command and press Enter.

`docs/COMMANDS.md` lists every command; the tables below cover the
filesystem, network and diagnostic commands in more depth.

### Filesystem commands

| Command | Usage | Notes |
|---|---|---|
| `ls` | `ls [prefix]` | Flat listing of every live path starting with `prefix` (or everything, if omitted). |
| `cat` | `cat <path>` | Read and print a file's content, permission-checked as the current shell user. |
| `catv` | `catv <path>` | Like `cat`, but also verifies a companion SHA-256 digest if one was written with `writev`. Reports `INTEGRITY FAILURE` if the digest doesn't match; a file with no digest reads normally (verification is opt-in per path). |
| `write` | `write <path> <text>` | Create or overwrite a file. New files default to mode 0644, owned by the current shell user. |
| `writev` | `writev <path> <text>` | Like `write`, but also stores a SHA-256 digest at a companion `<path>.sha256` file for later verification via `catv`. |
| `rm` | `rm <path>` | Delete a file (write permission required). |
| `mv` | `mv <old-path> <new-path>` | Rename, permission-checked on both sides. Atomic across a crash — see `DHARAFS_MANUAL.md`'s transaction section. |
| `log` | `log <name> <text>` | Append-only log API: writes to `/logs/<name>-NNNN.log`, rolling over to a new numbered file automatically once the current one nears 3584 bytes. |
| `bootlog` | `bootlog [verbose\|quiet]` | Console diagnostics (2026-12-12). Default **quiet**: kernel lines tagged `... DIAG` (boot checkpoints, USB/SD/WiFi bring-up traces) are dropped -- early-boot output is synchronous (~0.1 ms a byte) and cost ~1 s of boot. `verbose` shows them now and at the next boots (critical config `con_verbose`; CAP_SYS). Every boot ends with `boot: kernel ready in N ms (M ms since power-on)`. |
| `bootdebug` | `bootdebug [on\|off]` | The ~90 early-boot self-tests (DharaFS, NAND, network stack, crypto, WiFi frames) at the next boots (critical config `boot_debug`; CAP_SYS). Off in production: they exercise the SD card for minutes. With it on the boot finishes the DharaFS recovery scan before them and shows diagnostics. Checked by `qemu_bootdebug_test`. |
| `stream` | `stream write <path> <bytes> [seed]` / `stream read <path> [seed]` / `stream rm <path>` / `stream` | Large files in bounded steps (fs/dstream.vani, 2026-12-07): a 32-byte manifest at `<path>` plus 4 KB segments `<path>~A000`... or `~B000`... (ordinary files, so `ls` lists them). A new version goes into the set the manifest does not use and the manifest is written last: a crash mid-write leaves the previous version intact. Each step moves one segment; the DharaFS mutex is released between steps (narrow mode). `write` stores a generated test pattern; `read` prints the length and a checksum, and verifies the pattern when given the seed. Paths up to 26 bytes. Kernel API: `dstream_open_write/write/close`, `dstream_open_read/read/close_read`, `dstream_open_remove`. |
| `chmod` | `chmod <path> <mode-decimal>` | e.g. `chmod /f 420` for `rw-r--r--` (420 = 0644 octal). Owner or root only. |
| `chown` | `chown <path> <uid> <gid>` | Root only — even a file's own owner cannot give it away. |
| `attr` | `attr <path>` or `attr <path> <immutable\|append\|system> <on\|off>` | Query or set the immutable/append-only/system attributes. A non-root owner can set either protective attribute but never clear it once set; only root can undo them. `system` has no enforcement of its own (informational). |

### Networking commands (loopback-only — see §1)

| Command | Usage | Notes |
|---|---|---|
| `ping` | `ping <a.b.c.d>` | ICMP echo. Only ever succeeds against `0.0.0.0`/self under QEMU — no real second host exists on the loopback-only netif. |
| `ifconfig` | `ifconfig` | Shows the interface MAC and current DHCP client state. |
| `netstat` | `netstat` | Dumps the ARP cache and both TCP connection slots' current state. |
| `tcpecho` | `tcpecho <text>` | Full TCP three-way handshake + data + close round trip, self-talking over loopback. |
| `udpecho` | `udpecho <text>` | UDP send/receive round trip, self-talking over loopback. |
| `tcprtx` | `tcprtx` | Deliberately drops the first SYN and proves the real 2-second retransmission timer recovers the connection. |
| `tlsecho` | `tlsecho <text>` | Full TLS 1.3 handshake (`tls_connect`/`tls_accept`, both roles) + AEAD-encrypted echo, self-talking over loopback (round 67). |
| `fw` | `fw add\|list\|flush\|default ...` | Packet filtering (round 60, see §1) — manage the 8-rule table from the shell. |

### System / diagnostic commands

| Command | Usage | Notes |
|---|---|---|
| `eval` | `eval <expr>` | Small arithmetic expression evaluator (`+ - * / ( )`), traps on overflow and division by zero. |
| `id` | `id` | Shows the active uid/gid for the current shell session. |
| `su` | `su <uid> <gid> [password]` | Switches the active permission context. uid 0 is root (bypasses all permission checks). Unconditional for a uid that has never had a password set (round 61); once `passwd` sets one, it's genuinely required and checked, with 3-strike lockout. |
| `passwd` | `passwd <uid> <new_password>` | Sets/changes a uid's password (round 61) — root or the uid itself only. Stores a fresh salt + PBKDF2-HMAC-SHA256 output, never the password. Min 8 characters, checked against a small weak-password blocklist. 20,000 PBKDF2 iterations as of round 68 (~13s), up from the original bug-limited 200. |
| `verify` | `verify <path>` | Verifies `<path>` against a companion `<path>.sig` (a raw 64-byte Ed25519 signature) using a compile-time-pinned public key (round 67) — the "smaller substitute" for secure boot this project's own hardware ceiling rules out (see §1/`TODO.md`). |
| `crypto` | `crypto on\|off\|status` | Toggles DharaFS media (at-rest) encryption live, no reboot needed (round 69). AEAD (ChaCha20-Poly1305) with real tamper detection and a per-block write-counter closing the original two-time-pad weakness — see `DHARAFS_MANUAL.md` §8. |
| `gpio` | `gpio <pin> in\|out\|read\|write <0\|1>\|pull none\|up\|down` | General-purpose I/O (round 71) — direct BCM2835 GPFSEL/GPSET/GPCLR/GPLEV register access, pin 0-53. `pull` is real, spec-correct code but unverifiable under QEMU (real-hardware-only). |
| `fb` | `fb init <w> <h> <bpp>\|status\|fill <x> <y> <r> <g> <b>` | HDMI framebuffer (round 71) via the VideoCore mailbox property-channel interface — allocates a pixel buffer at the requested resolution/depth and writes pixels directly into it. No real HDMI signal to see under QEMU; the mode-set/pixel-write path itself is fully verified. |
| `hid` | `hid poll\|status` | USB HID boot-protocol keyboard/mouse (round 71) — one bounded interrupt-IN poll per `poll`, decoding whatever report comes back. Live-verified against real QEMU `usb-kbd`/`usb-mouse` devices, including real injected keypresses. |
| `diagnose` | `diagnose` | One-shot health report: uptime ticks, scheduler ready count, heap usage (current == high-water mark, since the allocator never frees), CPU frequency + governor history, allocation count, FS commit count, context switch count, IRQ count, `dhruva_prio_lock` call count, mutex contention count + worst-case wait ticks (round 59), and (round 66) up to the last 32 ticks (~16s) of recent history — tick/context-switch/IRQ/prio-lock-count as of each real timer tick, oldest first, for a "what was activity like recently" view alongside the running totals above. Since 2026-12-10 also `kernlog_queue` (kernel-log lines queued / persisted / lost / last append status) and `console_lines` (partial lines buffered now, partial lines sent after the 20 ms hold, over-long lines sent in pieces). |
| `pagetables` | `pagetables [on\|off]` | Per-task page tables (step 6a, 2026-12-07): status, or switch them on/off from the next boot (CAP_SYS; stored in the critical config store). Off = one global table, ARM domains isolate tasks 0-14 only. |
| `pmem` | `pmem [test <pages> \| lockprobe]` | Pageable memory for best-effort tasks (step 6b): `test` writes a pattern into every page through the 32-page window, reads it back and verifies; `lockprobe` shows a lock holder is refused; no argument: write budget used this hour. |
| `fault` | `fault alloc\|write\|irqburst\|netdrop <n>` | Fault injection (round 51 + round 62). `alloc <n>`: triggers a real, unrecoverable OOM-fatal halt after the Nth heap allocation — no confirmation, no undo, by design. `write <n>`: the Nth subsequent real SD write fails (a real I/O error, no hardware touched). `irqburst <n>`: the next timer tick jumps the clock forward by n extra ticks (a time-warp, not a real preemption-burst simulation — see `TODO.md`). `netdrop <n>`: the next n outgoing network frames are silently dropped while still reporting success, exercising TCP retransmission on demand. `contain [on\|off]` (2026-12-10): fault containment -- a dynamic user task (task_spawn_usr) whose own code takes a data/prefetch abort is stopped alone, the system continues; off = every abort halts. `xwrite`: such a task stores into another task's stack (stopped by containment). `conline <1-16>` (2026-12-10): that many tasks each print 10 lines built from 20 separate print calls with sleeps between them; every line must still arrive whole (`CL[<slot>] 0 1 2 3 4 5 6 7 end`). |

Since 2026-12-11 `diagnose` also prints `uart rx budget exhausted Nx, FIFO
overruns N` (times console input was masked by the RX interrupt budget, and
bytes lost to a full 16-byte UART FIFO), and `tasks` prints `lock misuse:
bad unlocks N` (mutex unlocks refused because the caller did not own the
mutex; non-zero means a locking bug).

### WiFi and BLE diagnostics, network upload (2026-12-11, 12-12)

All of these are off or read-only by default. Background and measurements:
`WIFI_RX_DIAGNOSIS_2026_12_11.md`.

| Command | Usage | Notes |
|---|---|---|
| `wifi rxdiag` | `wifi rxdiag [reset]` | Per-frame receive accounting since boot or the last `reset`: USB transfers and multi-frame bundles; 802.11 classification (mgmt, ctrl, not for us, unprotected...); frames addressed to us accepted vs dropped (and why); received-rate histograms for frames to us and for our AP's beacons; beacon TIM (whether the AP says it is holding frames for us); ToDS relay counters; the radio chip's own RX counters through the radio HAL (`wifi_radio_phystat`). `reset` also clears the chip counters. |
| `wifi rxdiag crc` | `wifi rxdiag crc on\|off` | The radio also delivers frames that failed their FCS check; they are counted (how many claim to be for us, how many from our AP) and then dropped. Off by default. |
| `wifi rxdiag promisc` | `wifi rxdiag promisc on\|off` | Accept-all receive filter (RCR AAP + ADF). With chip RX decryption on, other stations' data frames are still filtered by the chip. Off by default. |
| `wifi maxrate` | `wifi maxrate [<1-54 Mb/s>\|off]` | Highest rate the board offers in its Association Request, applied from the next join (`wifi drop` then `wifi join`). The AP's basic rates are always kept. No argument prints the setting; `off` removes the limit. Not persisted across reboot. |
| `wifi autojoin` | `wifi autojoin [on\|off]` | Join WiFi at boot (2026-12-12). On (the default) the board joins by itself a few seconds after the USB probe finds the radio, when an SSID is configured (`critconfig set wifi_ssid ...`), and re-joins with backoff (5 s up to 5 min) if the link drops. `off` is stored in the critical config store and also stops automatic re-joins right away (until the next `wifi join`). No argument prints both states. |
| `wifi rxhw` | `wifi rxhw on\|off` | Chip RX decryption (prints the resulting SECCFG register). Off: every frame is decrypted in software (slower), so the chip cannot discard a frame unseen. Default on; a reboot restores it. |
| `ble loop` | `ble loop [small]` | BLE host self-test (2026-12-12): the whole stack (GAP, L2CAP, ATT/GATT client and server, Nordic UART Service, SMP legacy and Secure Connections pairing, bonds, HID over GATT, L2CAP credit-based channels, privacy) runs against itself through a virtual controller, no radio needed; 63 PASS/FAIL lines and a RESULT line. `small`: the controller reports 27-byte ACL buffers (as the real dongle), so larger PDUs are fragmented. Details: `BLE.md`. |
| `ble host` | `ble host [usb\|virt]` | State of the new BLE host: transport, own address, ACL buffer size and credits, packet counters, open connections (role, peer, MTU, encryption). `usb` / `virt` (re)initializes it on the USB dongle or the virtual controller. |
| `ble hscan` | `ble hscan [seconds]` | Active scan through the new host (1-30 s, default 5): address, type, connectable, name, `[NUS]` for Nordic UART advertisers. On the dongle the USB host controller is held for the whole scan (WiFi pauses). |
| `ble hconnect` | `ble hconnect <AA:BB:CC:DD:EE:FF> [public\|random]` | Connect as central, exchange MTU, discover every service, characteristic and notify descriptor, and list them. |
| `ble hpair` | `ble hpair [sc\|legacy]` | Pair the central link (Just Works): LE Secure Connections by default, `legacy` to force legacy pairing. Prints the result and whether the link is encrypted. |
| `ble hdisconnect` | `ble hdisconnect` | Drop the central link. |
| `ble bonds` | `ble bonds [load\|save\|forget\|persist on\|off]` | Bond keys (in memory; on the card when persisted, AEAD-encrypted under the device key in the critical config store, keys `ble_pk0-3` / `ble_ok0-3`). With `persist on` every new bond is saved automatically. Without a device key secrets are refused. |
| `ble service` | `ble service [on\|off]` | BLE peripheral service (own task, 2026-12-12): the board as a BLE **keyboard** (HID over GATT) plus the Nordic UART Service (echo). Advertises as "DhruvaOS" while nothing is connected, Just Works pairing, bonds kept with `ble bonds persist on`. `on`/`off` applies now and at the next boots (critical config `ble_service`, default off -- the dongle polling costs power; CAP_SYS). While on, `hadv`/`hscan`/`hconnect`/`hpair`/`loop`/`host usb` are refused. Holds the USB host controller (shared with WiFi) at most 20 ms per pass; best-effort priority, at most 30% CPU. |
| `ble type` | `ble type <text>` / `ble typeln <text>` | Type text on the connected, paired host through the BLE keyboard (US English layout: letters, digits, punctuation, space, Tab). `typeln` adds Enter. Needs `ble service on` and an encrypted connection; a 512-byte queue, up to 4 keystrokes per 4 ms pass. |
| `ble hadv` | `ble hadv [seconds] [display] [kbd]` | Interactive peripheral test session (blocks the console): advertise, serve GATT/NUS echo, log connections and pairing; `display` = authenticated pairing with a PIN announced before the phone asks; `kbd` = also the HID service (no typing -- use `ble service` + `ble type`). |
| `ble trace` | `ble trace [on\|off]` | Print every L2CAP frame in/out in hex (debugging; off by default). |
| `kernelupload net` | `kernelupload net [port]` | Default port 4433. Receive a signed kernel image over TLS into the inactive slot. Since 2026-12-11 a dropped connection keeps the bytes already written: the board listens again (up to 3 times, 90 s each) and a resume-capable uploader (header flag bit 1, the default in `test/kernel_upload_net.py`; `--no-resume` turns it off) is told `AT <offset>` and sends only the rest. The commit still re-reads the whole slot and checks the signed digest. Uploaders without the flag start from zero as before. |
| `kernelupload netresume` | `kernelupload netresume [on\|off]` | Off-switch for the resume above (no argument prints the setting). Off: a dropped connection ends the upload as before. Default on. |

Type anything unrecognized to see the full command list echoed back.

### Console output (2026-12-10)

Every task's console output is line-buffered in the kernel
(core/console.vani): a task's bytes collect in its own 248-byte buffer and
reach the UART as one whole line when the newline arrives, so lines from
different tasks never interleave mid-line. A partial line (a prompt,
progress dots) goes out 20 ms after its first byte; a line longer than 248
bytes goes out in 248-byte pieces. Boot code, exception reports and
interrupt-context prints write directly (they can sit between two task
lines, never inside one).

## 4. Memory model

- **`dhruva_alloc_bytes(n)`** is a bump allocator that **never
  frees**. This is deliberate, not a bug: every real allocation in
  this codebase is either a one-time boot-time scratch buffer or a
  persistent, reused-forever buffer for a function that's called
  repeatedly (see `feedback_dhruva_never_free_heap_pattern` in project
  memory, or just: if you're adding a new function that will be called
  more than once at runtime, give it a *persistent* scratch buffer —
  allocated once at boot — rather than calling `dhruva_alloc_bytes`
  inside the function body itself).
- **Exhaustion is a clean, loud, whole-system halt**, not silent
  corruption. `dhruva_alloc_bytes` prints a diagnostic (requested
  size, bytes used, capacity) and halts with interrupts disabled — a
  genuine stop, not just the calling task freezing. `heap_usage_self_
  test` (part of the boot self-test battery) is the real, permanent
  early-warning canary: it checks for at least 16KB of headroom after
  every self-test allocation has already happened, specifically so a
  future change that eats into that margin fails loudly at boot
  instead of manifesting as an unexplained runtime halt later.
- You can deliberately exercise the OOM-fatal path with `fault alloc
  <n>` (see §3) rather than only via the host-side test harness's
  synthetic constructions (`test/host_harness/`, which tests DharaFS
  and crypto logic under ASAN/UBSAN as an ordinary host process — see
  its own `README.md`).

## 5. Extending the kernel today

The kernel is split into layers under `kernel/` (`docs/ARCHITECTURE.md`):
`app/` (the shell, applications), `net/`, `wifi/`, `bt/`, `fs/`,
`services/`, `core/` (scheduler, IPC, clock), `drivers/`, `board/`,
`arch/`, and `hal/` (the contracts portable code uses to reach hardware).

- **A new shell command:** tutorial *Adding a shell command*
  (`tutorials/src/advanced/04_add_command.md`).
- **New tasks and applications:** tutorial *Your own tasks*
  (`advanced/07_tasks.md`), with `kernel/app/examples.vani` as the worked
  example: `task_spawn_usr`, message queues, event flags, DharaFS logging,
  `/config/startup`.
- **A network protocol of your own:** tutorial *Your own commands and
  protocols* (`advanced/06_commands_protocols.md`, `app/protodemo.vani`).
- **A new self-test:** a `fn your_thing_self_test() -> i64` reporting
  PASS/FAIL with `uart_puts`, called from the boot sequence under
  `boot_debug_enabled()` or from a command, plus a QEMU test in `test/`
  that checks its output.
- **A new MMIO register:** declare it once as a `#[mmio(size=N)]`-tagged
  top-level `const` with the others, so `vanic check` verifies it does not
  overlap an existing region; reach it from portable code only through a
  `hal/` contract (the build's layer gate fails otherwise).
- **Generic algorithms** (math, codecs, data structures) belong in a kosh
  package (`vani-*` repositories, vendored with `tools/vendor_sync.py`), not
  in the kernel: never edit `vendor/` directly.

Run `vanic check kernel/kernel_main.vani` and `python3 tools/layer_deps.py
--check` before a full build: they catch most mistakes in seconds.

## 6. Building and running

```sh
./build.sh                                   # produces build/dhruva.elf
python3 test/qemu_run.py build/dhruva.elf    # quick boot smoke test (no SD image)
python3 test/phase4_milestone.py build/dhruva.elf   # full live shell/network milestone, with a real SD image
python3 test/run_qemu_suite.py               # the whole QEMU regression suite, 3 tests at a time (~18 min)
python3 test/run_qemu_suite.py --quick       # smoke tier (~5 min) for the edit-build loop
```

Run the full suite before committing a kernel change; `--quick` is for
iterating. Each test uses its own temp directory and fixed host ports
(listed in `run_qemu_suite.py`): a new test must pick an unused port.

For interactive use:

```sh
qemu-system-arm -M raspi1ap -kernel build/dhruva.elf -serial stdio -display none \
    -drive file=<sd-image>,if=sd,format=raw,cache=writethrough
```

Regression battery (see `test/*.py`): `phase4_milestone.py` (live
milestone), `heap_stress.py` (reboot-loop heap growth detection),
`power_yank.py` (DharaFS crash-consistency sweep — also, incidentally,
the most sensitive detector this project has for a corrupted UART byte
stream, since it does a strict decode of the raw serial capture; see
`feedback_aapcs_callee_saved_registers_asm` in project memory for why
that matters). `test/host_harness/` (removed 2026-12-01; superseded by the DharaFS repo's vani host suites) ran DharaFS + crypto logic under
ASAN/UBSAN as an ordinary host process — see its own `README.md`.

## 7. See also

- `docs/DHARAFS_MANUAL.md` — the filesystem, in full.
- `docs/TODO.md` — the honest, currently-open backlog (task-creation
  API, real NIC/BLE/WiFi drivers, priority-inversion detection, and
  more), each item sized against what actually exists today.
- `docs/PORTING.md` — the Pi 4/5 port's current state.
- `docs/HARDWARE_IN_LOOP.md` — connecting and testing against a real
  Pi 1 Model B + SD card, on top of (not instead of) this project's
  QEMU-based regression battery.
