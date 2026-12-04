/* Dhruva Phase 2 -- IRQ entry/exit (ARM32), now with real preemption.
 *
 * Step A (BUG-229 fixed, tick delivery proven) always returned to
 * whatever was interrupted. Step B let the timer tick actually switch
 * which task runs. This version fixes a real bug Step B's simple
 * 2-task round robin never exercised: EVERY task in this scheduler
 * runs in SVC mode with its own dedicated per-task stack (that's what
 * makes task_sleep_ticks's plain `bl`-based context switch work at
 * all), but IRQ mode has its OWN separate banked sp, fixed at boot to
 * a small shared scratch stack (_irq_stack_top, kernel/board/rpi1/link.ld).
 * The first version of this file built its saved-context frame with
 * `stmdb sp!` while still in IRQ mode -- meaning that frame lived on
 * the shared IRQ stack, not on the interrupted task's own stack. That
 * "worked" as long as the interrupted task always happened to be the
 * one immediately resumed (Step B's round robin, and every task here
 * that always voluntarily calls task_sleep_ticks before any tick can
 * catch it running). It broke the instant a task was ever actually
 * caught running by a real hardware tick and something ELSE was
 * scheduled next -- the ONLY task that ever happens to in this demo is
 * idle (every other task always sleeps itself before the next tick
 * arrives): idle's "saved sp" ended up pointing into the shared IRQ
 * stack, which the very next interrupt's own entry sequence
 * unconditionally overwrites, and worse, the mismatched sp_irq left
 * dangling after switching to some OTHER task's frame meant the IRQ
 * stack pointer itself drifted into whatever task's memory happened
 * to be resumed. Found by instrumenting the scheduler with raw UART
 * debug prints (dbg_putc et al., since this bug predates having any
 * reliable print path once it triggers) and noticing sp_table[idle]
 * held an address nowhere near idle's actual allocated stack.
 *
 * Fix: stage the raw register dump on the IRQ stack exactly as
 * before (harmless -- it's popped back off within a few instructions,
 * before anything else can reuse that space), then relocate it onto
 * the interrupted task's REAL stack by switching to SVC mode with the
 * `cps` instruction (ARMv6+, mode-only switch -- does not touch the
 * I/F mask bits, so IRQs stay masked throughout) and copying it there.
 * From that point on, everything -- irq_dispatch, scheduler_switch_
 * from_irq, and the final restore of whichever task gets picked next
 * -- runs genuinely in SVC mode using the real per-task stack, which
 * is exactly what task_sleep_ticks already does for its own voluntary
 * switches. The two paths are now consistent: `sp_table` entries are
 * ALWAYS pointers into a real per-task stack, never into IRQ's shared
 * scratch space, regardless of whether a switch was tick-driven or
 * voluntary.
 */

/* ROUND 2026-09-19 (task #253, real-WCET investigation): 2-word scratch
 * for the USR-mode sp_usr/lr_usr capture below, replacing a `cps
 * #0x1F; ...; cps #0x13` mode-switch dip with ARM's single-instruction
 * user-register STM form (`stmia Rn,{sp,lr}^`) -- see scheduler_
 * restore_usr_sp's own header comment (context_switch.S) for the full
 * "why" and the real Linux reference (arch/arm/kernel/entry-common.S's
 * `vector_swi`, `stmdb r8,{sp,lr}^`) this is confirmed against.
 * Dedicated to this file (not shared with fiq_entry.S's own identical
 * need) so the two exception classes never have to reason about each
 * other's use of it -- IRQ masks FIQ for its own entire dispatch
 * (`cpsid f` below) and FIQ auto-masks both on entry, so this file's
 * own use can never be interrupted by a second concurrent user of it,
 * by construction, without depending on that same guarantee holding
 * for a buffer some OTHER file also touches. */
.section ".bss"
.align 2
irq_usr_capture_scratch:
    .word 0, 0

