# USB host and networking: architecture revision (2026-12-18)

Goal (user, 2026-12-18): Bluetooth, WiFi and wired LAN work independently,
and networking is seamless across them. Today they are coupled through the
USB host controller, and the network stack assumes one active link.

## 1. What the board showed (measured, 2026-12-18)

| Symptom | Cause |
|---|---|
| USB host mutex held 21.5 s by one task | `wifi join` holds it for the whole scan + association + DHCP |
| The BT task slept holding the USB mutex 148x | BT host code (`btc_lock`) holds it around whole operations, pump loops and their sleeps included |
| With WiFi down, the A2DP sink stalled ~40 s of a 2 min stream | the wired-LAN fallback polls synchronously under the same mutex; BT transmit waits behind it |
| A2DP sink lost 24% (12.6% after read chaining) | BT reads competed with the tick, the 64-slot ring (~70 ms) filled whenever the BT task was held off |
| Every network service polls frames itself; bulk receivers need the device to themselves (owner token) | receive is pull-based on one interface; the endpoint demultiplexer queues only what others pull |
| One "active link": WiFi when up, else wired | `netif_*` routes everything to a single device |

## 2. Today's structure

```
 tasks (sshd, tlsd, task_e/DHCP, shell, BT service, ...)
   |  each: lock USB_HC_MUTEX -> synchronous transfer on channel 0 -> unlock
   |  (long holds: joins, scans, polls with NAK budgets, whole BT operations)
 DWC2 channel 0: control + bulk OUT + polled IN (wired LAN, WiFi control)
 DWC2 channel 1: WiFi bulk IN ring (interrupt-driven, zero-copy)       <- good
 DWC2 channel 2: split poller -- HID + BT events/ACL (interrupt-driven) <- good
 channels 3-7: unused
 netif: one link (WiFi if up, else wired), frames pulled by whoever polls
```

Channels 1 and 2 already show the right model: a transfer is always
pending, the interrupt moves completions into a ring and re-arms, nobody
waits and nobody holds a lock. Everything on channel 0 is the old model.

## 3. Target

### 3.1 USB core: asynchronous transfers, one owner of the controller

- **Transfer requests (URBs).** A class driver submits `(device, endpoint,
  direction, buffer, length)` and gets a completion (a ring slot, or a wake
  of the waiting task). The core owns all eight DWC2 host channels and
  assigns them per transfer; it handles split transactions through the
  hub's TT centrally (non-periodic vs periodic, CSPLIT retry rules), so no
  class driver touches channel registers.
- **Standing IN transfers** for every streaming endpoint -- WiFi bulk IN,
  wired-LAN bulk IN, BT events and ACL, HID -- each re-armed from the
  interrupt into its own zero-copy ring (the channel 1/2 code generalised).
- **Control and bulk OUT** are queued per device and started from the
  interrupt when a channel is free; the submitting task sleeps until its
  completion (bounded, with a timeout). No task ever holds the controller
  while it sleeps.
- **The USB host mutex goes away.** What remains are short critical
  sections on the channel scheduler (bounded, WCET-gated like the poller).
- **Per-device recovery** (reset, re-enumeration, the BT dongle's stuck
  state) is a core operation on one device; it never stops the others.

### 3.2 Class drivers: event-driven

- **WiFi (RTL8188CU):** register reads/writes become queued control
  transfers; scan / join / 4-way handshake run as a state machine in the
  WiFi task, each step a few short transfers -- other devices keep
  running in between.
- **Wired LAN (LAN9512 / CDC-ECM):** a standing bulk-IN ring (like WiFi's)
  and a TX queue, instead of synchronous polls with NAK budgets.
- **Bluetooth (BCM20702):** RX already is a standing transfer; HCI commands
  and ACL OUT become queued transfers; the BT host stops wrapping its
  operations in any USB lock.

### 3.3 Network: several interfaces at once

- **Interfaces** `lo`, `eth0`, `wlan0` (later `bnep0` for Bluetooth PAN),
  each with its own RX ring, TX queue, MAC, ARP cache, DHCP lease and link
  state, all up at the same time.
- **One network task** drains every interface's ring, runs ARP/IP/ICMP and
  delivers to endpoints (sockets). Services never touch a device: they wait
  on their endpoint. The owner token and the "demos poll every frame"
  pattern go away; tcpsink, tlsd (kernelupload) and sshd become endpoint
  users with per-connection receive queues sized for bulk TCP.
- **Routing:** a small table -- connected subnets per interface, default
  routes with metrics (wired preferred when its link is up, WiFi otherwise)
  and failover on link loss. "Seamless" means: services listen on every
  interface, new connections use the best route, a link going down moves
  the default route within a second, and the board stays reachable on the
  remaining link. (An established TCP connection is tied to its addresses;
  it survives only if its interface stays up -- true of any IPv4 host
  without multipath TCP.)
- **Bluetooth as a network link:** BT PAN (BNEP over the classic link the
  A2DP work already brings up) is the IPv4 option; BLE IPSP needs IPv6
  (deferred, docs/TODO.md). Planned after the stages below.

## 4. Stages (each: QEMU suite green, WCET and stack gates green, deployed to
the inactive slot with the old path selectable, real-board checks while the
user is at the board -- the remote-update path must keep working throughout)

