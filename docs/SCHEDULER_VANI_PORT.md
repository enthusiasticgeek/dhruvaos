# Plan: move the scheduler from ARMv6 asm into vani

Status: Phases 1-7 done (2026-12-03). Remaining: delete the asm reference copies and self-tests after a soak period. It follows
the standing rule that all DhruvaOS logic is vani, with asm only for true
CPU primitives.

## Why

The scheduler's policy and state still live in `kernel/arch/armv6/*.S`:
about 1,900 asm instructions. That has three costs:

- **Portability.** A new CPU must re-implement policy, not just
  primitives. `hal/sched_prims.vani` lists 49 names a port has to provide
  today; most should never have been CPU-specific.
- **Safety.** The vani gates (bounds checks, WCET and stack budgets,
  checked arithmetic) don't apply to asm. The 28 accessor stubs ported on
  2026-12-02 wrote wherever an out-of-range task index pointed.
- **Change cost.** Every policy change (priorities, aging, quanta, mutex
  inheritance) is hand-written asm, reviewed by `asm_safety_audit.py`
  rather than compiled.

## What exists today

| Part | Where | Size | Notes |
|---|---|---|---|
| Exception entry/exit (SWI, IRQ, FIQ), register save/restore, mode switching | `swi_entry.S`, `irq_entry.S`, `fiq_entry.S` | ~690 insns | **Stays asm.** Includes the FIQ-in-SWI-entry fix (2026-11-28). |
| Context switch mechanics (save SP/LR/SPSR, restore frame) | `context_switch.S` | part of `scheduler_switch_from_irq`, `scheduler_restore_usr_sp` | **Stays asm** (small). |
| **Task picking** `scheduler_pick_next` (ceiling gate, round-robin quantum, aging, `spn_old/new_algorithm`) | `context_switch.S` | ~250 insns | A **vani model already exists**: `scheduler_pick_next_shadow_predict` (core/sched.vani), checked against the asm decision on every switch. **0 mismatches in all 141 logged `diagnose` runs.** |
| Sleep: `task_sleep_ticks_impl` | `context_switch.S` | ~90 insns | Writes `sleep_until_table`, heartbeat, then picks and switches. |
| Priority ceiling: `dhruva_prio_lock/unlock_impl` | `context_switch.S` | ~35 insns | `eff_prio`, `ceiling_depth` tables. |
| Mutex with priority inheritance: `dhruva_mutex_lock/unlock_impl` | `context_switch.S` | ~160 insns | Owner/waiter tables, block timing, contended path blocks the caller. `MAX_MUTEXES = 4`, all used. |
| Task creation, `start_multitasking`, `task_table_init` | `context_switch.S` | ~140 insns | Slot search, stack frames, initial tables. |
| Resume-state guards (`resume_pc_sentinel_check`, bad-mode handlers) | `context_switch.S`, `swi_entry.S` | ~200 insns | Diagnostics plus halt; mostly printing. |
| State tables used by asm logic | `context_switch.S` data | 16 tables + round-robin and counter words | `eff_prio`, `base_prio`, `ceiling_depth`, `sleep_until`, `ready_wait_ticks`, `task_run_ticks`, `mutex_owner`, `mutex_waiters`, `mutex_block_start_tick`, `task_heartbeat_last_tick`, `task_deadline_ticks`, `sp_table`, `usr_sp_table`, `usr_resume_pc/spsr_table`, `swi_last_num_table`, `rr_*`, counters. |
| Pure-data bookkeeping (14 tables, 28 accessors) | done | | Ported 2026-12-02 to `core/state/sched_stats_state.vani`. |

## Target shape

```
asm (arch/armv6)                       vani (core/)
-------------------------------------  ------------------------------------
vectors, SWI/IRQ/FIQ entry & exit      sched_pick_next()          policy
save/restore registers + SPSR          sched_sleep(ticks)         -> next task
switch_to(next) mechanics              sched_prio_lock/unlock     -> next task
SWI number dispatch (jump table)       sched_mutex_lock/unlock    -> next task
                                       sched_task_create / start
#[no_mangle] static tables  <-------   (state owned by vani, read by asm
  sp_table, usr_sp_table,                only where the switch needs it)
  usr_resume_pc/spsr_table, current
```

