/* Dhruva Task #246 (RTOS true-compliance pass, 2026-09-18) -- FIQ entry
 * for the timer tick, BCM2835's one real interrupt-priority mechanism.
 *
 * Mirrors irq_entry.S's own save/relocate/dispatch/restore shape as
 * closely as possible (same 17-word frame layout, same scheduler_
 * switch_from_irq/scheduler_pick_next call convention, same final
 * `ldmia ...^` restore) -- but the register-banking rules are
 * genuinely different for FIQ, and getting that difference wrong is
 * exactly the kind of mistake this project's own crash history (round
 * 68's true-lr bug, scheduler_pick_next's own documented incident, and
 * this same session's own subagent incident: unverified assembly in
 * this exact class of code, found broken, reverted) warns against, so
 * it's worth spelling out precisely before the code itself:
 *
 * IRQ mode banks ONLY r13(sp)/r14(lr) -- r0-r12 are the SAME physical
 * registers as whatever was interrupted (SVC mode, always, in this
 * project). irq_entry.S exploits this: it can `stmdb sp!, {r0-r12,lr}`
 * immediately, using the INTERRUPTED task's own live r0-r12 directly,
 * then relocate that staged block onto the task's real stack after
 * switching to SVC mode.
 *
 * FIQ mode banks r8-r14 -- FIVE more registers than IRQ. r8-r12 here
 * are FIQ's OWN private copies (a genuine ARM feature specifically so
 * a fast interrupt handler never needs to save/restore them) -- they
 * are NOT the interrupted task's r8-r12, and the moment execution
 * leaves FIQ mode (e.g. `cps` to SVC), any register number 8-12 stops
 * referring to FIQ's copies and starts referring to that OTHER mode's
 * own r8-r12 instead. Two direct consequences, both load-bearing for
 * this file's own structure below:
 *   1. Only r0-r7 need to be staged/relocated here -- r8-r12 are
 *      FIQ's own, safe to use freely as scratch, and simply don't
 *      exist as "the interrupted task's r8-r12" until SVC mode is
 *      entered, at which point they ARE that, live, already exactly
 *      where they need to be (no relocation needed for those five).
 *   2. Anything computed into r8-r12 (or FIQ's own sp/lr) is LOST the
 *      instant `cps` changes mode away from FIQ -- only r0-r7 survive
 *      a mode transition intact. Every value that needs to cross the
 *      `cps #0x13` below (the staged-frame pointer, the interrupted
 *      cpsr+resume-pc) is deliberately carried in r0-r3, never r8-r12.
 *
 * FIQ also has a real, architecture-guaranteed safety property IRQ
 * does not: taking an FIQ exception automatically masks BOTH further
 * FIQs (so this handler can never itself be re-entered) AND further
 * IRQs (so it can never be preempted by ordinary IRQ-level work
 * either) -- the CPU does this for us, no explicit `cpsid` needed on
 * entry here, unlike irq_entry.S's own new `cpsid f` (that one exists
 * for the OPPOSITE direction: protecting IRQ-level code, which does
 * NOT get F auto-masked, from being preempted by this FIQ). The
 * matching real correctness work this asymmetry required -- masking
 * FIQ at every existing SVC-mode scheduler-state critical section
 * (context_switch.S: task_sleep_ticks, dhruva_mutex_lock/_unlock,
 * task_create, `cpsid i` -> `cpsid if`) -- is already done; this
 * handler's own atomicity comes for free from the hardware. */

/* ROUND 2026-09-19 (task #253, real-WCET investigation): 2-word scratch
 * for the USR-mode sp_usr/lr_usr capture below -- see irq_entry.S's
 * own matching `irq_usr_capture_scratch` comment for the full "why"
 * (single-instruction user-register STM instead of a `cps` dip,
 * confirmed against real Linux's `vector_swi`). Dedicated to this file
 * for the same reason irq_entry.S's own copy is dedicated to it: IRQ
 * and FIQ auto-mask each other (this file's own header comment), so
 * neither can ever preempt the other's use of its own scratch. */
.section ".bss"
.align 2
fiq_usr_capture_scratch:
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

