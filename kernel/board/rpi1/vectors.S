/* Dhruva Phase 2 -- ARM exception vector table (Pi 1 / ARM1176, ARMv6).
 *
 * ARMv6 has no VBAR (that's an ARMv7+ addition) -- the vector table
 * location is fixed at either 0x00000000 (low vectors, the reset
 * default) or 0xFFFF0000 (high vectors). This uses low vectors, but
 * TASK #163 FIX (first real-hardware boot, 2026-09-12): this table is
 * no longer LINKED at address 0 directly. It used to be, and that
 * worked fine under QEMU's own `-kernel` ELF loader (which places
 * each of an ELF's segments at its own independent address) -- but
 * real Pi firmware loads `kernel.img` as ONE flat raw binary at a
 * single fixed address (0x8000), with no way to also place a second,
 * disjoint region at address 0. This table is now linked AT 0x8000
 * instead -- the real entry point, where firmware both loads AND
 * jumps on real hardware -- immediately followed by the real boot
 * code (boot.S's own `boot_entry`, not `_start` anymore: `_start` is
 * THIS table now, matching the real firmware's own idea of where
 * the kernel begins). `boot_entry`'s own first action explicitly
 * copies this table down to address 0 at runtime, since that's where
 * the CPU's own hardware actually reads exception vectors from, but
 * is NOT an address real firmware can be told to load a plain raw-
 * binary kernel.img at. See link.ld's own comment (`.vectors` output
 * section) for the full reasoning, confirmed directly against
 * dwelch67/raspberrypi's own well-known, proven blinker05 example.
 *
 * This is genuinely board/architecture-specific, not just BCM2835-
 * specific -- PandaBoard's Cortex-A9 is ARMv7-A and *does* have VBAR,
 * so it gets to relocate its vector table wherever convenient instead
 * of fighting over address 0. A PandaBoard port needs its own version
 * of this file, not a shared one.
 *
 * Classic ARM vector-table trick: every entry is `ldr pc, [pc, #24]`,
 * which -- because of ARM's pipeline, PC reads as (this instruction's
 * address + 8) -- loads from a literal pool placed immediately after
 * the 8 vector instructions (8*4 = 32 = 0x20 bytes further on; #24
 * plus the implicit +8 = 0x20). Every vector uses the identical
 * encoding; only the corresponding literal-pool word differs.
 */