1. **USB core scheduler + Bluetooth on it.** Channel allocator over channels
   1-7, standing IN transfers generalised from the rxq/hidq code, queued
   control and bulk OUT with task wake-up; the BT dongle moves first (its
   RX already works this way). BT host drops `btc_lock`. Check: A2DP sink
   loss with WiFi and wired LAN busy; `tasks` shows no USB hold > a few ms
   from BT.
2. **WiFi on the core.** Control transfers queued; join/scan as a state
   machine. Check: `wifi join` while BT streams -- no BT stall; upload rate
   and the deploy path unchanged.
3. **Wired LAN on the core.** Standing bulk-IN ring + TX queue. Check:
   WiFi down -> wired keeps the board reachable, BT unaffected.
4. **Multi-interface network stack.** Per-interface state, network task,
   routing table with failover, per-interface DHCP. Check: pull the
   Ethernet cable / drop WiFi while SSH and BT audio run.
5. **Retire the USB host mutex and the network owner token**; bulk TCP via
   endpoint queues. Check: kernelupload while sshd and BT audio run.
6. **Bluetooth PAN** (BNEP) as a third IPv4 interface.

Stages 1-3 remove the coupling the user saw; stage 4 makes networking
seamless; 5 removes the last global locks; 6 adds Bluetooth networking.

## 5. Findings while doing stage 2a (2026-12-18/19)

Stage 2a (WiFi join without holding the USB host mutex across the whole
join) landed in 8e76739. The A2DP sink lost 3.1% of packets during a
mid-stream `wifi join` (9.7% before); on 12-19, 0.4% (22 of 5182). Four
couplings turned up on the way, each fixed in the same commit:

- **The shell runs commands under the FS lock plus a priority ceiling**
  (`dhruva_prio_lock(2)`), except the commands in `shell_cmd_fs_free`. A
  long `wifi join` therefore held DharaFS and outranked best-effort tasks
  for its whole duration. Network commands that wait must be FS-free.
- **The automatic re-join ran in the shell task's idle branch** and froze
  the console for the join. It runs in task_wrx now (`wifi_aj_due_get`),
  and therefore the join must never wait for DHCP: the replies are drained
  by task_wrx itself. Only the shell's `wifi join` waits, to report.
- **A stale `leased_ip` after a re-join let sshd take the network**
  (`netif_fg_session` while the link is up and the address is nonzero),
  pausing the DHCP client, which then stayed in SELECTING.
  `dhcp_client_start` clears the lease; sshd requires a nonzero lease.
- **task_e deadlocked on its own USB mutex** (`task_wrx_drain` re-locked it
  inside task_e's locked section) and `reboot` then hung in the radio
  power-off on the same mutex. Owner-checked `usb_hc_hold` /
  `usb_hc_release`, and a bounded wait in the power-off.

The deadlock also showed that the watchdog was fed by the timer interrupt
unconditionally. It is now fed only while the priority-0 supervisor
(core/health.vani) runs and finds no deadlock cycle, no task runnable
without progress for 120 s, no lock wait over 10 min. Verified on the
board 12-19: `fault deadlock` -> hardware reset -> the reason printed at
the next boot.

### What the remaining 0.4% loss is (measurement in progress)

The audio ring never overflowed (overflows 0), so packets were gone before
reaching the board: the dongle's buffer filled while the host was not
reading it (the phone then flushes stale audio), or the radio lost them.
`ring-full=4` shows the host's Bluetooth ring filled four times. Candidate:
the BLE/audio task (slot 14) runs at the same priority as task_wrx and the
shell with a 30%-per-second CPU cap; past the cap it drops to the idle
band. `bt gaps` (12-19) logs, per gap, the longest packet interval nearby,
the ring-full count, the USB lock owner, the task's budget demotions and
whether a join was running; `prio <task> <0-3>` allows an A/B run at a
higher priority. The fix follows the data: a real-time class for the audio
path (reserved CPU while streaming), the join receive moved onto the rxq
(stage 2b), or -- if gaps line up with scan bursts and nothing else -- radio
coexistence.

Prerequisite fixed on the way: `dhruva_prio_unlock(base)` took the base
priority from its caller, and 30 call sites passed a constant (mostly 3);
raising a task's priority was silently undone by its first ceiling unlock.
Unlock now restores the task's own `base_prio_table` entry.