Rule for the asm side: no decisions. It saves the interrupted context,
calls one vani function with interrupts masked, and restores whichever
task id that function returns.

## Phases

Each phase ships on its own and is verified before the next one starts.

**Phase 1: state ownership moves to vani (data only, no logic change).** DONE 2026-12-03.
- Done: 36 tables and counters are `#[no_mangle]` statics in
  `core/state/sched_state.vani`, and 43 accessors are vani (inline,
  bounds-checked).
- Asm-private scratch stays in asm: the LR capture ring, the restore
  scratch and the mask-start timestamp.
- All 97 remaining asm functions in `context_switch.S` are
  instruction-identical, with literal-pool symbols resolved and checked.
- `sched_prims` shrank from 49 to 23 names. QEMU passed 14/14.
- Board (net48): IRQ dispatch worst 67 µs, prelude 41 µs, tick average
  23 µs, mutex handoff 20 µs. That is no regression; the WCET budget
  raises reflect the model's cost for bounds checks, not real time.
- `current_eff_prio` stays asm, because the SD driver's asm calls it.
- These tables become `#[no_mangle] static` arrays in
  `core/state/sched_state.vani`. asm keeps referencing the same symbols,
  so every asm instruction is unchanged. This is the pattern
  `IRQ_FROM_KERNEL` already proved on the board.
- The table accessors in asm get vani bodies with bounds checks, as in
  the 2026-12-02 port.
- Verify: QEMU suite; disassembly of every asm routine unchanged except
  literal-pool addresses; board run.

**Phase 2: vani picks the task; asm becomes the shadow.** DONE 2026-12-03 (as below).

As built:

- **The vani picker.** `core/sched_pick.vani` holds `sched_pick_next`, a
  line-for-line port that includes every side effect: run ticks,
  round-robin state, the context-switch count, `current_task` and aging.
- **The asm wrapper.** `scheduler_pick_next` is now a thin wrapper. It
  calls the vani picker, loads `sp_table[best]` and writes DACR last,
  keeping its old register contract.
- **The reference.** The original asm is kept as
  `sched_pick_reference_asm`. Its logic is unchanged; it saves r4-r11
  and has no DACR tail.
- **The boot self-test.** On every boot, `sched_pick_selftest(3000)`
  runs both pickers on 3,000 random states (signed-boundary ticks,
  0/0x80000000/0xFFFFFFFF sleep values, priority 255, wait counters
  around `AGING_CAP`, ceiling holders). It compares the choice and every
  table, and activates the vani picker only on 0 mismatches. Otherwise
  the wrapper keeps the reference.
- **Mutation-checked.** An aging-floor change produced 250/3000
  mismatches and a `< AGING_CAP` → `<=` change produced 2299/3000; both
  booted on the asm fallback. Real hardware: 0 mismatches on every boot
  (net49-net53).
- **Speed.** The first port was 2.6x slower per call on the board (15.1
  vs 5.9 µs). Root cause: vanic emitted the induction-variable alloca of
  a `for` inside an `if` in the middle of the function, so it was a
  dynamic stack allocation that mem2reg could not promote. Every
  iteration loaded and stored a 64-bit counter in non-cacheable RAM.
  Fixed in the compiler (all `for` inductions are hoisted, as scalar
  `let`s are). Hot-path reads now skip redundant per-access bounds checks
  (indices are masked to 0-15). Result: 6.7 vs 5.9 µs per call, 170
  instructions against the asm's ~200.
- **Board (net53) against the baseline.** The compiler fix sped up every
  such loop in the kernel:

  | Measure | Baseline | net53 |
  |---|---|---|
  | mutex handoff | 20-23 µs | 23 µs |
  | tick average | 23-24 µs | 17 µs |
  | IRQ dispatch, worst | 67-88 µs | 42 µs |
  | IRQ prelude | 41-52 µs | 31 µs |
  | wake average | 39 µs | 36 µs |

