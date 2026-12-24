/* Dhruva Task #253 Phase 3 (RTOS true-compliance pass, 2026-09-18) --
 * the real SWI syscall trap, letting USR-mode task code reach the
 * genuinely privileged scheduler primitives (task_sleep_ticks_impl,
 * dhruva_mutex_lock_impl/_unlock_impl -- see context_switch.S's own
 * rename comments on each) without itself needing SVC-mode privilege.
 *
 * Architecturally SIMPLER than irq_entry.S/fiq_entry.S: IRQ/FIQ both
 * interrupt a task INVOLUNTARILY, mid-instruction, so they must save
 * and later restore the FULL r0-r12 register set via an explicit
 * 68-byte frame (see irq_entry.S's own header comment for the full
 * "why"). A syscall is different -- it's a VOLUNTARY call, and r0-r12
 * are NOT banked between USR and SVC mode at all (only r13/r14/SPSR
 * are) -- so the moment this handler is entered, r0-r12 ALREADY hold
 * exactly what the USR-mode caller left them as (r7 = syscall number,
 * r0-r3 = the real arguments, by this file's own convention), with no
 * staging/relocation needed at all. The ENTIRE job here is the three
 * things that genuinely ARE lost across the trap:
 *
 *   1. SPSR_svc (this task's own interrupted CPSR) and lr_svc (SWI's
 *      own return-address convention: already correct, unlike IRQ/
 *      FIQ's lr, which needs `sub lr,lr,#4` -- SWI's own lr already
 *      points at the instruction AFTER the `swi`) are both SINGLE
 *      PHYSICAL REGISTERS, banked per MODE not per task. If the
 *      dispatched function blocks (task_sleep_ticks_impl/dhruva_
 *      mutex_lock_impl's own blocked path can suspend this task for
 *      an arbitrary number of OTHER tasks' own ticks/syscalls), both
 *      registers will have been overwritten by every intervening
 *      exception from every OTHER task by the time this one resumes --
 *      exactly the same class of hazard usr_sp_table (context_
 *      switch.S) already solves for r13_usr, solved here the same way
 *      via two more per-task tables (usr_resume_spsr_table/usr_
 *      resume_pc_table, also context_switch.S) captured once at entry,
 *      before dispatch.
 *   2. r13_usr (sp_usr) -- same single-physical-register hazard,
 *      already solved by usr_sp_table/scheduler_restore_usr_sp
 *      (context_switch.S); captured here at entry via the standard
 *      SYS-mode register-bank dip (`cps #0x1F`, shares r13/r14 with
 *      USR but stays privileged -- the same technique irq_entry.S/
 *      fiq_entry.S's own mode-aware capture logic already uses).
 *
 * Whether the dispatched function returns immediately (task_sleep_
 * ticks_impl and dhruva_mutex_lock_impl's OWN fast/uncontended paths,
 * dhruva_mutex_unlock_impl always) or blocks and resumes much later
 * via its own 68-byte frame (whose resume_pc, since it was called via
 * `bl` from right here, correctly points back at swi_return_to_usr
 * below) makes NO difference to the restore logic: `current_task`
 * always correctly reflects whichever task is ACTUALLY resuming by
 * the time swi_return_to_usr runs (set by scheduler_pick_next along
 * the blocked path, or simply unchanged along the fast path), so one
 * shared restore, keyed on current_task, is correct either way -- the
 * exact same "one shared check works for both cases" property
 * scheduler_restore_usr_sp's own header comment already relies on.
 *
 * Does NOT need a USR-vs-SVC mode check the way irq_entry.S/fiq_
 * entry.S's own capture logic does: every real caller today is a USR-
 * mode task (all 10 -- 6 fixed + 4 dynamic -- converted in this same
 * round), and even a hypothetical future SVC-mode caller would behave
 * harmlessly here (the sp_usr capture/restore would just shuffle an
 * unused register; SPSR_svc/lr_svc's own capture-and-restore round
 * trip is correct regardless of what mode they describe, since
 * `movs pc, lr` after `msr spsr_cxsf, <captured value>` faithfully
 * resumes whatever mode was captured -- SVC included). */

.section ".text"

.global swi_entry
swi_entry:
    /* SVC mode now. r7 = syscall number, r0-r3 = args, all directly
     * live from the USR-mode caller (unbanked). lr = lr_svc = correct
     * return address already. SPSR_svc = interrupted USR CPSR. */
    /* BUG found+fixed 2026-09-19 (re-wire round, chasing the SD-driver/
     * shell-dispatch crash): taking `swi` auto-masks I (every exception
     * does) but NEVER F -- unlike every other scheduler-critical-section
     * entry point in this project (task_sleep_ticks_impl/dhruva_mutex_
     * lock_impl/_unlock_impl's own `cpsid if`, irq_entry.S's own `cpsid
     * f`), this file had no equivalent, leaving F genuinely unmasked
     * through both of its own `cps #0x1F` SYS-mode register-bank dips
     * below (entry capture here, and swi_return_to_usr's own restore) --
     * live-reachable, not theoretical: dhruva_mutex_lock_impl's own
     * fast/uncontended path restores the FULL original CPSR (`msr
     * cpsr_c, r1`, captured before ITS OWN `cpsid if`) before `bx lr`
     * back into swi_do_mutex_lock, which had F=0 the entire time (this
     * file never touched it) -- so by the time swi_return_to_usr's own
     * dip runs, F is back to unmasked. A real timer tick FIQ landing in
     * either dip window interrupts this task while the CPU is literally
     * IN SYS mode (0x1F) -- a THIRD mode fiq_entry.S's own true-lr mode
     * check (`cmp r3,#0x10` -- USR only) was never built to recognize,
     * only USR (0x10) vs "everything else assumed SVC"; SYS shares its
     * r13/r14 bank with USR, not SVC, so that fallthrough silently reads
     * the wrong physical register as this task's own "true" r14 at the
     * interrupted instant. Fixed here at the root (mask F for this
     * file's entire body, matching every other scheduler-critical-
     * section's own convention) rather than teaching fiq_entry.S a
     * third mode case -- no explicit `cpsie f` needed anywhere below:
     * every exit path here ends by restoring the ORIGINAL full CPSR
     * from a saved SPSR (either this function's own final `msr
     * spsr_cxsf`+`movs pc,lr`, or a dispatched function's own full
     * switch-away `ldmia ...^`), which naturally un-masks F again the
     * same way `cpsid if` elsewhere in this project relies on. */
    cpsid f
    /* SECOND real bug found+fixed here 2026-09-19 (same round as the
     * cpsid f fix above; THIS one, not that one, turned out to be the
     * actual cause of the SD-driver/shell-dispatch crash -- verified by
     * testing the cpsid f fix alone first, which built and ran clean
     * but reproduced the identical crash unchanged, then finding this
     * one and re-testing): r5/r6/r8/r9/r11 were being used as scratch
     * below WITHOUT saving them first -- wrongly reasoned, in the
     * comment this replaces, to be "genuinely free". They are NOT: per
     * AAPCS, r4-r11 are callee-saved, and this function is reached via
     * a plain `bl` from vani-compiled caller code (through the
     * trampolines below) that relies on that guarantee -- the exact
     * same bug class this project has hit before (see sdcard_state.S's
     * own file-level comment: "vani's generated caller code keeps
     * genuinely live values in [r4-r11] across calls on the strength
     * of that guarantee"). The trampolines only save/restore r4 (the
     * true-lr fix above) -- nothing saved r5/r6/r8/r9/r11, so any live
     * value a caller held in one of those across a call to task_sleep_
     * ticks/dhruva_mutex_lock/_unlock was silently destroyed by this
     * function's own bookkeeping before the caller ever got control
     * back. Worse for the two functions with a blocking path: task_
     * sleep_ticks_impl/dhruva_mutex_lock_impl's own 68-byte frame saves
     * "r5/r6/r8/r9/r11" too -- but by the time they run, this function
     * had ALREADY overwritten those registers with its own scratch
     * values, so the corrupted values got faithfully saved and later
     * faithfully RESTORED when the task woke back up -- a corrupted
     * register that only surfaces as a crash much later, whenever that
     * task next actually uses it (exactly matching the observed
     * symptom: a stack/buffer pointer that had decayed to a near-null
     * address, surfacing tens to hundreds of context switches after
     * the actual corruption). Fixed by saving the true originals first
     * and restoring them before ever reaching the dispatch below -- r4
     * (trampoline's own true-lr) and r0-r3/r7 (real arguments/syscall
     * number) are deliberately excluded from this save/restore, exactly
     * as before. */
    push {r5, r8, r9, r11}
    mrs r11, spsr             /* r11 = interrupted cpsr, temporarily */
    mov r5, lr                /* r5 = resume pc, temporarily */
    /* 2026-11-28: a SWI must come from USR mode once the scheduler runs. A
     * SWI from SVC (kernel code already inside an exception) overwrites the
     * outer exception's lr_svc/spsr_svc and stores a kernel return address
     * + SVC spsr as the TASK's resume state -- the long-open "SENTINEL:
     * corrupted resume state" crash and the 0xC0C0C0C0 prefetch abort, both
     * reproduced on real HW by `kernelupload net` with WiFi down. Report
     * the offender (r7 = syscall number, r5 = return address) and halt. */
    and r9, r11, #0x1F
    cmp r9, #0x10
    beq swi_entry_from_usr
    ldr r9, =multitasking_started  /* 2026-12-22: was context_switch_count */
    ldr r9, [r9]
    cmp r9, #0
    bne swi_from_privileged       /* before the scheduler starts: allowed */
