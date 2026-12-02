/* Dhruva Phase 2 -- fixed-priority preemptive scheduler + a minimal
 * Immediate Priority Ceiling Protocol mutex (ARM32). Round 184
 * (2026-09-12) added dynamic-priority AGING on top of fixed priority,
 * to bound how long a ready lower-priority task can be starved by an
 * always-ready higher-priority one -- see ready_wait_ticks_table's own
 * comment below for the full mechanism and its correctness argument.
 *
 * Three statically-prioritized tasks now (HIGH=0, MEDIUM=1, LOW=2 --
 * lower number wins), replacing Step B's plain 2-task round-robin.
 * scheduler_pick_next is the shared "who runs next" decision, called
 * from both the timer-tick path (scheduler_switch_from_irq) and the
 * new voluntary path (task_sleep_ticks) -- the same policy either way.
 *
 * Three statically-prioritized tasks now (HIGH=0, MEDIUM=1, LOW=2 --
 * lower number wins), replacing Step B's plain 2-task round-robin.
 * scheduler_pick_next is the shared "who runs next" decision, called
 * from both the timer-tick path (scheduler_switch_from_irq) and the
 * new voluntary path (task_sleep_ticks) -- the same policy either way.
 *
 * Priority numbering reservation (DHRUVA_ARCHITECTURE.md §4): idle is
 * deliberately the numerically-worst priority in this scheme (4, as
 * of Phase 3's task #5 below), not a hardcoded constant elsewhere --
 * when phase 6 networking adds a best-effort/network task band, it
 * belongs numerically *between* the lowest hard-RT priority and idle,
 * never above any hard-RT task. Phase 3's GC/compaction task is the
 * first tenant of exactly that reserved band: task index 4 (GC),
 * priority 3 -- below every hard-RT task (HIGH/MEDIUM/LOW, priorities
 * 0-2), above idle (priority 4, moved up one from Phase 2 to make
 * room). Task INDEX and priority NUMBER are independent by design
 * (eff_prio_table maps one to the other) -- GC is task index 4 here
 * only because it's the newest addition, not because index and
 * priority need to match; idle keeps its original index (3) with a
 * new priority value (4).
 *
 * Why dhruva_prio_lock/dhruva_prio_unlock don't need a locked-flag or owner field:
 * this is the actual point of Immediate Priority Ceiling Protocol, not
 * a shortcut. They just write the CALLING task's eff_prio_table entry
 * (boost to the mutex's ceiling on lock, restore to the task's true
 * priority on unlock) -- pure data, no switch of their own. Given a
 * mutex's ceiling is set to the highest priority of any task that will
 * ever lock it (0, HIGH's own priority, in this demo's single shared
 * mutex), NOTHING can be scheduled ahead of the current holder while
 * it holds the lock: scheduler_pick_next's "ties favor the incumbent"
 * rule means even HIGH itself, arriving at the same effective priority
 * the holder is now boosted to, does not preempt it. That's exactly
 * the textbook ceiling-protocol guarantee -- a task can never observe
 * a correctly-ceiling-assigned mutex already locked when it tries to
 * acquire it -- and it's what makes an explicit locked-flag/wait-queue
 * unnecessary for a single, non-nested shared resource. A general
 * multi-mutex system genuinely needs that machinery; this demo
 * doesn't, and pretending otherwise here would just be complexity
 * without a corresponding correctness need.
 *
 * Why task_sleep_ticks needs its own full context save (unlike
 * dhruva_prio_lock/unlock): unlike a priority-table write, giving up the CPU
 * means this task's own registers must survive until something resumes
 * it later -- exactly the same requirement kernel/arch/armv6/irq_entry.S has, and
 * for the same reason this function builds an identical-shaped frame
 * (spsr, pad, r0-r12, lr) so scheduler_pick_next's return value can be
 * restored by the exact same sequence regardless of whether a task was
 * suspended by the timer or by voluntarily sleeping.
 */

/* MAX_TASKS = 16 (round 54's general task-creation API): indices
 * 0-5 are the original fixed set (HIGH/MEDIUM/LOW/IDLE/GC/SHELL,
 * unchanged); 6-15 are free slots task_create can hand out at
 * runtime. eff_prio_table's own "255" sentinel marks a slot as
 * genuinely unused (never created, or -- there is no task-deletion
 * API yet -- see docs/TODO.md) rather than needing a separate
 * task_count variable: 255 is outside every real priority value this
 * scheduler has ever used (0-4 today), so an unused slot can never
 * win scheduler_pick_next's own "lowest eff_prio wins" comparison
 * against any real task, including idle (priority 4) -- verified by
 * tracing the comparison logic, not assumed. scheduler_ready_count
 * DOES need an explicit check against this sentinel (see its own
 * comment below) since it doesn't otherwise consult eff_prio_table at
 * all. start_multitasking seeds indices 6-15 to 255 explicitly --
 * .bss's own zero-init would otherwise leave them at 0, which looks
 * like a real, ready, HIGHEST-priority task and would crash the
 * instant the scheduler ever tried to switch to that slot's
 * uninitialized stack pointer before any real task_create() call. */
.section ".bss"
.align 4
sp_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0  /* saved/
                          * current sp per task; index 3 = idle, index
                          * 4 = GC/compaction (Phase 3 task #5), index
                          * 5 = shell (Phase 4), 6-15 = task_create's
                          * own free slots */
eff_prio_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0  /* effective
                          * (possibly ceiling-boosted) priority;
                          * initialized to each fixed task's true
                          * priority by start_multitasking (.bss is
                          * merely zeroed at boot, not set to
                          * {0,1,2,3,4,3,...}), and to the 255 "unused"
                          * sentinel for indices 6-15 until task_create
                          * populates one */
sleep_until_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0  /* tick_count
                          * value at which a task becomes ready again;
                          * 0 (the zeroed .bss default) means "never
                          * slept, always ready" since 0 <= any
                          * tick_count trivially holds -- true of idle
                          * (index 3) forever, since it never calls
                          * task_sleep_ticks, and harmless for an
                          * unused slot 6-15 too (eff_prio's own 255
                          * sentinel is what actually keeps
                          * scheduler_pick_next from ever picking it,
                          * regardless of this table's own value there) */
.global tick_count
tick_count:
    .word 0
/* DIAGNOSTIC (2026-10-22, true_lr=0 corruption investigation, round 2):
 * ring buffer recording EVERY true_lr-capture decision, for EVERY task
 * (no current_task gate -- round 1 gated this to task 3/IDLE only and
 * the cps-based-dip A/B retest (fiq_entry.S/irq_entry.S headers) proved
 * the single-instruction stmia form was never the hazard, so the
 * question is now cross-task propagation through the single shared
 * r14_usr register via scheduler_restore_usr_sp, which needs every
 * task's history, not just IDLE's). ROUND 3 added a second producer,
 * resume_pc_sentinel_check itself (below) -- round 2's entries only
 * cover the OUTGOING task's capture at preemption; the actual question
 * is about the INCOMING task's frame at resume time, a different event
 * in the general case, so round 3 logs every resume ATTEMPT (all 5 of
 * resume_pc_sentinel_check's own call sites) centrally, tagged 9.
 * 16 entries x 5 words (20 bytes): [0]=tag (1=FIQ-USR-path, 2=FIQ-SVC-
 * path, 3=IRQ-USR-path, 4=IRQ-SVC-path, 9=resume_pc_sentinel_check
 * entry), [1]=captured true_lr (tags 1-4) or candidate true_lr (tag 9),
 * [2]=staged spsr of the interrupted context (tags 1-4) or candidate
 * resume_pc (tag 9, field reused -- not spsr for this tag), [3]=
 * TIMER_CLO at capture time (for ordering), [4]=current_task. Index
 * wraps 0..15. FIQ auto-masks IRQ and IRQ masks FIQ (`cpsid f`, already
 * in place by the time either file reaches its own capture point) so
 * fiq_entry.S/irq_entry.S can never race each other OR resume_pc_
 * sentinel_check (always called from inside one of those same masked
 * contexts, or from a `cpsid if`-masked voluntary-switch critical
 * section) on this shared index. */
/* RESOLVED (2026-10-22/23, true_lr=0 investigation): live hardware data
 * (round 3's ring, chronologically sorted by TIMER_CLO) showed task 3
 * (IDLE) captured with true_lr=0 mid-stream inside fn_governor_desired_
 * freq_mhz_v2 (0x332280). A round-4 double-dip-and-compare latch (dip
 * r14_usr twice in immediate succession at the same capture site in
 * fiq_entry.S/irq_entry.S, since removed) was built to test a genuine
 * CPU-level hazard on this ARM1176 -- but disassembly settled it first:
 * that function's prologue saves the real lr to its own stack frame and
 * then freely reuses r14 as a scratch/accumulator register for its
 * checked 64-bit multiply-accumulate body (three separate `mov lr, #0`
 * sites), returning via `pop {..., pc}` without ever touching lr again.
 * r14_usr can legitimately be 0 at an arbitrary preemption point --
 * ordinary compiler codegen, not corruption, not a CPU race. The real
 * bug was resume_pc_sentinel_check treating true_lr as if it must
 * always be a valid code address; fixed there by dropping that range
 * check (see its own header comment). */
.global lr_capture_ring_idx
lr_capture_ring_idx:
    .word 0
.global lr_capture_ring
lr_capture_ring:
    .space 320
/* task #253: .global so irq_entry.S/fiq_entry.S's own new mode-aware
 * USR-context-capture logic can reference it directly by symbol
 * (cross-file) -- every OTHER reference to this label is same-file,
 * within context_switch.S itself, which never needed .global before
 * this round. */
.global current_task
current_task:
    .word 0
.global syscall_reschedule_count
syscall_reschedule_count:
    .word 0             /* TASK #352 SCHED SHADOW MISMATCH fix (2026-
                         * 10-12): counts every call to scheduler_pick_
                         * next made OUTSIDE the IRQ/FIQ path -- today
                         * that's exactly task_sleep_ticks_impl's own
                         * call site and dhruva_mutex_lock_impl's block
                         * path (see both sites' own comments below) --
                         * as opposed to scheduler_switch_from_irq's tail
                         * call, which is the ONLY one scheduling_
                         * decision_prelude's shadow model (kernel_main.
                         * vani) actually predicts. context_switch_count
                         * alone can't distinguish "the IRQ path's own
                         * predicted switch happened" from "a syscall-
                         * triggered switch happened instead, AND the
                         * IRQ path's own predicted switch tied (no
                         * actual current_task change, so spn_finish
                         * below never incremented it)" -- both give
                         * ctxsw_delta==1, satisfying the old guard,
                         * while actually comparing the stale prediction
                         * against a decision it never modeled at all.
                         * Live-observed on real HW: a rapid UART RX IRQ
                         * burst (kernelupload) gave GC (task_e) more
                         * chances to hit its own ceiling-2 section's
                         * mutex-block/sleep calls between consecutive
                         * shadow checks, firing "SCHED SHADOW MISMATCH
                         * p=00000002 a=00000004" repeatedly -- both
                         * p(task_c) and a(task_e) were each correct
                         * decisions from two different, uncoordinated
                         * call paths, not a real scheduler bug. This
                         * counter lets the shadow check require ITS
                         * delta to be exactly 0 (not just ctxsw_delta
                         * <=1) before trusting the comparison -- see
                         * scheduling_decision_prelude's own updated
                         * comment. */
.global sched_svc_preempt_deferred_count
sched_svc_preempt_deferred_count:
    .word 0
.global context_switch_count
context_switch_count:
    .word 0             /* Round 53: total number of times scheduler_
                         * pick_next actually changed current_task to a
                         * DIFFERENT task -- not just how many times it
                         * ran (which happens every tick regardless of
                         * whether anything changed). A real,
                         * workload-independent metric: this counts
                         * genuine scheduling activity no matter what
                         * the running tasks actually do, unlike a
                         * deadline/budget model (which needs a real
                         * timing-constrained task to mean anything --
                         * see docs/TODO.md's own note on why that's
                         * deferred). */
prio_lock_count:
    .word 0             /* Round 53: total number of dhruva_prio_lock
                         * calls -- how many times any task entered a
                         * ceiling-protected critical section. */
irq_count:
    .word 0             /* Round 53: total number of IRQs serviced
                         * (both the 500ms timer tick and UART RX) --
                         * incremented from kernel_main.vani's own
                         * irq_dispatch, which runs on every one. */
rr_quantum_ticks: .word 0          /* 2026-11-30: set at boot, sched_ms_to_ticks(10); 0 = rotate every tick (.bss) */
rr_slice_start_tick: .word 0       /* tick the current task was switched in */
.global rr_quantum_ticks_get
.global rr_quantum_ticks_set
.global rr_slice_start_tick_get
rr_last_picked:
    .word 0             /* Round 75: round-robin cursor for fairness
                         * among equal-priority ready tasks -- see
                         * scheduler_pick_next's own updated header
                         * comment. The index most recently chosen by
                         * the NEW (non-ceiling-protected) tie-breaking
                         * path; the next tie starts its scan just past
                         * this index, so repeated ties rotate through
                         * every ready contender instead of always
                         * landing on the same one. .bss's zero-init
                         * start is harmless -- worst case, the very
                         * first tie ever broken starts its scan at
                         * index 1 instead of some other arbitrary
                         * index, no different in kind from any other
                         * starting point. */

/* ROUND 2026-09-18 (Gap B): bookkeeping for kernel_main.vani's shadow-
 * model self-test -- see the eff_prio_table_get_at group's own comment
 * above for the full design. Plain scalar state, same shape as
 * everything else in this file; 0xFFFFFFFF is the sentinel "no
 * prediction made yet" (never a real task index, MAX_TASKS=16). */
spn_shadow_predicted_task:
    .word 0
spn_shadow_ctxsw_baseline:
    .word 0
spn_shadow_tick_baseline:
    .word 0             /* ROUND 2026-09-20 (task #273): fixes a real,
                         * live-observed false-positive mismatch report
                         * -- see scheduling_decision_prelude's own
                         * updated comment (kernel_main.vani) for the
                         * full root cause (a genuine timer FIQ nesting
                         * inside an in-progress irq_dispatch's own
                         * UART RX drain loop, invalidating an already-
                         * stashed prediction while still passing the
                         * pre-existing ctxsw-delta<=1 guard). Stamped
                         * alongside spn_shadow_ctxsw_baseline at
                         * prediction time; the mismatch check now also
                         * requires THIS to still match tick_count,
                         * since a nested FIQ always advances tick_count
                         * by construction (it's the timer tick) while
                         * an ordinary UART RX IRQ never does. */
spn_shadow_syscall_baseline:
    .word 0             /* TASK #352 SCHED SHADOW MISMATCH fix (2026-
                         * 10-12): stamped alongside spn_shadow_ctxsw_
                         * baseline/spn_shadow_tick_baseline at
                         * prediction time, from syscall_reschedule_
                         * count_get() -- see that counter's own header
                         * comment above for the race this closes (a
                         * syscall-triggered reschedule, outside the IRQ/
                         * FIQ path this shadow model actually predicts,
                         * can give ctxsw_delta==1 on its own while the
                         * IRQ path's own predicted switch ties). The
                         * mismatch check now also requires THIS to
                         * still match its own baseline. */
spn_shadow_fingerprint_baseline:
    .word 0             /* TASK #356 (2026-10-15): holistic replacement
                         * for adding a fourth narrow counter -- see
                         * spn_shadow_compute_fingerprint's own header
                         * comment (kernel_main.vani) for the full
                         * reasoning. A real, live-observed mismatch
                         * (dhruva_prio_lock/_unlock mutating eff_prio_
                         * table/ceiling_depth_table without ever
                         * calling scheduler_pick_next, so neither
                         * context_switch_count nor syscall_reschedule_
                         * count change when they run) that task #354's
                         * own fix could not see. Stamped alongside the
                         * other baselines above at prediction time. */
spn_shadow_mismatch_count:
    .word 0
spn_shadow_prediction_valid:
    .word 0             /* .bss can only zero-init (a real assembler
                         * error caught this: "attempt to store non-
                         * zero value in section .bss" on an earlier
                         * attempt to use a 0xFFFFFFFF sentinel
                         * directly in spn_shadow_predicted_task
                         * instead) -- 0 = no prediction made yet
                         * (correctly true before the very first IRQ
                         * ever completes this logic), 1 = pending.
                         * Task index 0 (a real, valid prediction) is
                         * no longer ambiguous with "no prediction"
                         * this way. */

/* Round 55: a real, second synchronization primitive (dhruva_mutex_
 * lock/unlock, below) alongside the existing priority-CEILING protocol
 * (dhruva_prio_lock/unlock, above) -- a genuine blocking mutex with
 * PRIORITY INHERITANCE, where a lower-priority holder really can delay
 * a higher-priority waiter and that delay is recovered from dynamically
 * (unlike ceiling protocol, which prevents the delay from ever
 * happening by construction). See dhruva_mutex_lock's own comment. */
base_prio_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0  /* each task's
                          * TRUE, uninherited priority. Needed because
                          * inheritance can boost a task's eff_prio_
                          * table entry on behalf of a waiter the
                          * boosted task never itself knows about -- so
                          * there must be a separate place to restore
                          * from on unlock, unlike dhruva_prio_lock/
                          * unlock's ceiling protocol, where the caller
                          * always already knows its own base priority
                          * statically and passes it back explicitly.
                          * Populated by start_multitasking for the 6
                          * fixed tasks and by task_create for dynamic
                          * ones, exactly mirroring eff_prio_table's own
                          * seeding. */
/* Task #253 architectural fix (2026-09-19): explicit ceiling-critical-
 * section DEPTH per task, replacing scheduler_pick_next's own former
 * "eff_prio[current] < base_prio[current]" proxy for "is current_task
 * inside a dhruva_prio_lock/unlock section right now". That proxy is
 * structurally unable to represent the answer correctly for any task
 * whose base_prio is ALREADY the system ceiling (0 today, task_a/HIGH)
 * -- dhruva_prio_lock(0) on such a task boosts eff_prio to 0, i.e. NO
 * CHANGE, since it started at 0 already, so eff_prio never differs
 * from base_prio and the old gate could never trigger for it. Found
 * live: converting task_a to USR mode exposed this for the first time
 * (task_a is the only task whose own base_prio is 0) -- its own
 * ceiling-0 critical sections (uart_puts_bounded's internal lock, and
 * its own explicit lock/unlock around "acquired/released resource")
 * got ZERO "ties favor incumbent" protection, silently letting the
 * fair round-robin path preempt it mid-section and corrupt shared
 * scheduler state (task_d/IDLE's own sleep_until_table entry, in the
 * observed crash). An explicit depth counter, orthogonal to whatever
 * numeric priority a task happens to hold, is correct regardless: it
 * answers "is this task genuinely inside its own critical section"
 * directly, the same question every real Priority Ceiling Protocol
 * implementation (Sha/Rajkumar/Lehoczky 1990) needs answered, instead
 * of inferring it from a side effect (a changed priority number) that
 * happens not to occur at the system ceiling. A COUNTER, not a single
 * bit -- dhruva_prio_lock/unlock nest for real in this codebase (task_
 * a_wake_body's own explicit lock(0)/unlock(0) wraps a uart_puts_
 * bounded call that ALSO takes/releases this same lock internally) --
 * a boolean would have the inner unlock incorrectly clear protection
 * while the outer lock is still logically held. Populated by dhruva_
 * prio_lock_impl/dhruva_prio_unlock_impl below; consulted by scheduler_
 * pick_next's own gate in place of the old eff_prio/base_prio compare. */
ceiling_depth_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0

.equ MAX_MUTEXES, 4
mutex_owner_table:
    .word 0, 0, 0, 0    /* owning task index per mutex, or 255
                         * ("unlocked") -- task_table_init seeds this to
                         * 255 for all MAX_MUTEXES slots before anything
                         * can call dhruva_mutex_lock, same sentinel
                         * convention as eff_prio_table's free-slot
                         * marker. */
mutex_waiters_table:
    .word 0, 0, 0, 0    /* one bit per task index (0-15) currently
                         * blocked in dhruva_mutex_lock on this mutex.
                         * .bss's own zero-init is already the correct
                         * "nobody waiting" default -- no seeding
                         * needed, unlike mutex_owner_table's 255
                         * sentinel. */

/* Round 59: priority-inversion instrumentation -- the "remaining, not
 * done" note on the blocking mutex's own docs/TODO.md entry. A real
 * blocking primitive (round 55) is what FINALLY makes any of this
 * observable at all (the priority-CEILING protocol prevents inversion
 * by construction, producing no scheduling-visible signal to measure
 * -- see that TODO.md entry's own history). */
mutex_contention_count:
    .word 0             /* total number of times dhruva_mutex_lock
                         * actually had to block a caller (mutex already
                         * held) -- NOT how many times it was called;
                         * an uncontended lock/unlock pair increments
                         * nothing here, matching context_switch_count's
                         * own "count real events, not call volume"
                         * convention (round 53). */
mutex_wait_worst_ticks:
    .word 0             /* the longest observed gap, in ticks, between
                         * a task blocking in dhruva_mutex_lock and
                         * dhruva_mutex_unlock actually handing it
                         * ownership -- a real worst-case wait, not an
                         * estimate. .bss's zero-init is the correct
                         * "no contention observed yet" starting value
                         * (a real wait is always >= 1 tick by the time
                         * it's even measurable, since blocking and
                         * resuming can't happen within the same tick
                         * this driver can distinguish). */
mutex_handoff_t0:
    .word 0             /* ROUND 2026-09-18 (RTOS true-compliance pass,
                         * task #240): TIMER_CLO value the LOW-priority
                         * mutex demo task records right before calling
                         * dhruva_mutex_unlock() -- read back by the
                         * HIGH-priority waiter immediately after its own
                         * dhruva_mutex_lock() call returns, giving a
                         * real measured unlock-to-running latency
                         * (context switch + mutex handoff combined),
                         * not an estimate. Treating 0 as "not yet set"
                         * is a safe sentinel here (unlike a task-index
                         * value elsewhere in this file) -- TIMER_CLO is
                         * never genuinely 0 by the time any task first
                         * runs. */
mutex_handoff_worst_us:
    .word 0             /* longest observed unlock-to-resumed-execution
                         * latency seen so far, in microseconds -- feeds
                         * schedulability_analysis.py's own context-
                         * switch/handoff overhead term once a real
                         * value has been captured from a live run. */

/* ROUND 2026-09-18 (RTOS true-compliance pass, task #243): real
 * measured cost of one full timer-tick IRQ dispatch under QEMU --
 * TIMER_CLO-bracketed from irq_dispatch's own entry to its own return,
 * kept only when was_timer_tick==1 (see kernel_main.vani's own call
 * site). Directly answers task #191/192's own open question (round
 * 191's reverted 100ms-tick attempt, round 192's DACR-trap-overhead
 * hypothesis) with real data instead of guessing again: is QEMU's own
 * per-tick overhead now small enough to justify re-attempting a finer
 * tick, after the 2026-09-17 DACR follow-up removed the UART-RX path's
 * unnecessary dacr_open_all() call (the timer-tick path's OWN
 * dacr_open_all()/stack_canary_check_all() cost is unchanged by that
 * fix -- still the real, necessary cost this measures). Pure vani-code
 * MMIO reads, no assembly changed here -- this file only adds the
 * scalar + accessors. */
irq_tick_worst_us:
    .word 0
/* Task #253 Phase 3 instrumentation round (2026-09-19, user request:
 * "add more instrumentation... check other established reputed OS
 * source code as a guide"). Real, hardware-measured cost of the SWI
 * trap's own FAST (never-blocking) round trip -- syscalls #2/#3/#4
 * (dhruva_mutex_unlock/dhruva_prio_lock/dhruva_prio_unlock), which
 * task_a's own wake body and every uart_puts_bounded call project-wide
 * (task #185's own mutual-exclusion fix, routed through the trap since
 * task #253's race fix -- see dhruva_prio_lock_impl's own header
 * comment) exercise on every single call. Deliberately excludes
 * syscalls #0 (task_sleep_ticks) and #1 (dhruva_mutex_lock)'s own
 * CONTENDED path: both can resume arbitrarily later via a completely
 * separate trap instance's own swi_return_to_usr, so a plain t0/t1
 * bracket around THIS instance would measure unrelated blocked wall-
 * clock time, not trap overhead, for any caller that actually blocks --
 * see swi_entry.S's own measurement site for the full reasoning on why
 * only these three are safe to bracket this way.
 *
 * Checked against a real, reputable reference before adding this
 * (per this project's own established "verify against proven reference"
 * discipline): fetched seL4's own arm_swi_syscall (src/arch/arm/32/
 * traps.S, seL4/seL4 master, a formally-verified microkernel on this
 * exact classic-ARM banked-register USR/SVC architecture, about as
 * reputable and latency-obsessed a reference as exists for this exact
 * problem). Confirmed seL4 pays a FULL unconditional `stmdb sp,
 * {r0-lr}^` register save on EVERY trap, including its own documented
 * "CONFIG_FASTPATH" -- the fastpath check for its two hottest syscalls
 * (SYSCALL_CALL/SYSCALL_REPLY_RECV) happens AFTER that same full save,
 * skipping only the downstream generic C dispatch/capability-lookup
 * cost, never the entry save itself. This project's own swi_entry.S
 * already does LESS work than seL4's baseline entry (r0-r12 genuinely
 * unbanked, never saved at all -- only sp_usr/lr_svc/SPSR, which
 * actually need it), so shrinking the entry sequence further is not
 * where real savings are left; seL4's own design instead confirms the
 * right lever is reducing HOW OFTEN a hot path traps at all -- exactly
 * what this instrumentation is measuring the real cost of, to make
 * that argument with hardware numbers instead of just this comment. */
.global swi_fast_worst_us
swi_fast_worst_us:
    .word 0
.global swi_fast_total_us
swi_fast_total_us:
    .word 0
.global swi_fast_count
swi_fast_count:
    .word 0