.section ".vectors", "ax"
.global _start
.global _vectors
_start:
_vectors:
    ldr pc, [pc, #24]   /* 0x00: reset */
    ldr pc, [pc, #24]   /* 0x04: undefined instruction */
    ldr pc, [pc, #24]   /* 0x08: software interrupt (SWI/SVC) */
    ldr pc, [pc, #24]   /* 0x0C: prefetch abort */
    ldr pc, [pc, #24]   /* 0x10: data abort */
    ldr pc, [pc, #24]   /* 0x14: reserved */
    ldr pc, [pc, #24]   /* 0x18: IRQ */
    ldr pc, [pc, #24]   /* 0x1C: FIQ */
.word boot_entry
.word fault_undef
.word swi_entry           /* Task #253 Phase 3 (2026-09-18): real
                            * handler now, kernel/arch/armv6/swi_entry.S -- was
                            * fault_swi (crash stub) up to this round;
                            * the syscall trap for USR-mode task code
                            * to reach genuinely privileged scheduler
                            * primitives, see that file's own header
                            * comment. */
.word fault_prefetch_abort
.word fault_data_abort
.word fault_reserved
.word irq_entry
.word fiq_entry           /* Task #246 (2026-09-18): real handler now,
                            * kernel/arch/armv6/fiq_entry.S -- was fault_fiq (crash
                            * stub) up to this round; the timer tick is
                            * routed here instead of ordinary IRQ, see
                            * that file's own header comment. */

/* 2026-12-04: image identity block at byte 0x40 (right after the 16-word
 * table copied to address 0): magic "DHRVIDNT", format 1, the security
 * version (kernel/SECURITY_VERSION, passed in by build.sh), reserved.
 * Read by the anti-rollback check on upload (services/update.vani ksvn_*)
 * and by the PC upload tool; covered by the image signature. */
.ascii "DHRVIDNT"
.word 1
.word DHRUVA_SECURITY_VERSION

/* Phase 2 doesn't recover from most of these -- just halts, so a real
 * bug shows up as "the board stopped," not as running on into
 * corrupted state. undef/reserved still have no UART diagnostic; not
 * required for anything built so far. fiq (task #246, 2026-09-18) and
 * swi (task #253 Phase 3, 2026-09-18) are no longer in this group --
 * see kernel/arch/armv6/fiq_entry.S/kernel/arch/armv6/swi_entry.S, real handlers now that the
 * timer tick is FIQ-routed and USR-mode task code has a real syscall
 * trap.
 *
 * Round 38: fault_data_abort/fault_prefetch_abort get a real
 * diagnostic instead -- MMU permission faults (this round's own W^X
 * enforcement) are now a genuinely expected event, not an
 * unrecoverable bug, and a silent `b .` would make debugging any real
 * page-table mistake here effectively impossible (no JTAG on this
 * project's QEMU target). Neither handler ever returns -- both halt
 * forever after printing, same as every other fault here -- so
 * there's no need to preserve/restore any register state, only to
 * read the fault info before it's gone and report it.
 *
 * DFAR/DFSR (data) and IFAR/IFSR (prefetch) are read here, in Abort
 * mode, BEFORE switching to SVC mode with `cps` -- the exact same
 * proven pattern irq_entry.S already uses to reach vani code safely
 * (Abort mode's own banked sp only needs to survive these few MRC
 * reads, never a real push, so _abort_stack_top's 4KB is generous
 * headroom, not a tight fit). IFAR is an ARMv6 addition (ARM1176JZF-S
 * implements it) -- confirmed empirically as part of this round's own
 * live verification, not just assumed from architecture docs alone,
 * since QEMU's own source wasn't available to cross-check against
 * this time (unlike every other peripheral in this project). */
.global fault_undef
.global fault_reserved
fault_undef:
fault_reserved:
    b .

.global fault_data_abort
fault_data_abort:
    /* ARCHITECTURAL FIX (2026-09-19/20, task #253 scheduler-freeze
     * investigation): this handler used to `cps #0x13` (switch to SVC
     * mode) and build its own report frame there, on the theory that
     * "never returning, safe to reuse whatever's on that stack." That
     * reasoning has a real hole: it assumes sp_svc is merely "some
     * task's stack we're about to clobber harmlessly" -- but sp_svc can
     * ALSO simply be INVALID (corrupted, or exactly 0/NULL) at the
     * moment of a genuine fault, especially for the exact class of bug
     * this investigation is chasing (a scheduler-state stack pointer
     * reaching NULL). If sp_svc itself is bad, `sub sp,sp,#16` and the
     * `str`s right after it ALSO fault -- a genuine double-fault that
     * silently swallows the ENTIRE report, which is EXACTLY what live
     * GDB caught happening (docs/TODO.md's own task #253 writeup):
     * fault_data_abort's own entry hit, but no "FATAL:" line ever
     * reached the UART, because building ITS OWN report frame on the
     * (corrupted) sp_svc faulted a second time.
     *
     * Fixed at the architectural level: ABT mode already has its own
     * dedicated, guaranteed-valid stack (sp_abt, set up once at boot --
     * see boot.S's own round-38 comment, `_abort_stack_top`, a fixed
     * 4KB region never touched by any task or any other exception
     * mode). Building the ENTIRE report frame here, in ABT mode, on
     * sp_abt, and calling `abort_report_data` WITHOUT ever switching to
     * SVC at all, means this handler can report a real fault regardless
     * of what corrupted sp_svc -- exactly the guarantee a fault handler
     * is supposed to provide (the same reason ARM gives every exception
     * mode its own banked sp/lr in the first place, and the same
     * principle real OSes rely on for fault/panic handlers that must
     * work even when the interrupted context is thoroughly broken).
     *
     * Also masks FIQ on entry (`cpsid f`) -- ABT mode's own exception
     * entry auto-masks I but NOT F, the exact same "third privileged
     * mode fiq_entry.S's own true-lr check was never built to
     * recognize" gap already found and fixed once in swi_entry.S (see
     * that file's own header comment) -- without this, a real timer
     * tick landing mid-report here would hit fiq_entry.S's own mode
     * check (USR vs "assume SVC"), misread THIS abort-mode context as
     * SVC, and corrupt scheduler state exactly the way that earlier fix
     * already had to prevent for the syscall path.
     *
     * Trade-off, accepted deliberately: `orig_lr` in the report below
     * used to be lr_SVC (the ORIGINAL calling function's own return
     * address, only reachable by physically switching to SVC mode --
     * ARMv6 has no banked-register-read instruction across modes, that
     * is an ARMv7+ virtualization-extension addition). Staying in ABT
     * mode throughout means this field is now lr_ABT instead (the
     * abort's own return-address convention, closely related to but
     * not identical to fault_pc/r2 below) -- a real loss of one
     * diagnostic nicety, worth it for a fault handler that can no
     * longer be silently defeated by the exact class of corruption it
     * exists to report. */
    cpsid f
    /* Task #317/#318 follow-up (guard-rail audit, 2026-10-02): forces
     * uart_capture_active off before anything else -- a NEW failure
     * mode this project never had to guard against until today's
     * `/dev`-path capture mechanism (boot/uart_capture_state.S)
     * existed. If capture was left stuck active (e.g. a crash
     * mid-capture, inside whatever triggered THIS fault), every
     * uart_puts call below -- including the "FATAL: Data Abort..."
     * report itself -- would silently vanish into a dead buffer
     * instead of reaching the UART, turning a reportable fault into a
     * silent hang with zero diagnostic output: exactly the failure
     * mode a fault handler exists to prevent. r4/r5 are safe scratch
     * here -- both get overwritten by `mov r4,r0`/`mov r5,r1` a few
     * lines below before anything reads them for a real purpose. */
    mov r4, #0
    ldr r5, =uart_capture_active
    str r4, [r5]
    /* SECOND real bug found live via GDB right after the ABT-mode fix
     * above: `abort_report_data` itself (or something it calls) can
     * ALSO fault -- observed directly, a real recursive re-entry into
     * this exact handler, over and over, each time from the SAME
     * instruction (identical lr/r2 on every hit after the first).
     * Before this fix, sp_abt was NEVER reset on entry -- each
     * recursive re-entry did its own `sub sp,sp,#16` starting from
     * WHEREVER the previous (failed) attempt left off, silently eating
     * 16 bytes of sp_abt per recursion with no bound, walking off the
     * bottom of `_abort_stack_top` (4KB) and corrupting whatever memory
     * sits below it -- caught only because a live GDB breakpoint here
     * happened to be watching; on real hardware this would have been a
     * second, silent, undiagnosable corruption on top of the first.
     * Resetting sp to `_abort_stack_top` on EVERY entry means a
     * recursive fault during report-building can happen at most once
     * more before hitting this same reset point again -- it can no
     * longer run away or corrupt adjacent memory, even though the
     * underlying "something the report path touches is ALSO corrupted"
     * finding (docs/TODO.md's own task #253 writeup) is not yet fixed. */
    ldr sp, =_abort_stack_top
    mrs r9, spsr                /* 2026-12-10: the interrupted mode, for
                                  * task_fault_contain (core/sched_tasks.vani) */
    ldr r10, =abort_spsr_word
    str r9, [r10]
    mov r4, r0
    mov r5, r1
    mov r6, r2
    mov r7, r3
    mrc p15, 0, r0, c6, c0, 0   /* DFAR: data fault address */
    mrc p15, 0, r1, c5, c0, 0   /* DFSR: data fault status */
    sub r2, lr, #8              /* fault_pc = lr_abt - 8 */
    mov r3, r4                  /* orig_r0 -> arg4 */
    mov r8, lr                  /* orig_lr (now lr_abt -- see header
                                  * comment above for why this changed) */
    sub sp, sp, #16             /* on sp_abt now, always valid -- see
                                  * header comment above */
    str r5, [sp, #0]            /* orig_r1 -> arg5 (stack) */
    str r6, [sp, #4]            /* orig_r2 -> arg6 (stack) */
    str r7, [sp, #8]            /* orig_r3 -> arg7 (stack) */
    str r8, [sp, #12]           /* orig_lr -> arg8 (stack) */
    bl abort_report_data
    cmp r0, #1                  /* 2026-12-10: 1 = a user task was stopped, */
    beq fault_abort_contained   /* the system continues */
    /* TASK #357 (2026-10-15, REVISED same day after a real-HW
     * recurrence exposed the first attempt's own bug): best-effort
     * stack dump, added strictly AFTER the already-proven report
     * above has already reached the UART -- so even if this part
     * double-faults, the original fault's own report is never at
     * risk; the existing re-entry protection two comments up (sp
     * reset to _abort_stack_top on EVERY entry) already bounds that
     * to "one more re-entry, reporting the new fault instead of
     * looping/corrupting", exactly the guarantee it was built for.
     *
     * FIRST ATTEMPT (real-HW-tested, found broken): tried to read
     * sp_usr via `cps`-style round-trip (ABT -> USR -> back to ABT ->
     * SVC -> back to ABT), copying the pattern this project's own
     * boot.S already uses for its IRQ/ABT stack setup. That pattern
     * only works between PRIVILEGED modes (SVC/IRQ/ABT) -- USR mode
     * is fundamentally different: per the ARM architecture, writing
     * CPSR's control bits (including the mode field) via plain `msr
     * cpsr_c` is a no-op when the CURRENT mode is already USR
     * (unprivileged code cannot elevate its own privilege this way).
     * So the attempted "USR -> back to ABT" step silently failed,
     * execution stayed stuck in USR mode, and the SUBSEQUENT "-> SVC"
     * attempt ALSO silently failed for the same reason -- confirmed
     * live: a real recurrence of this exact crash dumped IDENTICAL
     * values for "sp_usr" and "sp_svc", which should never happen if
     * both reads were real, because both actually came from whatever
     * mode the core got stuck in (almost certainly USR, the first and
     * only mode actually, successfully, entered).
     *
     * FIXED: dropped the live mode-switch entirely. Only `mrs r0,
     * spsr` (reading the interrupted context's real CPSR, captured
     * automatically by hardware at abort entry -- no mode switch
     * needed for this one) survives from the original attempt.
     * abort_dump_task_stacks (kernel/kernel_main.vani) now instead
     * reads current_task_get()'s sp_table/usr_sp_table entries --
     * the SAME per-task saved-frame state the scheduler's own
     * context-switch code (kernel/arch/armv6/context_switch.S) uses to resume a
     * task, already safely readable from ABT/SVC without touching
     * USR mode at all. This is also more directly useful than a live
     * sp_usr read would have been: it's the actual SAVED resume frame
     * (spsr/r0-r12/true_lr/resume_pc, see context_switch.S's own
     * "68-byte frame" comment) that a corrupted-resume-PC bug would
     * show up in directly, not an approximation of it. */
    mrs r0, spsr
    bl abort_dump_task_stacks
    /* BUG FOUND 2026-11-16 (real board hang, watchdog audit): this halt
     * was a bare `b .` with zero recovery -- see kernel_main.vani's own
     * WATCHDOG_ENABLE_FOR_REAL_HARDWARE header comment, which already
     * documented this exact gap for every vectors.S fault handler, and
     * runtime_stubs.c's own exit_panic_watchdog_arm/dhruva_oom_fatal,
     * the C-side halt paths that got the identical fix for the same
     * reason. Same register protocol, written directly here (not a
     * call out to the C helper) since that function is `static` and
     * this halt must work standalone, consistent with this file's own
     * "must work even in a corrupted state" philosophy.
     *
     * REVISED 2026-11-21 (user: "auto detect qemu or real hw... so you
     * dont have to track manually"): was gated by a compile-time
     * `#ifdef EXIT_WATCHDOG_ARM_FOR_REAL_HARDWARE` (build.sh's
     * VECTORS_CFLAGS, build_real_hw.sh); now reads hardware_is_real_hw_
     * get() (boot/hwdetect_state.S) instead -- a plain 3-instruction
     * load-and-return with no stack use at all, safe to call even from
     * a possibly-corrupted fault context, and it only ever reads a
     * flag some EARLIER, healthy boot moment already cached -- it does
     * NOT re-run the mailbox probe here. See that flag's own kernel_
     * main.vani call site for the full detection mechanism and its
     * fail-safe-to-0 (don't arm) default. */
    bl hardware_is_real_hw_get
    cmp r0, #0
    beq fault_data_abort_skip_wdog
    ldr r0, =0x20100024 /* PM_WDOG */
    ldr r1, =0x5A020000 /* password | 2-second timeout (2 << 16) */
    str r1, [r0]
    ldr r0, =0x2010001C /* PM_RSTC */
    ldr r1, [r0]
    bic r1, r1, #0x30 /* clears the same bits as C's wrcfg_clr=0xFFFFFFCF */
    orr r1, r1, #0x20
    ldr r2, =0x5A000000
    orr r1, r1, r2
    str r1, [r0]
fault_data_abort_skip_wdog:
    b .

.global fault_prefetch_abort
fault_prefetch_abort:
    /* Same architectural fix as fault_data_abort above -- stays in ABT
     * mode throughout (sp_abt, guaranteed valid, never sp_svc) and
     * masks FIQ on entry. See that function's own header comment for
     * the full "why". */
    cpsid f
    /* Preemptive-audit follow-up (2026-10-03, task #325's own real-HW
     * Prefetch Abort during idle): r0-r3/lr used to go unreported here
     * entirely ("recorded as 0", abort_report_prefetch's own old
     * comment) -- this handler simply never saved them before the IFAR/
     * IFSR MRC reads below overwrote r0/r1. Mirrors fault_data_abort's
     * own capture exactly, saved into r4-r8 BEFORE anything else
     * (including the uart_capture guard just below, now on r9/r10
     * instead of r0/r1 for exactly this reason) can touch r0-r3: lr in
     * particular is the faulting function's own return address, the
     * single most useful piece of context for telling "a corrupted
     * function pointer was jumped through" apart from "a corrupted
     * return address was jumped to" -- neither distinguishable from the
     * bare wild PC alone, which is all this handler used to report. */
    mov r4, r0
    mov r5, r1
    mov r6, r2
    mov r7, r3
    mov r8, lr
    /* Same uart_capture guard-rail as fault_data_abort above -- see
     * that function's own comment for the full "why". r9/r10 instead of
     * r0/r1 (fault_data_abort's own choice), since r0-r3 now hold the
     * ORIGINAL fault-time values captured just above and must stay
     * untouched until the MRC reads below deliberately overwrite them. */
    mov r9, #0
    ldr r10, =uart_capture_active
    str r9, [r10]
    ldr sp, =_abort_stack_top   /* see fault_data_abort's own header
                                 * comment for why every entry resets sp
                                 * rather than trusting it's still valid */
    mrs r9, spsr                /* 2026-12-10: see fault_data_abort */
    ldr r10, =abort_spsr_word
    str r9, [r10]
    mrc p15, 0, r0, c6, c0, 2   /* IFAR: instruction fault address */
    mrc p15, 0, r1, c5, c0, 1   /* IFSR: instruction fault status */
    mov r2, r0                  /* fault_pc = addr itself for a Prefetch
                                  * Abort (IFAR already IS the faulting
                                  * instruction's own address, no lr-8
                                  * adjustment needed the way Data
                                  * Abort's lr-based fault_pc requires) */
    mov r3, r4                  /* orig_r0 -> arg4 */
    sub sp, sp, #16             /* on sp_abt now, always valid */
    str r5, [sp, #0]            /* orig_r1 -> arg5 (stack) */
    str r6, [sp, #4]            /* orig_r2 -> arg6 (stack) */
    str r7, [sp, #8]            /* orig_r3 -> arg7 (stack) */
    str r8, [sp, #12]           /* orig_lr -> arg8 (stack) */
    bl abort_report_prefetch
    cmp r0, #1                  /* 2026-12-10: see fault_data_abort */
    beq fault_abort_contained
    /* TASK #357 (revised): same fixed stack dump as fault_data_abort's
     * own -- see that function's own header comment for the full
     * "why" (the first attempt's USR-mode round-trip was architecturally
     * broken; fixed by reading sp_table/usr_sp_table directly instead
     * of trying to live-read sp_usr). */
    mrs r0, spsr
    bl abort_dump_task_stacks
    /* Same 2026-11-16 fix, now 2026-11-21-revised the same way, as
     * fault_data_abort's own identical halt -- see that call site's
     * own header comment for the full "why". */
    bl hardware_is_real_hw_get
    cmp r0, #0
    beq fault_prefetch_abort_skip_wdog
    ldr r0, =0x20100024 /* PM_WDOG */
    ldr r1, =0x5A020000 /* password | 2-second timeout (2 << 16) */
    str r1, [r0]
    ldr r0, =0x2010001C /* PM_RSTC */
    ldr r1, [r0]
    bic r1, r1, #0x30 /* clears the same bits as C's wrcfg_clr=0xFFFFFFCF */
    orr r1, r1, #0x20
    ldr r2, =0x5A000000
    orr r1, r1, r2
    str r1, [r0]
fault_prefetch_abort_skip_wdog:
    b .

/* 2026-12-10: FAULT CONTAINMENT (core/sched_tasks.vani task_fault_contain).
 * abort_report_data/_prefetch returned 1: the faulting user task has been
 * removed from the scheduler. Return from the abort -- in USR mode, as the
 * task was -- into task_fault_park (swi_entry.S), which only sleeps via
 * SWI: the scheduler switches away and never picks the task again. The
 * park uses no stack, so a task whose own stack is the problem still
 * parks cleanly. Registers r0-r12 are left as they are: nothing reads
 * them again. */
fault_abort_contained:
    ldr r0, =abort_spsr_word
    ldr r0, [r0]
    bic r0, r0, #0xE0           /* ARM state, IRQ+FIQ enabled (the task's own setting) */
    msr spsr_cxsf, r0
    ldr lr, =task_fault_park
    movs pc, lr

.global abort_spsr_get
abort_spsr_get:
    ldr r0, =abort_spsr_word
    ldr r0, [r0]
    bx lr

.pushsection .data
.align 2
.global abort_spsr_word
abort_spsr_word:
    .word 0
.popsection