.global fiq_entry
fiq_entry:
    sub lr, lr, #4                  /* FIQ's own lr is 4 ahead of the
                                     * instruction that should actually
                                     * resume -- same convention, same
                                     * reasoning, as irq_entry.S's own
                                     * `sub lr, lr, #4`. */

    /* Stage the interrupted context's real r0-r7 (the genuinely SHARED
     * set) onto FIQ's own dedicated stack (sp_fiq, kernel/board/rpi1/link.ld) --
     * temporary, relocated onto the task's real stack below, same
     * stage-then-relocate strategy irq_entry.S uses, just for a
     * different register set. */
    stmdb sp!, {r0-r7}                /* low-to-high in memory: r0,r1,...,r7 */
    mrs r0, spsr                      /* r0 = interrupted cpsr -- r0's own
                                        * real value is already safely
                                        * staged above, free to clobber now */
    BB_RECORD 1
    /* TASK #357 follow-up (2026-10-18, real-HW root-cause investigation,
     * re-applying an earlier-reverted fix): ARM IRQ exception entry
     * auto-masks I but NOT F -- irq_entry.S's own first real instruction
     * is `cpsid if` (see that file), meaning there is a genuine, narrow
     * window between hardware exception entry and that instruction
     * where IRQ mode is live with F still unmasked. If this timer FIQ
     * lands in exactly that window, SPSR_fiq (just read into r0 above)
     * reports mode=0x12 (IRQ) -- irq_entry.S's own partially-built state
     * (its banked lr_irq/spsr_irq already hold the ORIGINAL interrupted
     * context, not this FIQ's) is not something this function has any
     * case for; capturing "true_lr"/mode here would stamp a stale or
     * conflated value into the frame this FIQ builds, corrupting
     * whichever task eventually gets resumed through it. Fixed the same
     * way Linux's own `ARM: entry: Block IRQs in early IRQ context`
     * patch (same hardware-level race, cited by an earlier investigation
     * pass this round) accepts as the correct mitigation: bail out
     * immediately, undoing the one `stmdb` above and returning via the
     * standard FIQ-return idiom, deferring to the NEXT time F is
     * unmasked (irq_entry.S's own `cpsid if`, a handful of instructions
     * away, is reached either way -- the timer match condition stays
     * pending at the hardware level since this bailout never reaches
     * timer_tick_dispatch's own TIMER_CS write-1-to-clear, so nothing is
     * lost, only deferred until it's actually safe to process). Tried
     * once already this round and reverted after an apparent QEMU
     * regression -- but this file's own earlier, purely-diagnostic
     * (behaviorally inert) instrumentation attempt independently proved
     * QEMU's failure rate for this exact hot path swings wildly (10% to
     * 90%) from ANY instruction-count change near here, regardless of
     * whether that change does anything at all -- so that QEMU evidence
     * is not trusted on its own merits anymore. Real hardware gives a
     * far more reproducible signal for the actual bug this round is
     * chasing (consistent, repeatable crash shortly after PASS, once
     * UART RX IRQs genuinely start interleaving with the timer FIQ for
     * the first time in the whole boot sequence) -- validate THERE, not
     * under QEMU, before judging this fix again. r2 is free scratch
     * here (its own real value was already staged by the stmdb above). */
    and r2, r0, #0x1F
    cmp r2, #0x12
    bne fiq_entry_not_irq_race
    /* 2026-11-30 ROOT CAUSE of the 1 kHz real-HW reset (BLACKBOX capture:
     * FIQ re-entered every ~0.5 us in IRQ mode at pc=0x18, forever). This
     * FIQ arrived in the window right after IRQ exception entry -- IRQ mode
     * at the vector (0x18), F still clear. Returning there with F still
     * clear re-takes the still-pending timer FIQ BEFORE the vector's
     * instruction executes, so irq_entry's `cpsid f` is never reached: a
     * livelock with no tick and no watchdog kick. Return with F masked
     * instead (same deferral as the SVC case below): the IRQ handler runs,
     * and the tick FIQ is taken the moment the IRQ returns to the task. */
    orr r0, r0, #0x40
    msr spsr_cxsf, r0
    ldr r1, =fiq_irq_race_deferred_count
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
    ldmia sp!, {r0-r7}
    movs pc, lr
