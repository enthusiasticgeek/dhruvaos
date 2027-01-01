# DhruvaOS architecture: layers, hardware abstraction, configuration

Status: steps 1-4 done (2026-12-02); the portable layers reach hardware
only through HAL contracts, enforced by the build. Step 5 (Pi 4) pending.

Goal: networking, WiFi, BLE, storage and the scheduler stop knowing which
board they run on, so a new board means writing drivers and a board file,
not editing protocol code. Performance and safety must not suffer.

## Principles

1. **Static binding first.** A hardware boundary is a set of plain vani
   functions with a fixed contract, for example `netdev_tx(frame, len)`.
   The build links exactly one implementation per boundary, chosen by the
   kernel config. Calls are direct and inlinable, with no function
   pointers or vtables on hot paths, so the abstraction is free at run
   time.
2. **Tables only where there is real multiplicity.** Runtime dispatch
   tables (the DHDL registry, the radio driver tables) exist only where
   several instances really coexist: several network interfaces, several
   USB class drivers. Calling an empty slot returns -1; it never jumps to
   0.
3. **Layers only depend downward.** Upper layers include the protocol
   layers, which call the HAL contracts. They never call a driver
   directly, never touch a register address, and never use a board
   constant.
4. **Configuration is compile time.** `config/<board>.conf` turns into a
   generated vani module of `const`s. A disabled feature is an `if` on a
   const, which LLVM folds away, so it costs nothing.
5. **The safety gates stay on everything.** WCET and stack budgets,
   bounds checks and the asm safety audit apply to every layer; moving
   code never relaxes them.

## Layers (top to bottom)

```
kernel/
  app/        shell, UI, self-tests, demo tasks
  services/   kernel update (kernelupload, kernelslot, stage0 OTA), crash log,
              critical config, DHDL
  net/        ARP, IPv4, ICMP, UDP, TCP, DHCP client and server, DNS, packet
              filter, TLS 1.3, SSH, MQTT, HTTP     -> uses hal/netdev
  wifi/       802.11 management, WPA2 (EAPOL, PTK/GTK), link, rekey -> uses hal/wifi_radio
  bt/         HCI host, L2CAP, ATT, GATT, SMP, GAP (central, peripheral) -> uses hal/hci_transport
  fs/         DharaFS glue (DharaFS itself is a separate package) -> uses hal/blockdev
  core/       scheduler (policy + run queues), tasks, sync (mutexes, critical
              sections, priority ceiling), timers (tick, hrtimer, tickless),
              allocator, runtime, panic, logging
  hal/        contracts only: blockdev, netdev, wifi_radio, hci_transport,
              console (UART), timer, irq, cpu (arch), dma, fb, gpio, power/clock
  drivers/    one directory per device family, implementing hal/ contracts:
              sd/bcm2835_sdhost, usb/dwc2 (+ hub, class drivers), net/lan9512,
              wifi/rtl8188cu, bt/hci_usb, uart/pl011, gpio/bcm2835, dma/bcm2835,
              fb/videocore, mbox/videocore
  board/rpi1/ peripheral base addresses, IRQ numbers, clock tree, memory map,
              board init order (which drivers, in what order)
  arch/armv6/ exception vectors, IRQ/FIQ/SWI entry, context switch core, MMU
              setup, CPU primitives (CPSR, cp15, barriers)
config/       rpi1.conf, rpi4.conf, ... -> build/config_gen.vani
```

Of these, only `arch/`, `board/` and `drivers/` are board-specific.

## HAL contracts

Each contract is one file under `kernel/hal/`, and documents for every
function:

- the signature;
- the context it may be called from (task, IRQ or FIQ);
- whether it may block, and its worst-case time;
- its stack budget;
- its error values.

A driver implements a contract under the contract's function names.

### How a contract is written and enforced

A contract file holds no code, only documentation and one line per name:

```
// contract: timer_now_us() -> u32
//   Free-running microsecond counter ... Any context, never blocks, O(1).
```

Boards and drivers implement the names, usually as `#[inline]` wrappers
over the chip-specific function (`timer_now_us()` is
`mmio_read_u32(TIMER_CLO)` on the Pi 1). Inlining makes the boundary free
at run time, and vanic's WCET model charges an `#[inline]` callee no call
overhead, so budgets don't grow either.

`tools/layer_deps.py --check` runs in every `build.sh` and fails the build
if:

- a portable layer (net, wifi, bt, fs, core, services, app, crypto) names
  anything defined in drivers/, board/ or arch/ that is not a contract
  name;
- a portable layer contains a raw peripheral address (0x20xxxxxx,
  0x7Exxxxxx, 0xFExxxxxx);
- a contract name has no implementation in drivers/board/arch;
- a contract line's signature differs from the implementation's.
- a portable layer declares an `extern "C" fn` (an asm symbol): such
  declarations live in `arch/<arch>/` or `board/<board>/`, and the names
  portable code uses are contract names.

`tools/gen_hal_contract.py` regenerates a contract's name list from what
the portable layers actually use of a driver directory, and refuses
chip-named entries (`dwc2_*`, `rtl*`, `lan9512_*`), so a generic name
must exist first. `--add NAME...` appends hand-chosen names with their
real signatures.

### The contracts (kernel/hal/)

| Contract | What it covers | Pi 1 implementation |
|---|---|---|
| timer | `timer_now_us`, `timer_tick_program`, one-shot `timer_oneshot_{init,arm,ack}`, `delay*` | board/rpi1 (system timer C1/C3) |
| platform | watchdog, real-HW detection, boot diagnostics, hardware RNG, OTP/serial, board shell commands, DHDL describe hooks | board/rpi1, drivers/videocore |
| cpu | barriers, WFI, halt, context-switch/IRQ statistics | arch/armv6 |
| sched_prims | scheduler primitives still in asm: sleep, mutex and priority-ceiling SWIs, current task, tick count, per-task state tables (priorities, deadlines, heartbeats, run ticks, SPN predictor), MMU domain helpers | arch/armv6 (context_switch.S, swi_entry.S, rt_prim.S) |
| console | UART TX queue, RX helpers, polled panic output, diagnostics | drivers/uart (PL011) |
| blockdev | `blockdev_{read,write}[_once]`, batch, optional USB storage | drivers/sd (SDHOST), drivers/usb (MSD) |
| usb | host-stack calls class code needs: bulk/interrupt transfers, HCI command/event/ACL, hub, HID queue, WiFi RX queue, controller lock `USB_HC_MUTEX_ID` | drivers/usb (DWC2) |
| netdev | `usbnet_present/tx/rx` for wired adapters | drivers/net/usbnet.vani (CDC-ECM, LAN9512) |
| wifi_radio | `wifi_radio_bind` (fills the frame tx/rx table) plus key install, BSSID, preamble, power-off, diagnostics | drivers/wifi (RTL8188CU) |
| display | `display_mode_{open,get,release}`, GPIO | drivers/fb (VideoCore mailbox) |
| audio | output `audio_out_*` (ring topped up by the caller); input `audio_in_*` (a mono capture ring drained with copy-out reads, overruns counted); see docs/MEDIA_HAL_DESIGN.md | drivers/audio/bcm2835_pwm.vani (3.5 mm jack), drivers/audio/bcm2835_pcm.vani (I2S microphone, P5 header); both on drivers/dma/dmaeng.vani channel claims |
| power | CPU frequency governor, throttle status | drivers/videocore |
| memory | data-cache policy and device-shared memory: the board's cacheable RAM, never-cached persistent RAM and DMA pool (`MEM_*`), `mem_cache_policy_apply`, `mem_dcache_{on,set}`, streaming `dma_sync_for_{device,cpu}`; `dma_alloc_coherent` (core) allocates from the pool | board/rpi1/memory_map.vani (ranges), arch/armv6/cache_policy.vani (descriptors, enable) |
| storage | the raw block layout of the boot medium: `SDL_<REGION>_BASE` / `_BLOCKS` for every DharaFS metadata region, the kernel slots, stage0-OTA table, critical config, WiFi firmware, diagnostics; `SDL_FIRST_PARTITION_BASE` | board/rpi1/storage_layout.vani |

The BLE host binds its HCI transport the same way WiFi binds its radio
(`ble_radio_set_send_cmd_fn(usb_bt_hci_command)`), so `bt/` has no USB
knowledge.

A new board provides: `config/<board>.conf`, `kernel/board/<board>/`
(`modules.vani` listing its drivers, the timer/platform implementations,
`shell_cmds.vani`, `storage_layout.vani`, `memory_map.vani`), and a driver for each contract
it needs. With `layer_deps --check` and `storage_layout_check` passing,
nothing above the HAL needs editing.