/* ROUND 2026-09-20 (RTOS true-compliance follow-up): worst-case
 * interrupt latency -- a real, still-open gap RTOS_GAP_ANALYSIS.md
 * named directly: "Nothing in this project computes or asserts 'an
 * interrupt is serviced within N cycles of assertion, worst case.'"
 * The standard, defensible way to bound this on a bare-metal system:
 * worst-case latency = (longest real duration BOTH I and F stay
 * masked, anywhere in this codebase) + a small, fixed, well-documented
 * hardware vector-fetch cost (a handful of ARM1176 cycles, negligible
 * next to any microsecond-scale software window -- not itself worth
 * measuring dynamically).
 *
 * swi_fast_worst_us above already covers the FAST syscalls (#2/#3/#4
 * -- dhruva_mutex_unlock/dhruva_prio_lock/dhruva_prio_unlock), and its
 * own header comment explicitly says why #0/#1's blocking path is
 * excluded there: a blocked call can resume via a LATER, separate
 * trap instance, so a plain start/end bracket around the WHOLE syscall
 * would measure unrelated blocked time, not trap/masking overhead.
 * That exclusion left exactly the two genuinely masked-the-whole-time
 * windows this project has never measured: `task_sleep_ticks_impl`'s
 * own scheduling decision (always taken, no fast path) and `dhruva_
 * mutex_lock_impl`'s own genuinely-contended branch (dml_contended) --
 * both mask via `cpsid if` well before this point and stay masked
 * continuously through `scheduler_pick_next` up to the SAME function's
 * own final restore, which is what actually re-enables I/F (see each
 * site's own stamp comment below for why measuring the LOCAL bracket,
 * not "whichever task's restore eventually runs," is a sound proxy:
 * every restore tail in this project is the same small, fixed-cost
 * instruction sequence).
 *
 * irq_mask_worst_us is the single, combined worst-case across BOTH
 * sites -- the real number `docs/RTOS_GAP_ANALYSIS.md`'s own worst-
 * case-interrupt-latency claim should cite, feeding test/
 * schedulability_analysis.py the same way swi_fast_worst_us/measured_
 * ctxsw_handoff_ms already do. */
.global irq_mask_worst_us
irq_mask_worst_us:
    .word 0
.global irq_mask_total_us
irq_mask_total_us:
    .word 0
.global irq_mask_count
irq_mask_count:
    .word 0
irq_mask_start_us:
    .word 0

/* Task #253 Phase 3 bug-B investigation (2026-09-19) -- see task_sleep_
 * ticks_impl's own comment at its diagnostic insertion site. .bss's
 * zero-init is a harmless starting value: every read of this word is
 * gated behind the SAME function invocation's own prior write (the
 * store happens unconditionally right before `bl scheduler_pick_next`;
 * the gated read happens right after, on the same straight-line path),
 * so the initial value is never actually observed either way. */
sleep_ticks_diag_last_outgoing:
    .word 0
/* Task #253 Phase 3 bug-B investigation (2026-09-19) -- caps sleep_
 * ticks_diag_print at 8 total firings, see that print's own call site
 * for the full "why". .global so kernel/arch/armv6/fiq_entry.S's own matching
 * diagnostic (investigating whether task_a's SECOND, tick-driven
 * resume ever reaches that restore path at all) can share the same
 * cap rather than doubling the cumulative print cost. */
.global sleep_ticks_diag_fire_count
sleep_ticks_diag_fire_count:
    .word 0
mutex_block_start_tick_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
                        /* tick_count at the moment task[i] most
                         * recently blocked in dhruva_mutex_lock --
                         * parallel to sleep_until_table (MAX_TASKS=16
                         * entries), read back by dhruva_mutex_unlock
                         * when it hands ownership to task[i] to compute
                         * how long it actually waited. Not meaningful
                         * for a task that has never blocked (reads 0,
                         * i.e. "tick 0" -- harmless, since this table is
                         * only ever READ for a task dhruva_mutex_unlock
                         * is actively waking from mutex_waiters_table,
                         * which can only be set by dhruva_mutex_lock
                         * having already written this entry first). */

/* Round 184 (2026-09-12): dynamic-priority AGING, closing the exact gap
 * round 83's own comment left undocumented-away ("naive fixed-priority
 * scheduling with no round-robin among equal/lower priorities and no
 * aging" -- docs/TODO.md). Round 75 already fixed fairness among tasks
 * TIED at the same priority; this closes the other half: a lower-
 * priority ready task that is NEVER tied with anything, permanently
 * outranked by an always-ready higher-priority task, still deserves a
 * bounded worst-case wait, not an unbounded one.
 *
 * Mechanism: ready_wait_ticks_table[i] counts consecutive scheduling
 * decisions where task i was READY but NOT the one picked; reset to 0
 * the instant it IS picked. scheduler_pick_next's fair (non-ceiling-
 * boosted) path computes an "aged priority" = eff_prio[i] - min(eff_
 * prio[i], ready_wait_ticks[i] >> AGING_SHIFT) for ranking purposes
 * ONLY -- this table is never written into eff_prio_table itself, so
 * dhruva_prio_lock/unlock's and dhruva_mutex_lock/unlock's own boost/
 * restore bookkeeping (which both read AND write eff_prio_table
 * directly, assuming it reflects only real ceiling/inheritance boosts)
 * stays exactly correct, completely unaware aging exists. The `min()`
 * clamp means a starved task's aged priority can fall to 0 (this
 * scheme's best) but never below it -- aging brings a starved task UP
 * TO PARITY with whatever's currently contending, never past it, and
 * round 75's existing round-robin tie-breaking is what actually gives
 * it a turn once tied. With AGING_SHIFT below, a task at priority N
 * reaches parity with priority 0 after N * 16 ticks of being passed
 * over -- e.g. LOW (priority 2) waits at most ~32 ticks.
 *
 * Deliberately does NOT apply to the ceiling-boosted-incumbent path
 * (spn_old_algorithm): that path exists specifically so ties favor the
 * incumbent unconditionally while it holds a ceiling-protected lock --
 * see this file's own top-of-file comment. Aging touching that
 * decision at all would silently reopen the exact race the ceiling
 * protocol exists to prevent, so it's routed around entirely rather
 * than reasoned about ad hoc.
 *
 * Deliberately DOES apply to every ready task except idle (index
 * IDLE_TASK_INDEX below) -- including the GC/best-effort band (index
 * 4, priority 3). This is a considered tradeoff, not an oversight:
 * DHRUVA_ARCHITECTURE.md's own "never above any hard-RT task" note is
 * a convention for how *new static priority numbers* get assigned, not
 * an instantaneous runtime invariant -- and unbounded GC starvation is
 * itself a real bug (a GC that provably never runs under sustained
 * hard-RT load can exhaust memory). Idle is the one hard exclusion:
 * running idle ahead of ANY genuinely ready task is never correct
 * regardless of how long idle has waited, so idle's own counter is
 * simply never incremented, permanently pinning its aged priority at
 * its true one (4). */
.equ IDLE_TASK_INDEX, 3
.equ AGING_SHIFT, 13        /* 13 at a 1 ms tick (P2): keep ~8 s per priority level; see SCHED_TICK_US */        /* 16 ticks of being passed over = 1 priority
                            * level of aging credit; tunable, not
                            * derived from any hardware constant */
.equ AGING_CAP, (64 << AGING_SHIFT)   /* 2026-11-30: scales with AGING_SHIFT (1024 at 4; at 13 a fixed 1024 made the aging bonus always 0). Saturate the raw counter well above any
                            * value that could still change the aged-
                            * priority formula's outcome (max real
                            * priority in use today is 4, needing at
                            * most 4 << AGING_SHIFT = 64 ticks of credit
                            * to fully saturate its own bonus) -- purely
                            * defense in depth against an unbounded
                            * 32-bit counter, not load-bearing for
                            * correctness. */
.equ MAX_DOMAIN_TASK_INDEX, 14  /* round 192: task indices 0-14 map to
                            * ARMv6 domains 1-15 (domain = index+1,
                            * domain 0 reserved for kernel/shared); index
                            * 15 (MAX_TASKS-1) has no 16th domain
                            * available -- see mmu_l2_table_task_domains'
                            * own comment in kernel/arch/armv6/mmu_init.S for the full
                            * design and why this is an honest, currently
                            * -inert limitation, not a bug. */
ready_wait_ticks_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0

/* Round 189 (2026-09-12): per-task CPU-time accounting, real and
 * always-on regardless of whether any task has a declared deadline/
 * budget yet (none do -- docs/RTOS_GAP_ANALYSIS.md's own "no deadline-
 * miss detection" item is correctly scoped there as blocked on a real
 * periodic workload to make a MISS meaningful; this is deliberately
 * NOT that -- it's the measurement primitive future deadline/budget
 * work will need, buildable and useful today on its own). Incremented
 * once per scheduler_pick_next decision, attributing that tick to
 * whichever task was `current_task` AT THE START of the decision --
 * the same "one tick of CPU" sampling convention `tick_count` itself
 * already uses, and correct regardless of which of the two tie-
 * breaking algorithms below actually runs, or whether the pick
 * changes at all (a task re-picked repeatedly just keeps accruing,
 * correctly). */
task_run_ticks_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0

/* ROUND 2026-09-18 (RTOS true-compliance pass, task #241): the
 * measurement primitive round 189's own comment above said this would
 * need -- a real, periodic demo task set now exists with real declared
 * deadlines (schedulability_analysis.py's own dhruvaos_demo_task_set_
 * analysis, task #240/226), so "blocked on a real workload" no longer
 * applies.
 *
 * Deliberately does NOT touch scheduler_pick_next or scheduler_switch_
 * from_irq at all -- this project's own established, hard-learned
 * discipline for that exact function (see its own header comment, and
 * task #240's own incident earlier this same round: unverified
 * assembly written directly into this path was found broken and
 * reverted). Built entirely as an independent OBSERVER instead,
 * exactly like Gap B's shadow-model: read-only accessors below expose
 * ready_wait_ticks_table (round 184, already-safe, already-existing)
 * to vani code, which does the actual miss-detection logic from
 * irq_dispatch's own top -- the same safe vantage point Gap B's own
 * shadow check already uses.
 *
 * task_deadline_ticks_table: 0 = no declared deadline for this task
 * (don't check it) -- a real deadline is always >= 1 tick for every
 * task that has one, so 0 is an unambiguous "unset" sentinel, same
 * reasoning as mutex_handoff_t0's own comment.
 *
 * Honest imprecision, stated plainly: ready_wait_ticks_table counts
 * scheduling DECISIONS a ready task was passed over, not strictly
 * "ticks" -- task_sleep_ticks/dhruva_mutex_unlock trigger extra
 * decisions outside the timer-tick path too (see Gap B's own comment).
 * A tick-based deadline compared against this is a real, CONSERVATIVE
 * bound (fires at or before the true tick-based deadline would be
 * exceeded, never after, since decisions can only happen MORE often
 * than once per tick, never less) -- not an exact tick count, and not
 * claimed as one. */
task_deadline_ticks_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
task_deadline_worst_wait_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
                        /* longest ready_wait_ticks_table value ever
                         * observed for task[i] while it had a declared
                         * deadline -- a real worst-case-wait watermark,
                         * not an estimate. */
task_deadline_miss_count_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
                        /* incremented exactly once per overrun episode
                         * (edge-triggered on ready_wait_ticks_table[i]
                         * == task_deadline_ticks_table[i], not >=,
                         * since the counter increments by exactly 1
                         * per decision -- see irq_dispatch's own call
                         * site for the exact check). */

/* ROUND 2026-09-20 (RTOS true-compliance follow-up): per-thread
 * execution-time supervision -- a real, still-open gap the audit's own
 * RTOS_GAP_ANALYSIS.md named directly: "No per-thread execution-time
 * supervision, only a system-wide watchdog... CMSIS-RTOS2's 'thread
 * watchdog' pattern (a per-thread timeout, checked independently) is
 * the standard reference design." task_deadline_ticks_table above
 * (task #241) answers a DIFFERENT question -- "how long has a READY
 * task been kept WAITING to be scheduled" (starvation/priority-
 * inversion) -- and is structurally blind to the failure this table
 * exists for: a task that IS running (or genuinely, correctly
 * blocked) but has stopped making its own real forward progress,
 * which never shows up in ready_wait_ticks_table at all (a running
 * task's own "ready wait" is always 0).
 *
 * task_heartbeat_last_tick_table: tick_count at the moment task[i]
 * last voluntarily gave up the CPU for a real, sanctioned reason --
 * task_sleep_ticks_impl (which ALWAYS blocks, no fast path) or
 * dhruva_mutex_lock_impl's own genuinely-contended branch (a real
 * wait for a resource, not a bug) -- see each function's own stamp
 * site below. Deliberately NOT stamped by dhruva_mutex_lock's own
 * fast/uncontended path, dhruva_prio_lock/unlock, or any other
 * syscall: those are point-in-time calls a genuinely stuck task
 * (looping forever without ever reaching its own next real
 * task_sleep_ticks/blocking-mutex call) could still make repeatedly,
 * which would defeat the whole point of this check by looking like
 * proof of life when it isn't.
 *
 * task_heartbeat_bound_table: 0 = not supervised (task_d/IDLE's own
 * permanent value -- it never calls task_sleep_ticks at all, using
 * cpu_wfi() instead, so it structurally can't have a heartbeat here;
 * an idle thread isn't watchdog-supervised in the CMSIS-RTOS2 model
 * either). Every other task gets a real, generous multiple of its own
 * declared wake period (task_heartbeat_init, kernel_main.vani) --
 * generous specifically to absorb legitimate scheduling jitter and
 * blocking (this demo set's own measured worst mutex-handoff latency
 * is 174us, task_e/task_f's own measured worst blocking terms are
 * 50ms/325.6ms respectively -- all comfortably under one 500ms tick)
 * without ever false-triggering on normal operation.
 *
 * task_heartbeat_stuck_count_table: incremented once per overrun
 * episode the SAME edge-triggered discipline task_deadline_miss_
 * count_table above uses (see scheduling_decision_prelude's own check,
 * kernel_main.vani) -- detection and reporting only, matching task
 * #241's own scope; a real recovery ACTION (distinct from detection)
 * was task #271's own separate scope, DONE 2026-09-20:
 *
 * task_wcet_enforce_evicted_count_table: a task that overruns its own
 * heartbeat bound is forced OFF the CPU, not just counted -- scheduling_
 * decision_prelude sets sleep_until_table[i] = now + bound (the exact
 * same "not ready" mechanism task_sleep_ticks_impl itself already uses
 * and scheduler_pick_next already trusts), so the very next scheduler_
 * pick_next call in this same tick skips it, same as any other blocked
 * task. Self-healing: the task becomes ready again automatically once
 * the cooldown elapses, no kill/reset machinery needed. Deliberately
 * SKIPPED whenever ceiling_depth_table[i] > 0 (task is genuinely
 * holding a ceiling-protected critical section) OR task_holds_any_
 * mutex_get_at(i) == 1 (task genuinely holds a regular priority-
 * inheritance mutex, dhruva_mutex_lock -- a different mechanism, not
 * tracked by ceiling_depth_table at all) -- evicting a holder of
 * EITHER kind without also releasing what it holds would strand every
 * other task waiting on that same resource, a strictly worse outcome
 * than the overrun itself; those cases still increment the stuck
 * counter above (detected) but not this one (not enforced), an
 * intentional, honestly-scoped gap matching this project's own
 * established pattern of narrowing enforcement to cases it can act on
 * safely rather than enforcing everywhere and accepting a worse
 * failure mode. This is effectively ARINC 653's "freeze the
 * overrunning partition until the next window" applied per-task
 * instead of per-partition.
 *
 * ROUND 2026-09-20 (task #280 follow-up): the mutex-holder half of
 * this skip is NEW -- task #280's own live QEMU verification (`fault
 * stuckmutex`) found the gate only ever checked ceiling_depth_table,
 * so a stuck mutex holder WAS being evicted (unlike a stuck ceiling
 * holder), which could only delay its own progress toward releasing
 * the mutex everyone else was waiting on. See task_holds_any_mutex_
 * get_at's own header comment above for the accessor this adds. */
task_heartbeat_last_tick_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
task_heartbeat_bound_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
task_heartbeat_stuck_count_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
task_wcet_enforce_evicted_count_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0

/* ROUND 2026-09-18 (task #253, RTOS true-compliance pass): real USR-
 * mode task execution needs its own per-task state, separate from
 * everything above -- r13_usr/r14_usr (the "user stack pointer"/"user
 * link register") are banked PER PROCESSOR MODE, not per task: there
 * is exactly ONE physical r13_usr in this whole CPU, shared by every
 * USR-mode task, the same way there is exactly one r13_svc shared by
 * every task's own kernel-side execution. Whichever task is CURRENTLY
 * resumed into USR mode owns whatever r13_usr physically holds right
 * now -- so every place in this project that resumes a DIFFERENT task
 * (task_sleep_ticks, dhruva_mutex_lock/_unlock, irq_entry.S,
 * fiq_entry.S, start_multitasking) must explicitly reload r13_usr from
 * THIS task's own saved value before jumping back into its USR-mode
 * code, exactly the same reasoning that already makes r13_svc/sp_table
 * necessary for the SVC-mode case -- see scheduler_restore_usr_sp's
 * own comment below for where this actually happens, and irq_entry.S/
 * fiq_entry.S's own new mode-aware capture logic for where usr_sp_
 * table gets WRITTEN (a USR-mode task's own live sp_usr, captured the
 * instant IRQ/FIQ interrupts it -- the ONLY other place r13_usr can
 * change without going through this table).
 *
 * is_usr_mode_task: 0 = this task index runs in SVC mode, unchanged
 * from every task in this project before this round (every restore
 * site's new usr_sp restore step is a harmless no-op for these).
 * 1 = this task index runs in USR mode -- today, ONLY task index 3
 * (task_d/IDLE, IDLE_TASK_INDEX above) is ever set to 1: IDLE is the
 * one task that calls none of the ~65 real privileged call sites
 * (task_sleep_ticks/dhruva_mutex_lock/_unlock/dhruva_prio_lock/
 * _unlock/task_create), so it's the one task that can run in genuine
 * USR mode WITHOUT also needing a working SWI syscall trap yet (see
 * docs/RTOS_GAP_ANALYSIS.md's own task #253 entry for the fuller
 * design and why the other 5 fixed tasks + task_create's dynamic
 * tasks stay SVC-mode for now, a deliberate, honestly-scoped stopping
 * point, not an oversight). */
.align 2
/* .global on both: irq_entry.S/fiq_entry.S's own new mode-aware
 * capture logic references usr_sp_table directly by symbol
 * (cross-file). is_usr_mode_task itself is only ever read via the
 * is_usr_mode_task_get_at accessor from elsewhere, but marked .global
 * anyway for consistency and in case a future direct reference needs
 * it (harmless either way).
 *
 * All-zero here (BUG caught by the assembler itself, not live testing:
 * `.bss` cannot hold a non-zero initializer -- "attempt to store
 * non-zero value in section `.bss'", a real error, not a warning, the
 * first build attempt with task index 3 hardcoded to 1 right in this
 * table failed on) -- task_d_init_stack_usr below sets index 3's
 * entry to 1 explicitly at boot time instead, the same "set it
 * explicitly rather than rely on .bss's own zero-init" discipline
 * task_create's own sleep_until_table comment already uses. */
.global is_usr_mode_task
.global usr_sp_table
is_usr_mode_task:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
usr_sp_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0

/* Task #253 redesign attempt 4 (2026-09-20): 2-word scratch for
 * scheduler_restore_usr_sp's own combined sp_usr+lr_usr restore below --
 * see that function's own header comment for the full design. Dedicated
 * (not shared with irq_usr_capture_scratch/fiq_usr_capture_scratch) for
 * the same reason those two are dedicated to their own files: this
 * function can never race a concurrent user of ITS OWN scratch, by
 * construction (it always runs to completion, uninterrupted by its own
 * caller's own masking -- every call site holds `cpsid if` or an
 * exception's own automatic masking across this call), but sharing a
 * buffer with irq_entry.S/fiq_entry.S's own capture-side scratch would
 * require reasoning about their independence all over again for no
 * benefit. */
.align 2
usr_sp_lr_restore_scratch:
    .word 0, 0

/* Task #253 Phase 3 (2026-09-18): the SWI syscall trap's own per-task
 * resume state -- see kernel/arch/armv6/swi_entry.S's own header comment for the
 * full design. usr_sp_table above already solves this exact problem
 * (a single physical banked register shared by every task) for
 * r13_usr; these two solve the SAME problem for SPSR_svc and lr_svc,
 * which get clobbered by ANY intervening SWI/exception from another
 * task while this one is blocked inside a syscall (task_sleep_ticks_
 * impl/dhruva_mutex_lock_impl's own blocked path can take arbitrarily
 * long, during which many OTHER tasks' own syscalls and timer FIQs
 * may run) -- captured once, at SWI entry, before dispatching to the
 * real privileged function; restored once, at the very end of every
 * syscall (whether it returned immediately or blocked and resumed
 * much later), keyed on current_task so it's correct regardless of
 * which task is ACTUALLY resuming by the time that final restore
 * runs. */
.global usr_resume_spsr_table
.global usr_resume_pc_table
usr_resume_spsr_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
usr_resume_pc_table:
    .word 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0

.section ".text"

.global task_run_ticks_get_at
task_run_ticks_get_at:
    ldr r1, =task_run_ticks_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

/* 2026-12-01: task_run_ticks_table[r0] += r1 -- tickless idle credits the
 * ticks it skipped to the idle task (kernel_main.vani), so CPU-load and
 * per-task run accounting stay right. Caller has interrupts masked
 * (FIQ / IRQ context). */
