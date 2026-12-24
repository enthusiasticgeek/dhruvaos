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
- Done 2026-12-10: kernel-log writes no longer touch DharaFS without the
  lock. kernlog_write_* ran from the USB driver (any task, often with the
  USB mutex held), from boot and from the abort handlers, and appended to
  DharaFS on the spot -- racing whichever task was mid-operation, and
  reusing dharafs_path_scratch, which a shell command may be holding a
  path in. Lines now go into an 8-entry RAM queue (services/kernlog.vani);
  only a holder of the FS lock writes them out (the writer itself if it
  already holds it, else task_e beside seclog_flush; an abort handler only
  when the FS mutex is free). The queue also waits out the boot recovery
  scan, which refuses appends: the boot-time "USB dwc2_init status" line
  had never reached the card. `diagnose` shows the queue counters.
- Done 2026-12-10: `heap`, `latency`, `fault spawn` and `fault conline`
  run without the DharaFS lock (RAM only).
- Done 2026-12-10: fault containment. A data or prefetch abort halted the
  whole system whoever caused it. Now a dynamic user task (task_spawn_usr)
  whose own code faults in USR mode -- holding no ceiling, mutex, DharaFS
  lock or pmem session -- is stopped alone: its slot is freed, its network
  endpoints released, and the abort returns into task_fault_park (a
  stackless sleep), so the scheduler switches away for good. Real-time
  tasks keep running. Built-in services, kernel-mode faults and anything
  holding shared state still halt (with the watchdog) as before.
  `fault contain [on|off]`; checked by qemu_pagetables_test.
- Remaining, deliberately: shell file commands hold the DharaFS lock for
  the whole command. They share DharaFS's scratch buffers between the FS
  call and the printing that follows (`cat` prints straight out of the
  read buffer), so releasing the lock inside a command needs a per-command
  copy-out audit. Real-time tasks are not affected: the shell's ceiling is
  priority 2, real-time tasks (0-1) preempt it, and no real-time task takes
  the DharaFS lock (pmem refuses them; streaming releases it between
  segments). What waits is the best-effort band (task_e, task_fsq, sshd).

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

Done 2026-12-07, as two parts:
- **6a, per-task page tables.** ARM domains (16) isolated the stacks of
  tasks 0-14 only; tasks 15 and up shared the heap. Now each slot has a
  region (0-14 keep theirs at 0x00A00000, 15+ at 0x06000000) and its own L1
  table: the global table maps every region privileged-only, task t's copy
  maps region t user read/write. Entries are not-global and the switch
  writes TTBR0 and the ASID (t + 1) through the reserved ASID 0. Off-switch:
  `pagetables off` (stored in the critical config store, which does not
  depend on DharaFS recovery -- a DharaFS file was silently ignored on the
  boot after a crash).
- **6b, pageable memory: explicit, not demand paging.** A page fault that
  does SD I/O behind an ordinary load has no latency bound to state, so
  best-effort tasks reach pageable data through `pmem_pin`/`pmem_unpin`
  (core/pmem.vani): a 32-page window in the task's own region, backed by
  DharaFS files, at most one 4 KB write-back and one 4 KB read per pin, a
  global write budget per hour. Refused for real-time tasks (base priority
  below 3), for callers holding any lock, and with page tables off.

- Per-task page tables (protection stage 3) first.
- Then optional pageable regions for best-effort user tasks only (never
  kernel, never real-time tasks, never anything holding a lock), backed
  by a dedicated DharaFS area with a write budget to bound SD wear. Built
  only when a real workload needs it; the 420 MB of unused RAM makes that
  unlikely for this board.


### WCET of the assembly primitives (2026-12-23)

