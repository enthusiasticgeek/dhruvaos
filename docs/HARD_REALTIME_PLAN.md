# Hard real-time plan (2026-12-06)

Goal: every path a real-time task can wait on has a bound that does not
grow with the number of tasks, files, frames or bytes in flight, and that
bound is checked at build time (`#[wcet]`, `#[bounded_stack]`) or measured
and reported at run time (`tasks`, `latency show`). No swap: a page fault
to SD would put milliseconds of flash I/O into a real-time path (see
"Memory" below for what replaces it).

Related: SCHEDULER_V2_DESIGN.md, ISOLATION_AND_MEMORY_PLAN.md,
RTOS_GAP_ANALYSIS.md, TIME_AND_PROFILING.md.

## Where the time goes today

| Path | Cost today | Problem |
|---|---|---|
| Tick: picker | one sweep of all task slots (64) | grows with slots; 76000-cycle WCET at 64 |
| Tick: aging | every ready task's wait counter, every tick | O(slots) per tick for a feature that only lifts idle |
| Tick: tickless idle | scans all sleepers | O(slots) |
| Tick: budget expiry | scans all slots while any task is demoted | O(slots) |
| Network receive | tasks poll (2-20 ms sleeps, 1 s accept sleeps) | latency = poll period; CPU spent spinning |
| DharaFS compaction / erase | holds the priority ceiling for a whole pass | blocks every priority-2/3 task for the pass |
| SD driver | busy-waits on the controller | CPU burnt, interrupts held off in bursts |
| Heap | one bump allocator, no budgets | one subsystem can exhaust everyone |

## Order

Each step: build gates green (WCET, stack, HAL, asm tables), full QEMU
suite green, deployed to the inactive slot, and a console off-switch for
anything that changes scheduling or I/O behaviour.

### 1. Constant-time scheduler

**Done 2026-12-06.** What changed in practice:
- Ready queues, timeout list and O(1) state-change primitives (`rq_wake`,
  `rq_block`, `rq_relevel`); every scheduler-table writer calls one.
- Budget expiry: two demoted tasks per tick from a rotating cursor over a
  demoted-task bitmap, instead of a scan of every slot.
- Heartbeat eviction: at most one queue update per tick.
- Tickless idle: the queues and the timeout list's head, no sleeper scan.
- Aging removed from the constant-time picker (the linear fallback keeps
  it). Round robin is per priority level.
- Costs moved, not hidden: a wake now enqueues (a few dozen instructions),
  so the interrupt handlers that wake tasks got higher, still constant,
  WCET budgets (hrtimer_irq 13300 -> 36000 cycles for up to 16 wakes,
  usb_rxq_irq, usb_hq_service, con_putc).
- The consistency check (task_e, every pass) found 0 mismatches in the
  QEMU suite.

Bitmap ready queues as in uC/OS-III, FreeRTOS (`uxTopReadyPriority`) and
Zephyr's multiq: a ready bitmap per priority level, a summary word of
non-empty levels, and a round-robin cursor per level.

- **Pick**: lowest set bit of the summary word (count-trailing-zeros via a
  de Bruijn table, no loop), then the next ready task after the level's
  cursor within that level's bitmap (`TASK_SET_WORDS` words, 2 at 64
  slots). Independent of how many tasks exist.
- **Timeouts**: sleeping tasks sit in a list sorted by wake tick. Insert is
  done by the sleeping task in its own syscall (bounded by the number of
  sleepers); the tick only pops the head while it is due, so tick cost is
  O(tasks waking this tick).
- **State changes** go through one API (`rq_add`, `rq_del`, `rq_level`,
  `timeout_add`, `timeout_del`): sleep, block, unlock hand-off, wake from
  IRQ, priority inheritance, priority ceilings, budget demotion, task
  creation.
- **Aging removed.** Fixed-priority scheduling is what makes response
  times analyzable; today aging only lifts the idle task after 8 s.
  Best-effort tasks are protected from each other by CPU budgets.
- **Wait accounting** becomes "ready since" stamps (O(1) at enqueue and
  pick) instead of incrementing every ready task's counter every tick.
- **Safety net**: a periodic consistency check (task_e, once a second)
  rebuilds the queues from the per-task tables and compares; a mismatch
  is counted, reported, and repaired. The old linear picker stays
  selectable from the console (`sched picker linear|o1`).

### 2. Bounded critical sections

**Started 2026-12-06.** Measured first (`tasks` per-mutex longest hold,
`latency show`): priority 0-1 tasks see at most ~10-15 us of masked
interrupts and a ~25 us worst interrupt handler, and are not blocked by
the DharaFS ceiling. The long blocking was in the service band: the shell
held the DharaFS mutex and ceiling 2 around every command (6.6 s for a
WiFi join; seconds for ping, DNS, tcpsink).
- Done: commands that never touch DharaFS (ping, nslookup, tcpsink, id,
  who, tasks, sched, uptime, ifconfig, netstat, eval, ntp/ntp sync/kick)
  run without the mutex and the ceiling (shell_exec_line).
- Done: a lock assertion in the SD driver (as Linux lockdep_assert_held):
  every SD transfer after boot must come from the task holding the
  DharaFS mutex; violations are counted and shown by `tasks`. Checked by
  qemu_sched_test and qemu_kernel_upload_net_test: 0.