.global task_run_ticks_add_at
task_run_ticks_add_at:
    ldr r2, =task_run_ticks_table
    ldr r3, [r2, r0, lsl #2]
    add r3, r3, r1
    str r3, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global task_deadline_ticks_table_get_at
task_deadline_ticks_table_get_at:
    ldr r1, =task_deadline_ticks_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_deadline_ticks_table_set_at
task_deadline_ticks_table_set_at:
    ldr r2, =task_deadline_ticks_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

/* TASK #356 (2026-10-15): the new spn_shadow_fingerprint_baseline
 * state/accessors added further down this file pushed this section's
 * automatic end-of-file literal pool more than 4KB away from the
 * `ldr =symbol` pseudo-ops just above -- a real assembler error
 * ("pool needs to be closer"), not a false alarm. This .ltorg forces
 * an EARLIER pool emission right here, close enough for those three
 * instructions to reach; later code (including the new accessors)
 * gets served by the next pool (explicit or the file's own automatic
 * end-of-section one) same as before. First .ltorg this file has
 * ever needed -- previously always small enough for gas's own
 * automatic placement to stay in range on its own. */
.ltorg

.global task_deadline_worst_wait_table_get_at
task_deadline_worst_wait_table_get_at:
    ldr r1, =task_deadline_worst_wait_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_deadline_worst_wait_table_set_at
task_deadline_worst_wait_table_set_at:
    ldr r2, =task_deadline_worst_wait_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global task_deadline_miss_count_table_get_at
task_deadline_miss_count_table_get_at:
    ldr r1, =task_deadline_miss_count_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_deadline_miss_count_table_increment_at
task_deadline_miss_count_table_increment_at:
    ldr r1, =task_deadline_miss_count_table
    ldr r2, [r1, r0, lsl #2]
    add r2, r2, #1
    str r2, [r1, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

/* Accessors for task_heartbeat_last_tick_table/task_heartbeat_bound_
 * table/task_heartbeat_stuck_count_table -- see those tables' own
 * header comment above for the full design. Same shape as every other
 * accessor in this file. */
.global task_heartbeat_last_tick_table_get_at
task_heartbeat_last_tick_table_get_at:
    ldr r1, =task_heartbeat_last_tick_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_heartbeat_last_tick_table_set_at
task_heartbeat_last_tick_table_set_at:
    ldr r2, =task_heartbeat_last_tick_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global task_heartbeat_bound_table_get_at
task_heartbeat_bound_table_get_at:
    ldr r1, =task_heartbeat_bound_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_heartbeat_bound_table_set_at
task_heartbeat_bound_table_set_at:
    ldr r2, =task_heartbeat_bound_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global task_heartbeat_stuck_count_table_get_at
task_heartbeat_stuck_count_table_get_at:
    ldr r1, =task_heartbeat_stuck_count_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_heartbeat_stuck_count_table_increment_at
task_heartbeat_stuck_count_table_increment_at:
    ldr r1, =task_heartbeat_stuck_count_table
    ldr r2, [r1, r0, lsl #2]
    add r2, r2, #1
    str r2, [r1, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global task_wcet_enforce_evicted_count_table_get_at
task_wcet_enforce_evicted_count_table_get_at:
    ldr r1, =task_wcet_enforce_evicted_count_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global task_wcet_enforce_evicted_count_table_increment_at
task_wcet_enforce_evicted_count_table_increment_at:
    ldr r1, =task_wcet_enforce_evicted_count_table
    ldr r2, [r1, r0, lsl #2]
    add r2, r2, #1
    str r2, [r1, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

/* TASK #357 follow-up (2026-10-16): second .ltorg this file has ever
 * needed -- adding resume_pc_sentinel_check (further down this same
 * file) pushed the run of `ldr rX, =table_name` accessors between here
 * and the first .ltorg (above) far enough that gas's own automatic
 * pool placement could no longer reach them (same "pool needs to be
 * closer" error the first .ltorg's own comment already explains).
 * Pure assembler bookkeeping -- forces gas to place the literal
 * constants pending since the last .ltorg here instead of further
 * down; no effect on emitted instruction semantics or runtime
 * behavior. */
.ltorg

/* ROUND 2026-09-20 (task #271): the two real enforcement primitives --
 * ceiling_depth_table_get_at (read-only, same shape/safety class as
 * Gap B's own eff_prio_table_get_at etc. above -- a plain single-
 * instruction table read, never calls scheduler_pick_next itself, so
 * none of round 75's own white-box-test crash risk applies here) lets
 * scheduling_decision_prelude check "is this task genuinely holding a
 * ceiling-protected section" before deciding whether eviction is safe.
 * sleep_until_table_set_at is the eviction mechanism itself: same
 * shape as task_heartbeat_last_tick_table_set_at (r0=index, r1=value),
 * writing the exact table scheduler_pick_next's own "ready" gate
 * already reads on every decision -- no new control-flow path in the
 * scheduler itself, just feeding its existing, already-trusted input. */
.global ceiling_depth_table_get_at
ceiling_depth_table_get_at:
    ldr r1, =ceiling_depth_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

/* ROUND 2026-09-20 (task #280 follow-up): mutex-holder analogue of
 * ceiling_depth_table_get_at above -- task #280's own live QEMU
 * verification (fault stuckmutex) found a real asymmetry: the
 * eviction-skip gate above protects a ceiling holder (checked via
 * ceiling_depth_table) but had NO equivalent check for a task holding
 * a regular priority-INHERITANCE mutex (dhruva_mutex_lock), a
 * genuinely different mechanism this codebase deliberately does NOT
 * track in ceiling_depth_table at all. Forcibly evicting a mutex
 * holder mid-critical-section doesn't release the mutex -- it only
 * delays the holder's own progress toward releasing it, the exact
 * same "strictly worse outcome" reasoning task_wcet_enforce_evicted_
 * count_table's own header comment already uses to justify skipping
 * ceiling holders. r0 = task index in; scans mutex_owner_table's
 * MAX_MUTEXES slots (a fixed, small, bounded loop -- 4 iterations
 * today) and returns 1 if r0 owns any of them, else 0. Task indices
 * are always < 16; mutex_owner_table's own "unlocked" sentinel is 255
 * (task_table_init's own seed value), so no valid task index can ever
 * collide with it. */
.global task_holds_any_mutex_get_at
task_holds_any_mutex_get_at:
    push {r4, r5, r6}
    mov r4, r0
    ldr r5, =mutex_owner_table
    mov r6, #0
.Ltask_holds_mutex_loop:
    cmp r6, #MAX_MUTEXES
    bge .Ltask_holds_mutex_not_found
    ldr r1, [r5, r6, lsl #2]
    cmp r1, r4
    beq .Ltask_holds_mutex_found
    add r6, r6, #1
    b .Ltask_holds_mutex_loop
.Ltask_holds_mutex_not_found:
    mov r0, #0
    b .Ltask_holds_mutex_done
.Ltask_holds_mutex_found:
    mov r0, #1
.Ltask_holds_mutex_done:
    pop {r4, r5, r6}
    mov r1, #0
    bx lr

/* Third .ltorg this file has needed (task #357 follow-up, 2026-10-18):
 * same "pool needs to be closer" reason as the first two (see their
 * own comments above) -- the resume_pc_sentinel_bad diagnostic dump
 * added further down this file pushed the literal pool for this
 * region's own `ldr =...` instructions (task_holds_any_mutex_get_at's
 * mutex_owner_table, etc.) out of GNU as's PC-relative range. */
.ltorg

.global sleep_until_table_set_at
sleep_until_table_set_at:
    ldr r2, =sleep_until_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

/* ROUND 2026-09-18 (RTOS/DharaFS safety-certification audit, Gap B):
 * read-only accessors for scheduler_pick_next's own input tables --
 * eff_prio_table/base_prio_table/sleep_until_table/ready_wait_ticks_
 * table/rr_last_picked. Exist for exactly one purpose: an independent,
 * side-effect-free vani-level REIMPLEMENTATION of scheduler_pick_
 * next's own decision algorithm (kernel_main.vani's scheduler_pick_
 * next_shadow_predict), cross-checked against what the REAL live
 * scheduler actually picks, entirely by OBSERVATION (current_task_get/
 * context_switch_count_get, both already existing, safe accessors) --
 * never by calling scheduler_pick_next itself. See that function's own
 * header comment for why: round 75 already tried a white-box test that
 * called scheduler_pick_next directly and found a real, never-fully-
 * root-caused crash (a wild SP jump ~200KB out, deep inside a wrapper's
 * own return path, even after fixing the more obvious r4-r7 AAPCS
 * clobber bug). These five accessors are plain, single-instruction
 * table reads -- zero risk, same shape and same r1-clearing discipline
 * as every other `_get_at`/`_get` accessor in this file (see context_
 * switch_count_get's own comment on why r1 must be explicitly zeroed,
 * not left as whatever garbage happened to be in it -- a real bug
 * found and fixed here once already). */
.global eff_prio_table_get_at
eff_prio_table_get_at:
    ldr r1, =eff_prio_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

/* Task #286 (2026-09-25): write counterparts for eff_prio_table/
 * ready_wait_ticks_table/rr_last_picked, same shape as sleep_until_
 * table_set_at above (r0=index, r1=value) -- Gap B's own original
 * accessors here were deliberately read-only ("an independent, side-
 * effect-free shadow model... never a direct call into the real
 * function, round 75's own... crash history"), but that constraint was
 * about never calling the REAL scheduler_pick_next with synthetic
 * state, not about the shadow predictor itself. scheduler_16_levels_
 * self_test (kernel_main.vani) needs these three to inject a full
 * synthetic 16-distinct-priority scenario into the SAME tables the
 * (already continuously live-validated) shadow predictor reads, run a
 * full ladder sweep through it, and restore every table to its exact
 * prior value before returning -- safe specifically because this only
 * ever runs during kernel_main's own single-threaded boot-time self-
 * test sequence, strictly before start_multitasking ever hands off, so
 * nothing else reads or depends on these tables while the injection is
 * live. */
.global eff_prio_table_set_at
eff_prio_table_set_at:
    ldr r2, =eff_prio_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global base_prio_table_get_at
base_prio_table_get_at:
    ldr r1, =base_prio_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global sleep_until_table_get_at
sleep_until_table_get_at:
    ldr r1, =sleep_until_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global ready_wait_ticks_table_get_at
ready_wait_ticks_table_get_at:
    ldr r1, =ready_wait_ticks_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

/* Task #286 -- see eff_prio_table_set_at's own header comment above
 * for the full "why" (scheduler_16_levels_self_test, kernel_
 * main.vani). Same shape as every other _set_at here. */
.global ready_wait_ticks_table_set_at
ready_wait_ticks_table_set_at:
    ldr r2, =ready_wait_ticks_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

.global rr_last_picked_get
rr_last_picked_get:
    ldr r0, =rr_last_picked
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global rr_last_picked_set
rr_last_picked_set:
    ldr r1, =rr_last_picked
    str r0, [r1]
    mov r1, #0
    bx lr

.global spn_shadow_predicted_task_get
spn_shadow_predicted_task_get:
    ldr r0, =spn_shadow_predicted_task
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_predicted_task_set
spn_shadow_predicted_task_set:
    ldr r1, =spn_shadow_predicted_task
    str r0, [r1]
    mov r1, #0
    bx lr

.global spn_shadow_ctxsw_baseline_get
spn_shadow_ctxsw_baseline_get:
    ldr r0, =spn_shadow_ctxsw_baseline
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_ctxsw_baseline_set
spn_shadow_ctxsw_baseline_set:
    ldr r1, =spn_shadow_ctxsw_baseline
    str r0, [r1]
    mov r1, #0
    bx lr

.global spn_shadow_tick_baseline_get
spn_shadow_tick_baseline_get:
    ldr r0, =spn_shadow_tick_baseline
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_tick_baseline_set
spn_shadow_tick_baseline_set:
    ldr r1, =spn_shadow_tick_baseline
    str r0, [r1]
    mov r1, #0
    bx lr

.global spn_shadow_syscall_baseline_get
spn_shadow_syscall_baseline_get:
    ldr r0, =spn_shadow_syscall_baseline
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_syscall_baseline_set
spn_shadow_syscall_baseline_set:
    ldr r1, =spn_shadow_syscall_baseline
    str r0, [r1]
    mov r1, #0
    bx lr

.global spn_shadow_fingerprint_baseline_get
spn_shadow_fingerprint_baseline_get:
    ldr r0, =spn_shadow_fingerprint_baseline
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_fingerprint_baseline_set
spn_shadow_fingerprint_baseline_set:
    ldr r1, =spn_shadow_fingerprint_baseline
    str r0, [r1]
    mov r1, #0
    bx lr

.global spn_shadow_mismatch_count_get
spn_shadow_mismatch_count_get:
    ldr r0, =spn_shadow_mismatch_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_mismatch_count_increment
spn_shadow_mismatch_count_increment:
    ldr r0, =spn_shadow_mismatch_count
    ldr r1, [r0]
    add r1, r1, #1
    str r1, [r0]
    mov r0, r1
    mov r1, #0
    bx lr

.global spn_shadow_prediction_valid_get
spn_shadow_prediction_valid_get:
    ldr r0, =spn_shadow_prediction_valid
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global spn_shadow_prediction_valid_set
spn_shadow_prediction_valid_set:
    ldr r1, =spn_shadow_prediction_valid
    str r0, [r1]
    mov r1, #0
    bx lr

/* Shared "who runs next" policy: the lowest eff_prio_table value among
 * tasks whose sleep_until_table <= tick_count (i.e. ready). Returns
 * r0 = the chosen task's sp and updates current_task -- does not touch
 * the stack itself (the caller has already saved everything that
 * matters before reaching here), so this is safe to freely clobber
 * r0-r9 (and now r12) in.
 *
 * Task 3 is a dedicated idle task (priority 3, worse than every real
 * task, never sleeps) -- the standard RTOS answer to "what runs when
 * nothing else is ready," and load-bearing for a subtler reason too:
 * it guarantees the scan below always has at least one real, ready
 * candidate to fall back to, so "nobody else happens to be ready right
 * now" can never silently re-select a task that just called task_
 * sleep_ticks to stop running (its own sleep request would otherwise
 * be completely ignored, looping it forever instead of ever truly
 * yielding -- found the hard way, an early Phase 2 bug).
 *
 * ROUND 75 UPDATE: this used to unconditionally favor whichever task
 * was already current_task on any tie (docs/RTOS_GAP_ANALYSIS.md's own
 * "No fairness among equal-priority ready tasks" gap -- two always-
 * ready tasks at the same priority, e.g. indices 2 and 5, meant index
 * 2 won forever and 5 could starve indefinitely, confirmed by reading
 * the old `cmp r6,r7 / movlt r7,r6 / movlt r8,r9` comparison directly).
 * Now rotates fairly among genuine ties via rr_last_picked -- BUT ONLY
 * when doing so is actually safe. It is NOT safe unconditionally: this
 * project's priority-CEILING protocol (dhruva_prio_lock/unlock, above)
 * depends specifically on ties favoring the incumbent whenever that
 * incumbent is the one currently holding a ceiling-boosted lock --
 * that is the entire mechanism by which a correctly-ceiling-assigned
 * mutex holder can never be preempted by a task arriving at the same
 * (boosted) effective priority (see this file's own top-of-file
 * comment on dhruva_prio_lock/unlock). Round-robin-ing that exact tie
 * would silently reintroduce the race the protocol exists to prevent.
 *
 * So: if current_task is ready AND currently boosted (eff_prio_table
 * < base_prio_table for it -- i.e. it holds a ceiling-protected lock
 * right now), this function falls back to the OLD "ties favor the
 * incumbent" algorithm, completely unchanged, for that one decision.
 * Otherwise (current not ready, or ready but at its own true
 * priority), it uses the NEW round-robin-aware algorithm. Known,
 * accepted limitation: this only special-cases a BOOSTED CURRENT task,
 * not a hypothetical boosted NON-current task -- true of every mutex
 * this project exercises today (a task is only ever boosted while it
 * is the one actually running), but worth re-checking if a future
 * round (docs/TODO.md's DharaFS-concurrency item) ever has two
 * independent ceiling-protected critical sections active concurrently
 * on different tasks.
 *
 * NOT self-tested directly (round 75): a white-box test calling this
 * function against controlled table state (via a `.global` escape
 * hatch + TEST-ONLY setters, all since removed) was attempted and
 * abandoned after finding a real, unresolved bug it triggered live --
 * this function freely clobbers r4-r7 as scratch without saving them,
 * safe for its actual callers below (both hand-written assembly in
 * this same file, which already account for it) but a genuine AAPCS
 * violation the instant anything following the standard C ABI (vani's
 * own generated code, which treats r4-r7 as callee-saved) calls it
 * directly -- corrupting live local state elsewhere with no fault at
 * the point of corruption. A wrapper saving/restoring r4-r11 around
 * the call fixed THAT bug specifically (confirmed via disassembly:
 * push/pop pairing was correctly balanced), but a second, deeper crash
 * remained (a real Data Abort inside the wrapper's own return path,
 * SP found jumping ~200KB to a wild, unmapped address for reasons not
 * fully root-caused despite extensive live tracing) that didn't
 * reproduce even with the wrapper fix in place. Given the actual
 * algorithm change above was already independently verified via full
 * live regression (phase4_milestone.py's own MUTEX-LOW/HIGH ceiling-
 * protocol demo trace, byte-for-byte unchanged from before this
 * round, plus correct task_create() slot ordering), shipping a
 * self-test that could crash the system was judged worse than having
 * no automated self-test for this specific property at all. If a
 * future round wants to add one, calling scheduler_pick_next (or any
 * wrapper around it) from vani-compiled code is the first suspect if
 * it reproduces this same failure mode again -- do not assume a
 * simple r4-r11 save/restore wrapper alone is sufficient without
 * re-verifying live under QEMU first. */
scheduler_pick_next:
    /* Round 65 hardening: this function freely uses r8-r11 as scratch
     * below (tentative-best index, loop counter, context_switch_count
     * bookkeeping) without ever saving/restoring them, on the theory
     * that it's always safe -- whichever task is "live" in these
     * registers at the call site has already had its full context
     * (r0-r12) saved elsewhere (irq_entry.S's relocate step, or this
     * same function's own sibling task_sleep_ticks/dhruva_mutex_unlock
     * frame-building) before this ever runs, and gets it restored
     * afterward regardless of what this function leaves in the live
     * registers. That reasoning is still believed correct, but a live
     * investigation (project memory: Dhruva round 65, the task_f
     * runtime-trap bug) directly observed r8 -- which sha256_compress
     * holds its own `w` message-schedule pointer in for its ENTIRE
     * execution, per an earlier round's own finding -- change value
     * across exactly this function's own entry/exit while a real IRQ
     * fired mid-computation, immediately preceding (within 1-2
     * instructions) a genuine wild-pointer Data Abort in the resumed
     * task. Never proven to be THIS specific clobber causing that
     * abort (the resumed task's own r8 read back correctly restored in
     * the same trace), but this is the one concrete, reproducible
     * anomaly found after extensive live tracing, sits exactly on the
     * interrupt-affected call path, and costs nothing to harden
     * defensively: explicitly preserve the caller's r8-r11 the same
     * way this project's own scheduler_switch_from_irq (which tail-
     * calls straight into this function) and irq_entry.S's own save/
     * restore already treat every other register. */
    push {r8, r9, r10, r11}
    ldr r0, =tick_count
    ldr r1, [r0]                  /* r1 = tick_count */
    ldr r2, =current_task
    ldr r3, [r2]                  /* r3 = current task index */
    ldr r4, =eff_prio_table
    ldr r5, =sleep_until_table

    /* Round 189: attribute this tick to whichever task was current
     * BEFORE this decision -- see task_run_ticks_table's own comment.
     * r6/r12 are free scratch here (not yet assigned any meaning this
     * early in the function). */
    ldr r12, =task_run_ticks_table
    ldr r6, [r12, r3, lsl #2]
    add r6, r6, #1
    str r6, [r12, r3, lsl #2]

    /* Round 75 gate, FIXED task #253 (2026-09-19): is current_task
     * ready right now, AND genuinely inside a ceiling-protected
     * critical section? If so, this decision MUST use the old "ties
     * favor the incumbent" algorithm -- see this function's own header
     * comment for why round-robin here would be a real correctness
     * regression, not just a style choice. Was "eff_prio[current] <
     * base_prio[current]" (a proxy that breaks for task_a/HIGH, whose
     * base_prio is already the system ceiling -- see ceiling_depth_
     * table's own header comment for the full incident); now a direct
     * read of ceiling_depth_table[current], set/cleared by dhruva_
     * prio_lock_impl/dhruva_prio_unlock_impl themselves, correct
     * regardless of what numeric priority the task holds. */
    ldr r6, [r5, r3, lsl #2]      /* sleep_until[current] */
    cmp r6, r1
    bgt spn_new_algorithm          /* current not ready -> no protection
                                    * needed, use the fair algorithm */
    ldr r12, =ceiling_depth_table
    ldr r7, [r12, r3, lsl #2]     /* ceiling_depth[current] */
    cmp r7, #0
    beq spn_new_algorithm          /* depth == 0 -> not in a critical
                                    * section, use the fair algorithm */

spn_old_algorithm:
    /* Unchanged from before round 75: ties favor the incumbent
     * unconditionally. Only reached when current_task is ready AND
     * genuinely inside a ceiling-protected critical section (task #253:
     * ceiling_depth_table[current] > 0, checked by the gate above --
     * NOT "boosted" in the old eff_prio-vs-base_prio sense, which broke
     * for task_a/HIGH; see this file's own ceiling_depth_table comment).
     * r7 held ceiling_depth[current] on entry here (just tested against
     * 0 above) -- re-seed explicitly with eff_prio[current], the value
     * this block's own tie-breaking loop actually needs. */
    ldr r7, [r4, r3, lsl #2]       /* seed = eff_prio[current] */
    mov r8, r3                     /* tentative best index = current */

    mov r9, #0
spn_loop:
    cmp r9, #16                    /* MAX_TASKS (round 54) -- indices
                                    * 6-15 are task_create's own free
                                    * slots, eff_prio=255 until
                                    * populated, which this loop's own
                                    * existing `cmp r6,r7 / movlt`
                                    * comparison already handles
                                    * correctly with no other change
                                    * needed (255 can never beat idle's
                                    * real priority 4, verified by
                                    * tracing this exact comparison) */
    bge spn_finish
    cmp r9, r3
    beq spn_next                   /* current already accounted for above --
                                    * skip so it can't out-tie itself */
    ldr r6, [r5, r9, lsl #2]      /* sleep_until[i] */
    cmp r6, r1
    bgt spn_next                   /* not ready -> skip */
    ldr r6, [r4, r9, lsl #2]      /* eff_prio[i] */
    cmp r6, r7
    movlt r7, r6
    movlt r8, r9
spn_next:
    add r9, r9, #1
    b spn_loop

spn_new_algorithm:
    /* Round 75: fair (round-robin) tie-breaking, safe here because
     * current_task is either not ready or not boosted (gated above).
     * Pass 1 -- find the lowest AGED priority (round 184: eff_prio[i]
     * minus its aging bonus, see this file's own ready_wait_ticks_table
     * comment) among ALL ready tasks (including current, which
     * competes on equal footing with everyone else in this path). Idle
     * (index 3, priority 4, never sleeps, never ages -- see
     * IDLE_TASK_INDEX) guarantees r7 always ends up <= 4, never the
     * empty-scan sentinel. r12 = &ready_wait_ticks_table, loaded once
     * here and still valid (read-only) through pass 2 below. */
    ldr r12, =ready_wait_ticks_table
    mov r7, #255                    /* min aged priority found so far */
    mov r9, #0
spn_p1_loop:
    cmp r9, #16
    bge spn_p1_done
    ldr r6, [r5, r9, lsl #2]       /* sleep_until[i] */
    cmp r6, r1
    bgt spn_p1_next                 /* not ready -> skip */
    ldr r6, [r4, r9, lsl #2]       /* eff_prio[i] */
    ldr r0, [r12, r9, lsl #2]      /* ready_wait_ticks[i] */
    mov r0, r0, lsr #AGING_SHIFT   /* r0 = aging bonus */
    /* 2026-12-01: aging only inside the best-effort band. Priorities 0-2
     * (hard-RT) never age; a best-effort task ages at most up to 3 --
     * before this a CPU-bound priority-2 task aged to 0 and took round-
     * robin turns ahead of a woken priority-0 task (measured: 46 ms). */
    cmp r6, #3
    movlt r0, #0
    blt 71f
    sub r6, r6, #3
    cmp r0, r6
    movgt r0, r6
    add r6, r6, #3
71:
    sub r6, r6, r0                  /* r6 = aged_prio[i] */
    cmp r6, r7
    movlt r7, r6
spn_p1_next:
    add r9, r9, #1
    b spn_p1_loop
spn_p1_done:
    /* 2026-11-30 round-robin QUANTUM: if the current task is still ready
     * and ties for the best aged priority, keep it until it has run
     * rr_quantum_ticks (set at boot from sched_ms_to_ticks(10)) instead of
     * rotating on every tick -- at the 1 ms tick, equal-priority tasks
     * otherwise swap 1000x/s. A strictly better task still wins at once
     * (it would not tie at r7). Mirrored in scheduler_pick_next_shadow_
     * predict. */
    ldr r6, [r5, r3, lsl #2]       /* sleep_until[current] */
    cmp r6, r1
    bgt spn_rrq_rotate             /* current not ready */
    ldr r0, [r4, r3, lsl #2]       /* eff_prio[current] */
    ldr r8, [r12, r3, lsl #2]
    mov r8, r8, lsr #AGING_SHIFT
    cmp r0, #3                     /* same band rule as pass 1 */
    movlt r8, #0
    blt 72f
    sub r0, r0, #3
    cmp r8, r0
    movgt r8, r0
    add r0, r0, #3
72:
    sub r0, r0, r8                 /* aged_prio[current] */
    cmp r0, r7
    bne spn_rrq_rotate             /* not tied for best */
    ldr r6, =rr_slice_start_tick
    ldr r6, [r6]
    sub r6, r1, r6                 /* ticks in this slice */
    ldr r0, =rr_quantum_ticks
    ldr r0, [r0]
    cmp r6, r0
    bhs spn_rrq_rotate             /* slice used up */
    mov r8, r3                     /* keep running the current task */
    b spn_finish
spn_rrq_rotate:
    /* Pass 2 -- among ready tasks tied at r7 (the min AGED priority
     * just found), pick whichever comes first when scanning circularly
     * starting just AFTER rr_last_picked, so repeated ties rotate
     * through every tied contender in turn instead of always landing
     * on the same index. r9 here is an OFFSET (1..16) from
     * rr_last_picked, not a raw task index -- `and r6,r6,#15` folds it
     * back into 0-15 (valid since MAX_TASKS=16 is a power of 2). r8 is
     * used as scratch for the aging computation below (safe: nothing
     * reads r8's value in this path until it's deliberately written
     * with the final pick, either here or the fallback below). */
    ldr r10, =rr_last_picked
    ldr r11, [r10]                  /* r11 = last picked index */
    mov r9, #1
spn_p2_loop:
    add r6, r11, r9
    and r6, r6, #15                 /* r6 = candidate index */
    ldr r0, [r5, r6, lsl #2]       /* sleep_until[candidate] */
    cmp r0, r1
    bgt spn_p2_next                 /* not ready -> skip */
    ldr r0, [r4, r6, lsl #2]       /* eff_prio[candidate] */
    ldr r8, [r12, r6, lsl #2]      /* ready_wait_ticks[candidate] */
    mov r8, r8, lsr #AGING_SHIFT
    cmp r0, #3                      /* same band rule as pass 1 */
    movlt r8, #0
    blt 73f
    sub r0, r0, #3
    cmp r8, r0
    movgt r8, r0
    add r0, r0, #3
73:
    sub r0, r0, r8                  /* r0 = aged_prio[candidate] */
    cmp r0, r7
    bne spn_p2_next                 /* not at the min aged priority -> skip */
    mov r8, r6                      /* found this tick's pick */
    b spn_p2_found
spn_p2_next:
    add r9, r9, #1
    cmp r9, #16
    ble spn_p2_loop
    mov r8, #3                      /* unreachable in practice -- idle
                                    * (index 3) is always ready and
                                    * always <= min_prio, so pass 2
                                    * always finds a match within 16
                                    * steps; fall back to idle
                                    * explicitly rather than leaving r8
                                    * undefined if this is ever reached
                                    * anyway. */
spn_p2_found:
    str r8, [r10]                   /* rr_last_picked = this pick, so
                                    * the NEXT tie starts past it */

spn_finish:
    cmp r8, r3                     /* did the picked task actually
                                    * change from current? (r10/r11 are
                                    * free scratch here -- unused by
                                    * the rest of this function) */
    beq spn_no_switch
    ldr r10, =rr_slice_start_tick
    str r1, [r10]                  /* new task: its quantum starts now */
    ldr r10, =context_switch_count
    ldr r11, [r10]
    add r11, r11, #1
    str r11, [r10]
spn_no_switch:
    str r8, [r2]                   /* current_task = best index */

    /* Round 184: update ready_wait_ticks_table now that this decision
     * is final (r8). Runs regardless of which algorithm above made the
     * pick -- correct either way: under spn_old_algorithm (ceiling-
     * boosted incumbent), everyone else still correctly accrues wait
     * credit while genuinely passed over, and the incumbent (r8==r3)
     * still correctly resets to 0. A task that is not ready right now
     * (still asleep) is left untouched -- sleeping is voluntary, not
     * starvation, and waking from a long sleep must not hand out a
     * false aging credit for time it was never actually waiting to
     * run. IDLE_TASK_INDEX is permanently excluded (see this file's
     * ready_wait_ticks_table comment for why). r1 (tick_count), r5
     * (&sleep_until_table), and r8 (final pick, read-only from here) are
     * all still live and correct from earlier in this function. */
    ldr r12, =ready_wait_ticks_table
    mov r9, #0
aging_update_loop:
    cmp r9, #16
    bge aging_update_done
    cmp r9, #IDLE_TASK_INDEX
    beq aging_update_next          /* idle never ages -- see comment above */
    ldr r6, [r5, r9, lsl #2]       /* sleep_until[i] */
    cmp r6, r1
    bgt aging_update_next          /* not ready -> leave counter as-is */
    cmp r9, r8
    bne aging_update_bump
    mov r7, #0
    str r7, [r12, r9, lsl #2]      /* just picked -> reset its wait clock */
    b aging_update_next
aging_update_bump:
    ldr r7, [r12, r9, lsl #2]
    ldr r6, =AGING_CAP
    cmp r7, r6
    bge aging_update_next          /* already saturated -> leave */
    add r7, r7, #1
    str r7, [r12, r9, lsl #2]
aging_update_next:
    add r9, r9, #1
    b aging_update_loop
aging_update_done:

    /* Round 192: ARMv6 domain-based cross-task memory isolation --
     * write the DACR that makes r8 (the task just picked) the only
     * one whose own private stack domain is actually reachable this
     * tick, closing docs/RTOS_GAP_ANALYSIS.md's "no fault containment
     * between tasks" gap. See kernel/arch/armv6/mmu_init.S's own
     * mmu_l2_table_task_domains comment for the full design; this is
     * the ONE place that design's "restriction starts at the first
     * real scheduling decision" promise is actually kept. Domain 0
     * (bit0:1 of DACR) is unconditionally granted Client on every
     * write, matching mmu_init's own permanent choice for it (kernel/
     * shared memory -- code, globals, the heap, mutex/FS-queue state
     * -- must always stay reachable from every task, isolation only
     * targets each task's own PRIVATE stack). r8 (final pick) is
     * read-only here, still needed unmodified for the sp_table read
     * just below -- r6/r7/r9/r10/r11 are free scratch (aging loop
     * above is done with them). Runs unconditionally, whether or not
     * the pick actually changed from current -- an idempotent MCR
     * write is cheap, and always recomputing avoids any subtlety from
     * trying to skip it on a no-switch tick.
     *
     * Round 2026-09-17 (RTOS audit follow-up): a "skip this write when
     * r8==r3 (no real switch)" version was drafted here and then
     * REVERTED before it ever built, after tracing the actual call
     * pattern: irq_dispatch (kernel_main.vani) calls dacr_open_all()
     * UNCONDITIONALLY at the very top of EVERY IRQ, before even
     * checking timer-vs-UART-RX, setting DACR to "everything open"
     * (0x55555555). scheduler_switch_from_irq/scheduler_pick_next run
     * right after, on every single IRQ, no exceptions. That means DACR
     * is ALREADY dirtied by the time this function is entered on
     * essentially every real invocation -- a "skip when no switch"
     * version would have left DACR wide open (isolation silently
     * defeated) on precisely the common no-switch-tick case it was
     * meant to speed up, not a performance miss but a real correctness
     * regression. The genuine fix for task #191's own DACR-trap finding
     * has to start at dacr_open_all's OWN call site instead -- it's
     * unconditional for every IRQ even though the cross-task read it
     * exists for (stack_canary_check_all) only actually runs inside
     * irq_dispatch's own `was_timer_tick == 1` branch -- not here. Not
     * attempted this round; recorded as the real next step, not
     * silently dropped. */
    cmp r8, #MAX_DOMAIN_TASK_INDEX
    bgt dacr_no_domain          /* index 15 -- no 16th domain available,
                                 * fall back to domain-0-only (see
                                 * MAX_DOMAIN_TASK_INDEX's own comment) */
    add r9, r8, #1              /* r9 = this task's own domain (1-15) */
    mov r10, #1
    mov r11, r9, lsl #1         /* r11 = bit position = domain*2 */
    mov r10, r10, lsl r11       /* r10 = Client bit for this domain */
    orr r10, r10, #1            /* + domain 0 = Client, always */
    b dacr_stash
dacr_no_domain:
    mov r10, #1                 /* domain 0 Client only */
dacr_stash:
    /* BUG caught live (round 192's own first real-multitasking test):
     * the DACR write must NOT happen here. This function's own entry
     * pushed {r8-r11} onto "sp" -- at that point, and still right now,
     * "sp" is the OUTGOING task's own sp_svc; the ACTUAL stack-pointer
     * SWITCH to the newly-picked task's own stack only happens in the
     * CALLER, after this function returns. Writing the restricted DACR
     * here, before the matching `pop` below, closes the OUTGOING
     * task's own domain while "sp" is STILL pointing into it -- the
     * pop then tries to read from now-forbidden memory and takes a
     * genuine Domain Fault on this function's own epilogue. Confirmed
     * live: the very first real scheduling decision after boot faulted
     * on exactly this pop, address matching where THIS function's own
     * entry-push had just written, current_task already updated to the
     * newly-picked task despite the fault occurring on the OUTGOING
     * task's own memory. Fix: stash the computed value in r1 (dead by
     * this point -- tick_count's own copy, this function's last use of
     * it was the aging-update loop above) and defer the actual MCR
     * write until AFTER the pop, when "sp" no longer matters to this
     * function at all. */
    mov r1, r10

    ldr r6, =sp_table
    ldr r0, [r6, r8, lsl #2]      /* r0 = sp_table[best] -- must read
                                    * this before the pop below touches
                                    * r8, but r0 itself is untouched by
                                    * that pop either way */
    pop {r8, r9, r10, r11}         /* restore the caller's own values --
                                    * safe: still the OUTGOING task's own
                                    * domain, unchanged since this
                                    * function's own entry push used it */
    mcr p15, 0, r1, c3, c0, 0      /* NOW switch DACR -- nothing after
                                    * this point touches memory via "sp"
                                    * until the caller performs its own
                                    * stack-pointer switch */
    bx lr

/* i64 dacr_open_all() -- round 192's own escape hatch from the domain
 * restriction above, for genuine cross-task KERNEL diagnostics that
 * need to read every task's own memory, not just the current task's.
 * Found live, the hard way: stack_canary_check_all() (boot/stack_
 * canary.S), called from irq_dispatch on every real timer tick, reads
 * EVERY tracked task's own stack-base sentinel to catch an overflow --
 * exactly the kind of legitimate cross-task access this whole domain
 * scheme would otherwise break, and did, on literally the very first
 * tick after real multitasking began (a genuine Domain Fault, address
 * inside a task other than whichever was current -- proof the
 * mechanism itself works correctly, just applied one level too
 * broadly at first).
 *
 * Sets DACR back to mmu_init's own boot-time value (0x55555555, every
 * domain Client) -- safe and temporary: irq_dispatch (this function's
 * only caller) always runs BEFORE scheduler_switch_from_irq/
 * scheduler_pick_next within the same IRQ (irq_entry.S's own `bl irq_
 * dispatch` precedes `bl scheduler_switch_from_irq`), and scheduler_
 * pick_next unconditionally OVERWRITES DACR on every single
 * invocation -- so this "open everything" state can never leak into
 * actual task-level execution; it only ever lasts for the remainder of
 * irq_dispatch's own kernel-context IRQ handling, then gets correctly
 * re-restricted to whichever task is picked next before anything
 * task-specific ever runs again. The general principle this
 * establishes: IRQ HANDLER BODY code is kernel context (needs
 * unrestricted access, matching domain 0's own permanent-Client
 * status), only TASK BODY code running between scheduling decisions is
 * domain-restricted. */
.global dacr_open_all
dacr_open_all:
    ldr r0, =0x55555555
    mcr p15, 0, r0, c3, c0, 0
    mov r0, #0
    bx lr

/* void *scheduler_switch_from_irq(void *current_sp, i64 was_timer_tick)
 * Called only from kernel/arch/armv6/irq_entry.S, after it has saved the
 * interrupted task's full context. Records that context, advances
 * tick_count (once, but ONLY when was_timer_tick is nonzero), and
 * tail-calls the shared policy.
 *
 * BUG (round 4 audit, 2026-08-27): this function used to advance
 * tick_count unconditionally, on every call -- i.e. on every IRQ
 * entry, not just a real timer tick -- directly contradicting this
 * comment's own claim of "every timer tick, exactly once". A UART RX
 * interrupt (fires whenever a character is typed at the interactive
 * shell, entirely unrelated to the 500ms timer) advanced tick_count
 * exactly as much as a genuine tick. Since tick_count is this whole
 * scheduler's only notion of elapsed time -- every task_sleep_ticks
 * call and sleep_until_table comparison is defined in terms of it --
 * typing at the shell silently sped up every other task's sleep
 * system-wide, with no relationship to real elapsed wall-clock time.
 * Fixed by having irq_entry.S pass through irq_dispatch's own new
 * return value (1 iff this IRQ was actually the timer) as a second
 * argument here, and only incrementing when it's nonzero. */
/* 2026-11-28: ROOT CAUSE of the long-open "SENTINEL: corrupted resume
 * state" crash. A SWI enters SVC mode with IRQs masked by hardware but
 * FIQs (the timer tick) still enabled until swi_entry's first
 * instruction; a tick landing in that window switched the task out while
 * it was in SVC mode, and the exit path's `msr spsr_cxsf` + `ldm ... ^`
 * then left spsr_svc = that frame's 0x93. On resume swi_entry read 0x93
 * as the task's USER status word, so the SWI "returned to user mode" in
 * SVC with IRQs masked: the task then ran privileged, and its next SWI
 * clobbered the shared SVC state (resume PC = SVC-stack fill 0xC0C0C0C0,
 * a Thumb-mode jump, or the sentinel). Reproduced on real HW on demand
 * (`kernelupload net` with WiFi down: a tight loop of 4 mutex SWIs per
 * iteration), caught by swi_entry's privileged-SWI guard
 * (caller_cpsr=0x93, empty SVC stack).
 * Rule now: never preempt kernel code. A switch happens only when the
 * interrupted context was USR mode; otherwise the tick is counted and the
 * interrupted kernel code resumes (every SWI handler runs with IRQ+FIQ
 * masked after its first instruction and blocks only via explicit
 * yields, so this window is the only async SVC preemption).
 * r0 = context frame (word 0 = interrupted spsr), r1 = was_timer_tick. */
.global scheduler_switch_from_irq_if_usr
scheduler_switch_from_irq_if_usr:
    ldr r2, [r0, #0]
    and r2, r2, #0x1F
    cmp r2, #0x10
    beq scheduler_switch_from_irq
    /* 2026-12-02: an IRQ that interrupted kernel (non-USR) code cannot
     * switch tasks, so a task it woke waits for the next switch point.
     * Count it and keep the last interrupted cpsr + pc (irq_from_kernel_get)
     * so `latency show` can name the code. r2/r3 are scratch here. */
    ldr r2, =IRQ_FROM_KERNEL
    ldr r3, [r2, #0]
    add r3, r3, #1
    str r3, [r2, #0]
    ldr r3, [r0, #0]
    str r3, [r2, #4]
    ldr r3, [r0, #64]
    str r3, [r2, #8]
    cmp r1, #0
    beq scheduler_switch_from_irq_if_usr_stay
    ldr r2, =tick_count
    ldr r3, [r2]
    add r3, r3, #1
    str r3, [r2]
    ldr r2, =sched_svc_preempt_deferred_count
    ldr r3, [r2]
    add r3, r3, #1
    str r3, [r2]
scheduler_switch_from_irq_if_usr_stay:
    bx lr                       /* r0 unchanged: resume the same context */

.global sched_svc_preempt_deferred_count_get
sched_svc_preempt_deferred_count_get:
    ldr r0, =sched_svc_preempt_deferred_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global scheduler_switch_from_irq
scheduler_switch_from_irq:
    mov r9, r1                     /* stash was_timer_tick -- r1 is about
                                    * to be reused as scratch below */
    ldr r1, =current_task
    ldr r2, [r1]
    ldr r3, =sp_table
    str r0, [r3, r2, lsl #2]      /* sp_table[current] = current_sp */

    cmp r9, #0
    beq scheduler_switch_from_irq_skip_tick
    ldr r4, =tick_count
    ldr r5, [r4]
    add r5, r5, #1
    str r5, [r4]
scheduler_switch_from_irq_skip_tick:
    b scheduler_pick_next          /* tail call: its `bx lr` returns to
                                    * OUR caller (irq_entry.S) directly */

/* void task_sleep_ticks(i64 ticks)
 * Voluntarily gives up the CPU until at least `ticks` timer ticks have
 * elapsed. Builds its own full-context frame (unlike dhruva_prio_lock/
 * unlock, which never switch anything) because this task will not run
 * again until something else resumes it later, possibly a long time
 * and many other switches after this call returns control (from this
 * function's own perspective, "returns" and "gets resumed" are the
 * same event). ticks is a plain i64, so AAPCS's 64-bit-argument
 * register pairing applies (r0:r1) -- only r0 (the low 32 bits) is
 * used, since no tick count in this design remotely approaches 2^32. */
/* Task #253 Phase 3 (2026-09-19): re-wired to task_sleep_ticks_impl,
 * with all USR-mode-relevant callers routed through the SWI trampoline
 * (kernel/arch/armv6/swi_entry.S, task_sleep_ticks_syscall renamed back to task_
 * sleep_ticks) -- see that file's own header comment for the true-lr
 * fix already verified working here, and for the separate SD-driver/
 * shell-dispatch crash this round is now chasing down before trusting
 * the trap at scale again. */
.global task_sleep_ticks_impl
task_sleep_ticks_impl:
    /* Task #246 (RTOS true-compliance pass, 2026-09-18): `cpsid i` ->
     * `cpsid if` here and at every other scheduler-state critical
     * section in this file (dhruva_mutex_lock/_unlock, task_create) --
     * the timer tick is now routed to FIQ, which can genuinely preempt
     * this exact kind of SVC-mode critical section (FIQ is NOT masked
     * by a bare `cpsid i`, only by the interrupt controller's own
     * automatic entry-time masking while ALREADY inside an FIQ/IRQ
     * handler -- a plain SVC-mode function like this one needs to ask
     * for that protection explicitly). Restoring is unaffected: every
     * site here either restores the FULL saved CPSR via `msr cpsr_c`
     * (dhruva_mutex_lock/_unlock/task_create), or -- this function
     * specifically -- never restores the live CPSR at all, always
     * switching away instead, with the RESUMED task's own eventual
     * state coming from a hardcoded `0x13` staged into its own saved
     * frame below (confirmed by reading that line directly), never
     * derived from the live CPSR this `cpsid if` affects -- so this
     * change is safe with zero effect on resumed-task state either way.
     *
     * Round 65 hardening: unlike dhruva_mutex_lock's own blocked path
     * (see its header comment -- explicit `cpsid i` before touching
     * any shared scheduler state), this function never masked
     * interrupts across its own multi-instruction critical section
     * below (building this task's own switch-away frame, then writing
     * sleep_until_table/sp_table for `current_task`). A real timer
     * tick landing anywhere in that window drives irq_entry.S's own
     * concurrent save/scheduler-switch path on the SAME stack, racing
     * to write the SAME sp_table[current_task] entry this function is
     * still in the middle of populating. At the time this was written,
     * not proven to be the sole cause of the (then-)still-open task_f
     * runtime-trap bug (project memory: Dhruva round 65) -- but it was
     * a genuine, real race against concurrently-modified shared
     * scheduler state with no mutual exclusion, exactly the class of
     * bug this project's own dhruva_mutex_lock already guards against
     * in its own analogous path -- masking here is free (this function
     * always ends by switching away, never by a normal `bx lr` return,
     * so there's no "restore the caller's original mask" step needed:
     * the resumed task's own interrupt state is governed entirely by
     * the spsr this function stages into its own saved frame below,
     * not by the live cpsr at any point in this function).
     *
     * Round 68: the actual mechanism behind the INTERRUPT-DRIVEN
     * portion of that bug class is now understood and fixed -- see
     * irq_entry.S's own header comment (the saved frame's "lr" slot
     * used to conflate the interrupted task's true r14 with the resume
     * PC; any hand-written bare `bx lr` leaf -- ~300 of them project-
     * wide, every `boot/*_state.S` accessor -- interrupted mid-body
     * would resume with r14==pc and self-loop until it dereferenced
     * something unmapped). This masking stays in place regardless --
     * still a real, independent race worth closing on its own -- but
     * is very likely no longer load-bearing for the specific crash
     * class this comment originally described. Round 62f's own
     * separate finding that the SHA-256/PBKDF2 corruption could also
     * occur with ZERO interrupts (single-threaded boot, before enable_
     * irqs() ever runs) is NOT explained by the round-68 fix -- that
     * narrower mystery, if it's still reproducible, remains genuinely
     * open. */
    cpsid if
    /* Round 68: explicit 17-word (68-byte) frame -- spsr, pad, r0-r12,
     * true_lr, resume_pc -- replacing the old 16-word stmdb-built one.
     * See irq_entry.S's own header comment for the full "why" (the old
     * single "lr" slot conflated true_lr and resume_pc, harmless for a
     * VOLUNTARY switch like this one -- where they're legitimately the
     * SAME value, "whoever called task_sleep_ticks" -- but fatal for
     * irq_entry.S's involuntary path). Kept explicit `str` rather than
     * `stmdb` so the true_lr/resume_pc duplication is easy to see is
     * deliberate, not an oversight. */
    sub sp, sp, #68
    str r0, [sp, #8]
    str r1, [sp, #12]
    str r2, [sp, #16]
    str r3, [sp, #20]
    str r4, [sp, #24]
    str r5, [sp, #28]
    str r6, [sp, #32]
    str r7, [sp, #36]
    str r8, [sp, #40]
    str r9, [sp, #44]
    str r10, [sp, #48]
    str r11, [sp, #52]
    str r12, [sp, #56]
    str lr, [sp, #60]               /* true_lr (== resume point here) */
    str lr, [sp, #64]               /* resume_pc, same value duplicated */
    /* ARCHITECTURAL FIX (2026-09-19, task #253 scheduler-freeze
     * investigation): was `mov r2,#0x13` -- plain SVC mode, I and F
     * BOTH unmasked. This is genuinely wrong: resume_pc above lands in
     * `swi_return_to_usr` (kernel/arch/armv6/swi_entry.S), NOT directly in the
     * resumed task's own USR-mode code -- that function has its own
     * real bookkeeping to do first (current_task/is_usr_mode_task
     * lookups, the sp_usr restore via `scheduler_restore_usr_sp`,
     * reading usr_resume_spsr_table/usr_resume_pc_table) BEFORE its own
     * final `movs pc,lr` does the REAL transition back to the task's
     * true original mode and interrupt state (from usr_resume_spsr_
     * table, captured at the task's own original syscall entry).
     * Landing in this SVC-mode intermediate stop with I/F already
     * unmasked leaves a genuine, live race window: a real timer FIQ
     * landing anywhere inside `swi_return_to_usr`'s own few
     * instructions re-enters fiq_entry.S's own interrupted-context
     * capture, which reads `current_task` (ALREADY updated to the
     * task now being resumed, by this exact function's own
     * `scheduler_pick_next` call above) and captures THIS transient,
     * mid-bookkeeping SVC-mode state as if it belonged to that task,
     * clobbering its own `sp_table`/`usr_sp_table` entries with
     * garbage from a state that was never meant to be resumed
     * standalone. Confirmed live via GDB (task #253 investigation,
     * docs/TODO.md's own writeup): a real Data Abort, DFAR=0xFFFFFFF0,
     * a WRITE to a stack pointer that had become exactly NULL -- the
     * signature this exact race window would produce if the captured
     * "sp_usr" happened to be 0 the instant the tick landed. Fixed by
     * masking I and F (0x13 -> 0xD3) for this INTERMEDIATE landing
     * only -- `swi_return_to_usr`'s own final `movs pc,lr` still
     * restores the task's TRUE original interrupt state from usr_
     * resume_spsr_table regardless, so this change only closes the
     * race window, it does not change the resumed task's own eventual
     * live state at all. */
    mov r2, #0xD3
    str r2, [sp, #0]                 /* spsr */
    mov r3, #0x51                    /* pad = builder tag 0x51 (sleep) */
    str r3, [sp, #4]                 /* pad */
    mov r3, #0

    mov r4, sp                      /* r4 = this context's sp */
    ldr r5, =current_task
    ldr r6, [r5]
    ldr r7, =tick_count
    ldr r8, [r7]
    add r8, r8, r0                  /* wake_time = tick_count + ticks;
                                     * r0 is still the original arg --
                                     * untouched by the explicit stores
                                     * above, same as stmdb's own
                                     * read-only-source-list behavior */
    ldr r9, =sleep_until_table
    str r8, [r9, r6, lsl #2]

    ldr r9, =sp_table
    str r4, [r9, r6, lsl #2]        /* sp_table[current] = our saved sp */

    /* ROUND 2026-09-20 (RTOS true-compliance follow-up): proof-of-life
     * stamp for the new per-thread execution-time supervision check --
     * see task_heartbeat_last_tick_table's own header comment above for
     * the full design. task_sleep_ticks always reaches this point (no
     * fast/no-op path, unlike dhruva_mutex_lock below), so this stamp
     * is unconditional. r7 still points at tick_count's own address
     * (loaded above, never overwritten); r8 was consumed into wake_time
     * (tick_count+ticks) already stored to sleep_until_table two lines
     * up, so it's free to reuse -- reload the RAW tick_count fresh
     * rather than trying to reconstruct it by subtracting r0 back out
     * of the now-mixed wake_time value. */
    ldr r8, [r7]
    ldr r9, =task_heartbeat_last_tick_table
    str r8, [r9, r6, lsl #2]

    /* Task #253 Phase 3 bug-B investigation (2026-09-19, live A/B
     * re-attempt froze solid -- HIGH/MEDIUM/IDLE all stopped advancing,
     * not just the shell -- with task_a converted to USR mode, matching
     * this file's own long-documented open question: this exact block-
     * then-much-later-resume cycle "had literally never been exercised
     * by a genuinely USR-mode-originated call before task_a's or task_
     * b's own conversion attempts," per kernel_main.vani's own task_a
     * setup comment). Record the OUTGOING task index into memory
     * (cheap, unconditional, one store -- not gated, since this alone
     * can't corrupt anything or cost meaningfully more than the
     * existing sp_table store two lines above) so the gated print below
     * can report it without needing r6 to survive the upcoming `bl
     * scheduler_pick_next` (AAPCS says it should, as a callee-saved
     * register, but this exact file has hit that assumption being wrong
     * before -- not worth risking on a diagnostic meant to be trustworthy
     * evidence). */
    ldr r9, =sleep_ticks_diag_last_outgoing
    str r6, [r9]

    /* ROUND 2026-09-20: worst-case interrupt latency measurement start
     * -- see irq_mask_worst_us's own header comment above for the full
     * design. r0-r3/r9 are all free scratch here (r9's own last real
     * use, the diag store, is done; `bl scheduler_pick_next` below
     * clobbers r0-r3 anyway, its own return value arriving in r0). */
    ldr r0, =0x20003004               /* TIMER_CLO */
    ldr r0, [r0]
    ldr r1, =irq_mask_start_us
    str r0, [r1]

    /* TASK #352 SCHED SHADOW MISMATCH fix: tag this as a syscall-
     * triggered reschedule BEFORE the call -- see syscall_reschedule_
     * count's own header comment above. r2/r3 free here (r0/r1 just
     * loaded for the irq_mask_start_us stamp above, both already
     * written to memory, not needed again until scheduler_pick_next's
     * own return value lands in r0). */
    ldr r2, =syscall_reschedule_count
    ldr r3, [r2]
    add r3, r3, #1
    str r3, [r2]

    bl scheduler_pick_next
    mov sp, r0
    /* DIAG continued: moved to AFTER the `mov sp, r0` stack-pointer
     * switch above -- NOT a stylistic choice. `scheduler_pick_next`'s
     * own LAST action before returning is the round-192 DACR domain
     * switch, restricting memory access to the NEWLY PICKED task's own
     * domain (plus domain 0) -- see that function's own header comment.
     * The first version of this diagnostic ran its push/pop BEFORE this
     * `mov sp, r0`, meaning "sp" was still the OUTGOING task's own
     * stack pointer while DACR had ALREADY switched to the new task's
     * domain -- exactly the same bug class scheduler_pick_next's own
     * "BUG caught live" fix (see its comment: "the DACR write must NOT
     * happen here... closes the OUTGOING task's own domain while sp is
     * STILL pointing into it") already exists to prevent, reintroduced
     * here by this diagnostic's own push/pop. Live-reproduced: a real
     * Data Abort (status=0000082B, ARMv6 DFSR "Domain fault, Page"),
     * fault address squarely inside a DIFFERENT task's own domain,
     * reproduced identically whether or not task_a itself was in USR
     * or SVC mode -- proving this was never a USR-mode-specific bug at
     * all, just this diagnostic's own placement. Now that sp has
     * already been switched, any push/pop below operates on the newly-
     * picked task's own genuine, DACR-matching stack -- safe. Fires
     * only when the FRESH current_task read is 0 (task_a) -- i.e. only
     * on a real "task_a is about to resume" event, not on every single
     * call this function receives from every other task project-wide.
     * Bounded by construction: this can fire at most as often as task_a
     * itself is actually scheduled -- not the kind of unconditional
     * hot-path print this project's own history has been burned by
     * twice already this session (see docs/TODO.md's own SD write-
     * diagnostic entries). r0 no longer needs preserving across the
     * print -- its only job (holding the chosen task's sp) is already
     * done, consumed into sp itself by the `mov sp, r0` above.
     *
     * Gated behind the DEBUG log category (2026-10-02, user: "clean
     * boot with no uart messages for issues we already resolved" --
     * the lr_usr bug this diagnostic was built for is FIXED and real-
     * HW-verified, task #253/#262) -- same bit boot_debug_enabled()
     * checks in kernel_main.vani. `bl` safe here: lr was already
     * clobbered by `bl scheduler_pick_next` a few lines above and
     * nothing below this block depends on it. */
    bl log_state_get_mask
    tst r0, #16
    beq sleep_ticks_diag_skip
    ldr r1, =current_task
    ldr r1, [r1]
    cmp r1, #0
    bne sleep_ticks_diag_skip
    /* Capped at 8 firings total (2026-09-19, self-caught via phase4_
     * milestone.py): this print already delivered its verdict (task_a's
     * own involuntary resume works; the real remaining bug is elsewhere
     * -- see kernel_main.vani's own task_a setup comment). Left
     * uncapped, it fires on every task_a wake cycle project-wide
     * (~24/run measured), and its own cumulative blocking-UART cost
     * was enough to occasionally tip tlsecho past its blind SETTLE_S
     * budget (same class of regression as this session's own SD
     * force_data_mode_settle finding) -- confirmed via two otherwise-
     * identical regression runs, one clean and one with tlsecho newly
     * failing. Capping keeps the diagnostic available (first 8 real
     * events is ample evidence for a future investigation) without an
     * ongoing per-run cost. */
    ldr r2, =sleep_ticks_diag_fire_count
    ldr r3, [r2]
    cmp r3, #8
    bge sleep_ticks_diag_skip
    add r3, r3, #1
    str r3, [r2]
    ldr r0, =sleep_ticks_diag_last_outgoing
    ldr r0, [r0]
    bl sleep_ticks_diag_print
sleep_ticks_diag_skip:
    bl scheduler_restore_usr_sp     /* task #253: no-op unless the task
                                     * about to resume (current_task, set
                                     * by scheduler_pick_next just above)
                                     * is USR-mode -- see that function's
                                     * own header comment */
    ldmia sp!, {r0, r1}
    msr spsr_cxsf, r0
    /* ROUND 2026-09-20: worst-case interrupt latency measurement end --
     * see irq_mask_worst_us's own header comment above for the full
     * design. r0-r3 are all free scratch here: the SPSR value just
     * consumed by `msr spsr_cxsf,r0` above is safely latched in the
     * SPSR register now, immune to any GPR operation; sp itself is
     * untouched (no push/pop -- must stay pointing at the frame's own
     * r0-r12 data for the restore immediately below); and every one of
     * r0-r12 is about to be unconditionally overwritten by that same
     * restore regardless of what this code leaves in them. */
    ldr r0, =0x20003004               /* TIMER_CLO */
    ldr r0, [r0]
    ldr r1, =irq_mask_start_us
    ldr r1, [r1]
    sub r0, r0, r1                    /* r0 = elapsed us */
    ldr r2, =irq_mask_worst_us
    ldr r3, [r2]
    cmp r0, r3
    strgt r0, [r2]
    ldr r2, =irq_mask_total_us
    ldr r3, [r2]
    add r3, r3, r0
    str r3, [r2]
    ldr r2, =irq_mask_count
    ldr r3, [r2]
    add r3, r3, #1
    str r3, [r2]
    /* TASK #357 follow-up (2026-10-16): sentinel check -- see this
     * file's own resume_pc_sentinel_check header comment. sp already
     * points at r0's slot here (same as every other restore site). */
    ldr r0, [sp, #56]
    ldr r1, [sp, #52]
    bl resume_pc_sentinel_check
    ldmia sp!, {r0-r12, lr, pc}^     /* see irq_entry.S's own restore
                                     * comment for why {lr,pc}^ replaces
                                     * the old {lr} + subs pc,lr,#0 */

/* Task #253 Phase 3 bug-B investigation (2026-09-19): self-contained,
 * blocking raw-UART print helpers for the gated diagnostic above --
 * same pattern already established twice this session (boot/sdcard_
 * state.S's own sdhost_diag_* helpers) for exactly this situation:
 * printing from deep inside hand-written assembly where neither vani's
 * uart_puts (unsafe calling convention from raw asm) nor the async
 * ring-buffer path (non-blocking, could drop bytes, and could itself
 * recurse into scheduler state this diagnostic is trying to observe)
 * are appropriate. Deliberately a fresh, file-local copy rather than
 * reusing sdcard_state.S's own (not .global there) -- keeps this
 * diagnostic fully self-contained and removable as one unit once bug B
 * is root-caused. Only ever touches r0-r3 -- see sleep_ticks_diag_print
 * itself, the only entry point this file's own diagnostic code calls;
 * the other three are its own internal helpers, called only from here. */
/* FIX (2026-09-28, real Pi 1B hardware): this used to poll TXFF and
 * strb straight to UART_DR itself, completely bypassing uart_tx_ring's
 * own per-byte critical section (boot/uart_tx_ring_state.S) -- the
 * ONLY thing serializing every OTHER UART writer in this project
 * (task-level uart_puts, both directions). This diagnostic fires from
 * inside the IRQ/context-switch path itself (see sleep_ticks_diag_
 * print's own call site above), which can land in the brief UNMASKED
 * gap BETWEEN a task's own successive per-character ring pushes (each
 * uart_tx_ring_push_and_drain call only masks IRQ for its own single-
 * byte push+drain, then fully unmasks before the caller's next
 * character) -- when it does, this function's raw, unsynchronized
 * write went straight onto the physical FIFO, interleaved mid-string
 * with whatever the preempted task was in the middle of printing.
 * This is the real, previously-undiagnosed root cause of this
 * project's own long-running real-HW-only UART corruption
 * investigation (docs/TODO.md; "idle"/"GOVERNOR" text degrading into
 * "d"/"i"/"l"/"e" fragments, sometimes escalating to a genuine
 * Prefetch Abort) -- a real software race between two independent,
 * unsynchronized writers sharing one physical FIFO, not a hardware/
 * electrical issue; QEMU never showed it because its own timer-IRQ
 * cadence relative to this diagnostic's narrow firing window never
 * happened to line up the same way. Fixed by routing through the SAME
 * shared ring mechanism instead of writing directly: uart_tx_ring_
 * push_and_drain_impl (boot/uart_tx_ring_state.S, .global) is pure
 * ring-buffer + hardware-register manipulation with NO scheduler
 * involvement at all (unlike vani's own uart_puts, which this
 * diagnostic's original header comment correctly avoided for a
 * DIFFERENT reason -- recursing into the SVC trampoline's own mode-
 * check could perturb the scheduler state this diagnostic exists to
 * observe) -- calling it directly here, exactly the same way its own
 * "already privileged" fast path already does for SVC/IRQ-mode
 * callers, carries none of that risk, while finally giving every
 * writer in this project the same single point of mutual exclusion. */
/* SELF-CAUGHT BUG (same round, before real-HW retest): the FIRST
 * version of this fix only preserved lr around the nested call,
 * exactly matching what uart_tx_ring_push_and_drain_impl's own AAPCS
 * contract technically allows (r0-r3 scratch) -- but sched_diag_put_
 * hex32's own loop below only saves r0-r3+lr ONCE around its whole
 * 8-digit loop, relying on r2 (the shifting value) and r3 (the digit
 * counter) surviving UNTOUCHED across each iteration's nested call
 * through sched_diag_put_hex1 into this function -- a real, implicit
 * contract the OLD strb-based body upheld only by accident (it never
 * touched r2 at all, and explicitly saved/restored r3). Breaking that
 * contract here corrupted r2/r3 on the very first hex digit, live-
 * caught under QEMU as a runaway flood of '0' bytes with no newlines
 * (r3 no longer reliably reaching 0, r2 stuck shifting garbage) --
 * proof this needed a QEMU regression run before ever reaching real
 * hardware. Fixed by preserving r0-r3 explicitly across the call, so
 * this function is observably a no-op on every register except
 * whatever the caller already expected changed (none). */
.global sched_diag_putc
sched_diag_putc:
    push {r0-r3, lr}
    bl uart_txq_push_impl          /* 2026-12-01: TX queue (boot/uart_txq.S) */
    mrs r0, cpsr
    tst r0, #0x80                  /* IRQs masked (fatal / halt paths): no TX */
    blne uart_txq_flush_sync       /* interrupt will come -- drain by polling */
    pop {r0-r3, lr}
    bx lr

.global sched_diag_puts
sched_diag_puts:
    push {r0, lr}
    mov r3, r0
sched_diag_puts_loop:
    ldrb r0, [r3], #1
    cmp r0, #0
    beq sched_diag_puts_done
    push {r3}
    bl sched_diag_putc
    pop {r3}
    b sched_diag_puts_loop
sched_diag_puts_done:
    pop {r0, lr}
    bx lr

.global sched_diag_put_hex1
sched_diag_put_hex1:
    push {r0, lr}
    and r0, r0, #0xF
    cmp r0, #9
    addgt r0, r0, #('A' - 10 - '0')
    add r0, r0, #'0'
    bl sched_diag_putc
    pop {r0, lr}
    bx lr

.global sched_diag_put_hex32
sched_diag_put_hex32:
    push {r0-r3, lr}
    mov r3, #8
    mov r2, r0
sched_diag_put_hex32_loop:
    mov r0, r2, lsr #28
    bl sched_diag_put_hex1
    mov r2, r2, lsl #4
    subs r3, r3, #1
    bne sched_diag_put_hex32_loop
    pop {r0-r3, lr}
    bx lr

/* void resume_pc_sentinel_check(r0 = candidate resume_pc, r1 = candidate
 * true_lr) -- task #357 follow-up (2026-10-16), the sentinel the user
 * asked for directly after this round's systematic concurrency audit
 * fully characterized the diag_wait_1 wild-jump crash's own mechanism
 * (a genuine resume into boot_entry's own address, correctly blocked by
 * the MMU on its second write) without ever finding what actually
 * trigger it. Called from all 5 of this project's real cross-task-
 * resume sites -- irq_entry.S's own IRQ resume, fiq_entry.S's own FIQ/
 * tick resume, and this file's task_sleep_ticks/dhruva_mutex_lock/
 * first-task-launch voluntary-switch resumes -- with both fields
 * freshly peeked off the resuming task's own 68-byte frame, immediately
 * before the shared `ldmia sp!, {r0-r12,lr,pc}^` idiom actually commits
 * to jumping there. Turns a silent wild jump into undefined, pre-MMU-
 * section code (exactly what the still-unexplained crash did) into a
 * loud, diagnosable halt instead.
 *
 * Valid range: [KERNEL_LINK_BASE, PERIPHERAL_BASE) = [0x00200000,
 * 0x20000000) -- 0x00200000 is this kernel's own real link address
 * since the A/B slot redesign (kernel/board/rpi1/link.ld); 0x20000000 is the
 * BCM2835 peripheral block's own base, confirmed via mmu_init.S's own
 * peripheral-range comment as comfortably above every real MMIO
 * address this project uses. Only r0 (resume_pc) is actually gated on
 * this range -- see the 2026-10-22 true_lr correction note below for
 * why r1 (true_lr) is logged but no longer validated.
 *
 * CORRECTION (2026-10-22, true_lr=0 investigation, round 5): this
 * header used to claim the same range check was also safe to apply to
 * r1/true_lr ("zero known legitimate false-positive surface"). That
 * was wrong. Real-HW repro nailed the fatal capture to task_d (idle)
 * stopped mid-fn_governor_desired_freq_mhz_v2 at the exact instruction
 * after a compiler-emitted `mov lr, #0` -- confirmed via disassembly:
 * that function's prologue pushes the real return address (`push
 * {r4-r9,sl,fp,lr}`) and then freely reuses r14 as a plain scratch/
 * accumulator register for its checked 64-bit multiply-accumulate
 * body (three separate `mov lr, #0` sites), returning via `pop {...,
 * pc}` without ever touching lr again. r14_usr can legitimately be
 * ANY value, including 0, at an arbitrary preemption point inside any
 * function that saves lr to its own frame and reuses it as scratch --
 * ordinary, correct AAPCS-legal codegen, not corruption, and not
 * specific to this one function (any register-pressure-heavy leaf/
 * interior code can do the same thing). Both capture mechanisms
 * (stmia^ and the cps #0x1F dip) agreeing on the same zero was never
 * evidence of a race -- it was evidence the value genuinely was zero.
 * resume_pc stays gated: it comes from the exception frame's own PC/
 * SPSR, independent of whatever the task was doing with r14, and is
 * the only field actually required for a safe resume.
 *
 * Never returns if invalid -- halts in place via an infinite branch,
 * after printing full diagnostics through sched_diag_puts/_put_hex32
 * (the same fully register-preserving, blocking raw-UART path fiq_
 * entry.S's own gated resume diagnostic already uses from deep
 * assembly context) -- preferring a live, diagnosable, watchdog-
 * recoverable hang (STAGE0_PREJUMP_WATCHDOG, task #353, resets and
 * retries/falls back through the A/B slot mechanism on real hardware
 * if WATCHDOG_ENABLE_FOR_REAL_HARDWARE is on) over actually executing
 * whatever the corrupted address pointed at. r4/r5 used as scratch
 * without saving -- this function's own bad-path never returns, and
 * the good-path never touches them, so there is nothing to restore
 * either way. */
.global resume_pc_sentinel_check
resume_pc_sentinel_check:
    /* 2026-11-28: mode/PC consistency at EVERY task resume (all five
     * restore sites call this with r0 = resume pc, r1 = true lr, spsr =
     * the status about to be restored, [sp, #-4] = the frame's pad word =
     * its builder's tag). After the scheduler starts, a non-USR frame may
     * only resume inside swi_entry.S's handlers (the blocking _impl
     * routines are reached by `bl` from swi_do_*). Anything else is the
     * corrupted-resume bug: report which builder made the frame. */
    ldr r12, [sp, #-4]
    mrs r2, spsr
    and r3, r2, #0x1F
    cmp r3, #0x10
    beq resume_mode_ok
    ldr r3, =context_switch_count
    ldr r3, [r3]
    cmp r3, #0
    beq resume_mode_ok
    ldr r3, =swi_entry
    cmp r0, r3
    blo resume_mode_bad
    ldr r3, =swi_handlers_end
    cmp r0, r3
    bhs resume_mode_bad
resume_mode_ok:
    push {r2, r3}
    push {r4, r5, r6, r7}
    /* DIAGNOSTIC (2026-10-22, true_lr=0 investigation, round 3): the
     * round-2 ring (fiq_entry.S/irq_entry.S) logs the OUTGOING task's
     * capture at preemption time -- but this function validates the
     * INCOMING (about-to-resume) task's frame, a different task's data
     * in the general case (only the same event when a task immediately
     * re-resumes itself). Log unconditionally, right here, at all 5 of
     * this function's own real call sites (irq_entry.S, fiq_entry.S,
     * task_sleep_ticks_impl/dhruva_mutex_lock_impl/start_multitasking's
     * own voluntary-switch resumes), before the actual check -- this is
     * the one place that sees every resume ATTEMPT regardless of which
     * path produced it. tag=9 marks these entries (vs. 1-4 for the
     * round-2 outgoing-capture entries sharing the same ring); field
     * layout for tag=9 is [0]=9 [4]=candidate true_lr (r1) [8]=
     * candidate resume_pc (r0, NOT spsr -- reusing the slot) [12]=
     * TIMER_CLO [16]=current_task (the task about to resume). r0/r1
     * must survive untouched for the real check below; r4-r7 pushed/
     * popped around this block since callers rely on them surviving a
     * resume_pc_sentinel_check call (the pre-existing push{r2,r3} same
     * convention, just extended). */
    ldr r4, =lr_capture_ring_idx
    ldr r5, [r4]
    mov r6, #20
    mul r5, r6, r5
    ldr r6, =lr_capture_ring
    add r6, r6, r5
    mov r7, #9
    str r7, [r6, #0]
    str r2, [r6, #4]                /* 2026-11-28: the spsr being restored (was true_lr) */
    str r0, [r6, #8]
    ldr r7, =0x20003004
    ldr r7, [r7]
    str r7, [r6, #12]
    ldr r7, =current_task
    ldr r7, [r7]
    str r7, [r6, #16]
    ldr r5, [r4]
    add r5, r5, #1
    and r5, r5, #15
    str r5, [r4]
    pop {r4, r5, r6, r7}
    ldr r2, =0x00200000
    cmp r0, r2
    blo resume_pc_sentinel_bad
    ldr r2, =0x20000000
    cmp r0, r2
    bhs resume_pc_sentinel_bad
    /* r1 (true_lr) deliberately NOT range-checked -- see the
     * 2026-10-22 correction note above the ring-logging block: it can
     * legitimately be any value, including 0, whenever the resuming
     * task was preempted inside code that reuses r14 as scratch. */
    pop {r2, r3}
    bx lr

resume_pc_sentinel_bad:
    mov r4, r0
    mov r5, r1
    /* TASK #357 follow-up (2026-10-18, real-HW retest after the
     * scheduler_ready_count fix): confirmed live -- every halt-path
     * print from here on out came out truncated at a few bytes on
     * real hardware ("SENTINEL: corrupted resu" and nothing more,
     * repeatedly, byte-for-byte identical cutoff across separate
     * boots), while QEMU never showed the truncation at all. Root
     * cause: uart_pio_busy (boot/uart_tx_ring_state.S, added by the
     * UART-PIO-vs-tick-drain race fix) is set to 1 by uart_putc for
     * the ENTIRE duration of its own unbounded "wait while TX FIFO
     * full" busy-wait loop (kernel_main.vani), cleared back to 0 only
     * after the real hardware write completes. If whatever task was
     * live inside that busy-wait at the moment of the ORIGINAL
     * corruption (the actual bug this sentinel exists to catch) never
     * resumes normally, that clear-back-to-0 never runs -- the flag
     * is stuck at 1 forever. Both uart_tx_ring_drain_only and uart_tx_
     * ring_push_and_drain_impl (which sched_diag_putc, this whole
     * function's own print primitive, calls into) bail out immediately
     * whenever this flag reads 1, so every byte pushed after that
     * point sits in the ring forever, never reaching the wire --
     * exactly the observed cutoff. Safe to force-clear here
     * unconditionally: this function never returns to normal
     * execution (it halts forever a few lines below), so there is no
     * "restore the caller's expectation" concern the way there would
     * be anywhere else this flag is touched -- only getting this
     * diagnostic itself OUT over the wire matters from this point on. */
    /* (2026-12-01: the uart_pio_busy flag is gone with the old ring) */
    ldr r0, =resume_pc_sentinel_msg1
    bl sched_diag_puts
    mov r0, r4
    bl sched_diag_put_hex32
    ldr r0, =resume_pc_sentinel_msg2
    bl sched_diag_puts
    mov r0, r5
    bl sched_diag_put_hex32
    mov r0, #10
    bl sched_diag_putc
    /* User request (2026-10-18): "domino effect" dump -- this only
     * runs ONCE, right before halting forever (never on the good
     * path, never in the per-tick hot path), so adding diagnostics
     * here is safe: it cannot perturb the timing that led to this
     * failure, unlike every earlier attempt to instrument the FIQ/IRQ
     * entry path itself. Dumps the recorded SPSR (freshly read back --
     * whatever the frame's own spsr field held was already staged into
     * the real SPSR_svc register by this point, specifically for the
     * restore this halt is replacing, so a plain `mrs` here reads it
     * faithfully with zero extra plumbing) and current_task, then
     * every one of r0-r12 straight off the frame (sp already points at
     * r0's own slot here, same as the existing resume_pc/true_lr
     * reads) -- answers the key question raw resume_pc/true_lr alone
     * can't: is ONLY this pair corrupted (a narrow, late-stage bug), or
     * is the WHOLE frame garbage (an earlier, wholesale corruption --
     * wrong sp, a wild write, or similar)? r6/r7/r8/r9 used as
     * additional scratch below -- same "never returns, nothing to
     * restore" reasoning as r4/r5 above. */
    mrs r6, spsr
    ldr r0, =resume_pc_sentinel_msg_spsr
    bl sched_diag_puts
    mov r0, r6
    bl sched_diag_put_hex32
    ldr r7, =current_task
    ldr r7, [r7]
    ldr r0, =resume_pc_sentinel_msg_task
    bl sched_diag_puts
    mov r0, r7
    bl sched_diag_put_hex32
    mov r0, #10
    bl sched_diag_putc
    mov r8, sp                       /* r8 = frame base (r0's own slot) */
    /* TASK #357 follow-up (2026-10-19): raw, direct-to-SD copy of this
     * same dump, bypassing UART/the ring entirely -- see sentinel_
     * raw_dump_write's own header comment below for the full "why"
     * (the UART print above has truncated at an unpredictable point
     * on every single real-HW occurrence so far; this is a second,
     * independent channel for the exact same data, costing nothing on
     * every normal boot since this whole function only runs on the
     * way to an unconditional halt). r10 = scratch dump buffer
     * (reused sd_wedge_ckpt_scratch -- safe here: this function never
     * returns, so there is no other concurrent use to collide with).
     * Layout: +0 resume_pc, +4 true_lr, +8 spsr, +12 current_task,
     * +16..+64 r0-r12 (13 words). */
    bl sd_wedge_ckpt_scratch_get
    mov r10, r0
    str r4, [r10, #0]
    str r5, [r10, #4]
    str r6, [r10, #8]
    str r7, [r10, #12]
    add r11, r10, #16                /* r11 = &buf[r0's own slot] -- the
                                        * 13 register words start here,
                                        * right after the 4 header
                                        * words above; r10 itself stays
                                        * unmodified (still needed as
                                        * the whole-buffer base for the
                                        * SD write after this loop) */
    mov r9, #0                       /* r9 = word index, 0..12 (r0..r12) */
resume_pc_sentinel_dump_loop:
    cmp r9, #13
    bge resume_pc_sentinel_dump_done
    ldr r0, =resume_pc_sentinel_msg_r
    bl sched_diag_puts
    mov r0, r9
    bl sched_diag_put_hex1
    ldr r0, =resume_pc_sentinel_msg_eq
    bl sched_diag_puts
    ldr r0, [r8, r9, lsl #2]
    str r0, [r11, r9, lsl #2]        /* same word, also persisted to
                                        * the raw-SD dump buffer */
    bl sched_diag_put_hex32
    mov r0, #' '
    bl sched_diag_putc
    add r9, r9, #1
    b resume_pc_sentinel_dump_loop
resume_pc_sentinel_dump_done:
    /* r10 still points at the dump buffer base; r8 (frame base) no
     * longer needed. r0=block_num (i64 -- AAPCS pairing: r0=low,
     * r1=high, MUST be explicit per this file's own repeated history
     * of silent register-pairing bugs on this exact pattern), r2=buf. */
    mov r2, r10
    ldr r0, =9842     /* 2026-11-27: was 8226, inside critical config copy A */
    mov r1, #0
    bl sdhost_write_block_once
    /* DIAGNOSTIC (2026-10-22, true_lr=0 investigation): dump the
     * lr_capture_ring (see its own .bss definition's header comment,
     * earlier in this file) -- best-effort over UART (may truncate like
     * every other print in this function) AND persisted to a second raw
     * SD block (8227, same scratch buffer reused -- block 8226's own
     * write above already completed, so overwriting it now is safe),
     * read back via the new "lrdump" shell command. Answers whether a
     * bad true_lr was ever captured live for task 3, or a good capture
     * gets clobbered afterward. */
    ldr r0, =resume_pc_sentinel_msg_ring
    bl sched_diag_puts
    bl sd_wedge_ckpt_scratch_get
    mov r10, r0
    ldr r11, =lr_capture_ring
    mov r9, #0
    mov r12, #20                     /* entry stride, bytes (not a power
                                       * of 2 since round 2 added the
                                       * current_task field -- mul, not
                                       * lsl) */
resume_pc_sentinel_ring_dump_loop:
    cmp r9, #16
    bge resume_pc_sentinel_ring_dump_done
    mul r4, r9, r12
    add r5, r11, r4                  /* r5 = &lr_capture_ring[r9] */
    ldr r0, [r5, #0]
    bl sched_diag_put_hex32
    mov r0, #' '
    bl sched_diag_putc
    ldr r0, [r5, #4]
    bl sched_diag_put_hex32
    mov r0, #' '
    bl sched_diag_putc
    ldr r0, [r5, #8]
    bl sched_diag_put_hex32
    mov r0, #' '
    bl sched_diag_putc
    ldr r0, [r5, #12]
    bl sched_diag_put_hex32
    mov r0, #' '
    bl sched_diag_putc
    ldr r0, [r5, #16]
    bl sched_diag_put_hex32
    mov r0, #10
    bl sched_diag_putc
    add r6, r10, r4                  /* r6 = &raw_dump_buf[r9] */
    ldr r0, [r5, #0]
    str r0, [r6, #0]
    ldr r0, [r5, #4]
    str r0, [r6, #4]
    ldr r0, [r5, #8]
    str r0, [r6, #8]
    ldr r0, [r5, #12]
    str r0, [r6, #12]
    ldr r0, [r5, #16]
    str r0, [r6, #16]
    add r9, r9, #1
    b resume_pc_sentinel_ring_dump_loop
resume_pc_sentinel_ring_dump_done:
    mov r2, r10
    ldr r0, =9843     /* 2026-11-27: was 8227, inside critical config copy A */
    mov r1, #0
    bl sdhost_write_block_once
resume_pc_sentinel_halt:
    b resume_pc_sentinel_halt

/* Fourth .ltorg this file has needed (task #357 follow-up, 2026-10-19):
 * same "pool needs to be closer" reason as the first three -- the raw
 * SD dump added above (sd_wedge_ckpt_scratch_get/sdhost_write_block_
 * once calls) pushed the 3rd .ltorg's own covered span out of range
 * for the earlier `ldr =sleep_until_table` et al. Placed right after
 * the halt loop's own single `b` instruction -- never reached as
 * code, safe to drop a literal pool here. */
.ltorg

.section ".rodata"
resume_pc_sentinel_msg_spsr:
    .asciz "SENTINEL: recorded_spsr="
resume_pc_sentinel_msg_task:
    .asciz " current_task="
resume_pc_sentinel_msg_r:
    .asciz "SENTINEL: r"
resume_pc_sentinel_msg_eq:
    .asciz "="
resume_pc_sentinel_msg1:
    .asciz "\nSENTINEL: corrupted resume state, refusing to jump! resume_pc="
resume_pc_sentinel_msg2:
    .asciz " true_lr="
resume_pc_sentinel_msg_ring:
    .asciz "\nSENTINEL: lr_capture_ring (tag true_lr spsr timer_clo task):\n"
.section ".text"

/* void sleep_ticks_diag_print(r0 = outgoing task index) -- prints
 * "SLEEP: task_a resumed, outgoing=<hex>\n". Called only from task_
 * sleep_ticks_impl's own gated diagnostic above (current_task==0 at
 * that exact point), so the "resumed" framing is always accurate. */
sleep_ticks_diag_print:
    push {r0, lr}
    ldr r0, =sleep_ticks_diag_msg
    bl sched_diag_puts
    pop {r0, lr}
    push {lr}
    bl sched_diag_put_hex32
    mov r0, #10
    bl sched_diag_putc
    pop {lr}
    bx lr

.section ".rodata"
sleep_ticks_diag_msg:
    .asciz "SLEEP: task_a resumed, outgoing="
.section ".text"

/* i64 dhruva_prio_lock(i64 ceiling) -- boosts the calling task's effective
 * priority to `ceiling`. i64 dhruva_prio_unlock(i64 base_priority) --
 * restores it. */
/* BUG found 2026-09-19 (task #253 Phase 3, converting task_a to USR
 * mode): these were "plain data writes... no lock-state/switch needed
 * here" (see this file's own original header reasoning) -- true as
 * long as scheduler_pick_next's own "boosted, ties favor incumbent"
 * rule was the ONLY protection needed, which in turn assumed current_
 * task is always consistent relative to whichever task is actually
 * executing. That assumption broke the instant TWO genuinely USR-mode,
 * FIQ-preemptible tasks (task_a and task_d/IDLE, both calling this via
 * uart_puts_bounded's own internal ceiling-0 lock) could race through
 * this exact read-current_task-then-write sequence concurrently --
 * live-reproduced via GDB watchpoints on eff_prio_table[3]/current_
 * task: IDLE's own eff_prio_table[3] got boosted to 0 and never
 * released, sleep_until_table[3] then received a bogus future wake
 * time from an UNRELATED task_sleep_ticks call (current_task read as 3
 * instead of the real caller's own index), which made IDLE (task_d) --
 * the scheduler's own permanent "always ready" fallback that
 * guarantees a real candidate is always found -- look "not ready", and
 * scheduler_pick_next's own pass 2 fell through to its unused-slot
 * sentinel (255) and picked a never-created task index, whose sp_table
 * entry is NULL, crashing on resume.
 *
 * FIRST FIX ATTEMPT (reverted, caught before ever passing a test): add
 * `cpsid if` around the read-then-write, same pattern as every OTHER
 * scheduler-critical-section in this file. WRONG -- `cps`/`cpsid`/
 * `cpsie` are privileged instructions, silently a no-op (not a fault,
 * just ignored) when executed in USR mode, per ARM architecture. Since
 * task_a and task_d call this DIRECTLY, with no SWI trap (the entire
 * reason these were "safe to call from USR mode" in the first place),
 * that fix would have been dead code for exactly the two callers that
 * needed it.
 *
 * REAL FIX: route through the SWI trap like task_sleep_ticks/dhruva_
 * mutex_lock/_unlock -- see kernel/arch/armv6/swi_entry.S's own trampolines
 * (syscalls #3/#4) and dhruva_prio_lock_impl/dhruva_prio_unlock_impl
 * below, which now do mask interrupts (legal there -- SVC mode). */
.global dhruva_prio_lock_impl
dhruva_prio_lock_impl:
    // BUG (found live, round 53, via a genuinely corrupted UART byte
    // stream under QEMU -- caught by power_yank.py itself failing to
    // even decode the output, not a subtle test assertion): this used
    // r4/r5 as scratch for the new counter increment. dhruva_prio_lock
    // is called directly from vani-COMPILED C code (not just other
    // hand-written asm in this file), and r4-r11 are CALLEE-SAVED
    // under AAPCS -- the compiler is free to keep a live variable in
    // r4 or r5 across this call, and clobbering them without saving/
    // restoring silently corrupts whatever the caller had there. r1/r2
    // below are safe (caller-saved scratch registers, and r2 is
    // already reassigned by the pre-existing code right after, same
    // pattern this function already used for r2/r3 before this fix).
    mrs r12, cpsr
    cpsid if
    ldr r1, =prio_lock_count
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
    ldr r2, =current_task
    ldr r3, [r2]
    ldr r2, =eff_prio_table
    str r0, [r2, r3, lsl #2]
    /* Task #253 architectural fix (2026-09-19): bump this task's own
     * ceiling-critical-section depth -- see ceiling_depth_table's own
     * header comment for the full "why" (scheduler_pick_next's own
     * "ties favor incumbent" gate now reads this directly, instead of
     * inferring "am I in a critical section" from whether eff_prio
     * changed, which silently never worked for a task whose base_prio
     * is already the system ceiling). A COUNTER, not a flag -- this
     * project's own dhruva_prio_lock/unlock calls nest for real
     * (uart_puts_bounded's own internal lock, called from inside
     * task_a_wake_body's own explicit lock/unlock section). */
    ldr r2, =ceiling_depth_table
    ldr r1, [r2, r3, lsl #2]
    add r1, r1, #1
    str r1, [r2, r3, lsl #2]
    msr cpsr_c, r12
    mov r0, #0              /* return value: 0 (unused by every caller
                              * today, but see test_compare_buffers'
                              * comment in sdcard_state.S for why a
                              * garbage-high-word i64 return is a real,
                              * not just theoretical, bug class here) */
    mov r1, #0
    bx lr

.global dhruva_prio_unlock_impl
dhruva_prio_unlock_impl:
    mrs r12, cpsr
    cpsid if
    ldr r2, =current_task
    ldr r3, [r2]
    /* Matching decrement -- see dhruva_prio_lock_impl's own comment
     * above. Floored at 0 defensively (`movmi`, taken only if the
     * subtract goes negative): should never actually happen if every
     * lock is paired with its own unlock, but a stray extra unlock
     * must not leave this task permanently "protected" forever instead
     * of silently doing nothing, the way an unmatched dhruva_prio_lock
     * call already silently does nothing harmful today. */
    ldr r2, =ceiling_depth_table
    ldr r1, [r2, r3, lsl #2]
    subs r1, r1, #1
    movmi r1, #0
    str r1, [r2, r3, lsl #2]
    /* RTOS audit fix (2026-10-17, networking-stack audit fork): this
     * used to write eff_prio_table[current] = base_priority
     * UNCONDITIONALLY, every call -- correct for a non-nested lock/
     * unlock pair, but wrong the instant a call nests (confirmed real:
     * ssh_real_accept/_deliver_one_frame/_server_cmd each take their
     * OWN inner dhruva_prio_lock(2)/_unlock(3) pair around a netif_
     * recv_frame call, while shell_dispatch()'s OUTER dhruva_prio_
     * lock(2)/_unlock(3) wrap is still active around the whole ssh
     * command -- kernel/kernel_main.vani:35040-35058). The inner
     * unlock's blind write reset eff_prio_table to 3 (base) even
     * though ceiling_depth_table[current] still correctly said "depth
     * 1, still inside the outer section" -- silently defeating the
     * outer lock's own mutual-exclusion guarantee for however long
     * remained until the NEXT inner lock call or the outer unlock.
     * Fix: only an unlock that brings depth back to 0 (i.e. the
     * OUTERMOST one) actually restores eff_prio_table -- any unlock
     * that still leaves depth > 0 leaves eff_prio_table exactly as
     * the still-active enclosing lock set it, which is always correct
     * for this project's real nesting pattern (every observed inner
     * lock re-requests the SAME ceiling the outer one already holds).
     * The pre-existing stray-extra-unlock defensive floor above is
     * unaffected: that case already had depth==0 going in, so it still
     * takes the write-eff_prio branch below exactly as before. */
    cmp r1, #0
    bne dhruva_prio_unlock_still_nested
    ldr r2, =eff_prio_table
    str r0, [r2, r3, lsl #2]
dhruva_prio_unlock_still_nested:
    msr cpsr_c, r12
    mov r0, #0
    mov r1, #0
    bx lr

/* u32 current_eff_prio() -- reads eff_prio_table[current_task]. Lets a
 * task observe its OWN effective priority live (e.g. to prove a
 * dhruva_mutex_lock inheritance boost actually happened), without
 * needing to know its own task index. Only touches r0/r1 (caller-
 * saved) -- no push/pop needed. */
.global current_eff_prio
current_eff_prio:
    ldr r0, =current_task
    ldr r0, [r0]
    ldr r1, =eff_prio_table
    ldr r0, [r1, r0, lsl #2]
    bx lr

/* u32 dhruva_mutex_lock(u32 mutex_id)
 * Round 55: a real, SECOND synchronization primitive alongside the
 * priority-CEILING protocol above (dhruva_prio_lock/unlock). Ceiling
 * protocol prevents inversion by construction (no blocking, no wait
 * queue -- see this file's header comment). This is the opposite shape
 * on purpose: a genuine wait queue where a lower-priority holder really
 * CAN delay a higher-priority waiter, with PRIORITY INHERITANCE
 * (dynamic, not a static ceiling) recovering from that delay -- the
 * waiter's own priority is temporarily lent to the holder for exactly
 * as long as it holds the mutex, restored by dhruva_mutex_unlock.
 * Ceiling protocol remains the right tool whenever every critical
 * section's ceiling is known statically in advance; this is for the
 * case where it isn't.
 *
 * Direct ownership handoff, not "wake and re-race": dhruva_mutex_unlock
 * (below) picks exactly one waiter and publishes ownership to it BEFORE
 * marking it ready, under the same IRQ-masked section as its own scan
 * -- so a task resuming from the blocked path below never re-checks
 * anything, it already owns the mutex the moment it runs again.
 *
 * Out of scope (both genuinely unneeded for this round's own demo, not
 * oversights): recursion (locking a mutex you already hold deadlocks
 * against yourself) and nested-mutex inheritance stacking (unlock
 * restores the FULL base priority unconditionally, not "the next-
 * highest ceiling still held").
 *
 * Register discipline -- this function has TWO differently-shaped
 * exits: a normal `bx lr` return (mutex was free) and a full context
 * switch away, resuming the caller much later via a saved frame (mutex
 * contended) -- same two-shaped-exit pattern as task_sleep_ticks. The
 * fast path only ever touches r0-r3 (caller-saved -- round 53's AAPCS
 * lesson about r4-r11 doesn't apply to a path that never uses them).
 * The blocked path saves the FULL r0-r12+lr context (same frame shape
 * as task_sleep_ticks) as literally its first action, before touching
 * r4-r11 as scratch -- whatever the ORIGINAL caller had in them is
 * already safely captured in the frame, and gets restored verbatim
 * whenever this task is eventually resumed, so no separate push/pop is
 * needed for that path either. The one subtlety a plain copy of
 * task_sleep_ticks wouldn't have: dhruva_mutex_lock has a real return
 * VALUE (0 = success), unlike void task_sleep_ticks, so the frame's
 * saved r0 slot is patched to 0 right after the save -- otherwise a
 * resumed caller would see r0 = the original mutex_id argument instead
 * of the return code. */
/* Task #253 Phase 3 (2026-09-19): re-wired to dhruva_mutex_lock_impl
 * -- see task_sleep_ticks_impl's own comment above for the full
 * story. */
.global dhruva_mutex_lock_impl
dhruva_mutex_lock_impl:
    mrs r1, cpsr
    cpsid if

    ldr r2, =mutex_owner_table
    ldr r3, [r2, r0, lsl #2]
    cmp r3, #255
    bne dml_contended

    ldr r3, =current_task
    ldr r3, [r3]
    str r3, [r2, r0, lsl #2]        /* owner = current_task */
    msr cpsr_c, r1
    mov r0, #0
    bx lr

dml_contended:
    /* r0 = mutex_id, r3 = owner task index (both still live from
     * above). Full context save FIRST -- see this function's own
     * header comment. Round 68: explicit 17-word (68-byte) frame --
     * see task_sleep_ticks's own comment for the full "why" (true_lr
     * vs resume_pc split, harmless duplication for a voluntary switch
     * like this one). */
    sub sp, sp, #68
    str r0, [sp, #8]
    str r1, [sp, #12]
    str r2, [sp, #16]
    str r3, [sp, #20]
    str r4, [sp, #24]
    str r5, [sp, #28]
    str r6, [sp, #32]
    str r7, [sp, #36]
    str r8, [sp, #40]
    str r9, [sp, #44]
    str r10, [sp, #48]
    str r11, [sp, #52]
    str r12, [sp, #56]
    str lr, [sp, #60]                /* true_lr (== resume point here) */
    str lr, [sp, #64]                /* resume_pc, same value duplicated */
    /* ARCHITECTURAL FIX (2026-09-19, task #253 scheduler-freeze
     * investigation): same fix as task_sleep_ticks_impl's own frame
     * above (0x13 -> 0xD3, masking I/F for this SVC-mode intermediate
     * landing in swi_return_to_usr only) -- see that site's own full
     * comment for the complete "why". This contended dhruva_mutex_lock
     * path resumes through the exact same swi_return_to_usr bookkeeping
     * window, so it carries the identical race exposure. */
    mov r4, #0xD3
    str r4, [sp, #0]                  /* spsr */
    mov r5, #0x4D                     /* pad = builder tag 0x4D (mutex wait) */
    str r5, [sp, #4]                  /* pad */
    mov r5, #0
    mov r4, sp                       /* r4 = frame base */
    mov r5, #0
    str r5, [r4, #8]                 /* patch saved r0 -> 0 (this call's
                                       * eventual return value once
                                       * resumed, not the mutex_id arg
                                       * still live in the r0 register
                                       * below) */

    ldr r5, =current_task
    ldr r5, [r5]                     /* r5 = current_task index */
    ldr r6, =sp_table
    str r4, [r6, r5, lsl #2]         /* sp_table[current] = our frame */

    /* Priority inheritance: only ever boosts, never lowers (a second,
     * lower-priority waiter arriving after an earlier boost must not
     * undo it). */
    ldr r7, =eff_prio_table
    ldr r8, [r7, r5, lsl #2]         /* current's own eff_prio */
    ldr r9, [r7, r3, lsl #2]         /* owner's (r3) current eff_prio */
    cmp r8, r9
    strlt r8, [r7, r3, lsl #2]

    /* Register as a waiter on mutex r0. */
    ldr r7, =mutex_waiters_table
    mov r9, #1
    lsl r9, r9, r5
    ldr r8, [r7, r0, lsl #2]
    orr r8, r8, r9
    str r8, [r7, r0, lsl #2]

    /* Round 59: priority-inversion instrumentation -- count this
     * genuine block (not every lock call, only ones that actually had
     * to wait), and record when it started so dhruva_mutex_unlock can
     * compute how long it actually waited once it hands this task
     * ownership. r0 (mutex_id) and r3 (owner index) are no longer
     * needed past this point, so r1/r2 are free scratch here without
     * disturbing anything the rest of this function still reads. */
    ldr r1, =mutex_contention_count
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
    ldr r1, =tick_count
    ldr r2, [r1]
    ldr r1, =mutex_block_start_tick_table
    str r2, [r1, r5, lsl #2]

    /* ROUND 2026-09-20 (RTOS true-compliance follow-up): same proof-
     * of-life stamp as task_sleep_ticks_impl's own -- see task_
     * heartbeat_last_tick_table's own header comment above for the
     * full design. This IS the genuinely-contended branch (a real
     * wait for a resource, not a bug) -- the fast/uncontended path
     * above returns immediately without ever reaching here, and is
     * deliberately NOT stamped (see that table's own comment on why).
     * r2 already holds the fresh tick_count value just stored to
     * mutex_block_start_tick_table; r1 is free again immediately
     * after that store. */
    ldr r1, =task_heartbeat_last_tick_table
    str r2, [r1, r5, lsl #2]

    /* Block: never ready via the ordinary tick comparison until
     * dhruva_mutex_unlock explicitly hands this task ownership. */
    ldr r7, =sleep_until_table
    ldr r8, =0x7FFFFFFF
    str r8, [r7, r5, lsl #2]

    /* ROUND 2026-09-20: worst-case interrupt latency measurement start
     * -- see irq_mask_worst_us's own header comment (top of this file)
     * and task_sleep_ticks_impl's own matching start-stamp comment for
     * the full design. r0-r3 all free scratch here, same reasoning. */
    ldr r0, =0x20003004               /* TIMER_CLO */
    ldr r0, [r0]
    ldr r1, =irq_mask_start_us
    str r0, [r1]

    /* TASK #352 SCHED SHADOW MISMATCH fix: same tag as task_sleep_
     * ticks_impl's own call site above -- see syscall_reschedule_
     * count's own header comment. r2/r3 free here, same reasoning. */
    ldr r2, =syscall_reschedule_count
    ldr r3, [r2]
    add r3, r3, #1
    str r3, [r2]

    bl scheduler_pick_next            /* IRQs stay masked straight
                                        * through the switch -- the
                                        * resumed frame's own spsr=0x13
                                        * re-enables them, same as
                                        * scheduler_switch_from_irq's
                                        * own tail-call, which never
                                        * explicitly re-enables either */
    mov sp, r0
    bl scheduler_restore_usr_sp     /* task #253: see task_sleep_ticks's
                                     * own call site above */
    ldmia sp!, {r0, r1}
    msr spsr_cxsf, r0
    /* ROUND 2026-09-20: worst-case interrupt latency measurement end --
     * see task_sleep_ticks_impl's own matching end-stamp comment above
     * for the full design (identical reasoning: r0-r3 free, sp/SPSR
     * untouched). */
    ldr r0, =0x20003004               /* TIMER_CLO */
    ldr r0, [r0]
    ldr r1, =irq_mask_start_us
    ldr r1, [r1]
    sub r0, r0, r1
    ldr r2, =irq_mask_worst_us
    ldr r3, [r2]
    cmp r0, r3
    strgt r0, [r2]
    ldr r2, =irq_mask_total_us
    ldr r3, [r2]
    add r3, r3, r0
    str r3, [r2]
    ldr r2, =irq_mask_count
    ldr r3, [r2]
    add r3, r3, #1
    str r3, [r2]
    /* TASK #357 follow-up (2026-10-16): sentinel check -- see this
     * file's own resume_pc_sentinel_check header comment. */
    ldr r0, [sp, #56]
    ldr r1, [sp, #52]
    bl resume_pc_sentinel_check
    ldmia sp!, {r0-r12, lr, pc}^     /* see irq_entry.S's own restore
                                     * comment for why {lr,pc}^ replaces
                                     * the old {lr} + subs pc,lr,#0 */

/* u32 dhruva_mutex_unlock(u32 mutex_id)
 * Always returns normally (never suspends the caller) -- push/pop
 * r4-r9 around the whole body per AAPCS (round 53's lesson: called
 * directly from vani-compiled C, r4-r11 are callee-saved). */
/* Task #253 Phase 3 (2026-09-19): re-wired to dhruva_mutex_unlock_impl
 * -- see task_sleep_ticks_impl's own comment above for the full
 * story. */
.global dhruva_mutex_unlock_impl
dhruva_mutex_unlock_impl:
    stmdb sp!, {r4-r9, lr}
    mrs r1, cpsr
    cpsid if

    ldr r4, =current_task
    ldr r4, [r4]                     /* r4 = current_task (outgoing owner) */

    /* Restore the outgoing owner's own true priority -- undoes any
     * inheritance boost. No nested-mutex stacking (see dhruva_mutex_
     * lock's own header comment), but this write used to be
     * UNCONDITIONAL regardless of whether this same task was ALSO
     * mid-way through an active dhruva_prio_lock ceiling section --
     * exactly the bug class dhruva_prio_unlock_impl's own 2026-10-17
     * nesting fix closed for ITS sibling unconditional restore
     * (ssh_real_accept/_deliver_one_frame/_server_cmd's inner lock
     * nested inside shell_dispatch's outer one, silently defeating
     * the outer lock's own mutual exclusion for however long
     * remained). 2026-10-23 audit: this function never got the
     * equivalent check. NOT currently exploitable -- no caller today
     * holds a ceiling section across a dhruva_mutex_lock/_unlock call
     * (only task_mutex_demo_low/_high ever call mutex_lock(0), and
     * neither also calls dhruva_prio_lock) -- but hardening
     * proactively rather than waiting for a second live incident of
     * the exact same root cause. */
    ldr r8, =ceiling_depth_table
    ldr r9, [r8, r4, lsl #2]
    cmp r9, #0
    bne dmu_skip_base_restore
    ldr r5, =base_prio_table
    ldr r6, [r5, r4, lsl #2]
    ldr r5, =eff_prio_table
    str r6, [r5, r4, lsl #2]
dmu_skip_base_restore:

    ldr r2, =mutex_waiters_table
    ldr r3, [r2, r0, lsl #2]
    cmp r3, #0
    bne dmu_has_waiters

    ldr r5, =mutex_owner_table
    mov r6, #255
    str r6, [r5, r0, lsl #2]         /* owner = unlocked */
    b dmu_done

dmu_has_waiters:
    /* Find the waiting task with the lowest (most urgent) BASE
     * priority among the set bits -- a blocked waiter's own eff_prio
     * entry is never itself boosted (only the OWNER's is, by whoever
     * is waiting on it), so base_prio and eff_prio agree for every
     * waiter; base_prio is used here purely for symmetry with the
     * restore above, not because it differs in practice. */
    ldr r5, =base_prio_table
    mov r6, #255                     /* best prio so far */
    mvn r7, #0                       /* best task index so far (0xFFFFFFFF) */
    mov r8, #0
dmu_scan:
    cmp r8, #16
    bge dmu_scan_done
    mov r9, #1
    lsl r9, r9, r8
    tst r3, r9
    beq dmu_scan_next
    ldr r9, [r5, r8, lsl #2]
    cmp r9, r6
    movlt r6, r9
    movlt r7, r8
dmu_scan_next:
    add r8, r8, #1
    b dmu_scan
dmu_scan_done:
    mov r9, #1
    lsl r9, r9, r7
    bic r3, r3, r9
    str r3, [r2, r0, lsl #2]         /* clear winner's waiter bit */

    ldr r5, =mutex_owner_table
    str r7, [r5, r0, lsl #2]         /* owner = winner */
    ldr r5, =sleep_until_table
    mov r9, #0
    str r9, [r5, r7, lsl #2]         /* winner ready immediately */

    /* Round 59: priority-inversion instrumentation -- compute how long
     * the winner (r7) actually waited (tick_count now minus the tick
     * it blocked at, recorded by dhruva_mutex_lock), and update the
     * worst-case-wait counter if this is the longest yet observed. */
    ldr r5, =mutex_block_start_tick_table
    ldr r6, [r5, r7, lsl #2]
    ldr r5, =tick_count
    ldr r5, [r5]
    sub r6, r5, r6                   /* r6 = wait_ticks */
    ldr r5, =mutex_wait_worst_ticks
    ldr r8, [r5]
    cmp r6, r8
    strgt r6, [r5]

dmu_done:
    msr cpsr_c, r1
    mov r0, #0
    ldmia sp!, {r4-r9, lr}
    bx lr

/* Phase 5 task #1 -- i64 cpu_wfi(): halts instruction fetch until ANY
 * exception is asserted (an IRQ, here -- the 500ms timer tick if
 * nothing else), then resumes at the very next instruction once the
 * interrupt has been taken and serviced, exactly as if it had never
 * paused. Assembles as the ARMv6K hint-space encoding (confirmed via
 * `arm-none-eabi-gcc -mcpu=arm1176jzf-s`'s own disassembly, e320f003 --
 * not the older CP15 `MCR p15,0,Rd,c7,c0,4` sequence some ARMv6
 * implementations need instead), which ARM1176JZF-S implements
 * directly. The real point of this over the idle task's old busy-delay
 * loop: real hardware stops clocking most of the pipeline while
 * halted, which QEMU can't meaningfully validate the wattage of (see
 * DHRUVA_ARCHITECTURE.md §7 Phase 5's own caveat about this), but the
 * *scheduling* effect -- idle genuinely blocking instead of spinning
 * until the next tick -- is real and observable under QEMU too. */
.global cpu_wfi
cpu_wfi:
    wfi
    mov r0, #0
    mov r1, #0
    bx lr

/* i64 mem_barrier() -- ARMv6 data memory barrier (DMB), issued via the
 * CP15 "old" encoding this architecture version uses (ARMv6 predates
 * the dedicated `dmb`/`dsb` mnemonics later architectures have; `mcr
 * p15, 0, Rd, c7, c10, 5` is the documented ARMv6-era equivalent).
 *
 * BUG (round 16 audit, 2026-08-28): needed anywhere this driver writes
 * ordinary memory via plain stores (a DMA buffer, the VideoCore
 * mailbox's own request buffer) and then writes a peripheral register
 * to hand that memory off to a genuinely separate hardware bus master
 * (the DWC2 host controller's own DMA engine, reading dwc2_dma_scratch
 * once HCDMA/HCCHAR are written; the VideoCore, reading governor_
 * mbox_buf once MAILBOX_WRITE is written) that accesses it via its own
 * independent path, not through the CPU at all. This project's own
 * boot.S header comment already documents that the MMU and caches are
 * off for this whole image's lifetime -- but that alone does NOT
 * guarantee write ordering on BCM2835: confirmed against Broadcom's
 * own documented peripheral-access precautions (raspberrypi.com forum
 * t=181306, citing the SoC's own errata/guidance), which state
 * peripheral accesses can complete out of order relative to each
 * other and to normal memory writes -- a property of the AXI bus's
 * multiple-in-flight-transaction model, independent of MMU/cache
 * state -- and explicitly recommend a write barrier before the first
 * write to a peripheral for exactly this "wrote memory, now handing
 * it to hardware" pattern. QEMU's own TCG emulation executes
 * everything in strict program order and never reorders anything, so
 * this entire bug class is invisible under this project's only
 * testing method (confirmed empirically: every DWC2/mailbox self-test
 * already passes without this barrier, under QEMU) -- it would only
 * ever surface as data corruption on real hardware, exactly the kind
 * of gap this project's own "verify against QEMU source, but know
 * what QEMU can't validate" discipline (already applied to DVFS
 * wattage in Phase 5, USB timing here in Phase 6) exists to catch
 * before it ships to a real board.
 *
 * Deliberately NOT applied to every MMIO sequence in this codebase --
 * only the two spots (DWC2's dwc2_control_in/control_no_data,
 * governor_apply_freq_mhz's own mailbox write) where the CPU hands
 * memory IT wrote to a genuinely separate hardware bus master reading
 * it via an independent path. Ordinary peripheral-register-to-
 * register sequences (the SD host command/data-transfer path, GPIO
 * alt-function setup) were flagged as a real, open question for a
 * future round rather than silently left unmentioned, not fixed here.
 *
 * RESOLVED for DWC2's own HPRT0 reset sequence (round 17 audit,
 * 2026-08-28, see dwc2_port_reset's own comment in kernel_main.vani
 * for the full writeup): re-checked against the same Broadcom source
 * this comment already cites, which draws the line precisely --
 * "accesses to the same peripheral will always arrive and return
 * in-order, but it is only when switching from one peripheral to
 * another that data can arrive out-of-order." Every register
 * dwc2_init touches on the way into and through dwc2_port_reset
 * (GSNPSID, GAHBCFG, HPRT0) lives in the one DWC2 IP block at base
 * 0x20980000 -- no cross-peripheral switch ever happens in that path,
 * so no barrier is architecturally required there. Same reasoning
 * closes SDHOST's own command sequence (sdhost_cmd/sdhost_init's CMD0
 * through CMD16, all SDHOST-to-SDHOST, base 0x20202000) -- no fix
 * needed there either.
 *
 * FIXED for round 18's real finding (2026-08-28): GPIO alt-function
 * setup is a genuine, different case from the two resolved above --
 * gpio_uart_alt_init/gpio_sdhost_alt_init each write GPIO registers
 * (base 0x20200000) to mux specific pins onto a DIFFERENT peripheral
 * (PL011 UART / SDHOST), and the caller (uart_init/sdhost_init) then
 * immediately starts driving that other peripheral -- a real
 * cross-peripheral switch, exactly the case Broadcom's guidance says
 * DOES need a barrier. mem_barrier() added at both call sites, right
 * after the GPIO helper returns and before the first register write
 * to the peripheral being muxed for. This is the same class of gap
 * this project already hit for real once before, with a wrong mux
 * VALUE rather than a timing gap around a correct one (see
 * gpio_sdhost_alt_init's own header comment) -- a missing barrier
 * here would fail the same way, just intermittently on real hardware
 * instead of always, and invisible under QEMU either way.
 *
 * FS journaling AUDITED, no barrier question even arises (round 19,
 * 2026-08-28): dharafs_init/dharafs_append/dharafs_compact never touch GPIO or UART
 * at all -- their only hardware dependency is sdhost_read_block/
 * write_block (SDHOST, base 0x20202000), already covered by the
 * SDHOST resolution above; everything else is local .bss state
 * (dharafs_state_*) or UART logging that's pure debug output, not a
 * functional dependency. Round 19's continued sweep of the rest of
 * the boot-time peripheral-init sequence found one more real gap of
 * the same class round 18 fixed: timer_ic_init() (kernel_main.vani)
 * writes the system timer's own match-flag-clear register then
 * immediately writes the interrupt controller's enable register --
 * a cross-peripheral switch this function's own comment says is
 * supposed to guarantee an order ("clear... before enabling"), fixed
 * the same way. uart_rx_irq_init()'s own analogous IMSC-then-
 * IC_ENABLE2 switch was checked and does NOT need the same fix --
 * PL011's interrupt line is level-sensitive (live IMSC & RIS), not a
 * one-shot flag a race could lose, so write order there doesn't
 * affect correctness. watchdog_arm() only ever touches the one PM
 * peripheral (same-peripheral, already covered) and isn't even wired
 * into the live boot path -- not applicable either way. */
/* Round 35 (task #325, user: "research online... domino effect with
 * bug at some other place?"): this function's own name and every
 * call site's own comment describe the DSB guarantee ("nothing
 * guaranteed that write had actually reached memory before the
 * HCDMA/HCCHAR writes just below hand this same address off to the
 * DWC2 controller's own DMA engine, a genuinely separate hardware
 * bus master") -- but the actual encoding used, CP15 c7,c10,opc2=5,
 * is DMB (Data Memory Barrier: orders this core's own memory
 * accesses relative to each other, no completion guarantee), not
 * DSB (Data Synchronization Barrier: opc2=4, the one that actually
 * drains the write buffer and blocks until prior explicit memory
 * accesses are complete) -- confirmed against both the ARM1176/
 * ARMv6 CP15 barrier encoding and the ARMv7-A ARM ARM's own
 * description of the legacy CP15 barrier ops, independently cross-
 * checked online. DMB does not give the guarantee this function's
 * own name and every caller's own reasoning assumes: it can't force
 * the CPU's write of the SETUP packet bytes out of its own write
 * buffer before the very next MMIO write (HCDMA/HCCHAR) hands the
 * address to a separate bus master. If the DMA engine reads stale/
 * not-yet-drained bytes, the SETUP *transaction* still completes
 * cleanly (DWC2 only cares about byte count and handshake, not
 * content) while the device receives a garbled/stale request --
 * fully sufficient to explain a device-side STALL on the immediately
 * following DATA stage, with the SETUP stage itself still reporting
 * success. Fixed to the correct opc2=4 (DSB). */
.global mem_barrier
mem_barrier:
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 4
    mov r0, #0
    mov r1, #0
    bx lr

/* void mem_barrier_dmb(void) -- 2026-10-23, real-HW overrun-clear
 * investigation: mem_barrier() above is a DSB (opc2=4), which waits
 * for ALL outstanding memory transactions system-wide to complete --
 * correct but genuinely expensive, fine for the boot-time/low-
 * frequency mailbox and DWC2 sites this same round also fixed, but
 * placed in the UART RX IRQ handler's own per-overrun-detected path
 * (which, under real sustained saturation, can be entered at a rate
 * the physical byte-arrival rate alone can't explain -- live-captured
 * evidence this same investigation), DSB's own wait-for-completion
 * cost could plausibly be the difference between "barely keeping up"
 * and "falling behind enough to cascade into more overruns". DMB
 * (opc2=5) only ORDERS the write before any later access, without
 * waiting for it to fully complete -- the actual guarantee this exact
 * write-then-cross-register-read hazard needs, matching the SD
 * driver's own already-established convention (sdhost_fill_loop's own
 * DMB-after-SDEDM-read, kernel/drivers/sd/bcm2835_sdhost_fifo.S) for this identical
 * problem class. */
.global mem_barrier_dmb
mem_barrier_dmb:
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 5
    mov r0, #0
    mov r1, #0
    bx lr

/* void shutdown_halt_forever(void) -- user-requested (2026-10-17,
 * real-HW SD-corruption investigation, task #357 follow-up): a hard
 * power cut while the board might still be mid-write to the SD card
 * is what's suspected to have damaged this session's own card (see
 * feedback_dhruva_realhw_power_cycle_safety memory note) -- DhruvaOS
 * had no way to tell the user "nothing is writing, it's genuinely
 * safe to pull power now" versus "a write might still be in flight".
 * This is that signal's implementation: called ONLY from shell_
 * dispatch_shutdown (kernel/kernel_main.vani) after that function's
 * own "safe to power off" banner has already reached the UART.
 *
 * Masks BOTH IRQ and FIQ (unlike fault_data_abort/fault_prefetch_
 * abort's own halt loop in kernel/board/rpi1/vectors.S, which only needs an
 * explicit `cpsid f` -- IRQ is already masked for them by the
 * hardware's own exception-entry behavior, since they're real
 * exceptions; this is a normal SVC-mode call, not a trap, so nothing
 * has masked IRQ yet) -- guarantees the scheduler's own timer tick
 * can never fire again after this point, so NOTHING in this kernel
 * can touch the SD card (or anything else) once the banner has
 * printed. Never returns, same shape as that same vectors.S halt
 * loop -- `b .` is the only genuinely correct way to express "stop
 * here forever" on this core. */
.global shutdown_halt_forever
shutdown_halt_forever:
    cpsid if
    b .

/* u32 scheduler_get_tick_count() -- round 22 (2026-08-28): read-only
 * access to this whole scheduler's own notion of elapsed time (see
 * this file's own header comment on tick_count, and irq_entry.S's
 * comment on what actually increments it), needed by DHCP's new
 * lease-renewal timer (kernel_main.vani's dhcp_client_check_lease) to
 * measure elapsed time since a lease was granted. u32, not i64,
 * matching tick_count's own single-word storage and every other
 * scalar accessor in this project's convention of returning a single
 * AAPCS register rather than risking the r0:r1-pairing bug class
 * netif_state.S's netif_set_slot_len hit. Pure read-only
 * introspection, same safety argument as scheduler_ready_count right
 * below: no state changes, no scheduling decision made here, safe to
 * call from any context including an ISR. */
.global scheduler_get_tick_count
scheduler_get_tick_count:
    ldr r0, =tick_count
    ldr r0, [r0]
    bx lr

/* Round 60 crash investigation: diagnostic-only accessor, read from
 * the Data Abort handler to report which task was running at fault
 * time (a fault handler must never assume the corruption it's
 * reporting hasn't also hit heap/stack state, but current_task is a
 * plain, always-valid .bss word -- safe to read unconditionally). */
.global current_task_get
current_task_get:
    ldr r0, =current_task
    ldr r0, [r0]
    bx lr

/* BUG (round 71 audit, 2026-09-05): all five *_get functions below
 * are declared `-> i64` in kernel_main.vani (genuine 64-bit AAPCS
 * return, r0:r1 pair) but only ever set r0 -- found while chasing
 * down a real corrupted-value bug in an unrelated new feature
 * (boot/fb_state.S's own accessors had the identical bug; see that
 * file's own comment for the full root-cause story) and then swept
 * for here too, this codebase's own established discipline after
 * finding one instance of a bug class. Each of these feeds `diagnose`
 * `uart_put_i64` directly -- garbage in r1 could have been silently
 * printing wrong (huge or negative) counter values in `diagnose`'s
 * own output this whole time, masked whenever leftover r1 happened
 * to already be zero. The diag_ring_push call sites for these same
 * three counters were never at risk (they truncate `as u32`, which
 * only ever reads r0). Fixed by explicitly zeroing r1: every one of
 * these counters is a genuine non-negative 32-bit count, so
 * zero-extension is always the correct 64-bit value. */
.global context_switch_count_get
context_switch_count_get:
    ldr r0, =context_switch_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global syscall_reschedule_count_get
syscall_reschedule_count_get:
    ldr r0, =syscall_reschedule_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global prio_lock_count_get
prio_lock_count_get:
    ldr r0, =prio_lock_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global mutex_contention_count_get
mutex_contention_count_get:
    ldr r0, =mutex_contention_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global mutex_wait_worst_ticks_get
mutex_wait_worst_ticks_get:
    ldr r0, =mutex_wait_worst_ticks
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global mutex_handoff_t0_get
mutex_handoff_t0_get:
    ldr r0, =mutex_handoff_t0
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global mutex_handoff_t0_set
mutex_handoff_t0_set:
    ldr r1, =mutex_handoff_t0
    str r0, [r1]
    mov r1, #0
    bx lr

.global mutex_handoff_worst_us_get
mutex_handoff_worst_us_get:
    ldr r0, =mutex_handoff_worst_us
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global mutex_handoff_worst_us_set
mutex_handoff_worst_us_set:
    ldr r1, =mutex_handoff_worst_us
    str r0, [r1]
    mov r1, #0
    bx lr

.global irq_tick_worst_us_get
irq_tick_worst_us_get:
    ldr r0, =irq_tick_worst_us
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global swi_fast_worst_us_get
swi_fast_worst_us_get:
    ldr r0, =swi_fast_worst_us
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global swi_fast_total_us_get
swi_fast_total_us_get:
    ldr r0, =swi_fast_total_us
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global swi_fast_count_get
swi_fast_count_get:
    ldr r0, =swi_fast_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

/* Accessors for irq_mask_worst_us/total_us/count -- see that table's
 * own header comment for the full design. */
.global irq_mask_worst_us_get
irq_mask_worst_us_get:
    ldr r0, =irq_mask_worst_us
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global irq_mask_total_us_get
irq_mask_total_us_get:
    ldr r0, =irq_mask_total_us
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global irq_mask_count_get
irq_mask_count_get:
    ldr r0, =irq_mask_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global irq_tick_worst_us_set
irq_tick_worst_us_set:
    ldr r1, =irq_tick_worst_us
    str r0, [r1]
    mov r1, #0
    bx lr

/* u32 is_usr_mode_task_get_at(u32 task_index) -- see is_usr_mode_task's
 * own header comment above for the full design. */
.global is_usr_mode_task_get_at
is_usr_mode_task_get_at:
    ldr r1, =is_usr_mode_task
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

/* void scheduler_restore_usr_sp() -- called immediately before EVERY
 * final `ldmia sp!,{r0,r1};msr spsr_cxsf,r0;ldmia sp!,{r0-12,lr,pc}^`
 * restore in this project (task_sleep_ticks below, dhruva_mutex_lock/
 * _unlock, irq_entry.S, fiq_entry.S, start_multitasking) -- see usr_
 * sp_table's own header comment above for the full "why". current_
 * task at every one of those call sites always already correctly
 * reflects WHICHEVER task is about to actually resume (set by
 * scheduler_pick_next before every one of them runs), regardless of
 * which specific site triggered the switch -- so one shared check
 * here, keyed on current_task, is correct from any of them. A no-op
 * for every SVC-mode task (is_usr_mode_task[i]==0, true for every
 * task in this project except IDLE today) -- existing behavior is
 * completely unchanged for those, by construction.
 *
 * ROUND 2026-09-19 (task #253, real-WCET investigation): the `cps
 * #0x1F; mov sp,r1; cps #0x13` dip below used to be how this read/
 * wrote sp_usr -- two real mode-switch instructions on the hottest
 * shared restore path in the whole scheduler, paid on every single
 * context switch touching a USR-mode task. Confirmed against real
 * Linux (arch/arm/kernel/entry-common.S's own `vector_swi`, `stmdb r8,
 * {sp,lr}^`) that ARM mode (not Thumb-2, which this project never
 * targets) has a dedicated single-instruction form for exactly this:
 * LDM/STM with the `^` suffix and PC excluded from the register list
 * transfers the USER-bank version of whatever registers ARE listed,
 * from ANY privileged mode, with NO mode switch at all -- Linux's own
 * `store_user_sp_lr`/`load_user_sp_lr` macros (entry-header.S) use the
 * slower `cps`-based dance ONLY as a Thumb-2 fallback, where this form
 * isn't encodable; their own comment says so directly. Not valid with
 * register writeback (`!`) per the ARM ARM -- none used here. Replaces
 * both the redundant value-load (`ldr r1,[r1,r0,lsl#2]`) AND the
 * `cps`/`mov`/`cps` triple with one `ldmia` reading sp_usr straight out
 * of usr_sp_table's own memory.
 *
 * ROUND 2026-09-20 (task #253 redesign attempt 4 -- real root cause,
 * minimal fix, no frame resizing): this function used to restore ONLY
 * sp_usr, never lr_usr -- lr_usr (r14_usr) is a SINGLE PHYSICAL
 * REGISTER shared by every USR-mode task, and the shared exception-
 * return idiom every restore call site ends with (`ldmia sp!,{r0-12,
 * lr,pc}^`) loads its own "lr" word into whichever mode's bank is
 * ACTIVE WHEN THAT INSTRUCTION EXECUTES -- still SVC, since the mode
 * switch to USR only takes effect as that instruction retires, per the
 * ARM ARM's own LDM-exception-return pseudocode (general-purpose
 * registers load first, into the CURRENT bank; PC/CPSR load last).
 * Confirmed directly against real Linux (arch/arm/kernel/entry-
 * header.S's `restore_user_regs`): Linux NEVER folds a user-mode
 * resume's r0-r12+lr restore into the same combined, pc-inclusive `^`
 * form this project's shared restore tail uses (that form -- Linux's
 * own `svc_exit` -- is reserved for SAME-mode resume, e.g. IRQ
 * returning to interrupted SVC code, where "lr loads into the active
 * bank" is exactly correct because no mode switch happens). For a
 * genuine user-mode resume, Linux always uses a SEPARATE, non-pc `^`
 * form (`ldmdb r2,{r0-lr}^`, entry-header.S) specifically BECAUSE
 * excluding pc from the list changes this from "LDM exception return"
 * to "LDM user registers" -- unconditionally targeting the USER bank
 * of every listed register, lr included, regardless of current mode,
 * with no mode switch of its own at all. This function's own existing
 * `ldmia r1,{sp}^` already relies on exactly that same non-pc form for
 * sp_usr -- it was simply never extended to lr at the same time.
 *
 * Three previous attempts at this fix (2026-09-20, reverted --
 * memory: project_dhruva_task253_lr_usr_redesign_attempt_2026_09_20)
 * all tried to GROW the 68-byte frame to carry sp_usr/lr_usr as new
 * fields, which requires every restore tail's own fixed instruction
 * count to agree on the new size -- exactly the class of asymmetry
 * that caused two of those three regressions. This fix needs no frame
 * resizing at all: irq_entry.S/fiq_entry.S's own capture-side fix
 * (round 2026-09-19, `stmia r1,{sp,lr}^`) ALREADY stores the correct
 * lr_usr value into the EXISTING true_lr field (frame offset 60) --
 * that work was already committed, tested, and never reverted; only
 * the RESTORE side (here) was still discarding it. At the moment this
 * function runs, "sp" (post this function's own `push{r0-r3}` below)
 * points 16 bytes into the about-to-resume task's own frame, so
 * [sp,#76] == [original frame base, #60] == that same true_lr field.
 *
 * That field's value is ALWAYS safe to write into lr_usr, even though
 * it is not always semantically "a real lr_usr" -- for a task resuming
 * via irq_entry.S/fiq_entry.S (genuinely preempted mid-USR-code), it
 * IS the real lr_usr, correctly captured. For a task resuming via
 * task_sleep_ticks_impl/dhruva_mutex_lock_impl's own voluntary block-
 * then-resume (always SVC-mode-internal: true_lr there is "return to
 * swi_return_to_usr", kernel/arch/armv6/swi_entry.S), writing that address into
 * lr_usr is harmless because it is UNCONDITIONALLY overwritten before
 * ever being read: swi_return_to_usr's own final `movs pc,lr` uses
 * lr_SVC (loaded via a plain, non-banked `ldr`, untouched by this
 * function), and lands back inside the calling trampoline
 * (task_sleep_ticks/dhruva_mutex_lock/etc., swi_entry.S), whose very
 * first instruction on resume is `mov lr, r4` -- r4 having staged the
 * task's TRUE original lr_usr, unbanked, safely round-tripped through
 * this exact frame's own ordinary r0-r12 save/restore the whole time.
 * So the transient "wrong" write this function makes in that case is
 * always replaced before any code path can observe it.
 *
 * r0-r3 preserved defensively (every call site is about to overwrite
 * them from its own restore anyway, but preserving costs nothing and
 * removes any need to re-audit this if a future call site's own
 * register usage differs) -- r4-r11 never touched, so no AAPCS
 * callee-save concern even though every caller here is hand-written
 * asm, not vani code. */
.global scheduler_restore_usr_sp
scheduler_restore_usr_sp:
    push {r0-r3}
    ldr r0, =current_task
    ldr r0, [r0]
    ldr r1, =is_usr_mode_task
    ldr r1, [r1, r0, lsl #2]
    cmp r1, #0
    beq scheduler_restore_usr_sp_done
    ldr r1, =usr_sp_table
    add r1, r1, r0, lsl #2  /* r1 = &usr_sp_table[current_task] */
    ldr r2, [r1]             /* r2 = saved sp_usr */
    ldr r3, [sp, #76]        /* r3 = resuming frame's own true_lr field
                             * (original frame base + 60, adjusted +16
                             * for this function's own push{r0-r3}
                             * above) -- see this function's own header
                             * comment for why this is always either a
                             * genuine lr_usr or a harmless, soon-
                             * overwritten value */
    ldr r1, =usr_sp_lr_restore_scratch
    str r2, [r1]
    str r3, [r1, #4]
    ldmia r1, {sp, lr}^      /* single instruction restores BOTH sp_usr
                             * and lr_usr -- no mode switch, no pc in
                             * the list, see this function's own header
                             * comment */
scheduler_restore_usr_sp_done:
    pop {r0-r3}
    bx lr

.global irq_count_increment
irq_count_increment:
    ldr r0, =irq_count
    ldr r1, [r0]
    add r1, r1, #1
    str r1, [r0]
    mov r0, r1
    bx lr

.global irq_count_get
irq_count_get:
    ldr r0, =irq_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

/* u32 sp_table_get_at(u32 index) -- read-only accessor for sp_table
 * (this file's own, local -- never `.global` before now -- per-task
 * saved SVC-stack-pointer table, the SAME state scheduler_pick_next's
 * own restore path reads to resume a task). Declared in kernel_main.
 * vani for a long time (`extern "C" fn sp_table_get_at`) but never
 * actually implemented anywhere -- a stale declaration, not
 * previously a real caller -- until task #357's own abort-handler
 * stack-dump diagnostic (2026-10-15) became the first real use. */
.global sp_table_get_at
sp_table_get_at:
    ldr r1, =sp_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

/* u32 usr_sp_table_get_at(u32 task_index) / i64 usr_sp_table_set_at(
 *   u32 task_index, mut ref i64 value) -- see usr_sp_table's own
 * header comment above for the full design. _set_at is called exactly
 * once per USR-mode task, at creation time, to seed its initial sp_usr
 * (dhruva_alloc_usrstack_domain's own caller in kernel_main.vani) --
 * every LATER update happens automatically, via irq_entry.S/
 * fiq_entry.S's own new mode-aware capture logic, never through this
 * setter again. */
.global usr_sp_table_get_at
usr_sp_table_get_at:
    ldr r1, =usr_sp_table
    ldr r0, [r1, r0, lsl #2]
    mov r1, #0
    bx lr

.global usr_sp_table_set_at
usr_sp_table_set_at:
    ldr r2, =usr_sp_table
    str r1, [r2, r0, lsl #2]
    mov r0, #0
    mov r1, #0
    bx lr

/* mut ref i64 prepare_stack_common_usr(mut ref i64 stack_top,
 *                                        fn() -> i64 entry_addr)
 * Byte-for-byte identical to prepare_stack_common above, EXCEPT
 * spsr=0x10 (USR mode) instead of 0x13 (SVC) -- see is_usr_mode_
 * task's own header comment for the full "why". Duplicated rather
 * than parameterized (a 3rd "which mode" argument would work, but
 * every OTHER two-shaped-exit function in this project already
 * favors visible duplication over a shared branchy helper for this
 * exact class of fragile frame-construction code -- see fiq_entry.S's
 * own header comment on why its restore tail is duplicated from
 * irq_entry.S's rather than branched-to) -- kept next to prepare_
 * stack_common on purpose so a future change to one is easy to notice
 * needs the same change in the other. task_d is the only caller
 * today (task_d_init_stack_usr, below); a freshly-launched USR-mode
 * task's own initial sp_usr is NOT set here -- that's usr_sp_table's
 * own job (seeded separately by task_d_init_stack_usr's own caller in
 * kernel_main.vani), consulted later by scheduler_restore_usr_sp the
 * first time this task actually gets scheduled. */
.global prepare_stack_common_usr
prepare_stack_common_usr:
    sub r0, r0, #68
    mov r2, #0x10          /* spsr = USR mode -- the one difference from
                             * prepare_stack_common's own 0x13 */
    str r2, [r0, #0]       /* spsr */
    mov r2, #0x1A          /* pad = builder tag 0x1A (task init) */
    str r2, [r0, #4]       /* pad */
    mov r2, #0
    str r2, [r0, #8]       /* r0 */
    str r2, [r0, #12]      /* r1 */
    str r2, [r0, #16]      /* r2 */
    str r2, [r0, #20]      /* r3 */
    str r2, [r0, #24]      /* r4 */
    str r2, [r0, #28]      /* r5 */
    str r2, [r0, #32]      /* r6 */
    str r2, [r0, #36]      /* r7 */
    str r2, [r0, #40]      /* r8 */
    str r2, [r0, #44]      /* r9 */
    str r2, [r0, #48]      /* r10 */
    str r2, [r0, #52]      /* r11 */
    str r2, [r0, #56]      /* r12 */
    str r1, [r0, #60]      /* true_lr = entry point */
    str r1, [r0, #64]      /* resume_pc = entry point */
    bx lr

/* mut ref i64 task_d_init_stack_usr(mut ref i64 stack_base,
 *                                     i64 stack_bytes)
 * task #253: task_d (IDLE)'s own USR-mode launch path -- same 2-arg
 * shape as task_d_init_stack above (stack_base -> r0, stack_bytes's
 * low word -> r2, matching this file's own established AAPCS i64-
 * pairing convention, see task_create's own header comment), just
 * calling prepare_stack_common_usr instead of prepare_stack_common.
 * Builds task_d's INITIAL SVC-side frame only (the one sp_table[3]
 * itself points at) -- task_d's own separate USR-mode stack (sp_usr)
 * is allocated and seeded into usr_sp_table[3] by this function's own
 * caller in kernel_main.vani (dhruva_alloc_usrstack_domain +
 * usr_sp_table_set_at), not here. */
.global task_d_init_stack_usr
task_d_init_stack_usr:
    /* is_usr_mode_task[3] = 1 -- set explicitly here rather than in
     * the table's own .bss initializer (the assembler correctly
     * rejects a non-zero .bss value; see that table's own comment),
     * using r3/r12 as scratch (r0-r2 must survive untouched for the
     * tail call below). */
    /* BUG found+fixed 2026-09-19 (task #253 Phase 3, converting task_a
     * to USR mode): this and every other task_X_init_stack_usr function
     * below originally used r4 for the scratch "value 1" write -- but
     * r4 is AAPCS callee-saved, and kernel_main.vani's own boot
     * sequence keeps genuinely live values in r4-r11 across calls on
     * the strength of that guarantee (same bug class as sdcard_state.S's
     * own file-level comment, and as the r5/r6/r8/r9/r11/r7 bugs just
     * fixed in swi_entry.S). Latent and harmless as long as only
     * task_d_init_stack_usr was ever called (nothing downstream needed
     * r4 preserved across it) -- surfaced the instant task_a_init_
     * stack_usr was wired in ahead of it in the same boot sequence: its
     * own r4 clobber destroyed kernel_main's still-live r4 (holding
     * stack_d), corrupting task_d_init_stack_usr's own later call with
     * a near-zero stack pointer. Fixed by moving the scratch write to
     * r12 (AAPCS caller-saved, always safe to clobber) in all six of
     * these functions -- r0-r2 must still survive untouched for the
     * tail call to prepare_stack_common_usr below. */
    ldr r3, =is_usr_mode_task
    mov r12, #1
    str r12, [r3, #12]     /* index 3 * 4 bytes */
    add r0, r0, r2
    ldr r1, =task_d
    b prepare_stack_common_usr

/* Task #253 Phase 3 (2026-09-18): the remaining 5 fixed tasks'
 * (HIGH/MEDIUM/LOW/GC/SHELL) own USR-mode launch paths -- byte-for-
 * byte the same pattern as task_d_init_stack_usr above, just each
 * setting its own task-index slot in is_usr_mode_task (0/1/2/4/5 --
 * index 3, task_d, is already set by task_d_init_stack_usr itself)
 * and branching to its own entry point. Every one of these now
 * genuinely NEEDS the SWI syscall trap (kernel/arch/armv6/swi_entry.S) -- unlike
 * task_d/IDLE, all five call at least one of task_sleep_ticks/dhruva_
 * mutex_lock/_unlock somewhere in their own body. */
.global task_a_init_stack_usr
task_a_init_stack_usr:
    ldr r3, =is_usr_mode_task
    mov r12, #1
    str r12, [r3, #0]       /* index 0 */
    add r0, r0, r2
    ldr r1, =task_a
    b prepare_stack_common_usr

.global task_b_init_stack_usr
task_b_init_stack_usr:
    ldr r3, =is_usr_mode_task
    mov r12, #1
    str r12, [r3, #4]       /* index 1 */
    add r0, r0, r2
    ldr r1, =task_b
    b prepare_stack_common_usr

.global task_c_init_stack_usr
task_c_init_stack_usr:
    ldr r3, =is_usr_mode_task
    mov r12, #1
    str r12, [r3, #8]       /* index 2 */
    add r0, r0, r2
    ldr r1, =task_c
    b prepare_stack_common_usr

.global task_e_init_stack_usr
task_e_init_stack_usr:
    ldr r3, =is_usr_mode_task
    mov r12, #1
    str r12, [r3, #16]      /* index 4 */
    add r0, r0, r2
    ldr r1, =task_e
    b prepare_stack_common_usr

.global task_f_init_stack_usr
task_f_init_stack_usr:
    ldr r3, =is_usr_mode_task
    mov r12, #1
    str r12, [r3, #20]      /* index 5 */
    add r0, r0, r2
    ldr r1, =task_f
    b prepare_stack_common_usr

/* mut ref i64 stack_region_top(mut ref i64 base, i64 bytes) -- trivial
 * `base + bytes` helper (same u32/i64-pairing convention as task_d_
 * init_stack_usr above: base -> r0, bytes's low word -> r2), used by
 * kernel_main.vani's own boot sequence to compute a USR stack's TOP
 * address (usr_sp_table_set_at needs the top -- sp grows down -- not
 * the base dhruva_alloc_usrstack_domain returns) without needing raw
 * pointer arithmetic on the vani side. Exactly the same one-
 * instruction computation every task_X_init_stack function above
 * already does internally for its own SVC-side stack; exposed here as
 * its own callable primitive since this particular addition needs to
 * happen on the CALLER's side (kernel_main.vani), not inside an
 * init_stack function, for the USR-stack case. */
.global stack_region_top
stack_region_top:
    add r0, r0, r2
    bx lr



/* TEST-ONLY (round 22, dhcp_renewal_self_test -- not part of any
 * live path): directly sets tick_count, so a boot self-test can
 * stage "N seconds have elapsed since the lease was granted" without
 * either waiting real wall-clock time for real ticks, or subtracting
 * an assumed margin from whatever tick_count happens to already be
 * at self-test time -- which, this early in boot, can genuinely
 * still be 0 or 1, and subtracting from that in u32 space is exactly
 * the kind of underflow this project's own inconsistent overflow
 * trap has hit for real before (see e.g. round 2's eval_apply
 * finding). Safe to mutate directly here specifically because every
 * self-test in this project runs from kernel_main's own single-
 * threaded setup, strictly BEFORE start_multitasking creates any task
 * or unmasks IRQs (see that function's own comment) -- no task's
 * sleep_until_table entry is meaningful yet, and no real timer IRQ
 * can fire concurrently to race this write, so there is no scheduling
 * side effect to worry about. */
.global scheduler_set_tick_count_test_only
scheduler_set_tick_count_test_only:
    ldr r1, =tick_count
    str r0, [r1]
    mov r0, #0
    bx lr

/* i64 scheduler_ready_count() -- Phase 5's run-queue-depth signal for
 * the governor: how many tasks have sleep_until_table[i] <= the
 * current tick_count (i.e. are actually ready right now), not
 * counting idle (task_d, index 3, always ready by design -- see
 * scheduler_pick_next's own comment on why idle must always qualify;
 * counting it would make "ready_count" read as "at least 1" forever,
 * useless as a load signal). Pure read-only introspection, safe to
 * call from any context including an ISR: no state changes, no
 * scheduling decision made here.
 *
 * Round 54: widened to scan all MAX_TASKS=16 slots, and -- UNLIKE
 * scheduler_pick_next, which never needed a fix for this -- this
 * function must explicitly skip an unused slot (eff_prio_table[i] ==
 * 255) too: it only ever looks at sleep_until_table, which an unused
 * slot's own .bss zero-init leaves at 0 (== "always ready"), and
 * would otherwise inflate the count with every never-created slot.
 *
 * TASK #357 follow-up (2026-10-18, real-HW SENTINEL register-corruption
 * investigation): found via a project-wide sweep for exactly this bug
 * class (functions declared `extern "C" fn` in kernel_main.vani --
 * i.e. called with a normal `bl` from vani/GCC-compiled code, where
 * AAPCS makes r4-r11 the CALLEE's responsibility to preserve -- that
 * freely clobber r4-r11 with no save/restore at all). This function
 * used r4, r5, r6, r9 as pure scratch (loop index, temporaries) with
 * zero protection -- unlike scheduler_pick_next's own r8-r11 (see its
 * header comment: an almost identical incident, round 65, fixed with
 * the exact same push/pop shape below) or dhruva_prio_lock_impl's own
 * r4/r5 (round 53), both already hardened for this. One real call site
 * (kernel_main.vani's `diagnose` shell command) runs directly inside
 * task_f/shell -- the exact task this round's own live SENTINEL catch
 * (resume_pc_sentinel_bad's new register dump) showed with garbage in
 * several r0-r12 slots, and the same run where phase4_milestone.py's
 * own "[FAIL] diagnose shows per-task run-ticks" clusters alongside
 * tlsecho/httpecho/mqttecho failing together -- consistent with (not
 * yet proven to be the sole cause of) a shared corruption event. If
 * GCC keeps any of task_f's own live local state in r4/r5/r6/r9 across
 * this call, it is silently destroyed the instant this function
 * returns -- fixed the same way as every other instance of this bug
 * class in this file: push the caller's values, pop them back
 * immediately before the one return. */
.global scheduler_ready_count
scheduler_ready_count:
    push {r4, r5, r6, r9}
    ldr r1, =tick_count
    ldr r1, [r1]                   /* r1 = tick_count */
    ldr r2, =sleep_until_table
    ldr r6, =eff_prio_table
    mov r3, #0                     /* r3 = count */
    mov r9, #0                     /* r9 = task index */
srq_loop:
    cmp r9, #16                    /* MAX_TASKS */
    bge srq_done
    cmp r9, #3                     /* skip idle (index 3) -- see comment above */
    beq srq_next
    ldr r5, [r6, r9, lsl #2]       /* eff_prio[i] */
    cmp r5, #255
    beq srq_next                   /* unused slot -- skip */
    ldr r4, [r2, r9, lsl #2]       /* sleep_until[i] */
    cmp r4, r1
    addle r3, r3, #1               /* ready if sleep_until[i] <= tick_count */
srq_next:
    add r9, r9, #1
    b srq_loop
srq_done:
    mov r0, r3
    mov r1, #0
    pop {r4, r5, r6, r9}            /* restore the caller's own values --
                                     * see this function's own header
                                     * comment for the full "why" */
    bx lr

/* mut ref i64 task_{a,b,c,d}_init_stack(mut ref i64 stack_base, i64 stack_bytes)
 * Builds a fake initial context, shaped identically to what every
 * restore path above expects (spsr, pad, r0-r12, lr). spsr=0x13 (SVC
 * mode, IRQ/FIQ enabled, ARM state), not zero -- zero decodes to a
 * reserved/invalid CPSR mode field, corrupting the CPU the instant a
 * task is first resumed. task_d is the idle task (see scheduler_pick_
 * next's comment for why it exists). */
.global task_a_init_stack
task_a_init_stack:
    add r0, r0, r2
    ldr r1, =task_a
    b prepare_stack_common

.global task_b_init_stack
task_b_init_stack:
    add r0, r0, r2
    ldr r1, =task_b
    b prepare_stack_common

.global task_c_init_stack
task_c_init_stack:
    add r0, r0, r2
    ldr r1, =task_c
    b prepare_stack_common

.global task_d_init_stack
task_d_init_stack:
    add r0, r0, r2
    ldr r1, =task_d
    b prepare_stack_common

.global task_e_init_stack
task_e_init_stack:
    add r0, r0, r2
    ldr r1, =task_e
    b prepare_stack_common

.global task_f_init_stack
task_f_init_stack:
    add r0, r0, r2
    ldr r1, =task_f
    b prepare_stack_common

prepare_stack_common:
    /* Round 68: explicit 17-word (68-byte) frame -- see irq_entry.S's
     * own header comment for the full "why" (true_lr vs resume_pc
     * split). A freshly-launched task has no meaningful "true_lr" of
     * its own yet (it never legitimately returns to anything via a
     * live r14), but the slot must still exist so the shared restore
     * code's fixed-size ldm reads a consistent layout -- entry point
     * duplicated into both words, same harmless pattern task_sleep_
     * ticks/dhruva_mutex_lock use for their own voluntary switches. */
    sub r0, r0, #68
    mov r2, #0x13
    str r2, [r0, #0]       /* spsr */
    mov r2, #0x1A          /* pad = builder tag 0x1A (task init) */
    str r2, [r0, #4]       /* pad */
    mov r2, #0
    str r2, [r0, #8]       /* r0 */
    str r2, [r0, #12]      /* r1 */
    str r2, [r0, #16]      /* r2 */
    str r2, [r0, #20]      /* r3 */
    str r2, [r0, #24]      /* r4 */
    str r2, [r0, #28]      /* r5 */
    str r2, [r0, #32]      /* r6 */
    str r2, [r0, #36]      /* r7 */
    str r2, [r0, #40]      /* r8 */
    str r2, [r0, #44]      /* r9 */
    str r2, [r0, #48]      /* r10 */
    str r2, [r0, #52]      /* r11 */
    str r2, [r0, #56]      /* r12 */
    str r1, [r0, #60]      /* true_lr = entry point */
    str r1, [r0, #64]      /* resume_pc = entry point */
    bx lr

/* Round 54 -- general task-creation API. Verified BEFORE writing this
 * that vani genuinely supports function pointers as real, first-class
 * values through both backends (a throwaway spike compiled a `fn() ->
 * i64` parameter all the way through vanic's LLVM path to a real ARM
 * `blx r0` indirect call, not just the C backend) -- so unlike the
 * existing task_a-f_init_stack functions above (each hardcoding its
 * own entry point via `ldr r1, =task_X`), this takes the entry point
 * as a genuine runtime argument and works for ANY vani function, not
 * just the 6 built in at compile time.
 *
 * mut ref i64 task_generic_init_stack(fn() -> i64 entry_fn,
 *                                       mut ref i64 stack_base,
 *                                       u32 stack_bytes)
 * entry_fn (a function pointer -- one register, no AAPCS i64-pairing
 * concern) -> r0; stack_base -> r1; stack_bytes (u32, deliberately not
 * i64, for the exact same reason -- see dharafs_buf.S's own file
 * comment on why every parameter there is u32) -> r2. Rearranges into
 * prepare_stack_common's own expected r0=stack_top/r1=entry_addr
 * shape and tail-calls it. */
.global task_generic_init_stack
task_generic_init_stack:
    add r1, r1, r2          /* r1 = stack_base + stack_bytes = stack top */
    mov r3, r0               /* stash entry_fn (r0 is about to be
                               * reused for prepare_stack_common's own
                               * r0=stack_top convention) */
    mov r0, r1               /* r0 = stack top */
    mov r1, r3               /* r1 = entry point */
    b prepare_stack_common

/* Task #253 Phase 3 (2026-09-18): task_create_usr's own USR-mode
 * counterpart to task_generic_init_stack above -- identical argument
 * shape, just tail-calling prepare_stack_common_usr (spsr=0x10)
 * instead of prepare_stack_common (spsr=0x13). */
.global task_generic_init_stack_usr
task_generic_init_stack_usr:
    add r1, r1, r2
    mov r3, r0
    mov r0, r1
    mov r1, r3
    b prepare_stack_common_usr

/* void task_table_init()
 * Seeds the 10 free slots (indices 6-15, task_create's own) of
 * eff_prio_table with the "unused" sentinel (255) -- .bss's own
 * zero-init would otherwise leave them at 0, which looks like a
 * real, ready, HIGHEST-priority task and would crash the instant
 * the scheduler ever tried to switch to that slot's uninitialized
 * stack pointer before any real task_create() call.
 *
 * MUST be called exactly once, before the FIRST task_create() call
 * and before start_multitasking (kernel_main.vani's boot sequence
 * does both). This used to be inlined directly into
 * start_multitasking, which is too late: kernel_main.vani calls
 * task_create() during its own boot-time setup, before
 * start_multitasking ever runs -- task_create's scan for the 255
 * sentinel found nothing (slots still read .bss's zeroed 0) and
 * always returned "no free slot" (0xFFFFFFFF), even though no slot
 * was actually taken. A second version of this fix that instead
 * left the seeding inside start_multitasking AND called it again
 * here would have been worse: it would silently overwrite any task
 * already created by a pre-start_multitasking task_create() call,
 * wiping out a live task's table entry. Splitting this into its own
 * one-shot function, called exactly once from kernel_main.vani
 * before anything else touches eff_prio_table, avoids both bugs. */
.global task_table_init
task_table_init:
    ldr r0, =eff_prio_table
    mov r1, #255
    mov r2, #6
ttinit_loop:
    cmp r2, #16
    bge ttinit_done
    str r1, [r0, r2, lsl #2]
    add r2, r2, #1
    b ttinit_loop
ttinit_done:
    // Round 55: also seed mutex_owner_table's MAX_MUTEXES slots to the
    // same 255 "unlocked" sentinel -- r1 still holds 255 from above.
    ldr r0, =mutex_owner_table
    mov r2, #0
ttinit_mutex_loop:
    cmp r2, #MAX_MUTEXES
    bge ttinit_mutex_done
    str r1, [r0, r2, lsl #2]
    add r2, r2, #1
    b ttinit_mutex_loop
ttinit_mutex_done:
    bx lr

/* u32 task_create(fn() -> i64 entry_fn, mut ref i64 stack_base,
 *                  u32 stack_bytes, u32 priority)
 * Finds a free slot (indices 6-15 -- 0-5 stay reserved for the fixed
 * HIGH/MEDIUM/LOW/IDLE/GC/SHELL set), builds the new task's initial
 * context via task_generic_init_stack above, and publishes it into
 * the scheduler's own tables. Returns the new task's index, or
 * 0xFFFFFFFF (u32 -1) if every slot is already taken.
 *
 * All four parameters are single registers (fn pointer, ref, and two
 * u32s -- deliberately not i64, same AAPCS-pairing-avoidance reasoning
 * as task_generic_init_stack above), so this is a completely ordinary
 * r0-r3 call with no stack-spilled arguments to get wrong.
 *
 * Safe to call after start_multitasking (i.e. from a running task,
 * not just at boot): the whole scan-and-publish sequence runs with
 * IRQs masked, so a concurrent scheduler_pick_next (from a timer tick
 * on any other core -- moot on this single-core target, but same
 * discipline as every other shared-table mutation in this file) can
 * never observe a half-published slot. */
.global task_create
task_create:
    stmdb sp!, {r4-r9, lr}
    mov r4, r0              /* entry_fn */
    mov r5, r1              /* stack_base */
    mov r6, r2              /* stack_bytes */
    mov r7, r3              /* priority */

    mrs r8, cpsr
    cpsid if

    ldr r0, =eff_prio_table
    mov r9, #6               /* first free-slot candidate */
tc_scan_loop:
    cmp r9, #16              /* MAX_TASKS */
    bge tc_no_slot
    ldr r1, [r0, r9, lsl #2]
    cmp r1, #255
    beq tc_found_slot
    add r9, r9, #1
    b tc_scan_loop
tc_no_slot:
    msr cpsr_c, r8
    mvn r0, #0                /* u32 -1 == 0xFFFFFFFF: no free slot */
    ldmia sp!, {r4-r9, lr}
    bx lr
tc_found_slot:
    mov r0, r4                /* entry_fn */
    mov r1, r5                /* stack_base */
    mov r2, r6                /* stack_bytes */
    bl task_generic_init_stack
    /* r0 = new task's initial sp; r9 is callee-saved across `bl` per
     * AAPCS, so it still holds the free slot index found above */

    ldr r1, =sp_table
    str r0, [r1, r9, lsl #2]
    ldr r1, =eff_prio_table
    str r7, [r1, r9, lsl #2]
    ldr r1, =base_prio_table   /* Round 55: mirror eff_prio_table's own
                                * store exactly -- this is the task's
                                * TRUE priority, restored by dhruva_
                                * mutex_unlock after any inheritance
                                * boost */
    str r7, [r1, r9, lsl #2]
    ldr r1, =sleep_until_table
    mov r2, #0
    str r2, [r1, r9, lsl #2]   /* explicitly ready immediately -- .bss
                                * zero-init already gives this for a
                                * never-before-used slot, but set it
                                * explicitly rather than rely on that,
                                * since there's no task-deletion API to
                                * reason about reuse safety for yet */

    msr cpsr_c, r8
    mov r0, r9                 /* return the new task's slot index */
    ldmia sp!, {r4-r9, lr}
    bx lr

/* u32 task_create_usr(fn() -> i64 entry_fn, mut ref i64 stack_base,
 *                       u32 stack_bytes, u32 priority)
 * Task #253 Phase 3 (2026-09-18): task_create's own USR-mode
 * counterpart -- byte-for-byte identical except it calls task_
 * generic_init_stack_usr instead of task_generic_init_stack, and ALSO
 * sets is_usr_mode_task[found slot] = 1 (task_create's own dynamic
 * slot-assignment means, unlike the 6 fixed tasks, this can't be set
 * ahead of time by a caller who already knows the index -- it's only
 * known once task_create_usr itself finds a free slot). The 4 dynamic
 * tasks this project creates today (task_custom_demo, task_mutex_
 * demo_low/high, task_fsq -- kernel_main.vani's own boot sequence)
 * all switch to calling this instead of plain task_create; each still
 * needs its OWN separate USR stack allocated and seeded into usr_sp_
 * table by its own caller in kernel_main.vani (dhruva_alloc_usrstack_
 * domain + usr_sp_table_set_at + stack_region_top), exactly the same
 * pattern task_d_init_stack_usr's own caller already established --
 * this function only returns the new task's index, same as plain
 * task_create, so that pattern is unchanged, just now also needed
 * for 4 more callers instead of 1. */
.global task_create_usr
task_create_usr:
    stmdb sp!, {r4-r9, lr}
    mov r4, r0
    mov r5, r1
    mov r6, r2
    mov r7, r3

    mrs r8, cpsr
    cpsid if

    ldr r0, =eff_prio_table
    mov r9, #6
tcu_scan_loop:
    cmp r9, #16
    bge tcu_no_slot
    ldr r1, [r0, r9, lsl #2]
    cmp r1, #255
    beq tcu_found_slot
    add r9, r9, #1
    b tcu_scan_loop
tcu_no_slot:
    msr cpsr_c, r8
    mvn r0, #0
    ldmia sp!, {r4-r9, lr}
    bx lr
tcu_found_slot:
    mov r0, r4
    mov r1, r5
    mov r2, r6
    bl task_generic_init_stack_usr
    /* r9 still holds the free slot index (callee-saved across `bl`) */

    ldr r1, =sp_table
    str r0, [r1, r9, lsl #2]
    ldr r1, =eff_prio_table
    str r7, [r1, r9, lsl #2]
    ldr r1, =base_prio_table
    str r7, [r1, r9, lsl #2]
    ldr r1, =sleep_until_table
    mov r2, #0
    str r2, [r1, r9, lsl #2]
    ldr r1, =is_usr_mode_task
    mov r2, #1
    str r2, [r1, r9, lsl #2]

    msr cpsr_c, r8
    mov r0, r9
    ldmia sp!, {r4-r9, lr}
    bx lr

/* i64 start_multitasking(mut ref i64 sp_a, mut ref i64 sp_b,
 *                          mut ref i64 sp_c, mut ref i64 sp_d,
 *                          mut ref i64 sp_e, mut ref i64 sp_f)
 * Seeds sp_table and eff_prio_table (base priorities -- .bss is only
 * zeroed by boot.S, not pre-set to {0,1,2,3,4,3}) and enters task_a
 * (HIGH) for the first time. Six ref args: the first four -> r0, r1,
 * r2, r3, one register each (no AAPCS pairing concern -- that's only
 * for plain i64 scalar args), filling every core argument register
 * with none left over. The fifth and sixth (sp_e, sp_f) have nowhere
 * left to go but the stack, at [sp,#0] and [sp,#4] respectively --
 * confirmed directly from throwaway probe functions' callsite
 * disassembly (`strd r8, [sp]`, storing r8 and r9 as a pair) before
 * writing this, same discipline as every other AAPCS assumption this
 * project has been burned by trusting instead of checking. r3 (sp_d)
 * must be saved off before it's reused as scratch for table addresses
 * below, and sp_e/sp_f must be read from the stack before this
 * function's own first push changes what those offsets mean. Never
 * returns in practice. */
.global start_multitasking
start_multitasking:
    ldr r4, [sp, #0]           /* sp_e, passed on the stack -- read
                                 * before anything below touches sp */
    ldr r8, [sp, #4]           /* sp_f, likewise */
    mov r5, r3                 /* save sp_d before r3 becomes scratch */

    ldr r6, =sp_table
    str r0, [r6, #0]
    str r1, [r6, #4]
    str r2, [r6, #8]
    str r5, [r6, #12]
    str r4, [r6, #16]          /* task 4 (GC) */
    str r8, [r6, #20]          /* task 5 (SHELL) */

    ldr r6, =eff_prio_table
    mov r7, #0
    str r7, [r6, #0]         /* task 0 (HIGH) priority 0 */
    mov r7, #1
    str r7, [r6, #4]         /* task 1 (MEDIUM) priority 1 */
    mov r7, #2
    str r7, [r6, #8]         /* task 2 (LOW) priority 2 */
    mov r7, #3
    str r7, [r6, #16]        /* task 4 (GC) priority 3 -- the reserved
                               * best-effort band, below every hard-RT
                               * task, above idle */
    str r7, [r6, #20]        /* task 5 (SHELL) priority 3 too -- same
                               * best-effort band as GC; ties between
                               * them rotate fairly (round 75) rather
                               * than always favoring one, though in
                               * practice both are normally sleeping
                               * and rarely contend at the same instant
                               * anyway */
    mov r7, #4
    str r7, [r6, #12]        /* task 3 (IDLE) priority 4 -- worst,
                               * as always */

    // Round 55: mirror the exact same 6 stores into base_prio_table --
    // each fixed task's TRUE priority, restored by dhruva_mutex_unlock
    // after any inheritance boost (eff_prio_table's own value can be
    // temporarily boosted; base_prio_table's never is).
    ldr r6, =base_prio_table
    mov r7, #0
    str r7, [r6, #0]
    mov r7, #1
    str r7, [r6, #4]
    mov r7, #2
    str r7, [r6, #8]
    mov r7, #3
    str r7, [r6, #16]
    str r7, [r6, #20]
    mov r7, #4
    str r7, [r6, #12]

    // Round 54: indices 6-15 (task_create's free slots) are NOT
    // touched here -- task_table_init() (see its own comment above)
    // already seeded them to the 255 "unused" sentinel, and must run
    // before this function so that any task_create() call made
    // during kernel_main.vani's own boot sequence (before
    // start_multitasking) sees real free slots. Re-seeding here would
    // clobber whatever task_create already published into a slot.

    ldr r6, =current_task
    mov r7, #0
    str r7, [r6]

    /* Round 192: this function hands off straight to task 0 (HIGH)
     * WITHOUT going through scheduler_pick_next -- its own DACR-
     * restriction write (see that function's own comment) never runs
     * for this very first task, which would otherwise leave DACR at
     * mmu_init's permissive boot-time value (every domain Client)
     * until the first real scheduling decision. Task 0's own domain is
     * always domain 1 (task_index+1, task_index==0 here, hardcoded
     * rather than computed since this path only ever picks task 0) --
     * same domain-0-plus-own-domain-Client, everything-else-No-Access
     * value scheduler_pick_next would compute: bit0:1 (domain 0) |
     * bit2:3 (domain 1) = 0x1 | 0x4 = 0x5. */
    mov r7, #5
    mcr p15, 0, r7, c3, c0, 0

    mov sp, r0
    bl scheduler_restore_usr_sp     /* task #253: see task_sleep_ticks's
                                     * own call site above -- a no-op
                                     * here today (task_a/HIGH, index 0,
                                     * is always the first-launched task
                                     * and stays SVC-mode), kept for the
                                     * same reason every other restore
                                     * site gets this call: correctness
                                     * shouldn't depend on WHICH task
                                     * happens to launch first. */
    ldmia sp!, {r0, r1}
    msr spsr_cxsf, r0
    /* TASK #357 follow-up (2026-10-16): sentinel check -- see this
     * file's own resume_pc_sentinel_check header comment. */
    ldr r0, [sp, #56]
    ldr r1, [sp, #52]
    bl resume_pc_sentinel_check
    ldmia sp!, {r0-r12, lr, pc}^     /* see irq_entry.S's own restore
                                     * comment for why {lr,pc}^ replaces
                                     * the old {lr} + subs pc,lr,#0 */

.section ".text"
rr_quantum_ticks_get:
    ldr r0, =rr_quantum_ticks
    ldr r0, [r0]
    mov r1, #0
    bx lr
rr_quantum_ticks_set:
    cmp r0, #1
    movlo r0, #1
    ldr r1, =rr_quantum_ticks
    str r0, [r1]
    mov r0, #0
    mov r1, #0
    bx lr
rr_slice_start_tick_get:
    ldr r0, =rr_slice_start_tick
    ldr r0, [r0]
    mov r1, #0
    bx lr
