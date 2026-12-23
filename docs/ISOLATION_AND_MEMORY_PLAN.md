# Isolation and memory expansion plan (2026-12-05)

Goal: services that do not depend on each other cannot see or disturb each
other's memory, network traffic, storage or devices -- while staying fast
(no copies or context switches on hot paths that do not need them), safe
(bounded, WCET-checked, fail-closed) and reliable for years of uptime. And
leave room in heap, stacks and DMA memory for the next large subsystems:
the full BLE stack, SCP, and USB mass storage. (The MIPI CSI-2 camera is
out of scope on Pi 1B since 2026-12-18; see 4.2.)

Related: PORTABILITY_AUDIT.md (step 3 = the isolation contract),
RAM_MAP.md (the current map), BLE.md, TIME_AND_PROFILING.md.

## 1. Where we are

Memory (Pi 1B, 448 MB of ARM RAM: 0x00000000-0x1BFFFFFF):

| What | Size | Use today | Headroom |
|---|---|---|---|
| Kernel code + rodata | 3 MB window | 2.2 MB | ~0.8 MB |
| Kernel heap (`RT_HEAP_BYTES`, never-free bump) | 768 KB, inside the 1 MB .bss section (32 MB own region since 2026-12-06) | ~410 KB at boot (soak) | was the binding limit |
| Task stack domains | 15 x 1 MB | 4-20 KB stacks | large |
| DMA pool (never cached) | 1 MB | USB, HID, mailbox | ~0.5 MB |
| Everything above 0x01A00000 | **~422 MB** | **unused** | -- |

So capacity is not the problem; layout is. The heap is boxed into the same
1 MB section as `.data`/`.bss` and the boot stacks, and the linker ASSERT at
0x00600000 stops it from growing.

Isolation already in place (protection stage 1, 2026-12-04):
- W^X.
- Per-task DACR domains for task stacks.
- Guard pages.
- `uaccess_ok` on the user-pointer supervisor calls.
- Read-only credentials.
- Privilege lockdown (only the shell and sshd may raise).
- Code CRC.
- Decoded faults and the `incident` report.