- **Still to do after a soak period.** Delete `sched_pick_reference_asm`,
  the self-test and the old shadow predictor
  (`scheduler_pick_next_shadow_predict` and its per-switch check), and
  drop the `sched_pick_use_vani` switch.
- The validated `scheduler_pick_next_shadow_predict` becomes
  `sched_pick_next`, the real decision.
- The asm `scheduler_pick_next` keeps running as the shadow for a soak
  period. The mismatch counter now counts asm disagreeing with vani, and
  must stay 0.
- Interface: the asm switch path calls `sched_pick_next()` (IRQ+FIQ
  masked, on the SVC stack) and switches to the id it returns.
- Then delete the asm pick and the shadow machinery.
- Gates: `#[wcet]` on `sched_pick_next`, budgeted from today's measured
  asm cost (tick dispatch worst 71 µs, average 24 µs). The latency probe
  must not regress: wake lateness ≤ 100 µs outside ceiling blocking, and
  `latency show` must not report kernel-mode IRQs.

**Phase 3: sleep.** DONE 2026-12-03.
- `core/sched_sleep.vani` has three functions: `sched_sleep_prepare`
  (sleep_until, sp_table, heartbeat, last-outgoing, the mask-start stamp,
  the reschedule count), `sched_sleep_diag` (the gated print) and
  `sched_mask_account` (masked-time statistics).
- `irq_mask_start_us` and `sleep_ticks_diag_last_outgoing` moved to vani
  statics. The frame save, pick, restore and return stay asm.
- `task_sleep_ticks_impl` shrinks to: save context, call
  `sched_sleep(ticks)` (vani: `sleep_until`, heartbeat stamps, the
  watchdog-eviction check, diagnostics, then pick), restore.
- `sleep_ticks_diag_print` and the other prints move to vani.

**Phase 4: priority ceiling.** DONE 2026-12-03.
- `core/sched_prio.vani` holds `dhruva_prio_lock_impl` and
  `dhruva_prio_unlock_impl`. They use the same names and contract
  (called from swi_do_prio_*), statement for statement, with IRQ+FIQ
  masked.
- Board (net54, phases 3+4):
  - deadline misses 0, stuck tasks 0;
  - mutex handoff 24 µs, masked worst 17 µs;
  - SWI fast path worst 3 µs, average 1 µs;
  - tick average 17 µs, IRQ dispatch worst 37 µs. `dhruva_prio_lock/unlock` logic to vani
(`eff_prio`, `ceiling_depth`, re-pick on unlock).

**Phase 5: mutexes with priority inheritance.** DONE 2026-12-03.
- `core/sched_mutex.vani` holds `sched_mutex_try_lock` (the fast path),
  `sched_mutex_block` (the blocking bookkeeping) and `sched_mutex_unlock`.
  The asm keeps the blocking path's frame, the pick and the return.
- The planned host model test was replaced by the stronger Phase 2
  pattern. Verbatim asm reference copies (`mutex_unlock_reference_asm`,
  `mutex_block_reference_asm`) and a boot test
  (`sched_mutex_selftest(2000)`: random valid states, unlock and block
  compared over 125 state words) gate `sched_mutex_use_vani`.
- Mutation-checked: an unlock tie-break change produced 321/2000
  mismatches and fell back to asm. (A `<`→`<=` change in the inheritance
  compare is behaviourally equivalent and correctly not flagged.)
- Ids ≥ 4 are now refused; the asm indexed past the tables.
- Board (net55): 29 real contentions, mutex handoff 25 µs, masked worst
  13 µs, DharaFS commits normal, 0 stuck tasks, 0 deadline misses. This is the riskiest
phase: the contended path blocks the caller, inheritance boosts the
owner, and unlock hands off and restores base priority.
- Before porting, write a host-side model test: drive random
  lock/unlock/sleep sequences through the vani functions compiled for the
  host, and check the invariants. Invariants: an owner's effective
  priority equals the minimum over its waiters and its base; no lost
  wakeups; waiters are FIFO within the same priority.
- Run the same sequences through the asm implementation under QEMU
  (scripted task set) and compare decision traces.