vanic's estimator costs vani code; an `extern "C" fn` (an assembly
primitive) used to cost its empty body -- 0 cycles plus the call. Fourteen
budgets were therefore proven with free primitives, among them
`irq_dispatch`, `timer_tick_dispatch`, `sched_pick_o1`/`_linear` and
`hrtimer_irq`. Now (vanic 22abe994) an undeclared extern makes a budget
UNBOUNDED, and `tools/asm_wcet.py` declares each primitive's cost from its
assembly: the longest path to its return (instruction-class costs; `bl` adds
the callee, a vani one through vanic's own estimate; `swi` follows the real
dispatch path to that syscall's handler; a backward branch means no bound).
The build checks every declared cost still covers its assembly.

- 61 primitives costed statically; `uart_txq_swi_push`/`_puts` by
  measurement (`latency show`), labelled as such.
- Excluded, each with its reason in the tool: the corrupted-state reports
  (`resume_mode_bad`, `resume_pc_sentinel_bad`, `swi_return_bad_mode`,
  `swi_from_privileged`, and the diagnostic prints they reach) and the
  DEBUG-category sleep diagnostic -- paths a correct kernel in production
  configuration never takes.
- Budgets re-baselined to the honest estimates (each with a dated comment),
  e.g. `irq_dispatch` 616,622 -> 1,943,399 cycles, `timer_tick_dispatch`
  136,836 -> 272,517, `uart_puts_bounded` 54,000 -> 224,140,
  `hrtimer_irq` 43,000 -> 73,079.

Follow-ups this exposed (real, not modelling artefacts):

1. **Console output in interrupt paths dominates the IRQ WCET.** Most of
   `irq_dispatch`'s ~2.8 ms worst case (at 700 MHz) is console prints on
   rare paths inside handlers, charged at their real cost. Move them to the
   deferred kernel log (kernlog queue) and lower the budgets again. The
   measured worst timer-tick dispatch is 43 us; the static bound must come
   down toward it.
2. **The console in polled mode is unbounded.** With the interrupt-driven
   TX queue not ready (`TXQ_READY` = 0), `txq_wait_room` waits up to 50 ms
   per call and `txq_kick` repeats it up to 100,000 times. The static
   analysis cannot separate that boot-only mode from run time, which is why
   the two console SWIs carry measured costs. Split the polled drain out of
   the run-time path (or bound it) so they can be costed statically.
3. Cache-range maintenance, the SD FIFO bursts and the task-stack builders
   loop over their argument and stay unbounded (correctly); no budget
   reaches them today.

Follow-ups 1 and 2 done (2026-12-23, same day):

- **The estimator over-counted guard clauses** (vanic): `if c { ...;
  return } rest` was charged cond + then + rest. It now tracks the paths
  that fall through and the paths that returned separately. The shell's
  RX echo, three guarded branches of which one runs per byte, went from
  13,779 to 6,769 cycles per byte.
- **Interrupt-only code queues bytes directly** (`uart_putc_irq`,
  `uart_txq_push_irq`): `uart_putc_nonblocking` was charged its task-mode
  SWI branch (2,100 cycles), which an interrupt handler never takes. The
  echo is now 1,534 cycles per byte.
- **Reports from the tick are notes** (core/irqnote.vani): the
  upload-stall and stack-canary reports (~40 bytes and three hex numbers
  formatted inside the tick) are a fixed four-word note. task_e prints
  them on its next pass; a note wakes task_e (which sleeps up to 10 s when
  the system is idle). The canary report is also kept
  in the kernel log, once per new set of breached tasks instead of
  every tick. A full ring drops the note and counts it.
- **The task console path is bounded**: `uart_txq_kick_masked` (called
  only once tasks exist, after the queue is interrupt-driven) no longer
  reaches the polled drain. In polled mode it does one FIFO top-up. Each
  line SWI (#12) does at most one line commit. A new SWI #17 sends up to
  8 bytes packed in registers, so it reads no task memory.
  `uart_puts_bounded` (a task) sends a string in at most two line SWIs,
  and `uart_put_i64_bounded` sends a number in three 8-byte SWIs, from a
  local array (the shared digit scratch could mix two tasks' digits). The
  console SWIs are costed statically (push 14,993 = one possible
  248-byte line commit; puts 76,899; put8 19,893). Nothing is costed by
  measurement any more.

| budget | before | after |
|---|---|---|
| irq_dispatch | 1,943,399 | 337,840 |
| timer_tick_dispatch | 272,517 | 72,408 |
| usb_rxq_irq | 22,759 | 11,744 |
| usb_hq_service | 17,147 | 6,296 |
| usb_hq_tick | 15,029 | 9,535 |
| hrtimer_irq | 73,079 | 70,610 |
| uart_puts_bounded | 224,140 | 188,726 |
| uart_put_i64_bounded | 53,416 (measured SWI) | 66,324 (static) |
| task_a_wake_body | 672,482 | 566,240 |
| task_mutex_demo_high_wake_body | 1,542,966 | 1,356,055 |

What is left in `irq_dispatch` (~0.5 ms at 700 MHz) is the UART RX
loop: up to 128 bytes per interrupt, each one pushed into the line
buffer and echoed. That is a real bound for a burst of one full line
(QEMU delivers lines that way). On the board, the 16-byte FIFO at
115200 baud gives about 17 bytes per interrupt. The measured worst
tick is 43 us.

## Status

| Step | State |
|---|---|
| 1 | done 2026-12-06: core/sched_rq.vani; `sched`, `sched picker linear` / `o1`; test/qemu_sched_test.py |
| 2 | 2026-12-12: DharaFS preemption points -- a best-effort task holding the DharaFS mutex and ceiling 2 drops to its base priority and yields one tick every 10 ms of file work (keeping the mutex), and SD card-busy waits sleep when the context can: SSH response during a 1 MB write median 520 -> 35 ms, worst 4.1 s -> 275 ms; during `ls /` worst 2.6 s -> 243 ms (board). Earlier: done for the service band: shell lock narrowed (`fslock`), SD lock assertion, compaction in bounded bursts that converge under load, lost-tick fixes, kernel-log writes only under the FS lock (2026-12-10). Left as is: file commands hold the FS lock per command (best-effort band only, see above) |
| 3 | done 2026-12-07: endpoint owners are woken when a frame is queued for them (netep_enqueue); netep_wait_ms waits for input (receive interrupt or queue) instead of 20 ms polls; ping, DNS, NTP and ARP time out by deadline |
| 4 | done 2026-12-07: core/arena.vani -- NET/USB/BLE/FS/APP arenas with configured budgets reserved at boot, O(1) kpool pools with checked frees; endpoint queues from the NET arena; `heap` reports them; checked by qemu_heap_soak_test. DMA pool v2 was done 2026-12-04 (dma_alloc_coherent) |
| 5 | done 2026-12-07: fs/dstream.vani -- streams of 4 KB segments with an A/B set and a manifest commit point; one segment per call; `stream` command; qemu_dstream_test |
| 6 | done 2026-12-07: (a) per-task page tables with ASIDs (arch/armv6/pagetables.vani): every task slot has its own 1 MB region and L1 table, two L2 views per region (user / privileged-only, same memory attributes), nG entries, TTBR0+ASID switch; tasks 15-63 isolated for the first time; task_spawn_usr (SWI #16) puts stacks in the slot's region; `pagetables [on|off]` (critical config store, next boot). (b) pageable memory for best-effort tasks (core/pmem.vani): explicit pin/unpin through a 32-page window in the task's region, DharaFS-backed, write budget; never real-time tasks or lock holders. qemu_pagetables_test |