Storage layout (2026-12-04): block numbers on the boot medium are board
facts, so they live only in `board/<board>/storage_layout.vani`; DharaFS
and the update service use the `SDL_*` names. `tools/storage_layout_check.py`
(a build gate) rejects overlapping regions, regions past the first
partition, a name missing from `hal/storage.vani`, and any PC card tool,
stage0 or asm literal that disagrees with the board file. It was added
after two silent collisions: block 9840 shared by the stage0-OTA table and
the SD wedge checkpoint, and the SD multi-block self-test writing into the
tail of kernel slot B. Endianness is a config key too
(`CONFIG_CPU_LITTLE_ENDIAN`); portable code that wants a word-wide fast
path checks it (or, in the DharaFS package, probes the CPU once).

Data cache (2026-12-04): which RAM may be cached is a board fact
(`board/<board>/memory_map.vani`: `MEM_CACHED_*`, never-cached
`MEM_PERSIST_*` for RAM read back after a reset, and the `MEM_DMA_POOL_*`
device-shared pool); how is the architecture's
(`arch/armv6/cache_policy.vani` turns Normal non-cacheable descriptors in
the cached range into write-back, at 1 MB granularity or 4 KB where a
coarse table exists, never-cached wins in a shared unit, then sets
SCTLR.C). It runs first in `kernel_main`, before any DMA or mailbox use.
Device sharing follows Linux: memory a device owns comes from
`dma_alloc_coherent()` (never cached: USB host DMA scratch and RX ring, the
HID poller's buffers, DMA-UART control block, the GPU mailbox bounce
buffer that every property call goes through); a cached buffer handed to a
device for one transfer uses `dma_sync_for_device` / `dma_sync_for_cpu`.
Page-table writers clean the descriptor's cache line (the walker reads
RAM). `CONFIG_DCACHE=n` keeps everything uncached; `cachectl data on|off`
switches at run time.

## Kernel configuration

`config/<board>.conf` -> `tools/genconfig.py` -> `kernel/config/config_gen.vani`
(generated, gitignored; `build.sh CONFIG=config/<file>.conf`, default
`config/rpi1.conf`). genconfig knows every key and its default, rejects
unknown keys and unmet dependencies, and checks values:

| Key | Default | Effect when `n` |
|---|---|---|
| CONFIG_WIFI | y (needs NET) | `wifi` shell command reports "not in this kernel build"; the WiFi RX task sleeps |
| CONFIG_BLE | y | `ble` command off |
| CONFIG_UI | y | `ui` command off; the UI task sleeps |
| CONFIG_SSH | y (needs NET) | `sshd` command off |
| CONFIG_TLS | y (needs NET) | `tlsd` and `kernelupload net` off (serial upload stays) |
| CONFIG_NET, CONFIG_DHARAFS | y | not switchable yet: the update path and persistent config need them |
| CONFIG_TICK_HZ | 1000 | scheduler tick rate (`SCHED_TICK_US` is derived from it); 100..1000, dividing 1000000 |
| CONFIG_TICKLESS | y | idle tick skipping allowed at boot |