- Opportunity: raise `MAX_MUTEXES` from 4 once the tables are vani. The
  mailbox lock wanted a slot on 2026-12-02 and none was free.

**Phase 6: task creation and start.** DONE 2026-12-03.
- `core/sched_tasks.vani` holds `task_table_init`, `task_create`,
  `task_create_usr` and `start_multitasking`. They use the same names and
  signatures; all callers are vani.
- Two kinds of primitive stay asm: the frame builders
  (`task_generic_init_stack(_usr)`) and `sched_enter_first_task`, the old
  `start_multitasking` tail kept verbatim (DACR=5, task 0's stack, its
  saved state).
- Slot ids came out identical (6-12). Slot search, initial table values,
user-stack setup. The register-frame layout stays an asm primitive
(`prepare_stack_common`).

**Phase 7: guards and diagnostics.** DONE 2026-12-03, with a deliberate
change of scope.
- Ported: `sleep_ticks_diag_print`, which runs on a valid stack. It was
  exercised once in a throwaway QEMU build, because the real trigger has
  fired once in the whole UART history; the output matched the old format.
- Kept in asm on purpose: the crash reporters (`resume_pc_sentinel_bad`,
  `resume_mode_bad`, `swi_return_bad_mode`). They save registers to
  static storage and print through register-passing helpers
  (`swi_priv_*`) so they work even when the stack pointer is the thing
  that is corrupt, and any vani function needs a valid stack. Also kept
  in asm: the hot `resume_pc_sentinel_check`, which reads SPSR and runs on
  every resume.
- Original plan text: Move `resume_pc_sentinel_check` and
the bad-mode printing to vani, called from the asm halt paths. They must
keep working with a corrupted task state, so they are print-only and can
never re-enter the scheduler.

## Verification, every phase

- **Build gates:** asm safety audit (0 DEFINITE), WCET and stack budgets,
  and `layer_deps --check`. The `sched_prims` contract must shrink each
  phase; that's the progress measure.
- **QEMU:** the 14 suites, plus the scheduler self-tests already in the
  kernel (the 16-level priority ladder, the mutex demo pair,
  deadline/heartbeat).
- **Real hardware, each phase:**
  - `diagnose`: deadline misses 0, shadow mismatches 0, mutex handoff
    ≈ 23 µs;
  - `latency show` idle and under `tcpsink` load;
  - a kernel upload at about 138 KiB/s;
  - WiFi join.
- **Baseline to beat, 2026-12-02 (net41–net47):**

  | Measure | Baseline |
  |---|---|
  | wake lateness, idle | ≤ 92 µs |
  | wake lateness under load | ≤ 100 µs, except IPCP-demo blocking ≤ 500 µs |
  | IRQ dispatch, whole | ≤ 88 µs |
  | critical sections | ≤ 8 µs |
  | mutex handoff | 23 µs |
  | tick cost | 24 µs average |

## Risks and how each is handled

| Risk | Handling |
|---|---|
| vani code trapping (overflow, bounds) inside an exception, with interrupts masked | Scheduler paths use `wrapping_*` and explicit range checks that return a safe default. `#[no_heap]`. A test injects out-of-range ids. |
| SVC/FIQ stack overflow from vani frames | `#[bounded_stack]` on every function called from entry asm. The stack analyzer gates the build. |
| Slower than asm (bounds checks, calls) | Measured per phase against the baseline. `#[inline]` helpers cost no WCET call overhead in vanic. |
| Reintroducing the 2026-11-28 class of entry-window bugs | Entry/exit asm is not touched. vani runs only after the full context save. |
| Decision drift between old and new during migration | Phase 2's dual-run (asm shadow) and Phase 5's trace comparison. |

## Out of scope

Tickless idle and hrtimer (already vani), SMP, and the Pi 4 AArch64
scheduler. The Pi 4 port becomes much cheaper once only the entry/exit
and switch primitives remain CPU-specific.

## Rough size

| Phase | Effort |
|---|---|
| Phase 1 | one session |
| Phase 2 | one session, plus a few days of soak on the board |
| Phases 3 and 4 | one session each |
| Phase 5 | two sessions, including the host model test |
| Phases 6 and 7 | one session together |