fiq_entry_not_irq_race:
    /* 2026-11-28: ROOT CAUSE of the long-open "SENTINEL: corrupted resume
     * state" crash (and the 0xC0C0C0C0 / Thumb-mode jumps). A SWI enters
     * SVC with IRQs masked but FIQs still enabled until swi_entry's first
     * instruction (`cpsid f`). A tick landing in that window went down the
     * normal path below, whose exit (`msr spsr_cxsf` in SVC + `ldm ... ^`)
     * uses spsr_svc as the return vehicle -- overwriting the in-flight
     * SWI's spsr_svc (the task's real USER status) with 0x93. swi_entry
     * then read 0x93 as the caller's mode and the task came back from the
     * SWI running privileged. Caught on real HW by the lr_capture_ring:
     * FIQ-from-SVC at the SWI entry, resume at 0x93, then swi_entry's
     * privileged-SWI guard (caller_cpsr=0x93).
     * Fix: once the scheduler runs, an FIQ that interrupted SVC code never
     * enters SVC. Mask FIQ in the interrupted context (exactly what its
     * next instruction, `cpsid f`, was about to do) and return from FIQ
     * mode -- spsr_fiq is the vehicle, spsr_svc is untouched. The timer
     * FIQ stays pending and is taken as soon as the SWI returns to USR.
     * (Every SVC context with FIQ enabled after scheduler start is that
     * one-instruction SWI-entry window; all other SVC code runs with FIQ
     * masked.)
     * 2026-12-06: the same window exists at the Data Abort and Undefined
     * vectors: exception entry masks IRQ but not FIQ, so a tick landing on
     * the vector's first instruction came down the task-switch path below
     * and staged an Abort-mode resume frame for the current task (FATAL
     * "corrupt resume ... cpsr=0x60000197 at pc=0x10" instead of the
     * explained fault; 2 in 6 runs of qemu_protect_test's `fault kprot`
     * under load). Defer exactly like SVC: F masked in the interrupted
     * context, back to the handler; the tick is taken when it returns. */
    cmp r2, #0x17                     /* Abort */
    beq fiq_entry_defer_exc
    cmp r2, #0x1B                     /* Undefined */
    beq fiq_entry_defer_exc
    cmp r2, #0x13
    bne fiq_entry_not_svc
    /* 2026-12-22: multitasking_started, not context_switch_count (0 until
     * the first switch -- the window after the handoff; sched_state.vani) */
    ldr r1, =multitasking_started
    ldr r1, [r1]
    cmp r1, #0
    beq fiq_entry_not_svc
    orr r0, r0, #0x40
    msr spsr_cxsf, r0              /* spsr_fiq: interrupted SVC context, F now masked */
    ldr r1, =sched_svc_preempt_deferred_count
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
    ldmia sp!, {r0-r7}
    movs pc, lr                    /* back to the SWI entry, in SVC, F masked */
fiq_entry_defer_exc:
    orr r0, r0, #0x40
    msr spsr_cxsf, r0              /* spsr_fiq: the Abort/Undefined handler, F now masked */
    ldr r1, =fiq_exc_deferred_count
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
    ldmia sp!, {r0-r7}
    movs pc, lr