Gates are `if CONFIG_X == 0 { ... }` on compile-time consts, which LLVM
folds, so an enabled feature costs nothing. Tasks keep their fixed IDs
and stack domains either way (a disabled feature's task just sleeps).
`config/rpi1-minimal.conf` (no WiFi, BLE, UI or SSH) is built and booted
by `test/qemu_config_minimal_test.py`.

## Migration plan (each step behaviour-preserving and verified)

Verification for every mechanical step:

- **LLVM IR, function by function:** each function's IR must be identical
  before and after, compared as a set so order doesn't matter
  (`tools/ir_equiv.py`).
- **Tests:** all 14 QEMU suites.
- **Hardware:** board deployment for steps that touch drivers.

1. **Split the monolith.** `kernel/kernel_main.vani` (68k lines) moves into
   the directories above, function by function
   (`tools/split_kernel.py`, a name-to-file map), with no behaviour
   change. Protocol layers go first (net, bt, crypto glue), then
   services, drivers, board, app.
2. **Introduce the HAL contracts.** Make every cross-layer call go through
   a contract name. Example: DharaFS calls `blockdev_read`, not
   `sdhost_read_block`. Done 2026-12-02: 723 portable->hardware references
   to 0, gated by `layer_deps.py --check`; the 82 asm `extern`
   declarations core/app carried moved to arch/armv6 the same day
   (`hal/sched_prims`). Moving the scheduler's state tables from asm into
   portable vani would shrink that contract and is the main remaining
   porting cost.
3. **Kernel config.** Add `config/rpi1.conf`, generate
   `config_gen.vani`, and have build.sh pick drivers from the config.
   Done, with feature gates (see Kernel configuration).
4. **Move the assembly.** Move `boot/*.S` into `arch/armv6/` and
   `board/rpi1/`.
5. **Pi 4.** Rebase `kernel_main_rpi4.vani` onto the shared core, net and
   bt layers, keeping only its own arch, board and drivers.

## Security model (2026-12-04)

DhruvaOS is a single-image RTOS: everything is compiled in, so the threats
are the network, whoever reaches a console, someone holding the SD card, and
one buggy component damaging the rest -- not untrusted local programs.

| Layer | What is enforced | Where |
|---|---|---|
| Boot / update | A slot is confirmed only after 90 s of healthy multitasking (a crash before that is a failed attempt; stage0 falls back after 3). Uploads need Ed25519 + (once `kernelsig setslh`) SLH-DSA-SHA2-128s signatures (FIPS 205, post-quantum, hybrid); images below the board's minimum security version are refused (`kernel/SECURITY_VERSION`, identity block at image byte 0x40). | services/update.vani, vendor/slhdsa |
| Keys at rest | Secrets (critconfig, DharaFS media blocks, SSH host key) derive from the OTP device key; nothing is newly encrypted under the legacy source-constant key. Media encryption on by default once a device key exists. | services/update.vani devkey_ensure, services/critconfig.vani |
| Network | Inbound default DENY (stateful: established TCP, SYN to a listener (rate-limited), DHCP/DNS replies, ICMP replies, rate-limited echo); fragments dropped. TLS 1.3 X25519MLKEM768; SSH mlkem768x25519-sha256, strict KEX; publickey, plus the password for any user that has one (root always: key AND password). | net/filter.vani, net/tlsd.vani, net/sshd.vani |
| Identity | Per-task credentials (uid, gid, supplementary groups) and capabilities (UPDATE, KEYS, NET_ADMIN, SYS, FS_ADMIN, AUDIT) instead of all-powerful root; `su` needs the target's password unless the caller is root, `exit` returns. Named users (`useradd/userdel/users`). Console login (`CONFIG_CONSOLE_LOGIN`, on for rpi1): terminals tty0 (UART) and tty1 (HDMI keyboard) each have their own login, identity, idle timeout and output; ssh0 is the SSH session; `who` lists them. No default password: on first boot the console accepts only `passwd root <password>`. Typed passwords are never echoed (console, keyboard, SSH). | core/cred.vani, app/shell.vani |
| Memory | Page tables and IRQ/FIQ/Abort stacks: no access from task (user-mode) code; credential tables: read-only (written via SWI #13). W^X as before. | arch/armv6/cache_policy.vani mem_protect_apply |
| Time | Per-task CPU budgets: over budget = demoted to the idle band until the period ends (sshd 60 %, UI 40 % by default). | core/sched_pick.vani |
| Audit | Logins, failures, lockouts, key/password/credential changes, firewall drops (summarised), update refusals, slot changes, capability denials -> /logs/security-*.log (`seclog`). | services/seclog.vani |

Remote recovery paths are kept on purpose: the host tools (test/realhw_probe.py,
test/kernel_upload.py) log in with the root password kept on the PC
(~/.config/dhruva/console_root_pw), `kernelupload net` from the console always
gets the network (an SSH session hands it over), and each protection has a
console switch (`fw default allow`, `memprot off`, `cachectl data off`,
`kernelsig clearslh`, `kernelslot allowdowngrade`, `budget <task> off`).

Known limits: stage0 itself is not signature-checked (the Pi 1 boot ROM
cannot verify stage0, and a stage0 that refuses to boot cannot be recovered
remotely); the UART `kernelupload` path checks Ed25519 only; sshd does not
re-key (it disconnects; OpenSSH re-keys only after ~1 GB); identities
limit what a *session* may do (no untrusted code is loaded, and in-kernel
code could call the credential SWI directly); whoever holds the SD card
can rewrite it on a PC (stage0 has no input path of its own; the card's
secrets stay encrypted under the OTP device key).