Not isolated yet:
- **Network receive.** One "network owner" task at a time pulls raw frames
  from the interface, and any frame it does not want is dropped. A
  background NTP sync, a DNS lookup or a shell `ping` therefore swallows
  frames meant for sshd (the intermittent "SSH timed out during banner
  exchange", 2026-12-05).
- **Heap.** One shared bump heap. Any kernel subsystem can corrupt any
  other's allocations, and none has a budget.
- **Devices.** Mailbox, OTP, power and watchdog registers are reachable
  from any privileged code (stage 2).
- **Storage.** The per-file permission model exists, but every kernel
  subsystem holds the same DharaFS handle.

## 2. Network isolation: kernel demultiplexing instead of an owner token

**Step 1 done 2026-12-06** (kernel/net/endpoint.vani):
- Every `netif_recv_frame` goes through `netep_recv`. A frame for another
  task's endpoint is queued for it (8 frames per endpoint, drops counted)
  instead of being dropped. Unclaimed frames go to the caller, as before.
- Endpoints: sshd TCP 22 while listening; NTP UDP 50123 and DNS UDP 50053
  for each exchange; `ping` its ICMP echo id. A task's "current" endpoint
  decides which of its own frames it takes directly, so a `ping` inside an
  SSH session leaves the session's segments queued.
- ping, nslookup and NTP no longer take the owner token: sshd keeps
  listening and sessions stay up while they run. `ping`/`nslookup` work
  inside an SSH session. Exclusive users (kernelupload net, tlsd, tcpsink)
  still take the token, and an idle or active sshd hands over gracefully.
- ARP replies are cached in the receive funnel whichever task pulls them,
  only for addresses with a request outstanding (no unsolicited entries).
- DNS, ping and ARP resolution take USB_HC_MUTEX_ID per step and sleep
  between polls (they held it across up to 1.3 s of busy wait). DNS waits
  3 s with two resends; ping resolves via the next hop.
- `netstat` lists the endpoints with queued/delivered/dropped counts.

Still open (later steps): wake-ups instead of polling, RST / ICMP
port-unreachable for unclaimed frames, send-side ownership checks, and
moving the remaining private receive loops (DHCP, TLS, tcpsink) onto
endpoints so the owner token can go entirely.

Replace "one task owns the NIC and reads raw frames" with the model every
production stack uses (Linux sockets, Zephyr net_context, lwIP PCBs):

1. **One receive path.** A single receive pump (task_wrx on WiFi; the same
   on USB Ethernet) is the only code that calls `netif_recv_frame`. It
   checks each frame once (lengths, checksums, firewall) and handles
   ARP, ICMP echo and DHCP itself.
2. **Endpoints.** A task registers `(protocol, local port[, remote
   address])` and gets an endpoint id. The kernel records which task owns
   each endpoint. (Correction 2026-12-06: every task, network stack
   included, runs in ARM user mode, so a `.kpriv` table would fault the
   stack itself. Step 1 keeps the table with the rest of the network state
   and enforces ownership on the receive path, which stops accidental
   cross-delivery; making it unforgeable by a hostile task needs the stack
   behind supervisor calls -- stage 3.) Each endpoint has a bounded receive queue: a fixed number of
   frame slots from a per-endpoint quota, never more than its share.
3. **Delivery.** A frame goes only to the endpoint that matches it. A full
   queue drops that endpoint's frame and counts it; other endpoints are
   unaffected. A TCP frame with no matching endpoint gets an RST. UDP gets
   an ICMP port-unreachable, rate-limited.
4. **Wake-ups, not polling.** A delivery wakes the owning task, which
   matches the event-driven direction (no 2 ms poll loops like
   `ntp_exchange` has today).
5. **Sending** checks that the calling task owns the endpoint and that the
   source port matches it.
6. **What it replaces:** `netif_owner_*`, `netif_fg_session_set`, the
   `wanted` handover, and every private `netif_recv_frame` loop (about 25
   call sites in dns, ntp, tls, ssh, dhcp, tcp, udp and shell). Self-tests
   that inject frames keep a test-only path.

The result: NTP, DNS, sshd, TLS, ping and a future BLE IP bridge run at
the same time, and none can read or eat another's traffic. Cost: one
table lookup per frame (at most 16 endpoints, linear scan with WCET
attribute). No extra copy: the frame slot moves to the queue.

## 3. Memory isolation and room to grow

### 3.1 Move the heap out of .bss (first, small, unblocks everything)

**Done 2026-12-05:** `MEM_HEAP_BASE` 0x01B00000, `CONFIG_HEAP_MB` (32 on
rpi1, 1 by default), guard sections either side, guard pages anywhere in
the heap through on-demand section splitting. Done ahead of the network
demultiplexing, because its per-endpoint queues need the memory.

- New board map entry: `MEM_HEAP_BASE`/`MEM_HEAP_END`, for example
  0x01A00000-0x039FFFFF (32 MB), write-back cached, never executable, with
  a guard page at each end. `RT_HEAP_BYTES` comes from config
  (`CONFIG_HEAP_MB`), checked against the board map at build time like
  `storage_layout`.
- The 768 KB in .bss is freed for its real purpose (.data/.bss growth).

### 3.2 Per-subsystem arenas with budgets

Each large subsystem gets its own arena (a sub-range of the heap region)
with a configured budget:

| Subsystem | Arena | Notes |
|---|---|---|
| core (scheduler, fs, console) | `CONFIG_ARENA_CORE_KB` | |
| net (TCP/IP, TLS, SSH, SCP) | `CONFIG_ARENA_NET_KB` | |
| ble | `CONFIG_ARENA_BLE_KB` | |
| usb (incl. mass storage) | `CONFIG_ARENA_USB_KB` | |
| camera (not on Pi 1B; see 4.2) | `CONFIG_ARENA_CAM_KB` | |

- An allocation is charged to its arena. Running past the budget fails
  that subsystem (it reports, then retries or degrades). It never takes
  memory from the others.
- `heap` and `profile` show usage and high-water mark per arena, with
  timestamps (extends TIME_AND_PROFILING.md).
- Arenas start on 1 MB section boundaries, so stage 2 can give each arena
  its own MMU domain. A wild pointer in BLE code then faults instead of
  corrupting TCP state.
- The never-free rule stays for boot-time structures. Each arena gets a
  fixed-size block pool for things that come and go (SCP transfers, BLE
  connections, USB requests), so a pool and its leaks stay bounded per
  subsystem.

### 3.3 Stacks

- Task stacks already live in per-task 1 MB domains with guard pages.
  Stack size becomes a per-task spawn argument, checked against the
  domain size, instead of the fixed 4 KB.
- The stack-depth gate (`task_stack_depth_check.py`) keeps checking
  every task's worst case at build time.
- With more than 15 tasks, the domain-per-task scheme runs out of DACR
  domains. This is the PORTABILITY_AUDIT step 3 change: per-task page
  tables with ASIDs, with domains reused for device groups. **Done
  2026-12-07** (`arch/armv6/pagetables.vani`): all 64 slots isolated;
  reusing domains for device groups is still open.

### 3.4 DMA memory

- The DMA pool grows from 1 MB to a configured size and becomes a small
  allocator with alignment, instead of fixed carve-outs.
- Large camera frame buffers would come from a separate, physically
  contiguous, never-cached region (see 4.2; not on Pi 1B).

## 4. Budgets for the planned subsystems

Rough sizes so the map can be reserved now; each line gets re-measured
when the subsystem is built.

### 4.1 Full BLE stack (BLE.md phases)

- HCI transport over the USB dongle.
- L2CAP, ATT, GATT client and server, SMP with LE Secure Connections
  pairing, and storage for bonding keys.
- Arena about 256 KB (32 connections' worth of L2CAP buffers plus the
  GATT database). Bonding keys go in DharaFS under /config/ble, encrypted.
- Its own task(s), and HCI event and ACL queues following the endpoint
  model in section 2.

### 4.2 MIPI CSI-2 camera -- OUT OF SCOPE on Pi 1B (2026-12-18)

Removed from the initial Pi 1B implementation; it comes back into scope
only with a hardware upgrade (Pi 4/5 class). Why:

- The image signal processor (debayer, white balance, denoise) sits in
  the closed VideoCore firmware. We would get raw Bayer frames and do all
  the processing on the 700 MHz ARM1176 (seconds per 5 MP frame).
- Sensor power, clock and LED pins and the receiver's power domain are
  normally the GPU firmware's job on Pi 1B -- bring-up we would have to
  reverse-engineer, with no QEMU model of the receiver to test against.
- The 32 MB never-cached frame pool it needed is better left free.

The design notes stay for the upgrade: the receiver (unicam) DMAs only
into its own contiguous, never-cached frame pool (`MEM_CAM_POOL_*`, at
least 3 frame buffers; one 5 MP RAW10 frame is about 6.3 MB, 1080p YUV420
about 3 MB), and nothing else is mapped writable for it; the camera arena
holds only control state (about 64 KB).

(The 640x480 MJPEG-over-WiFi stream via a USB camera is dropped outright:
see docs/TODO.md, 2026-12-18.)

### 4.3 SCP

- Runs over the existing SSH session channel (an scp-compatible sink and
  source).
- Streams in 32 KB windows into DharaFS. No whole-file buffering, so
  memory stays flat whatever the file size.
- Net arena: about 64 KB per transfer, with at most 2 transfers at once.
- File writes go through the caller's credentials, so DharaFS permissions
  apply as for the shell.

### 4.4 USB mass storage

- The Pi 1B's USB port sits behind the LAN9512 hub, so the board can only
  be a USB host. This means host-side mass storage: Bulk-Only Transport
  and the SCSI transparent command set, to read and write USB sticks.
- Transfer buffers come from the DMA pool, 64 KB each with two of them.
  The usb arena holds about 32 KB.
- Mounted media are reached through a block-device contract
  (hal/block.vani). DharaFS or a FAT reader then sits on top without
  knowing about USB.
- A stick that is pulled out must fail its in-flight I/O cleanly (the SD
  reader quirks taught us that).

### 4.5 Proposed map after this plan (Pi 1B)

| Range | Use |
|---|---|
| 0x00000000-0x019FFFFF | unchanged (code, .data/.bss, fs index, task domains, DMA pool) |
| 0x01A00000-0x039FFFFF | kernel heap, 32 MB, split into per-subsystem arenas |
| 0x03A00000-0x03BFFFFF | DMA pool v2 (2 MB) |
| 0x04000000-0x1BFFFFFF | free (~384 MB), reserved for per-task user memory (stage 3); the 32 MB camera frame pool once planned at 0x04000000 is not reserved on Pi 1B (4.2) |

All of it lives in `kernel/board/rpi1/memory_map.vani` (board facts in one
place, per the hardware-agnostic policy). Portable code only sees the
`hal/memory.vani` contract (`arena_alloc`, `dma_alloc_coherent`,
`frame_pool_alloc`).

## 5. Other isolation (protection stages 2-3)

| Resource | Isolation |
|---|---|
| Devices | Mailbox, OTP, power, watchdog and GPIO banks are grouped into DACR domains. Only their driver task, or a supervisor call, opens a domain. |
| Storage | A per-subsystem DharaFS mount view: SCP sees /home and /tmp; BLE sees /config/ble; nothing outside its view is reachable. |
| Tasks (stage 3 compartments) | User-mode tasks get their own page tables (ASIDs). They reach kernel services only through the supervisor-call table, with `uaccess_ok` on every pointer. |
| Diagnosis | Every refusal (endpoint send denied, arena budget hit, domain fault) is recorded with task, time and address in seclog and `incident`, so each event has a timestamped record for later diagnosis. |

## 6. Order

1. **Network demultiplexing (section 2).** Fixes a live bug (NTP or DNS
   eating sshd frames) and removes the owner token.
2. **Heap out of .bss (3.1)**, plus per-arena accounting in `heap` and
   `profile` (3.2, accounting only at first).
3. **Arena budgets enforced (3.2)**, and the DMA pool allocator (3.4).
4. **PORTABILITY_AUDIT step 3:** per-task page tables and ASIDs, with
   domains reused for device groups (stage 2).
5. **Then the subsystems**, each into its own arena: SCP (smallest), USB
   mass storage (needs hal/block), then the BLE full stack. (CSI-2 camera:
   not on Pi 1B, 4.2.)

Each step: QEMU suite green, stack and WCET gates green, then deploy to
the inactive slot with a console off-switch where it changes behaviour.