fiq_entry_not_svc:
    mov r1, lr                        /* r1 = resume pc -- same reasoning,
                                        * r1's real value already staged */
    stmdb sp!, {r0, r1}                /* staged block, low-to-high in
                                        * memory from the new sp:
                                        * [spsr, resume_pc, r0,r1,...,r7]
                                        * (10 words total) */
    mov r0, sp                        /* r0 (a SHARED register -- survives
                                        * the mode switch below) = pointer
                                        * to the staged block's base */

    cps #0x13                         /* -> SVC mode. r0 still = staged-
                                        * block pointer (survived, shared
                                        * reg). "lr" here is now lr_svc:
                                        * the interrupted task's TRUE r14,
                                        * completely untouched by anything
                                        * FIQ-side (banking means the mode
                                        * switch itself can't have changed
                                        * it) -- grab it immediately,
                                        * before any `bl` below gets a
                                        * chance to overwrite it, exactly
                                        * mirroring irq_entry.S's own
                                        * `mov r2, lr` at the equivalent
                                        * point. "sp" here is sp_svc: the
                                        * interrupted task's own real
                                        * stack, wherever it was left. */
    /* Task #253 (RTOS true-compliance pass, 2026-09-18): same mode-
     * aware capture irq_entry.S's own equivalent point now does -- if
     * the interrupted context was USR mode (is_usr_mode_task, today
     * only IDLE/task_d), lr_svc is NOT this task's true r14 (it's SVC
     * mode's own banked register, untouched by USR-mode execution);
     * the real value lives in lr_usr instead. Unlike irq_entry.S, spsr
     * isn't live in a register here anymore (it was pushed to the
     * staged block already) -- peek it back from [r0, #0] without
     * disturbing r0 itself (still needed as the staged-block source
     * pointer below). r1/r3/r5 are free scratch at this exact point
     * (r1's real value already staged to memory; r3/r5 not assigned
     * their own real purpose -- frame base / second frame-base copy --
     * until immediately after this block) -- r0, r2, r4, and r8-r12
     * (already live as the interrupted task's own real r8-r12 the
     * instant `cps #0x13` above executed, per this file's own header
     * comment) must NOT be touched here. */
    ldr r1, [r0, #0]        /* r1 = staged spsr (peek, r0 untouched) */
    and r3, r1, #0x1F
    cmp r3, #0x10
    bne fiq_entry_true_lr_svc
    /* DIAGNOSTIC REVERT, RESOLVED (2026-10-22/23, true_lr=0
     * investigation): the single-instruction `stmia ...,{sp,lr}^` form
     * (task #253) was suspected of a pipeline/timing hazard and
     * reverted here to this `cps #0x1F` dip as an A/B test; real-HW
     * retest showed the identical true_lr=0 under BOTH forms, ruling
     * out the capture instruction. Root cause found by disassembly
     * instead: resume_pc_sentinel_check (context_switch.S) was wrongly
     * treating true_lr as a value that must always look like a code
     * address. It doesn't -- compiler-generated code (confirmed in
     * fn_governor_desired_freq_mhz_v2's checked 64-bit multiply-
     * accumulate) routinely saves the real lr to its own stack frame
     * and freely reuses r14 as scratch afterward, so r14_usr can
     * legitimately be 0 (or anything else) at an arbitrary preemption
     * point. Fixed by dropping the range check on true_lr in
     * resume_pc_sentinel_check; no CPU hazard exists, so the `cps` dip
     * here is no longer load-bearing for correctness -- left as-is
     * rather than reverted back to `stmia` since that's a separate,
     * not-yet-requested optimization. */
    cps #0x1F               /* SYS mode -- shares r13/r14 with USR, still
                              * privileged, safe dip */
    mov r5, lr                /* r5 = true lr_usr, held temporarily */
    mov r3, sp                 /* r3 = live sp_usr */
    cps #0x13
    ldr r1, =current_task
    ldr r1, [r1]
    ldr r4, =usr_sp_table
    str r3, [r4, r1, lsl #2]   /* usr_sp_table[current_task] = sp_usr */
    mov r2, r5                 /* r2 = true lr_usr (final destination) */
    mov r6, #1                  /* diag tag: 1 = FIQ, USR-mode branch --
                                  * see lr_capture_ring's own header
                                  * comment (context_switch.S) */
    b fiq_entry_true_lr_done
fiq_entry_true_lr_svc:
    mov r2, lr                 /* r2 = interrupted task's TRUE r14 --
                                * unchanged SVC-mode case, exactly as
                                * this file always did before this
                                * round */
    mov r6, #2                 /* diag tag: 2 = FIQ, SVC-mode branch */
fiq_entry_true_lr_done:
    /* DIAGNOSTIC (2026-10-22, true_lr=0 investigation, round 2): record
     * this capture into lr_capture_ring (context_switch.S) for EVERY
     * task now, not just task 3/IDLE -- the cps-based-dip A/B retest
     * ruled out the capture instruction itself, so the open question is
     * cross-task propagation through the single shared r14_usr register
     * (scheduler_restore_usr_sp, context_switch.S), which needs every
     * task's history. r0 (staged-block pointer) and r2 (true_lr) must
     * survive untouched below; r1/r3/r4/r5/r7 are free scratch here (r4
     * not yet used as the relocate loop's relay register, r7 not yet
     * needed either). */
    ldr r5, =current_task
    ldr r5, [r5]
    ldr r3, =lr_capture_ring_idx
    ldr r4, [r3]
    mov r1, #20
    mul r1, r4, r1
    ldr r7, =lr_capture_ring
    add r1, r7, r1
    str r6, [r1, #0]            /* tag */
    str r2, [r1, #4]            /* captured true_lr */
    ldr r7, [r0, #0]            /* staged spsr -- r0 still = staged ptr */
    str r7, [r1, #8]
    ldr r7, =0x20003004         /* TIMER_CLO, for time-ordering */
    ldr r7, [r7]
    str r7, [r1, #12]
    str r5, [r1, #16]           /* current_task at capture time */
    add r4, r4, #1
    and r4, r4, #15
    str r4, [r3]
    sub sp, sp, #68                    /* allocate the 17-word (68-byte)
                                        * frame on the task's REAL stack --
                                        * same layout as everywhere else in
                                        * this project: spsr, pad, r0-r12,
                                        * true_lr, resume_pc */
    mov r3, sp                        /* r3 = destination frame base (F) */
    mov r6, r3                        /* r6 = second copy of F -- this is
                                        * what irq_dispatch/scheduler_
                                        * switch_from_irq actually want,
                                        * and what gets returned as the
                                        * "resume sp" eventually, exactly
                                        * mirroring irq_entry.S's own r6
                                        * usage */

    /* Copy the 10 staged words (spsr, resume_pc, r0..r7) from FIQ's
     * staging area into their real homes in the new frame. r4 is used
     * purely as a relay register for each word -- its OWN "real" value
     * (the interrupted task's r4) is one of the 8 words being relayed
     * THROUGH it, never confused with the relay itself, since each
     * load is immediately followed by its own store before the next
     * load overwrites r4 again (same one-word-at-a-time relay pattern
     * irq_entry.S's own relocate loop uses with its own r8). */
    ldr r4, [r0], #4                  /* staged spsr */
    str r4, [r3, #0]                  /* F+0 = spsr */
    /* TASK #357 follow-up (2026-10-16, real-HW crash investigation):
     * found while diffing this file against irq_entry.S's own
     * equivalent, word-for-word -- this file never wrote F+4 (the pad
     * word), unlike IRQ's own relocate loop, which copies it (with
     * irrelevant content, but AT LEAST something deterministic) as
     * part of its uniform 16-word copy. Every FIQ-driven save (i.e.
     * every timer tick, unconditionally) left this slot holding
     * whatever stale content the task's own stack already had there
     * before this frame was built. Harmless to the real restore path
     * (ldmia sp!,{r0,r1} loads it into r1, immediately overwritten by
     * the very next ldmia before anything reads r1 meaningfully), but
     * a real gap for abort_dump_task_stacks (kernel_main.vani) or any
     * future diagnostic that prints/trusts this field -- a stale value
     * there could misleadingly look like genuine corruption. Not
     * confirmed as the cause of the true_lr/resume_pc corruption this
     * investigation is chasing (those ARE written, correctly offset,
     * on every save -- verified line-by-line against this exact
     * layout) -- a real, separate, now-fixed gap found along the way. */
    mov r4, #0xF1                     /* builder tag 0xF1 (FIQ) */
    str r4, [r3, #4]                  /* F+4 = pad (deterministic 0, not
                                        * stale leftover stack content) */
    ldr r4, [r0], #4                  /* staged resume_pc */
    str r4, [r3, #64]                 /* F+64 = resume_pc */
    ldr r4, [r0], #4                  /* real r0 */
    str r4, [r3, #8]                  /* F+8 = r0 */
    ldr r4, [r0], #4                  /* real r1 */
    str r4, [r3, #12]
    ldr r4, [r0], #4                  /* real r2 */
    str r4, [r3, #16]
    ldr r4, [r0], #4                  /* real r3 (relayed through r4 --
                                        * does not touch our own pointer
                                        * register r3, which is never the
                                        * TARGET of any load in this
                                        * loop) */
    str r4, [r3, #20]
    ldr r4, [r0], #4                  /* real r4 (this IS our own relay
                                        * register's namesake, but again:
                                        * relayed value, not the register
                                        * itself -- harmless, same as
                                        * every other word here) */
    str r4, [r3, #24]
    ldr r4, [r0], #4                  /* real r5 */
    str r4, [r3, #28]
    ldr r4, [r0], #4                  /* real r6 (relayed -- does not
                                        * touch our own r6, which holds F
                                        * and is never a load target) */
    str r4, [r3, #32]
    ldr r4, [r0], #4                  /* real r7 -- last staged word */
    str r4, [r3, #36]

    str r2, [r3, #60]                 /* F+60 = true_lr (r2, captured
                                        * right after the mode switch) */

    /* r8-r12: no relay needed. We are in SVC mode, nothing has run
     * since the `cps` above that could have touched SVC's own r8-r12
     * -- they ARE, right now, exactly the interrupted task's real
     * r8-r12, still live. Store them directly. */
    add r5, r3, #40                    /* r5 = &F[r8's slot] (F+40) -- r5
                                        * is free scratch here (its own
                                        * real value was already relayed
                                        * and stored above) */
    stmia r5, {r8-r12}                  /* F+40..F+56 = r8,r9,r10,r11,r12,
                                        * in order; `stmia Rn, {..}`
                                        * (no `!`) leaves r5 itself
                                        * unmodified, which is fine, it's
                                        * not needed again */

    /* ROUND 2026-09-18 (verification pass on this file before trusting
     * it): irq_entry.S's own equivalent point does a `cps #0x12; add
     * sp,sp,#64; cps #0x13` dip back into IRQ mode specifically to pop
     * its staging area off sp_irq, "or the next interrupt entry stages
     * on top of leftover clutter instead of a clean stack" (see that
     * file's own comment on this exact step). This file was missing
     * the equivalent step entirely -- without it, sp_fiq would never
     * return to its _fiq_stack_top baseline, and every single FIQ
     * (i.e. every timer tick, effectively continuous) would leak
     * another 40 bytes (this file's own staging size -- 10 words, NOT
     * IRQ's 64/16) permanently off sp_fiq, walking clean off the
     * bottom of the 4KB _fiq_stack_top region (link.ld) after roughly
     * 4096/40 ~= 102 ticks and corrupting whatever memory sits below
     * it (_abort_stack_top, per link.ld's own layout) -- a guaranteed,
     * fast-manifesting crash that would NOT have shown up in any
     * static read of this file's own tail alone, only by directly
     * diff'ing every step against irq_entry.S's real equivalent
     * sequence, which is exactly how this was caught. Same fix,
     * FIQ's own mode value (0x11, not IRQ's 0x12) and staging size. */
    cps #0x11                      /* briefly back to FIQ mode, only to
                                    * undo the staging push -- r0/r3/r6
                                    * (unbanked) survive this dip intact,
                                    * exactly as r4/r5/r6/r7 survive
                                    * irq_entry.S's own equivalent dip;
                                    * r8-r12 become FIQ's own private
                                    * copies again here, harmless, not
                                    * read or written during this dip */
    add sp, sp, #40                 /* pop the 10-word (40-byte) staging
                                    * area back off sp_fiq -- restores it
                                    * to its _fiq_stack_top baseline */
    cps #0x13                      /* back to SVC mode for good */

    /* From here on, this is deliberately IDENTICAL to irq_entry.S's
     * own tail (dispatch + scheduler switch + restore) -- r6 holds the
     * same "pointer to a fully-built 17-word frame on the task's real
     * stack" contract either path produces, so the exact same restore
     * sequence is correct regardless of which exception originally
     * triggered the switch. Duplicated rather than branched-to
     * (irq_entry.S's own equivalent code is not exposed as a separate
     * callable label) -- kept byte-for-byte identical on purpose so a
     * future change to one is easy to notice needs the same change in
     * the other. */
    mov r0, r6
    bl timer_tick_dispatch          /* FIQ is exclusively the timer tick
                                     * (FIQ_CONTROL routes exactly one
                                     * source here) -- always a real
                                     * tick, by construction, so this
                                     * calls timer_tick_dispatch
                                     * directly rather than irq_
                                     * dispatch's own pending-bit check
                                     * (which now only ever looks at
                                     * UART RX, never the timer). Always
                                     * returns 1 (was_timer_tick) --
                                     * see kernel_main.vani's own
                                     * header comment on that function. */
    mov r9, r0                       /* stash across the mov below --
                                      * r4-r11 callee-saved across `bl`
                                      * per AAPCS, r9 survives untouched */

    mov r0, r6
    mov r1, r9
    bl scheduler_switch_from_irq_if_usr     /* returns r0 = the SP to resume,
                                      * possibly a different task's --
                                      * mode-agnostic (only touches
                                      * memory-resident scheduler state
                                      * plus a tail call to scheduler_
                                      * pick_next), confirmed by reading
                                      * it directly -- works identically
                                      * regardless of which exception
                                      * got us here. */
    mov sp, r0                       /* sets real sp_svc */
    /* Task #253 Phase 3 bug investigation (2026-09-19): same current_
     * task==0-gated diagnostic as task_sleep_ticks_impl's own
     * (context_switch.S) -- checking whether task_a's SECOND
     * involuntary resume (the one that never happens, per this
     * session's own live A/B testing: total system freeze after
     * exactly 2 "HIGH: waking/acquired/released" cycles) is even
     * reaching this FIQ-driven, tick-triggered restore path at all.
     * Placed AFTER `mov sp, r0` above, matching the FIXED (not the
     * original buggy) placement discipline task_sleep_ticks_impl's own
     * diagnostic needed -- doing this BEFORE the sp switch would fault
     * (DACR already switched to the newly-picked task's domain by
     * scheduler_pick_next, while sp would still point at the outgoing
     * task's own stack). Shares that diagnostic's own fire-cap counter
     * (sleep_ticks_diag_fire_count) so the two investigation points'
     * cumulative print cost stays bounded together, not doubled.
     *
     * Gated behind the DEBUG log category (2026-10-02, user: "clean
     * boot with no uart messages for issues we already resolved" --
     * the lr_usr bug this diagnostic was built for is FIXED and real-
     * HW-verified, task #253/#262) -- same bit boot_debug_enabled()
     * checks in kernel_main.vani. `bl` safe here: lr is already dead
     * at this point -- the preceding `bl scheduler_switch_from_irq`
     * already clobbered it, and the final restore a few lines below
     * loads the true resume lr/pc straight off the task's own stack
     * frame (`ldmia sp!, {r0-r12,lr,pc}^`), never from the lr
     * register itself. */
    bl log_state_get_mask
    tst r0, #16
    beq fiq_resume_diag_skip
    ldr r1, =current_task
    ldr r1, [r1]
    cmp r1, #0
    bne fiq_resume_diag_skip
    ldr r2, =sleep_ticks_diag_fire_count
    ldr r3, [r2]
    cmp r3, #8
    bge fiq_resume_diag_skip
    add r3, r3, #1
    str r3, [r2]
    ldr r0, =fiq_resume_diag_msg
    bl sched_diag_puts
fiq_resume_diag_skip:
    bl scheduler_restore_usr_sp      /* task #253: no-op unless the task
                                      * about to resume is USR-mode --
                                      * see that function's own header
                                      * comment (context_switch.S) */

    ldmia sp!, {r0, r1}
    msr spsr_cxsf, r0
    /* TASK #357 follow-up (2026-10-16): sentinel check -- see context_
     * switch.S's own resume_pc_sentinel_check header comment. */
    ldr r0, [sp, #56]
    ldr r1, [sp, #52]
    bl resume_pc_sentinel_check
    ldmia sp!, {r0-r12, lr, pc}^      /* restores r0-r12 AND the TRUE lr
                                      * from two independent words, then
                                      * jumps to the resume PC, restoring
                                      * CPSR (mode + I + F) from SPSR
                                      * atomically -- same exception-
                                      * return idiom irq_entry.S uses,
                                      * valid from SVC mode exactly as it
                                      * would be from IRQ or FIQ mode. */

/* void enable_fiqs(void) -- vani can't manipulate CPSR directly, so
 * this one-instruction wrapper is the only way to unmask FIQs from
 * vani code, mirroring irq_entry.S's own enable_irqs exactly. Checked
 * (2026-09-18) whether this actually needs a call site: it doesn't,
 * for the same reason enable_irqs itself is declared+defined but
 * never actually called anywhere (grep confirms zero call sites for
 * either). Every fake/resumed task frame in context_switch.S (prepare_
 * stack_common and both wake-from-block paths) stages spsr=0x13 --
 * SVC mode with BOTH the I bit (0x80) and F bit (0x40) already clear
 * -- so start_multitasking's very first restore unmasks IRQ and FIQ
 * together, atomically, the same instant task_a first runs; there is
 * no window where one is unmasked and the other isn't. Kept anyway,
 * same as enable_irqs, as an available primitive matching this
 * project's existing pattern rather than dead code to delete -- see
 * kernel_main.vani's own start_multitasking call-site comment for the
 * IRQ side of this same reasoning. */
.global enable_fiqs
enable_fiqs:
    cpsie f
    mov r0, #0
    mov r1, #0
    bx lr

.section ".rodata"
fiq_resume_diag_msg:
    .asciz "FIQ: task_a resumed (tick-driven)\n"
.section ".text"

.section ".data"
.align 2
.global fiq_irq_race_deferred_count
fiq_irq_race_deferred_count: .word 0
.global fiq_exc_deferred_count       /* ticks deferred out of the Abort/Undefined vectors */
fiq_exc_deferred_count: .word 0