swi_entry_from_usr:
    ldr r8, =current_task
    ldr r8, [r8]
    ldr r9, =swi_last_num_table
    str r7, [r9, r8, lsl #2]      /* this task's in-flight syscall number */

    ldr r8, =current_task
    ldr r8, [r8]
    ldr r9, =usr_resume_spsr_table
    str r11, [r9, r8, lsl #2]
    ldr r9, =usr_resume_pc_table
    str r5, [r9, r8, lsl #2]
    /* BUG found+fixed 2026-09-19 (task #253 Phase 3, converting task_a
     * to USR mode): this usr_sp_table write used to be unconditional --
     * "even a hypothetical future SVC-mode caller would behave
     * harmlessly here (the sp_usr capture/restore would just shuffle an
     * unused register)" (this file's own original header reasoning).
     * That reasoning breaks down the moment a genuinely USR-mode task
     * and an SVC-mode CALLER share the SAME task_index -- exactly
     * kernel_main.vani's own boot-time execution (current_task reads
     * its .bss default, 0, the entire time kernel_main itself is
     * running, before start_multitasking ever hands off) and task_a
     * (also index 0, once converted). Adding dhruva_prio_lock/_unlock
     * as syscalls (see this file's own trampolines below) meant every
     * ordinary boot-time uart_puts call -- NOT just uart_puts_bounded,
     * used throughout self-tests during boot, current_task==0 the
     * whole time -- now traps through here too, unconditionally
     * OVERWRITING usr_sp_table[0] with whatever boot-time sp_usr
     * garbage happened to be live, silently destroying kernel_main's
     * own correct `usr_sp_table_set_at(0, stack_a_usr_top)` seed made
     * moments earlier. Live-reproduced via GDB: task_a's own first
     * instruction faulted with sp_usr==0 (address -8, matching `push`
     * on a null stack) -- traced directly to this write, hit
     * repeatedly by boot-time uart_puts->dhruva_prio_lock calls between
     * the seed and start_multitasking. Fixed by gating this write (and
     * swi_return_to_usr's own matching sp_usr restore below) on is_usr_
     * mode_task[current_task], exactly the same check scheduler_
     * restore_usr_sp already uses -- the spsr/pc tables above stay
     * UNCONDITIONAL (genuinely needed by every caller, USR or SVC, to
     * survive an arbitrarily long nested-preemption detour -- only the
     * sp_usr-specific table was ever meant to be USR-only). */
    /* ROUND 2026-09-19 (task #253, real-WCET investigation): used to
     * unconditionally dip into SYS mode (`cps #0x1F; mov r6,sp; cps
     * #0x13`) to capture sp_usr into r6 BEFORE this gate, even for an
     * SVC-mode caller that will just discard it -- two real mode
     * switches paid on every single syscall regardless of caller mode.
     * Now computes the table address first and, only when actually
     * needed, stores sp_usr straight into memory with ARM's single-
     * instruction user-register STM form (`stmia Rn,{sp}^`, valid
     * because sp is in the list and pc is not, no writeback) -- see
     * scheduler_restore_usr_sp's own header comment (context_switch.S)
     * for the full "why" and the real Linux reference
     * (arch/arm/kernel/entry-common.S's `vector_swi`) this is
     * confirmed against. r6 no longer needed at all -- dropped from
     * the save/restore list below too. */
    ldr r9, =is_usr_mode_task
    ldr r9, [r9, r8, lsl #2]
    cmp r9, #0
    beq swi_entry_skip_usr_sp_capture
    ldr r9, =usr_sp_table
    add r9, r9, r8, lsl #2     /* r9 = &usr_sp_table[current_task] */
    stmia r9, {sp}^            /* store sp_usr directly -- no mode switch */
swi_entry_skip_usr_sp_capture:
    pop {r5, r8, r9, r11}      /* restore the caller's true originals
                               * before the dispatched function (or its
                               * own later-resumed frame) ever sees them
                               * again */

    /* Dispatch on r7 (syscall number). Each stub calls the real
     * privileged implementation directly (legal now -- we're in SVC
     * mode) and falls through to the shared restore below; for the
     * two functions with a blocking path, control may instead arrive
     * at swi_return_to_usr much later via that function's OWN 68-byte
     * frame (see this file's own header comment) -- either way, the
     * restore below is what actually runs next. */
    cmp r7, #0
    beq swi_do_sleep_ticks
    cmp r7, #1
    beq swi_do_mutex_lock
    cmp r7, #2
    beq swi_do_mutex_unlock
    cmp r7, #3
    beq swi_do_prio_lock
    cmp r7, #4
    beq swi_do_prio_unlock
    cmp r7, #5
    beq swi_do_sd_fill_fifo
    cmp r7, #6
    beq swi_do_sd_drain_fifo
    cmp r7, #7
    beq swi_do_uart_tx_ring
    cmp r7, #8
    beq swi_do_stack_cache
    cmp r7, #9
    beq swi_do_crit_enter
    cmp r7, #10
    beq swi_do_crit_exit
    cmp r7, #11
    beq swi_do_fatal_halt
    cmp r7, #12
    beq swi_do_uart_txq_puts
    cmp r7, #13
    beq swi_do_cred_op
    cmp r7, #14
    beq swi_do_gpio_bb
    cmp r7, #15
    beq swi_do_stack_scan
    cmp r7, #16
    beq swi_do_task_spawn
    cmp r7, #17
    beq swi_do_uart_txq_put8       /* 2026-12-23: up to 8 console bytes in registers */
    b swi_return_to_usr        /* unknown syscall number -- no-op,
                               * fall straight through to the restore
                               * rather than doing anything undefined */

swi_do_sleep_ticks:
    bl task_sleep_ticks_impl
    b swi_return_to_usr

/* 2026-12-07: #16 task_spawn_usr (core/sched_tasks.vani task_spawn_usr_impl) */
swi_do_task_spawn:
    bl task_spawn_usr_impl
    b swi_return_to_usr

swi_do_mutex_lock:
    bl dhruva_mutex_lock_impl
    b swi_return_to_usr

swi_do_mutex_unlock:
    push {r6}
    bl swi_fast_measure_start
    bl dhruva_mutex_unlock_impl
    bl swi_fast_measure_end
    pop {r6}
    b swi_return_to_usr

swi_do_prio_lock:
    push {r6}
    bl swi_fast_measure_start
    bl dhruva_prio_lock_impl
    bl swi_fast_measure_end
    pop {r6}
    b swi_return_to_usr

swi_do_prio_unlock:
    push {r6}
    bl swi_fast_measure_start
    bl dhruva_prio_unlock_impl
    bl swi_fast_measure_end
    pop {r6}
    b swi_return_to_usr

/* Syscall #5 (2026-09-24, 21st SD round): sdhost_fill_fifo_from_buffer
 * -- see kernel/drivers/sd/bcm2835_sdhost_fifo.S's own _impl header comment for the full
 * "why" (real structural gap vs. Linux's own bcm2835_sdhost_write_
 * block_pio, first attempted as a direct cpsid/cpsie call, reverted
 * after a live regression, fixed the same way dhruva_prio_lock/_unlock
 * needed the identical fix once before). Not bracketed by swi_fast_
 * measure_start/_end -- unlike prio_lock/unlock/mutex_unlock, this
 * genuinely does variable-length polled work (up to 128 words times a
 * bounded 100000-iteration-per-word retry cap), not a fixed handful of
 * instructions, so folding it into that same worst-case/total-time
 * accounting would conflate this new source of latency with the
 * others' -- left unmeasured here deliberately; a future round can add
 * its own dedicated counters (mirroring swi_fast_worst_us's own
 * pattern) if this trap's own overhead ever needs the same scrutiny. */
/* 2026-12-05: #5/#6 take a 512-byte buffer pointer from the task and use it
 * in privileged mode -- checked first (uaccess_ok: the task's own memory
 * only), or the SD card could be made to write over the MMU tables or the
 * credential table. A refused call returns -1 and is counted. */
swi_do_sd_fill_fifo:
    push {r0-r3}
    mov r1, #512
    mov r2, #0                     /* the kernel READS the task's buffer */
    bl uaccess_ok
    mov r12, r0
    pop {r0-r3}
    cmp r12, #0
    beq swi_uaccess_refused_5
    bl sdhost_fill_fifo_from_buffer_impl
    b swi_return_to_usr
swi_uaccess_refused_5:
    mov r1, r0
    mov r0, #5
    b swi_uaccess_refused
swi_uaccess_refused_6:
    mov r1, r0
    mov r0, #6
swi_uaccess_refused:
    bl uaccess_denied_note
    mvn r0, #0                     /* -1 */
    mvn r1, #0
    b swi_return_to_usr

/* Syscall #6 (2026-09-25, 30th SD round): sdhost_drain_fifo_to_buffer
 * -- the READ-side counterpart of syscall #5 above, added for the
 * exact same reason. Real Linux's own bcm2835-sdhost.c (drivers/mmc/
 * host/bcm2835-sdhost.c, a genuinely different, more authoritative
 * source than U-Boot's own port of it -- fetched fresh this same
 * round) wraps BOTH bcm2835_sdhost_read_block_pio and _write_block_pio
 * in local_irq_save/restore for their entire duration; this driver's
 * own write path already got that masking (syscall #5, 21st SD
 * round), but the read path never did, and stayed unmasked even after
 * this same round's burst-gate fix made it depend on genuinely
 * uninterrupted back-to-back SDDATA reads within a burst -- a timer
 * tick landing mid-burst would violate exactly the assumption that
 * fix relies on. Not bracketed by swi_fast_measure_start/_end for the
 * same reason syscall #5 isn't -- see that syscall's own comment. */
swi_do_sd_drain_fifo:
    push {r0-r3}
    mov r1, #512
    mov r2, #1                     /* the kernel WRITES the task's buffer */
    bl uaccess_ok
    mov r12, r0
    pop {r0-r3}
    cmp r12, #0
    beq swi_uaccess_refused_6
    bl sdhost_drain_fifo_to_buffer_impl
    b swi_return_to_usr

/* Syscall #13 (2026-12-04): cred_op(op, a, b) -- writes to the credential
 * table and the kernel-memory protection switch, which user mode may only
 * read (core/cred.vani, arch/armv6/cache_policy.vani). */
swi_do_cred_op:
    bl cred_op_impl
    b swi_return_to_usr

/* Syscall #14 (2026-12-04): gpio_bb_call(prog, nwords, flags, 0) -- run a
 * validated GPIO bit-bang program with IRQs masked (services/gpio.vani
 * gpio_bb_impl; it may unmask FIQ for the run and masks it again before
 * returning here). */
swi_do_gpio_bb:
    bl gpio_bb_impl
    b swi_return_to_usr

/* Syscall #15 (2026-12-05): stack_scan_call(task, which, from, nwords) --
 * read part of a task stack for its high-water mark (core/runtime.vani
 * stack_scan_impl opens all MMU domains for the duration, IRQs masked). */
swi_do_stack_scan:
    bl stack_scan_impl
    b swi_return_to_usr

/* Syscall #8 (2026-11-27): dhruva_stack_cache_set -- toggles data
 * caching of task-stack pages (CP15 writes, privileged only). */
swi_do_stack_cache:
    bl dhruva_stack_cache_set_impl
    b swi_return_to_usr

/* Syscalls #9/#10 (2026-11-27): a REAL critical section for USR-mode
 * tasks. `cpsid` is a no-op in USR mode, so code that bracketed shared
 * state with `mrs cpsr; cpsid i` (dhruva_alloc_bytes, ...) was not atomic
 * when called from a task. These set/clear I+F in the caller's saved
 * CPSR (usr_resume_spsr_table[current_task], restored by swi_return_to_
 * usr's `msr spsr_cxsf`): the task resumes in USR mode with IRQ and FIQ
 * masked -- the hardware honours I/F in USR, USR code just can't change
 * them itself. #9 returns the previous I/F bits as the token for #10. */
swi_do_crit_enter:
    ldr r2, =current_task
    ldr r2, [r2]
    ldr r3, =usr_resume_spsr_table
    ldr r1, [r3, r2, lsl #2]
    and r0, r1, #0xC0
    orr r1, r1, #0xC0
    str r1, [r3, r2, lsl #2]
    b swi_return_to_usr

swi_do_crit_exit:
    ldr r2, =current_task
    ldr r2, [r2]
    ldr r3, =usr_resume_spsr_table
    ldr r1, [r3, r2, lsl #2]
    bic r1, r1, #0xC0
    and r0, r0, #0xC0
    orr r1, r1, r0
    str r1, [r3, r2, lsl #2]
    mov r0, #0
    b swi_return_to_usr

/* Syscall #11: a USR task's panic/FATAL path cannot stop the system by
 * itself (it can't mask interrupts, so the scheduler kept running other
 * tasks). This halts in SVC with IRQ+FIQ masked: nothing else runs, so
 * the last-resort watchdog the caller already armed fires. Never returns. */
swi_do_fatal_halt:
    cpsid if
swi_fatal_halt_spin:
    b swi_fatal_halt_spin

/* Syscall #7 (2026-09-26): uart_tx_ring_push_and_drain -- see
 * boot/uart_tx_ring_state.S's own header comment for the full "why".
 * Real, previously-undiagnosed bug found while investigating genuine
 * real-HW UART bit corruption: this ring buffer's head/tail read-
 * modify-write was completely unmasked, and is called from BOTH
 * USR-mode task context (uart_puts_bounded, every ordinary task) AND
 * directly from real interrupt context (timer_tick_dispatch/
 * spn_shadow_report_mismatch, both running in privileged mode as part
 * of irq_entry.S's own handler) -- a single-core task-vs-interrupt
 * race on shared, unprotected global state, textbook data corruption
 * if an interrupt lands mid-update. Unlike syscalls #5/#6, the
 * PRIVILEGED-mode call path (from real interrupt context) never
 * reaches this dispatcher at all -- it can't safely issue a nested
 * SWI from inside an already-running SVC-mode interrupt handler
 * (would clobber lr_svc, corrupting that handler's own return
 * address) -- so uart_tx_ring_push_and_drain itself (boot/uart_tx_
 * ring_state.S) checks its own caller's current mode and only routes
 * through this trap when called from genuine USR mode, calling
 * uart_tx_ring_push_and_drain_impl directly otherwise. */
swi_do_uart_tx_ring:
    bl con_line_push_swi           /* 2026-12-10: the task's console line buffer (core/console.vani), then the TX queue */
    b swi_return_to_usr

swi_do_uart_txq_puts:
    bl con_line_puts_swi           /* r0 = string, r1 = offset -> r0 = new offset (line-buffered) */
    b swi_return_to_usr

swi_do_uart_txq_put8:
    bl con_line_put8_swi           /* r0/r1 = bytes 0-3/4-7 (low byte first), r2 = count (<= 8) -> r0 = bytes taken */
    b swi_return_to_usr

/* Task #253 Phase 3 instrumentation round (2026-09-19): real,
 * hardware-measured cost of the SWI trap's own fast round trip -- see
 * context_switch.S's own swi_fast_worst_us/total_us/count header
 * comment for the full "why" (only #2/#3/#4 are safe to bracket this
 * way; #0/#1 have a genuinely blocking path that can resume via a
 * LATER, separate trap instance). r6 as the t0/delta holder: verified
 * free ACROSS THE IMPL CALL ITSELF -- dhruva_prio_lock_impl/dhruva_
 * prio_unlock_impl only ever touch r0-r3/r12 (never r4-r11), and
 * dhruva_mutex_unlock_impl explicitly saves/restores r4-r9 itself
 * (`stmdb sp!, {r4-r9,lr}` / matching `ldmia`) -- AAPCS-compliant
 * either way, so r6 survives the `bl <impl>` intact regardless of
 * which of the three is dispatched.
 *
 * BUG found+fixed here (self-caught via phase4_milestone.py's own
 * mandatory post-change regression run -- "integer overflow in u32
 * sub" panic partway through boot, before this file's own first
 * commit): that impl-level safety is NOT the same thing as whole-
 * round-trip safety. r6 is AAPCS callee-saved -- a vani-compiled
 * CALLER of dhruva_prio_lock/_unlock/dhruva_mutex_unlock is free to
 * keep a live value in r6 across the call, trusting it survives -- but
 * the trampolines below (dhruva_prio_lock/_unlock/dhruva_mutex_unlock)
 * only ever save/restore r4/r7 around the trap (the true-lr and
 * syscall-number fixes, see this file's own earlier header comment),
 * nothing about r6. Using r6 as bare scratch here, with no save of its
 * own, silently destroyed any live value a caller held there --
 * exactly the same bug class this file's own "SECOND real bug" fix
 * above already hit once (r5/r8/r9/r11 used as scratch without saving
 * first). Fixed by push/pop-ing r6 around the ENTIRE measured region
 * in each dispatch stub below (not just inside these two helpers),
 * preserving the caller's true r6 across the whole round trip
 * regardless of what this instrumentation does with it internally.
 *
 * Safe as a bare register hand-off between measure_start/measure_end
 * with no locking of its own: IRQ is auto-masked by the `swi`
 * exception entry itself and FIQ by swi_entry's own `cpsid f` above,
 * so nothing can interleave a DIFFERENT syscall's own start/end pair
 * between these two calls on this single core. lr is free to clobber
 * via these nested `bl`s -- not needed again until swi_return_to_usr's
 * own fresh table lookups, which don't depend on it (see that
 * function's own header comment). */
swi_fast_measure_start:
    ldr r6, =0x20003004        /* TIMER_CLO */
    ldr r6, [r6]
    bx lr

swi_fast_measure_end:
    push {r0, r1}
    ldr r12, =0x20003004       /* TIMER_CLO */
    ldr r12, [r12]
    sub r6, r12, r6             /* r6 = elapsed us */
    ldr r12, =swi_fast_total_us
    ldr r1, [r12]
    add r1, r1, r6
    str r1, [r12]
    ldr r12, =swi_fast_count
    ldr r1, [r12]
    add r1, r1, #1
    str r1, [r12]
    ldr r12, =swi_fast_worst_us
    ldr r1, [r12]
    cmp r6, r1
    strgt r6, [r12]
    pop {r0, r1}
    bx lr

swi_return_to_usr:
    /* current_task here always correctly reflects whichever task is
     * ACTUALLY resuming (see this file's own header comment) -- fresh
     * lookup, not carried in a register across the dispatch above
     * (which may have gone through an arbitrarily long detour via
     * some OTHER task entirely).
     *
     * BUG caught before this ever ran (re-reading this file right
     * after writing it, not live-tested first): the first version of
     * this block used r0/r1 as its own scratch -- but r0 (and r1, for
     * task_sleep_ticks_impl's own i64 return) is exactly where the
     * dispatched function's REAL return value lives at this point,
     * completely unrelated to and never saved/restored around this
     * block's own current_task bookkeeping. Using r0/r1 here would
     * have silently clobbered every syscall's own return value with
     * `current_task`/table contents instead -- every USR-mode caller
     * would see garbage back from task_sleep_ticks/dhruva_mutex_lock/
     * _unlock, indistinguishable from a real logic bug in the caller
     * itself. r2/r3 are the correct scratch choice: never touched by
     * `cps`/`msr`/`movs pc,lr`, and not part of AAPCS's own return-
     * value convention (r0:r1 only, for anything up to 64 bits). */
    ldr r2, =current_task
    ldr r2, [r2]

    /* Gated on is_usr_mode_task, matching swi_entry's own entry-capture
     * fix above and scheduler_restore_usr_sp's own established pattern
     * -- see that fix's own comment for the full "why" (this restore
     * must NOT touch sp_usr for an SVC-mode caller sharing a task_index
     * with a genuinely USR-mode task, e.g. kernel_main.vani's own
     * boot-time execution and task_a both being index 0). r12, not r3,
     * for the lookup -- r3 still needs to hold usr_sp_table's own
     * looked-up value afterward, unclobbered. */
    ldr r12, =is_usr_mode_task
    ldr r12, [r12, r2, lsl #2]
    cmp r12, #0
    beq swi_return_skip_usr_sp_restore
    ldr r3, =usr_sp_table
    add r3, r3, r2, lsl #2     /* r3 = &usr_sp_table[current_task] --
                                * see swi_entry's own matching capture
                                * site above for the full "why" (single-
                                * instruction user-register LDM instead
                                * of a cps/mov/cps dip) */
    ldmia r3, {sp}^            /* load sp_usr directly -- no mode switch */
swi_return_skip_usr_sp_restore:

    ldr r3, =usr_resume_spsr_table
    ldr r3, [r3, r2, lsl #2]
    /* 2026-11-28: a SWI must return to USR mode. Catch the SWI whose
     * return would put a task into a privileged mode. */
    and r12, r3, #0x1F
    cmp r12, #0x10
    beq swi_return_mode_ok
    ldr r12, =multitasking_started  /* 2026-12-22: was context_switch_count */
    ldr r12, [r12]
    cmp r12, #0
    bne swi_return_bad_mode
swi_return_mode_ok:
    msr spsr_cxsf, r3

    /* Task #253 Phase 3 bug investigation continued (2026-09-19):
     * gated on current_task(r2)==0 (task_a), printing the ACTUAL
     * resume-pc value about to be used, right before the final jump --
     * to see directly whether it looks like a plausible code address or
     * garbage. Saves r0-r11 wholesale before touching anything (the
     * sched_diag_* helpers freely use r0-r3 internally) and restores
     * them verbatim afterward -- r0/r1 hold the dispatched syscall's
     * real return value, r2 is current_task, both still needed by the
     * real code below; none of r0-r3 may end up changed by the time
     * this block exits.
     *
     * BUG self-caught before this ever ran clean (first version
     * crashed at the very first boot-time syscall, "Data Abort at
     * address 800001D3"): r3 at this exact point does NOT hold usr_
     * resume_pc_table's base address -- it holds the VALUE just loaded
     * from usr_resume_spsr_table[r2] two lines above (`ldr r3,[r3,r2,
     * lsl#2]` overwrote r3's own base-address copy with the looked-up
     * SPSR value, then `msr spsr_cxsf,r3` consumed it). The first
     * version of this diagnostic wrongly reused that stale r3 as if it
     * were still usr_resume_pc_table's base, computing `[SPSR_VALUE +
     * current_task*4]` -- a wild address, dereferenced and faulted
     * immediately. Fixed by loading usr_resume_pc_table's own base
     * address fresh, into r6 (untouched at this point), instead of
     * trusting r3's stale contents. Shares the same fire-cap counter as
     * the other two investigation points.
     *
     * Gated behind the DEBUG log category (2026-10-02, user: "clean
     * boot with no uart messages for issues we already resolved" --
     * the lr_usr bug this diagnostic was built for is FIXED and real-
     * HW-verified, task #253/#262) -- same bit boot_debug_enabled()
     * checks in kernel_main.vani. `bl` safe here: r0-r11 are already
     * saved/restored around this whole block, and lr is reloaded
     * fresh from usr_resume_pc_table right after `swi_return_diag_
     * skip` regardless of which path got there. */
    push {r0-r11}
    bl log_state_get_mask
    tst r0, #16
    beq swi_return_diag_skip
    cmp r2, #0
    bne swi_return_diag_skip
    /* Excludes boot-time noise. First attempt gated on tick_count>0 --
     * self-caught as ALSO wrong: tick_count gets artificially advanced
     * by scheduler_set_tick_count_test_only, used by the DHCP lease-
     * renewal/DHCPNAK self-tests to simulate elapsed time, well before
     * start_multitasking ever runs (confirmed live: this diagnostic
     * fired during "DHCP: lease renewal"/"DHCP: client resets to INIT"
     * boot-time self-test output). context_switch_count is the correct
     * gate instead: it only increments inside scheduler_pick_next
     * itself when a real scheduling decision actually changes the
     * running task, and nothing during boot-time setup (DHCP/crypto/
     * SD/etc. self-tests) ever calls scheduler_pick_next, directly or
     * indirectly -- it's reachable only via task_sleep_ticks_impl,
     * dhruva_mutex_lock_impl's contended path, task_create, or the IRQ/
     * FIQ scheduling paths, none of which boot-time self-tests exercise. */
    ldr r6, =context_switch_count
    ldr r6, [r6]
    cmp r6, #0
    beq swi_return_diag_skip
    ldr r4, =sleep_ticks_diag_fire_count
    ldr r5, [r4]
    cmp r5, #8
    bge swi_return_diag_skip
    add r5, r5, #1
    str r5, [r4]
    ldr r6, =usr_resume_pc_table
    ldr r4, [r6, r2, lsl #2]        /* r4 = usr_resume_pc_table[0], the
                                      * value about to be loaded into lr
                                      * a few lines below */
    ldr r0, =swi_return_diag_msg
    bl sched_diag_puts
    mov r0, r4
    bl sched_diag_put_hex32
    mov r0, #10
    bl sched_diag_putc
swi_return_diag_skip:
    pop {r0-r11}

    ldr r3, =usr_resume_pc_table
    ldr lr, [r3, r2, lsl #2]
    movs pc, lr
.global swi_handlers_end
swi_handlers_end:

/* Reached from resume_pc_sentinel_check: r0 = resume pc, r1 = true lr,
 * r2 = spsr being restored, r12 = frame builder tag, sp = frame (r0 slot). */
/* r2 = current_task, r3 = the spsr about to be restored */
swi_return_bad_mode:
    cpsid if
    ldr r9, =swi_priv_regs
    str r2, [r9, #0]
    str r3, [r9, #4]
    ldr r10, =usr_resume_pc_table
    ldr r10, [r10, r2, lsl #2]
    str r10, [r9, #8]
    ldr r10, =swi_last_num_table
    ldr r10, [r10, r2, lsl #2]
    str r10, [r9, #12]
    str lr, [r9, #16]
    ldr r4, =srb_msg1
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #0]
    bl swi_priv_hex32
    ldr r4, =srb_msg2
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #12]
    bl swi_priv_hex32
    ldr r4, =srb_msg3
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #4]
    bl swi_priv_hex32
    ldr r4, =srb_msg4
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #8]
    bl swi_priv_hex32
    ldr r4, =srb_msg5
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #16]
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg5
    bl swi_priv_puts
    bl dhruva_panic_watchdog_arm_public
srb_spin:
    b srb_spin

.global resume_mode_bad
resume_mode_bad:
    cpsid if
    ldr r9, =swi_priv_regs
    stmia r9, {r0, r1, r2, r12}
    mov r11, sp
    ldr r4, =rmb_msg1
    bl swi_priv_puts
    ldr r6, =current_task
    ldr r6, [r6]
    bl swi_priv_hex32
    ldr r4, =rmb_msg2
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #8]
    bl swi_priv_hex32
    ldr r4, =rmb_msg3
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #0]
    bl swi_priv_hex32
    ldr r4, =rmb_msg4
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #12]
    bl swi_priv_hex32
    ldr r4, =rmb_msg5
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #4]
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg6
    bl swi_priv_puts
    mov r6, r11
    bl swi_priv_hex32
    ldr r4, =rmb_msg6
    bl swi_priv_puts
    mov r8, #0
rmb_frame_loop:
    cmp r8, #15
    bge rmb_frame_done
    ldr r6, [r11, r8, lsl #2]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    add r8, r8, #1
    b rmb_frame_loop
rmb_frame_done:
    ldr r4, =swi_priv_msg5
    bl swi_priv_puts
    bl dhruva_panic_watchdog_arm_public
rmb_spin:
    b rmb_spin

/* Trampolines -- RE-WIRED into the live call graph as of 2026-09-19
 * (task #253 Phase 3 continued): these now carry the real, plain
 * names (task_sleep_ticks/dhruva_mutex_lock/dhruva_mutex_unlock) --
 * every existing vani-side call site (kernel_main.vani's own extern
 * "C" fn declarations, ~65 of them) resolves to these trampolines
 * unchanged, exactly as designed. The genuine privileged
 * implementations now live under context_switch.S's own _impl-
 * suffixed names (task_sleep_ticks_impl/dhruva_mutex_lock_impl/
 * dhruva_mutex_unlock_impl), reachable only via swi_do_sleep_ticks/
 * swi_do_mutex_lock/swi_do_mutex_unlock above. Syscall number in r7
 * (this file's own convention, matching swi_entry's own dispatch
 * above), arguments passed through completely unchanged in r0-r3.
 *
 * The separate SD-driver/shell-dispatch crash that surfaced downstream
 * when this trap was previously exercised at scale under live QEMU
 * testing is being actively chased now that these are wired back in --
 * see docs/RTOS_GAP_ANALYSIS.md and docs/TODO.md for the live status.
 *
 * REAL BUG found and fixed here, live-tested (task #253 Phase 3,
 * 2026-09-18) -- the exact round-68 true-lr/resume-pc conflation bug
 * (see irq_entry.S's own header comment for that original incident),
 * recurring because the first version of this file didn't account for
 * it: taking an SWI exception from SVC mode (true whenever a task that
 * STAYS in SVC mode, like every task except IDLE today, calls one of
 * these trampolines) reuses the SAME physical lr_svc/SPSR_svc this
 * trampoline's OWN `bl`-based entry already occupied -- the CPU
 * itself, as part of taking the exception, overwrites lr_svc with the
 * SWI's own return address (this trampoline's own `bx lr` line) BEFORE
 * any software (including swi_entry's own capture logic) ever runs, so
 * the trampoline's real caller-return-address is unrecoverably gone by
 * the time swi_entry.S could try to save it. swi_return_to_usr's own
 * `movs pc, lr` then loads the STORED resume address into lr for the
 * jump -- correct for the PC, but that SAME instruction also becomes
 * this trampoline's own live `lr` from that point on, permanently
 * replacing whatever it should have been for the trampoline's own
 * final `bx lr` (task A's real original caller) -- exactly r14==pc,
 * self-loop territory. Invisible for task_d/IDLE (USR mode): lr_usr is
 * a genuinely SEPARATE banked register, untouched by an SVC exception,
 * so it naturally survives -- which is exactly why this bug was
 * missed originally and only surfaced once tasks that STAY in SVC
 * mode (a-f) started actually calling these trampolines live.
 *
 * Fixed the same way irq_entry.S/fiq_entry.S already fix the identical
 * class of problem: stash the trampoline's own TRUE lr into r4 (r0-r12
 * are never banked/touched by the SWI trap itself, in EITHER USR or
 * SVC mode, so r4 survives the whole round trip intact regardless)
 * BEFORE the trap, and explicitly restore it into lr afterward, rather
 * than trusting whatever physical lr happens to hold post-trap. r4 is
 * AAPCS callee-saved -- pushed/popped around the whole body, since
 * these are called directly from vani-compiled code that may have a
 * live value there.
 *
 * THIRD bug found+fixed here 2026-09-19 (same round as the cpsid f and
 * r5/r6/r8/r9/r11 fixes above -- found because even after both of
 * those, a NEW, different-looking crash appeared at the exact same
 * ctxsw=94 moment: buf_write_byte called with r0=0 from dharafs_read_
 * from_block_raw, a NULL base pointer, matching this project's own
 * previously-documented "was the base pointer really 0" crash shape --
 * see vectors.S's own round-62c comment): r7 carries the syscall
 * number below (`mov r7, #0/1/2`), but r7 is ALSO AAPCS callee-saved,
 * same as r4 -- and unlike r4, nothing here was saving/restoring the
 * caller's own original r7 across the trap. `mov r7, #0` (task_sleep_
 * ticks's own syscall number) makes this especially damaging: any
 * caller holding a live pointer in r7 across a task_sleep_ticks call
 * would have it silently replaced with a literal 0 (NULL) -- exactly
 * the observed symptom. Fixed the same way as r4: push the caller's
 * true r7 before overwriting it with the syscall number, pop it back
 * after `swi #0` returns -- push/pop with a register list restores in
 * register-number order regardless of list-write order, so `push
 * {r4,r7}` / `pop {r4,r7}` round-trips both correctly with no ordering
 * hazard against the `mov r7,#N` in between. */
/* 2026-12-10: where a user task stopped by a fault lands (board vectors.S
 * fault_abort_contained, after core/sched_tasks.vani task_fault_contain
 * freed its slot). USR mode, no stack use: sleep, and if ever resumed,
 * sleep again. The slot is off every run queue, so the scheduler switches
 * away at the first SWI and the task never runs again. */
.global task_fault_park
task_fault_park:
    mov r0, #0x100000
    mov r7, #0
    swi #0
    b task_fault_park

.global task_sleep_ticks
task_sleep_ticks:
    push {r4, r7}
    mov r4, lr
    mov r7, #0
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global dhruva_mutex_lock
dhruva_mutex_lock:
    push {r4, r7}
    mov r4, lr
    mov r7, #1
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global dhruva_mutex_unlock
dhruva_mutex_unlock:
    push {r4, r7}
    mov r4, lr
    mov r7, #2
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* Task #253 Phase 3 continued (2026-09-19): dhruva_prio_lock/_unlock
 * added as syscalls #3/#4 -- see context_switch.S's own dhruva_prio_
 * lock_impl/_unlock_impl header comment for the full "why" (these used
 * to be callable directly, no trap, until a genuine race between two
 * concurrently-preemptible USR-mode tasks -- task_a and task_d/IDLE --
 * both racing through the unmasked read-current_task-then-write
 * sequence corrupted scheduler state; the fix needs `cpsid if`, which
 * is a privileged instruction and silently a no-op in USR mode, so it
 * has to run on the SVC side of a real trap, same as every other
 * privileged operation in this file). Same trampoline shape as the
 * three above. */
.global dhruva_prio_lock
dhruva_prio_lock:
    push {r4, r7}
    mov r4, lr
    mov r7, #3
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global dhruva_prio_unlock
dhruva_prio_unlock:
    push {r4, r7}
    mov r4, lr
    mov r7, #4
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* sdhost_fill_fifo_from_buffer (syscall #5, 2026-09-24) -- keeps the
 * exact name/signature every existing vani-side call site (kernel_
 * main.vani) already uses; the real logic moved to sdhost_fill_fifo_
 * from_buffer_impl (kernel/drivers/sd/bcm2835_sdhost_fifo.S), same migration shape as
 * dhruva_prio_lock/_unlock above. r0 (buf) and r2:r3 (word_count pair,
 * this project's own established i64-after-1-register ABI quirk) pass
 * through completely unchanged -- nothing in swi_entry's own entry
 * capture touches r0-r3 before dispatch (see that function's own
 * header comment). */
.global sdhost_fill_fifo_from_buffer
sdhost_fill_fifo_from_buffer:
    /* 2026-12-06: a privileged caller (the fatal-fault handler writing its
     * crash record, in Abort/Undefined mode) cannot make a supervisor
     * call -- swi_entry treats that as a nested exception, so a data
     * abort's crash record was never saved. Call the implementation
     * directly: it saves CPSR and masks IRQ/FIQ itself. Tasks (USR) keep
     * the SWI path with its uaccess check. */
    mrs r12, cpsr
    and r12, r12, #0x1F
    cmp r12, #0x10
    bne sdhost_fill_fifo_from_buffer_impl
    push {r4, r7}
    mov r4, lr
    mov r7, #5
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* sdhost_drain_fifo_to_buffer (syscall #6, 2026-09-25, 30th SD round)
 * -- same migration shape as sdhost_fill_fifo_from_buffer above; keeps
 * the exact name/signature every existing vani-side call site already
 * uses, real logic moved to sdhost_drain_fifo_to_buffer_impl (boot/
 * sdcard_state.S). Same (buf, word_count) register shape as syscall
 * #5's own trampoline, so nothing about the parameter passing changes
 * here either. */
.global sdhost_drain_fifo_to_buffer
sdhost_drain_fifo_to_buffer:
    /* 2026-12-06: a privileged caller (the fatal-fault handler writing its
     * crash record, in Abort/Undefined mode) cannot make a supervisor
     * call -- swi_entry treats that as a nested exception, so a data
     * abort's crash record was never saved. Call the implementation
     * directly: it saves CPSR and masks IRQ/FIQ itself. Tasks (USR) keep
     * the SWI path with its uaccess check. */
    mrs r12, cpsr
    and r12, r12, #0x1F
    cmp r12, #0x10
    bne sdhost_drain_fifo_to_buffer_impl
    push {r4, r7}
    mov r4, lr
    mov r7, #6
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global dhruva_swi_crit_enter
dhruva_swi_crit_enter:
    push {r4, r7}
    mov r4, lr
    mov r7, #9
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* u32 uart_txq_swi_push(u32 c) / u32 uart_txq_swi_puts(str s, u32 off):
 * USR-mode entry to the UART TX queue (kernel/state/uart_txq.vani decides
 * the mode and calls these only from USR; swi_do_uart_tx_ring /
 * swi_do_uart_txq_puts call the vani *_impl functions). 2026-12-01: were
 * part of boot/uart_txq.S. Logic-free: r0/r1 pass through, result in r0. */
.global uart_txq_swi_push
uart_txq_swi_push:
    push {r4, r7}
    mov r4, lr
    mov r7, #7
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global uart_txq_swi_puts
uart_txq_swi_puts:
    push {r4, r7}
    mov r4, lr
    mov r7, #12
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* u32 uart_txq_swi_put8(u32 lo, u32 hi, u32 n): USR-mode console write of
 * up to 8 bytes packed in registers -- no task memory is read
 * (2026-12-23; con_line_put8_swi). Logic-free: r0-r2 pass through. */
.global uart_txq_swi_put8
uart_txq_swi_put8:
    push {r4, r7}
    mov r4, lr
    mov r7, #17
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global dhruva_swi_crit_exit
dhruva_swi_crit_exit:
    push {r4, r7}
    mov r4, lr
    mov r7, #10
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

swi_from_privileged:
    cpsid if
    /* save the caller's registers first: r4 = the SWI wrapper's own caller
     * (dhruva_mutex_lock & co. keep lr in r4 across the svc) */
    ldr r9, =swi_priv_regs
    stmia r9, {r0-r4, r12}
    /* Polled PL011 output only: interrupts are masked, so the TX ring
     * (sched_diag_putc) would never drain -- the first real-HW hit printed
     * 16 characters before the watchdog reset. r4 = string, r6 = value. */
    ldr r4, =swi_priv_msg1
    bl swi_priv_puts
    mov r6, r7
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg2
    bl swi_priv_puts
    mov r6, r5
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg3
    bl swi_priv_puts
    mov r6, r11
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg4
    bl swi_priv_puts
    ldr r6, =current_task
    ldr r6, [r6]
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg8
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #16]
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg9
    bl swi_priv_puts
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #0]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #4]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #8]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #12]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r8, =swi_priv_regs
    ldr r6, [r8, #20]
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg6
    bl swi_priv_puts
    mov r6, sp
    bl swi_priv_hex32
    ldr r4, =swi_priv_msg7
    bl swi_priv_puts
    /* the first 8 words on the SVC stack (the interrupted context's
     * frame: whoever trapped into SVC first) */
    mov r8, #0
swi_priv_stack_loop:
    cmp r8, #24
    bge swi_priv_stack_done
    ldr r6, [sp, r8, lsl #2]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    add r8, r8, #1
    b swi_priv_stack_loop
swi_priv_stack_done:
    ldr r4, =swi_priv_msg10
    bl swi_priv_puts
    ldr r8, =lr_capture_ring_idx
    ldr r8, [r8]
    mov r11, #0
swi_priv_ring_loop:
    cmp r11, #16
    bge swi_priv_ring_done
    add r9, r8, r11
    and r9, r9, #15
    mov r10, #20
    mul r9, r10, r9
    ldr r10, =lr_capture_ring
    add r5, r10, r9
    mov r0, #10
    bl swi_priv_putc
    ldr r6, [r5, #0]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r6, [r5, #4]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r6, [r5, #8]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r6, [r5, #12]
    bl swi_priv_hex32
    mov r0, #' '
    bl swi_priv_putc
    ldr r6, [r5, #16]
    bl swi_priv_hex32
    add r11, r11, #1
    b swi_priv_ring_loop
swi_priv_ring_done:
    ldr r4, =swi_priv_msg5
    bl swi_priv_puts
    bl dhruva_panic_watchdog_arm_public
swi_from_privileged_spin:
    b swi_from_privileged_spin

/* r0 = char. Clobbers r1, r2. */
swi_priv_putc:
    ldr r1, =0x20201018          /* PL011 FR */
swi_priv_putc_wait:
    ldr r2, [r1]
    tst r2, #0x20                /* TXFF */
    bne swi_priv_putc_wait
    ldr r1, =0x20201000          /* PL011 DR */
    str r0, [r1]
    bx lr

/* r4 = NUL-terminated string (advanced). Clobbers r0-r2, r4. */
swi_priv_puts:
    mov r3, lr
swi_priv_puts_loop:
    ldrb r0, [r4], #1
    cmp r0, #0
    beq swi_priv_puts_done
    bl swi_priv_putc
    b swi_priv_puts_loop
swi_priv_puts_done:
    bx r3

/* r6 = value. Clobbers r0-r3, r9, r10. */
swi_priv_hex32:
    mov r10, lr
    mov r9, #28
swi_priv_hex_loop:
    mov r0, r6, lsr r9
    and r0, r0, #0xF
    cmp r0, #10
    addlt r0, r0, #'0'
    addge r0, r0, #('A' - 10)
    bl swi_priv_putc
    subs r9, r9, #4
    bge swi_priv_hex_loop
    bx r10

.global dhruva_swi_fatal_halt
dhruva_swi_fatal_halt:
    mov r7, #11
    swi #0
    b dhruva_swi_fatal_halt

/* i64 cred_op(u32 op, u32 a, u32 b): privileged callers (boot) run the
 * implementation directly; USR-mode tasks go through SWI #13. */
.global cred_op
cred_op:
    mrs r12, cpsr
    and r12, r12, #0x1F
    cmp r12, #0x10
    bne cred_op_impl
    push {r4, r7}
    mov r4, lr
    mov r7, #13
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* i64 gpio_bb_call(prog, nwords, flags, z): privileged callers run the
 * implementation directly; USR-mode tasks go through SWI #14. */
.global gpio_bb_call
gpio_bb_call:
    mrs r12, cpsr
    and r12, r12, #0x1F
    cmp r12, #0x10
    bne gpio_bb_impl
    push {r4, r7}
    mov r4, lr
    mov r7, #14
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

/* u32 task_spawn_usr(entry, kbytes, ubytes, prio): privileged callers run
 * the implementation directly; USR-mode tasks go through SWI #16. */
.global task_spawn_usr
task_spawn_usr:
    mrs r12, cpsr
    and r12, r12, #0x1F
    cmp r12, #0x10
    bne task_spawn_usr_impl
    push {r4, r7}
    mov r4, lr
    mov r7, #16
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.global dhruva_stack_cache_set
dhruva_stack_cache_set:
    push {r4, r7}
    mov r4, lr
    mov r7, #8
    swi #0
    mov lr, r4
    pop {r4, r7}
    bx lr

.section ".rodata"
swi_return_diag_msg:
    .asciz "SWI_RETURN: task_a resume_pc=0x"
.section ".text"

.section ".rodata"
swi_priv_msg1: .asciz "\nFATAL: SWI issued from a privileged mode (nested exception) -- r7(syscall)=0x"
swi_priv_msg2: .asciz " return_addr=0x"
swi_priv_msg3: .asciz " caller_cpsr=0x"
swi_priv_msg4: .asciz " current_task=0x"
swi_priv_msg5: .asciz "\n -- halting (watchdog armed)\n"
swi_priv_msg6: .asciz " sp_svc=0x"
swi_priv_msg7: .asciz "\n svc_stack[0..23]: "
swi_priv_msg8: .asciz "\n wrapper_caller(r4)=0x"
swi_priv_msg9: .asciz " r0-r3,r12="
swi_priv_msg10: .asciz "\n event ring (tag value pc/spsr time task), oldest first:"
srb_msg1: .asciz "\nFATAL: SWI returning to a privileged mode -- task=0x"
srb_msg2: .asciz " syscall=0x"
srb_msg3: .asciz " table_spsr=0x"
srb_msg4: .asciz " table_pc=0x"
srb_msg5: .asciz " (handler lr=0x"
rmb_msg1: .asciz "\nFATAL: corrupt resume -- task=0x"
rmb_msg2: .asciz " restoring cpsr=0x"
rmb_msg3: .asciz " at pc=0x"
rmb_msg4: .asciz " (frame builder tag=0x"
rmb_msg5: .asciz "; 51=sleep 4D=mutex-wait 1A=task-init F1=FIQ, other=IRQ) true_lr=0x"
rmb_msg6: .asciz "\n frame r0..r12,lr,pc: "

.section ".bss"
.align 2
swi_priv_regs: .space 24
.align 2
.global swi_last_num_table
/* a word per task slot. Was .space 64 (16 slots) after the 64-slot change:
 * task 19's supervisor calls wrote over sd_rca, the next symbol, and every
 * SD write then failed (CMD13 to the wrong card address). 2026-12-06.
 * build gate: test/asm_task_table_check.py */
swi_last_num_table: .space (CONFIG_MAX_TASKS * 4)
.size swi_last_num_table, (CONFIG_MAX_TASKS * 4)