- Done: compaction runs in bursts of one-block steps, each taking and
  releasing the DharaFS mutex and ceiling (gc_compact_burst); a full pass
  went from about an hour to minutes.
- Done 2026-12-07: compaction converges under sustained writes. Found on
  the board: a pass that saw appends during it left next_block in place
  and still marked the log clean, so steady writes filled the log and
  every write failed until a reboot. Now (1) a pass extends over exactly
  what was appended during it and finalizes when an extension ends with
  nothing new, and (2) writers pay for reclamation once the log is over
  half full (writer-assisted compaction, as in log-structured file systems
  and flash translation layers): 8 one-block steps per block appended, 64
  when the log is full, at most 256 per call, only under the DharaFS
  mutex; kernel-log appends defer theirs as debt. `diagnose` shows pass
  extensions and writer-assist steps. qemu_dharafs_sustained_write_test:
  9000 writes into a 7600-block log, all ok. Board: 30-minute SSH write
  soak, 426 rounds, 0 failures (was 144).
- Done 2026-12-07: lost timer tick (the intermittent "hung" QEMU guest).
  Three paths left channel 1's compare in the past with no match pending,
  so the tick stopped until the counter wrapped (71 min), and the UART RX
  deferral (lifted only by a tick) left the console deaf: the boot and
  multitasking-handoff code armed the compare before clearing the match
  flag; the IRQ-mode tickless catch-up could be interrupted by the timer
  FIQ between reading the counter and writing the compare; and under QEMU
  even a re-aimed compare could land in the past. Now: clear, then arm;
  every compare write runs masked and is verified (re-aimed with a
  doubled margin until the counter is seen before it). Found with the
  QEMU monitor (`DHRUVA_QEMU_MONITOR`): CS=0, C1 far behind CLO.
- Next: DharaFS takes its own lock around each operation (fine-grained,
  recursive for nested calls), so no caller holds it across non-FS work;
  then remove the command-wide lock entirely.

- DharaFS compaction, erase and checkpoint run in steps with a fixed
  per-step bound; the priority ceiling is released between steps
  (preemption points), so the worst blocking time of a priority-2 task is
  one step, not a pass.
- The SD driver waits for transfer-complete and busy-end on interrupts
  where the controller provides them, and otherwise yields between
  bounded polls instead of spinning.
- `tasks` already reports each mutex's longest hold and holder; the goal
  for every ceiling/mutex is a documented bound, checked by a QEMU test.

### 3. Event-driven I/O

- Endpoints (network isolation step 1) get wait queues: a task blocks on
  its endpoint with a timeout; the receive path delivers the frame and
  wakes it. No poll loops in sshd, NTP, DNS, ping or TLS.
- Receive runs from the USB interrupt into a bounded ring (WiFi already
  does), drained by one receive task -- not by whichever task polls.
- The same pattern for the UART console, HID input and SD completion.

### 4. Memory: arenas with budgets

- Per-subsystem arenas (core, net, ble, usb, camera) carved from the heap
  region, each with a configured budget; `heap` and `profile` report usage
  and high-water mark per arena. Exhausting one arena fails only that
  subsystem.
- Fixed-size block pools per arena for objects that come and go
  (connections, transfers): O(1) alloc/free, bounded fragmentation.
- DMA pool v2: a small aligned allocator instead of fixed carve-outs.

### 5. Bounded streaming through DharaFS

- Open/read/write/close handles that move data in windows of at most N
  blocks per call, each call with a WCET; large files (SCP, logs, camera
  stills) never need whole-file buffers.
- Writes are staged into the log in bounded steps; a reader never waits on
  a whole-file operation.

### 6. Memory beyond RAM for best-effort work only

- Per-task page tables (protection stage 3) first.
- Then optional pageable regions for best-effort user tasks only (never
  kernel, never real-time tasks, never anything holding a lock), backed
  by a dedicated DharaFS area with a write budget to bound SD wear. Built
  only when a real workload needs it; the 420 MB of unused RAM makes that
  unlikely for this board.

## Status

| Step | State |
|---|---|
| 1 | done 2026-12-06: core/sched_rq.vani; `sched`, `sched picker linear` / `o1`; test/qemu_sched_test.py |
| 2 | done for the service band: shell lock narrowed (`fslock`), SD lock assertion, compaction in bounded bursts that converge under load, lost-tick fixes. Open: DharaFS-internal fine-grained locking |
| 3 | done 2026-12-07: endpoint owners are woken when a frame is queued for them (netep_enqueue); netep_wait_ms waits for input (receive interrupt or queue) instead of 20 ms polls; ping, DNS, NTP and ARP time out by deadline |
| 4 | done 2026-12-07: core/arena.vani -- NET/USB/BLE/FS/APP arenas with configured budgets reserved at boot, O(1) kpool pools with checked frees; endpoint queues from the NET arena; `heap` reports them; checked by qemu_heap_soak_test. DMA pool v2 was done 2026-12-04 (dma_alloc_coherent) |
| 5 | done 2026-12-07: fs/dstream.vani -- streams of 4 KB segments with an A/B set and a manifest commit point; one segment per call; `stream` command; qemu_dstream_test |
| 6 | in progress |
