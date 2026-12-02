# DhruvaOS architecture: layers, hardware abstraction, configuration

Status: design, plus a migration in progress (started 2026-12-01).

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
Each contract also has a QEMU-testable default or stub for when the
feature is off. The first contracts follow from the existing code:

| Contract | Functions (draft) | First implementation |
|---|---|---|
| blockdev | `blockdev_read(lba, buf)`, `blockdev_write(lba, buf)`, `blockdev_count()` | bcm2835 SDHOST |
| netdev | `netdev_tx(frame, len)`, `netdev_rx(buf) -> len`, `netdev_mac(out)`, `netdev_link_up()` | RTL8188CU (via wifi), LAN9512 |
| wifi_radio | the current `wifi_radio_*` table (tx/rx/channel/connect report) | RTL8188CU |
| hci_transport | `hci_cmd_send`, `hci_evt_poll`, `hci_acl_send`, `hci_acl_poll` | USB HCI over DWC2 |
| console | `console_putc/puts`, RX queue | PL011 (+ UART TX queue) |
| timer | `timer_now_us()`, tick programming, one-shot hrtimer | BCM2835 system timer |
| irq | enable/disable/ack per line, dispatch hook | BCM2835 IC |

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
   `sdhost_read_block`.
3. **Kernel config.** Add `config/rpi1.conf`, generate
   `config_gen.vani`, and have build.sh pick drivers from the config.
4. **Move the assembly.** Move `boot/*.S` into `arch/armv6/` and
   `board/rpi1/`.
5. **Pi 4.** Rebase `kernel_main_rpi4.vani` onto the shared core, net and
   bt layers, keeping only its own arch, board and drivers.