.section ".text"
/* 2026-11-30 BLACKBOX: record every interrupt entry into a RAM ring at
 * 0x009F0000 (never-cached section 9, board memory_map MEM_PERSIST_*; unused, above the loaded kernel image),
 * which survives a watchdog reset. The next boot snapshots it before
 * enabling interrupts (bb_boot_snapshot) and prints it after a hang
 * (`blackbox`). Entry (16 bytes): CLO, current_task | kind<<8, interrupted
 * pc, interrupted cpsr. Expects r0 = spsr, lr = resume pc; clobbers r1-r3
 * (already saved by the caller). Runs with FIQ masked (FIQ mode, or IRQ
 * after cpsid f), so writers never race. */
.macro BB_RECORD kind
    ldr r1, =0x009F0000
    ldr r2, [r1, #4]
    and r2, r2, #63           /* RAM is random on a cold boot */
    add r2, r1, r2, lsl #4    /* r2 = base + idx*16 (entry at +64) */
    ldr r3, =0x20003004
    ldr r3, [r3]
    str r3, [r2, #64]
    str lr, [r2, #72]
    str r0, [r2, #76]
    ldr r3, =current_task
    ldr r3, [r3]
    orr r3, r3, #(\kind << 8)
    str r3, [r2, #68]
    /* 2026-12-04: publish the index LAST, then drain the write buffer.
     * It used to be stored first and the ring is Normal non-cacheable
     * memory: the write buffer merged the repeated index stores and a
     * watchdog reset dropped them, so after `reboot` the saved index
     * lagged the entries by 4-9 (entries newer than "newest"). */
    sub r2, r2, r1
    add r2, r2, #16
    and r2, r2, #0x3F0        /* ((idx + 1) & 63) * 16 */
    lsr r2, r2, #4
    str r2, [r1, #4]
    mov r3, #0
    mcr p15, 0, r3, c7, c10, 4   /* DSB */
.endm

.global irq_entry
irq_entry:
    /* Round 68 -- ROOT CAUSE FOUND AND FIXED for the "still-open task_f
     * runtime-trap bug" (docs/TODO.md, context_switch.S's own task_
     * sleep_ticks comment): the saved-context frame's single "lr" word
     * used to serve TWO different purposes at once -- "the value to
     * restore into r14" and "the address to resume execution at" --
     * and for an INTERRUPT-driven switch (unlike a voluntary task_
     * sleep_ticks/dhruva_mutex_lock switch, where those two things are
     * legitimately the same value) these are NOT the same thing. The
     * interrupted task's TRUE r14 (whatever function it was executing
     * was itself going to `bx lr` back to, e.g. its own caller) was
     * NEVER actually saved anywhere -- it just sat in the physical
     * lr_svc register, banked and untouched right up until `bl irq_
     * dispatch`/`bl scheduler_switch_from_irq` below (real calls,
     * running in SVC mode after the `cps #0x13` switch) overwrote it
     * with THEIR OWN return addresses. At restore, `subs pc, lr, #0`
     * used that one clobbered-then-repurposed slot as both the new r14
     * AND the jump target -- so after resuming, r14 always equals pc.
     * Invisible for ordinary vani-compiled functions (their own
     * `push{fp,lr}`/`pop{fp,pc}` prologue saves lr to THEIR OWN stack
     * frame at entry, independent of the live register) -- but this
     * project has ~300 hand-written two-instruction `ldr/str ...; bx
     * lr` accessor leaves (every `*_get`/`*_set` in every `boot/*_
     * state.S` file, `buf_read_u32`/`buf_write_u32` among them) that
     * rely on the LIVE r14 surviving a preemption. If a timer/UART
     * interrupt lands exactly inside one of these, it resumes with r14
     * == its own entry address: the single `ldr`/`str` re-executes
     * fine, then `bx lr` jumps back into itself instead of returning,
     * repeatedly reading whatever it just loaded as a NEW base pointer
     * (`buf_read_u32`'s `r0 = *(u32*)(r0+r1)`, r1 fixed) until it
     * dereferences something unmapped -- a real hardware Data Abort
     * with a "wild-looking" address that's actually just wherever that
     * chase ended up. Matches every captured crash this investigation
     * found: the offset is always small/plausible (the real original
     * offset), it always lands in one of these bare leaves, and a
     * live-captured saved frame showed lr == pc == buf_read_u32's own
     * entry address immediately before the fault.
     *
     * Fix: save the interrupted task's TRUE lr_svc SEPARATELY from the
     * resume PC, growing the frame from 16 to 17 words (64 -> 68
     * bytes: spsr, pad, r0-r12, true_lr, resume_pc), and restore with
     * ARM's standard `ldmia {..., lr, pc}^` exception-return idiom,
     * which loads r14 and pc from two INDEPENDENT words (and restores
     * CPSR from SPSR atomically, same as the `subs pc,lr,#0` this
     * replaces) instead of conflating them into one. task_sleep_ticks/
     * dhruva_mutex_lock/prepare_stack_common/start_multitasking all
     * updated to the same 17-word layout for consistency -- for their
     * voluntary/initial-launch cases true_lr and resume_pc are
     * legitimately the same value, so they just store it twice. */
    /* Task #246 (RTOS true-compliance pass, 2026-09-18): mask FIQ for
     * this entire dispatch, same reasoning as context_switch.S's own
     * `cpsid i` -> `cpsid if` sites. Taking an IRQ exception
     * automatically masks further IRQs (the I bit) but NOT FIQ -- and
     * the timer tick is now FIQ-routed, meaning without this, a real
     * timer FIQ could preempt THIS path's own scheduler_switch_from_
     * irq call (below) while it's mid-flight, racing on the exact same
     * global scheduler tables (current_task, sp_table, eff_prio_table)
     * a concurrent FIQ-driven switch would also touch -- the same
     * class of hazard `cpsid if` already closes for task_sleep_ticks/
     * dhruva_mutex_lock/_unlock/task_create. No corresponding explicit
     * unmask is needed at the end: the final `ldmia ...^` below
     * restores the FULL CPSR (mode+I+F) from the resumed task's own
     * staged SPSR atomically, exactly how the I bit's own restore
     * already worked before this change -- `cps`'s own mode-only form
     * (used throughout this function) never touches I/F either way,
     * so this one `cpsid f` is the only place that needs to change. */
    cpsid f
    sub lr, lr, #4                /* IRQ's lr is 4 ahead of the instruction
                                   * that should actually resume */
    stmdb sp!, {r0-r12, lr}       /* stage on the IRQ stack -- temporary,
                                   * relocated below before anything else
                                   * can touch this memory. This "lr" is
                                   * lr_irq (resume PC), NOT the
                                   * interrupted task's own r14 -- see
                                   * above. */
    mrs r0, spsr
    BB_RECORD 2
    stmdb sp!, {r0, r1}           /* spsr + one padding word = 8 bytes;
                                   * 64 bytes staged total, UNCHANGED --
                                   * the true-lr word is appended
                                   * separately below, after relocation,
                                   * once we're back in SVC mode and can
                                   * actually read it. */

    mov r4, sp                    /* r4 = source (staged frame, on the IRQ
                                   * stack) -- r0-r12 aren't banked, so r4
                                   * survives the mode switch below intact */
    cps #0x13                     /* switch to SVC mode: "sp" now really is
                                   * sp_svc, the interrupted task's own
                                   * stack, wherever it was left -- I stays
                                   * masked, cps's mode-only form doesn't
                                   * touch it. Critically, "lr" here now
                                   * means lr_svc: the interrupted task's
                                   * TRUE r14, completely untouched since
                                   * the moment it was interrupted (banking
                                   * means the mode switch itself can't
                                   * have changed it) -- grab it immediately,
                                   * before the first `bl` below gets a
                                   * chance to overwrite it. */
    /* Task #253 (RTOS true-compliance pass, 2026-09-18): if the
     * interrupted context was USR mode (is_usr_mode_task, today only
     * IDLE/task_d), lr_svc here is NOT the interrupted task's true r14
     * -- lr_svc is SVC mode's OWN banked register, untouched by
     * anything USR-mode code did; USR mode has its OWN separately-
     * banked lr_usr, which is where this task's real return address
     * actually lives. r0 still holds the interrupted CPSR (from `mrs
     * r0, spsr` above, unmodified since -- survives the mode switch,
     * unbanked) -- check its mode bits before deciding which register
     * bank true_lr should come from. */
    and r3, r0, #0x1F
    cmp r3, #0x10
    bne irq_entry_true_lr_svc
    /* DIAGNOSTIC REVERT, RESOLVED (2026-10-22/23, true_lr=0
     * investigation): same revert as fiq_entry.S's own matching block
     * -- see that file's own header comment on this exact change for
     * the full "why" and how it was resolved (lr_capture_ring live-
     * confirmed the identical true_lr=0 from BOTH this `cps` dip and
     * the single-instruction `stmia ...,{sp,lr}^` form, ruling out the
     * capture instruction; root cause was resume_pc_sentinel_check
     * wrongly treating true_lr as always a code address, when
     * compiler-generated code legitimately reuses r14 as scratch).
     * r1/r3/r5 free scratch here (same set the original `cps`-based
     * version used) -- r0 (spsr) and r4 (staged pointer) must NOT be
     * touched, both still needed below. */
    cps #0x1F              /* SYS mode -- shares r13/r14 with USR, still
                             * privileged, safe dip (same technique this
                             * file's own IRQ-stack staging already used
                             * for a different mode) */
    mov r5, lr               /* r5 = true lr_usr, held here temporarily
                              * -- r5 isn't assigned its own real
                              * purpose (destination frame pointer)
                              * until right after this whole block, so
                              * safe to borrow */
    mov r3, sp               /* r3 = live sp_usr */
    cps #0x13
    ldr r1, =current_task
    ldr r1, [r1]
    ldr r2, =usr_sp_table
    str r3, [r2, r1, lsl #2]   /* usr_sp_table[current_task] = sp_usr */
    mov r2, r5                /* r2 = true lr_usr (final destination) */
    mov r6, #3                 /* diag tag: 3 = IRQ, USR-mode branch --
                                * see lr_capture_ring's own header
                                * comment (context_switch.S) */
    b irq_entry_true_lr_done
irq_entry_true_lr_svc:
    mov r2, lr                    /* r2 = interrupted task's TRUE r14 --
                                   * unchanged SVC-mode case, exactly as
                                   * this file always did before this
                                   * round */
    mov r6, #4                 /* diag tag: 4 = IRQ, SVC-mode branch */
irq_entry_true_lr_done:
    /* DIAGNOSTIC (2026-10-22, true_lr=0 investigation, round 2): record
     * this capture into lr_capture_ring (context_switch.S) for EVERY
     * task now, not just task 3/IDLE -- see fiq_entry.S's matching block
     * for the full "why" (cross-task propagation through the single
     * shared r14_usr register, via scheduler_restore_usr_sp). r0 (still
     * = raw interrupted spsr here) and r2 (true_lr) and r4 (staged-block
     * SOURCE pointer, needed by the relocate loop right below) must
     * survive untouched; r1/r3/r5/r7 are free scratch (r5/r7's own real
     * destination-pointer/loop-counter roles aren't assigned until after
     * this block). */
    ldr r5, =current_task
    ldr r5, [r5]
    ldr r3, =lr_capture_ring_idx
    ldr r1, [r3]
    mov r7, #20
    mul r1, r7, r1              /* Rd=r1, Rm=r7, Rs=r1 -- Rd==Rm is
                                 * UNPREDICTABLE on MUL per the ARM ARM,
                                 * Rd==Rs is fine; r7 picked as Rm
                                 * specifically to avoid that hazard */
    ldr r7, =lr_capture_ring
    add r7, r7, r1
    str r6, [r7, #0]           /* tag */
    str r2, [r7, #4]           /* captured true_lr */
    str r0, [r7, #8]           /* raw interrupted spsr */
    mov r1, r5                 /* stash current_task past the TIMER_CLO
                                 * ldr below, which needs r7 as its own
                                 * address scratch */
    ldr r5, =0x20003004        /* TIMER_CLO, for time-ordering */
    ldr r5, [r5]
    str r5, [r7, #12]
    str r1, [r7, #16]          /* current_task at capture time */
    ldr r1, [r3]               /* r3 still = &lr_capture_ring_idx, never
                                 * clobbered above */
    add r1, r1, #1
    and r1, r1, #15
    str r1, [r3]
    sub sp, sp, #68                /* 17-word frame now, not 16 */
    mov r5, sp                    /* r5 = destination, on the task's real
                                   * stack */
    mov r6, r5                    /* r6 = keep a copy -- this is the pointer
                                   * every caller downstream actually wants */
    mov r7, #16
irq_relocate_loop:
    ldr r8, [r4], #4
    str r8, [r5], #4
    subs r7, r7, #1
    bne irq_relocate_loop
    /* The 16 words just copied verbatim end with the staged "lr" (=
     * resume PC) at [r6, #60] -- correct content, wrong slot for the
     * new layout, where position 60 must hold the TRUE lr and the
     * resume PC moves to the new 17th word, position 64 (== r5, which
     * the loop above left pointing exactly one word past the copied
     * block). Swap them into their real homes. */
    ldr r9, [r6, #60]              /* r9 = resume PC (currently at 60) */
    str r9, [r5]                    /* position 64 = resume PC */
    str r2, [r6, #60]               /* position 60 = TRUE lr */

    cps #0x12                     /* briefly back to IRQ mode, only to undo
                                   * the staging push -- sp_irq must return
                                   * to its _irq_stack_top baseline, or the
                                   * next interrupt entry stages on top of
                                   * leftover clutter instead of a clean
                                   * stack */
    add sp, sp, #64                /* staging itself is still exactly 64
                                   * bytes -- UNCHANGED, only the
                                   * RELOCATED destination frame grew */
    cps #0x13                     /* back to SVC mode for good -- everything
                                   * from here on (irq_dispatch, the
                                   * scheduler, and the eventual resume) uses
                                   * the real per-task stack, same as
                                   * task_sleep_ticks's own switches */

    mov r0, r6
    bl irq_dispatch               /* ack + reschedule the timer, print --
                                   * unrelated to *which* task runs next,
                                   * still done every tick regardless; a
                                   * plain `bl` works the same from SVC mode
                                   * as it did from IRQ mode. Returns r0=1
                                   * iff this IRQ was a real timer tick (as
                                   * opposed to, e.g., a UART RX interrupt)
                                   * -- see irq_dispatch's own comment for
                                   * why scheduler_switch_from_irq needs to
                                   * know this. r9 stashes it across the
                                   * `mov r0, r6` below: r4-r11 are callee-
                                   * saved across `bl` per AAPCS, so r9
                                   * survives untouched. This `bl` (and the
                                   * next) is exactly what used to clobber
                                   * lr_svc before the true value was ever
                                   * saved -- now harmless, since r2's copy
                                   * is already safely in the relocated
                                   * frame by this point. */
    mov r9, r0

    mov r0, r6                    /* r0 = pointer to the relocated context --
                                   * this task's real resume point, now
                                   * correctly on ITS OWN stack */
    mov r1, r9                    /* r1 = was_timer_tick, for
                                   * scheduler_switch_from_irq to gate its
                                   * tick_count increment on */
    bl scheduler_switch_from_irq_if_usr   /* returns r0 = the SP to resume,
                                   * possibly a different task's -- also
                                   * always a real per-task-stack pointer,
                                   * now a 68-byte frame */
    mov sp, r0                     /* sets real sp_svc -- correct now,
                                   * unlike the old IRQ-mode-only version */
    bl scheduler_restore_usr_sp    /* task #253: no-op unless the task
                                   * about to resume is USR-mode -- see
                                   * that function's own header comment
                                   * (context_switch.S) */

    ldmia sp!, {r0, r1}
    msr spsr_cxsf, r0
    /* TASK #357 follow-up (2026-10-16): sentinel check -- see context_
     * switch.S's own resume_pc_sentinel_check header comment for the
     * full "why". Peeks both fields straight off the frame (sp already
     * points at r0's slot here; true_lr/resume_pc sit 52/56 bytes past
     * it) without disturbing sp, so the restore below is unaffected on
     * the (expected, every time so far) valid path. */
    ldr r0, [sp, #56]
    ldr r1, [sp, #52]
    bl resume_pc_sentinel_check
    ldmia sp!, {r0-r12, lr, pc}^    /* restores r0-r12 AND the TRUE lr from
                                   * two INDEPENDENT words, then jumps to
                                   * the (separately-stored) resume PC --
                                   * the caret suffix, with pc in the
                                   * register list, additionally restores
                                   * CPSR from SPSR atomically, same
                                   * exception-return semantics as the
                                   * `subs pc,lr,#0` this replaces, but
                                   * without conflating lr and pc into the
                                   * same value. Valid from SVC mode
                                   * exactly as it would be from IRQ mode
                                   * -- for a task resumed here for the
                                   * first time, indistinguishable from a
                                   * normal exception return, by the same
                                   * fake-initial-frame construction Phase
                                   * 1 established (see prepare_stack_
                                   * common, context_switch.S). */

/* void enable_irqs(void) -- vani can't manipulate CPSR directly, so
 * this one-instruction wrapper is the only way to unmask IRQs from
 * vani code. Called once from kernel_main after the timer/interrupt
 * controller are fully configured -- never before, since an IRQ
 * arriving before that setup completes would dispatch into a timer
 * state that was never armed. */
.global enable_irqs
enable_irqs:
    cpsie i
    mov r0, #0
    mov r1, #0
    bx lr

/* void disable_irqs_and_fiqs(void) / enable_irqs_and_fiqs(void) --
 * SD write-wedge investigation, 20th round (2026-09-24): comparing
 * this driver's own sdhost_fill_fifo_from_buffer PIO loop (boot/
 * sdcard_state.S) against Linux's own reference bcm2835-sdhost.c
 * PIO write path (bcm2835_sdhost_write_block_pio, fetched fresh from
 * raspberrypi/linux rpi-6.6.y) found a real structural difference
 * every prior round of this investigation missed, because all 19
 * prior rounds looked at register semantics and timeout values, never
 * at concurrency: Linux wraps its ENTIRE PIO write-block loop in
 * `local_irq_save(flags)`/`local_irq_restore(flags)`, unconditionally,
 * every single call -- this driver's own equivalent loop never masked
 * anything. This kernel is FIQ-driven-preemptive (round 191/246's own
 * comments, context_switch.S) with a periodic 500ms scheduler tick
 * PLUS ordinary IRQ sources (UART RX, USB) that can land at any time
 * -- every real-HW session in this saga has picocom attached (UART RX
 * IRQ traffic) and several also drive network tests (USB IRQ traffic)
 * concurrently with SD writes, while QEMU's own IRQ/FIQ timing model
 * and SD FIFO emulation have no equivalent real hardware backpressure
 * to violate. A write FIFO is far more time-sensitive than a read FIFO
 * (the card must drain it into flash cells in real time, vs. a read
 * FIFO the card can simply hold full and wait on) -- consistent with
 * this saga's own write-only symptom and the read side (already fixed,
 * task #217) never needing this. If a task switch or IRQ handler lands
 * between two SDDATA word writes for long enough, the controller's own
 * FSM can get stuck exactly where every real-HW log in this whole saga
 * has always shown it: WRITEDATA(3). These two primitives are the only
 * way for vani code (which can't manipulate CPSR directly) to bound
 * that window the same way Linux's own reference driver does -- see
 * their one call site (sdhost_write_block_once, kernel_main.vani) for
 * the exact scope (only the PIO fill loop itself, matching Linux's own
 * scope exactly -- not the surrounding command/status phases, which
 * still need to stay preemptible for this kernel's own WCET/
 * schedulability guarantees). `cpsid if`/`cpsie if` mask and unmask
 * BOTH bits in one atomic instruction, avoiding any window where only
 * one of IRQ/FIQ is masked the way two separate enable_irqs()+
 * enable_fiqs() calls would leave. */
.global disable_irqs_and_fiqs
disable_irqs_and_fiqs:
    cpsid if
    mov r0, #0
    mov r1, #0
    bx lr

.global enable_irqs_and_fiqs
enable_irqs_and_fiqs:
    cpsie if
    mov r0, #0
    mov r1, #0
    bx lr
