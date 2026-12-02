/* Dhruva Phase 0/2 boot code -- BCM2835 / Pi 1 Model B (ARM1176JZF-S, ARMv6).
 * QEMU's raspi1ap machine model loads this ELF directly via -kernel and
 * jumps to _start with SVC mode, interrupts masked, MMU/caches off --
 * the same state real BCM2835 firmware leaves the ARM core in after it
 * releases reset.
 *
 * ARMv6 has no `wfe`/`wfi` in the form later cores use, so the halt loop
 * below is a plain branch, not a low-power wait -- correctness first,
 * power-awareness is Phase 5's job, not boot code's.
 *
 * Phase 2 addition: give IRQ mode its own banked stack pointer before
 * anything else runs. ARM IRQ mode has separate banked r13(sp)/r14(lr)
 * from every other mode, so entering IRQ mode with sp_irq still zero
 * (its reset-time value) would corrupt memory at address 0 -- exactly
 * where the vector table lives -- the instant the first interrupt
 * arrives. Interrupts stay globally masked (the CPSR I-bit, untouched
 * here) until kernel_main explicitly unmasks them after the timer/
 * interrupt-controller setup in vani completes; this only prepares the
 * stack IRQ mode will use once that happens. */
/* REMOVED 2026-09-16: the ACT-LED BLINK_N diagnostic that used to live
 * here (blinks GPIO16 N times per checkpoint, raw GPIO writes + a
 * busy-wait, no UART needed) was explicitly TEMPORARY per its own
 * comment -- "removed once real hardware boot is confirmed working."
 * That happened 2026-09-13. It kept running on every boot since, and
 * turned out to be the ENTIRE root cause of the 5-10 minute real-
 * hardware boot delay this same investigation chased for days: its
 * busy-wait loop is a tight 2-instruction (`subs`/`bne`) sequence that
 * costs ~2-4 cycles per iteration when cached, but checkpoint 1 below
 * disables both I- and D-cache (a real, necessary fix, not something
 * to revert) -- from that point on, EVERY loop iteration re-fetches
 * those 2 instructions from SDRAM uncached. Measured directly via the
 * SNAP_TIMER checkpoints below on real hardware: ~50-65 CPU cycles per
 * iteration (not ~2-4), consistent within a tight band across all 6
 * checkpoints regardless of blink count -- the signature of a real,
 * fixed uncached-fetch cost, not noise. At up to 1.16 billion
 * iterations for the largest blink group (BLINK_N(6): 6*(80M+80M) +
 * 200M), that alone accounted for minutes of the delay, every boot,
 * for something that was only ever meant to be a temporary visual aid
 * before UART diagnostics existed. UART has been reliable since long
 * before this was noticed, and the SNAP_TIMER/BOOT DIAG mechanism
 * below is a strict upgrade over counting LED blinks by eye anyway --
 * removed rather than shrunk, since it no longer serves any purpose
 * the UART diagnostics don't already cover better. */
/* Round 2026-09-15 real-hardware timing investigation: the user reported
 * a real, reproducible 5-10 minute pause between the GPU's own "Starting
 * ARM" handoff and DharaFS/self-tests appearing on UART, with the SAME
 * LED checkpoint blink count repeating the whole time (i.e. not a reset
 * loop -- one checkpoint genuinely taking that long). A TIMER_CLO read
 * added at kernel_main's own first line already proved the pause is
 * entirely BEFORE kernel_main ever runs (TIMER_CLO read ~359s there vs.
 * the GPU's own ~2.7s "Starting ARM" timestamp, while everything AFTER
 * kernel_main -- SD init, DharaFS, the full self-test suite -- completes
 * in well under a minute), which points squarely at boot_entry's own
 * pre-kernel_main code below. This snapshots TIMER_CLO (BCM2835 System
 * Timer low 32 bits, free-running at 1MHz, independent of ARM core
 * state) at each of the existing 7 LED checkpoints PLUS boot_entry's own
 * very first instruction (checkpoint 0), so kernel_main can print all 8
 * once UART is up and pinpoint exactly which checkpoint transition eats
 * the time -- narrowing from "somewhere in ~250 lines of boot.S" to one
 * specific segment, the same evidence-first approach that found the
 * cache/MMU/vector-table bugs on 2026-09-12/13.
 *
 * Storage MUST be .data, not .bss: checkpoint 5 below zeroes .bss, which
 * would wipe any checkpoint values already stored there before that
 * point. Uses r2/r3 only -- verified free (not live) at every insertion
 * point: checkpoint 0 is the function's first instruction; checkpoints
 * 1/5/6 only have r0/r1 live at that point (cache-op garbage / bss-clear
 * loop vars, both already dead); checkpoints
 * 2/3/4 keep the saved CPSR in r0 and a scratch mode value in r1 across
 * the whole mode-switching block (see their own comments below) --
 * neither is r2 or r3, so this can't clobber them. */
.macro SNAP_TIMER slot
    ldr r2, =0x20003004         /* TIMER_CLO */
    ldr r3, [r2]
    ldr r2, =boot_checkpoint_\slot
    str r3, [r2]
.endm

/* TEMPORARY DIAGNOSTIC (2026-10-11, task #352 real-HW dress rehearsal):
 * stage0 reads the whole kernel payload, verifies its SHA-256, prints
 * "verified, jumping to 0x00200000", and calls entry() -- then
 * NOTHING. Zero bytes out of the UART afterward, reproduced twice at
 * the exact same point. This is the FIRST time this exact entry path
 * (a software jump from stage0's own C code, not a genuine GPU-
 * firmware hardware reset handoff) has ever run on real silicon --
 * every earlier real-HW boot (task #163) was a direct firmware load
 * at 0x8000, a fundamentally different handoff. The existing SNAP_
 * TIMER/BOOT DIAG checkpoint mechanism (below) is useless for this:
 * it stores into .data for kernel_main to print LATER, and if the
 * hang is anywhere in THIS prologue (before kernel_main ever runs),
 * nothing ever gets printed at all -- indistinguishable from "stage0
 * never even jumped." Using r10-r12 throughout (confirmed untouched
 * by every mode-switch/cache-op/bss-clear instruction in this whole
 * prologue, including the very first one below, where r0 is still the
 * live incoming slot/reason argument and must not be clobbered) so
 * this can be inserted at any point without interfering with anything
 * real. Same raw PL011 FR/DR register pokes stage0's own u_putc
 * already proved work on this exact board over this exact UART --
 * the GPIO ALT0 mux stage0 relied on is a peripheral register, not
 * cache/MMU state, so it's still correctly configured at this exact
 * moment regardless of what boot_entry's own prologue does next.
 * REMOVE once the real hang is found and fixed. */
.macro RAW_DIAG_PUTC char
    ldr r10, =0x20201018  /* UART0 FR */
    ldr r11, =0x20201000  /* UART0 DR */
diag_wait_\@:
    ldr r12, [r10]
    tst r12, #0x20        /* TXFF */
    bne diag_wait_\@
    mov r12, #\char
    str r12, [r11]
.endm

.section ".text.boot"
.global boot_entry

boot_entry:
    RAW_DIAG_PUTC 'A'   /* reached boot_entry's very first instruction */

    /* 2026-11-30: copy .data's initial image from its load address in the
     * flat kernel image (link.ld __data_load, right after .rodata) to its
     * run address -- before ANY .data store below (the slot index, the
     * SNAP_TIMER checkpoints). r0 (stage0's slot index) is preserved.
     * Then check the image arrived intact: a wrong .data is unpredictable,
     * so hang -- stage0's pre-jump watchdog resets into the other slot. */
    ldr r1, =__data_load
    ldr r2, =__data_start
    ldr r3, =__data_end
data_copy:
    cmp r2, r3
    bhs data_copy_done
    ldr r12, [r1], #4
    str r12, [r2], #4
    b data_copy
data_copy_done:
    ldr r1, =boot_data_magic
    ldr r1, [r1]
    ldr r2, =0xD47A1D0C
    cmp r1, r2
    beq data_ok
    RAW_DIAG_PUTC 'D'   /* .data image bad */
data_bad:
    b data_bad
data_ok:

    /* Task #308 Phase 5 (A/B kernel slots): stage-0 jumps here with
     * r0 = the slot index it just booted (0=A, 1=B) -- see
     * boot/stage0/stage0_main.c's own final jump. Stash it into .data
     * (same reasoning as the SNAP_TIMER checkpoints just below: .bss
     * gets zeroed at checkpoint 5, long before kernel_main could read
     * this) before anything else in boot_entry has a chance to
     * clobber r0 -- SNAP_TIMER itself only touches r2/r3, but the very
     * next real instructions after checkpoint 0 load r0 with the
     * current CPSR, so this must come first, not just "early". r1 is
     * free here (nothing live on entry per the architectural reset/
     * stage-0-handoff contract this function already relies on). */
    ldr r1, =_boot_slot_index
    str r0, [r1]

    /* 2026-10-25 follow-up (real-HW stage0-chain-load instant-crash
     * investigation): moved the SVC-mode-force + vector-table-copy
     * block (originally much further down, after RAW_DIAG_PUTC 'B'/
     * SNAP_TIMER 0) up to here -- immediately after the slot-index
     * stash, before anything else. This file's own 2026-09-13 comment
     * (preserved below, now describing a risk this reorder closes
     * further) already identified that a handoff via a plain branch
     * from a still-running context -- exactly what stage-0's own
     * entry()-call handoff is, task #308's whole premise -- cannot be
     * trusted to arrive with a clean vector table, and fixed the IRQ/
     * FIQ half of that risk (the CPSR mask bits). It did NOT close the
     * SYNCHRONOUS half: a data abort, prefetch abort, or undefined
     * instruction is not maskable by CPSR I/F at all, and until the
     * vector table copy below actually runs, ANY such exception
     * vectors through whatever table was already active -- for a
     * stage-0 handoff specifically, that is stage-0's OWN table
     * (boot/stage0/stage0_entry.S), whose synchronous-fault entries
     * all point at stage0_fault(), a bare `for(;;){}` with no watchdog
     * kick of its own. Live real-HW evidence motivating this: slot B
     * (stage-0 chain-load) printed "verified, jumping to 0x00200000"
     * then produced ZERO further bytes -- not even this function's own
     * very first RAW_DIAG_PUTC 'A', which already executes before this
     * point -- followed by a full hardware reset, reproduced
     * identically across multiple attempts with two different kernel
     * builds and a fresh re-upload+re-verify cycle (ruling out data
     * corruption and build-content as the cause). Slot A (direct
     * firmware load, not a stage-0 branch-handoff) never reproduced
     * this once, across many more boots. A synchronous exception
     * landing in stage-0's stale table during this exact window,
     * eventually caught by this project's own newly-widened stage-0
     * watchdog (which stage0_fault() never learned to kick) forcing a
     * full reset with nothing printed in between, is the only
     * mechanism found during this audit that fits every one of those
     * symptoms at once. Not yet proven with certainty (real hardware
     * access to add stage-0-side instrumentation would confirm it
     * conclusively), but minimizing this window is correct regardless
     * of whether it is THE cause or merely A cause -- every mature A/B
     * bootloader (Zephyr/MCUboot, Android's boot_control+AVB, the
     * U-Boot bootcount/bootlimit mechanism RAUC and Mender both build
     * on) either does a full hardware reset between "bootloader
     * decided" and "new image runs," or, where it instead branches
     * directly like stage-0 does here, re-establishes the new image's
     * own exception/fault handling before anything else -- never after
     * diagnostic work that could itself fault. This reorder makes
     * boot_entry match that same discipline: r0 stash (must stay
     * absolutely first, see its own comment above) is the only thing
     * that may run before the new image's own vector table is live. */
    mrs r0, cpsr
    bic r0, r0, #0x1F      /* clear mode bits */
    orr r0, r0, #0xD3      /* SVC mode (0x13) | I mask (0x80) | F mask (0x40) */
    msr cpsr_c, r0

    ldr r0, =_start
    mov r1, #0
    ldmia r0!, {r2, r3, r4, r5, r6, r7, r8, r9}
    stmia r1!, {r2, r3, r4, r5, r6, r7, r8, r9}
    ldmia r0!, {r2, r3, r4, r5, r6, r7, r8, r9}
    stmia r1!, {r2, r3, r4, r5, r6, r7, r8, r9}
    RAW_DIAG_PUTC 'C'   /* vector table copied -- this image's own
                          * synchronous-fault handling is live from here
                          * on, regardless of how boot_entry was reached */

    RAW_DIAG_PUTC 'B'   /* r0 stashed */

    SNAP_TIMER 0    /* checkpoint 0: boot_entry's own first instruction --
                     * a small value here (close to the GPU's own
                     * "Starting ARM" timestamp) rules out the GPU/ARM
                     * handoff itself as the source of the delay. */

    /* FOUND 2026-09-13, comparing against Linux's own arch/arm/kernel/
     * head.S (ENTRY(stext)) after the vector-table fix above still did
     * not produce a working real-hardware boot -- the user's own
     * suggestion to check other proven GitHub Pi 1 sources, not just
     * dwelch67's minimal examples, is what surfaced this. Linux's own
     * ARM entry point does NOT trust the CPU is in SVC mode with
     * interrupts masked when the kernel starts -- its very first real
     * action (after an optional Hyp-mode check, irrelevant here: this
     * ARM1176 core predates Hyp mode entirely) is `safe_svcmode_
     * maskall`: force SVC mode, mask IRQ AND FIQ, unconditionally,
     * before anything else runs. The comment on that macro in
     * arch/arm/include/asm/assembler.h is explicit that this exists
     * because various real bootloaders/firmware do NOT reliably hand
     * off in that state -- this is not theoretical caution, it is a
     * real, extensively-hit class of bug across the whole ARM Linux
     * ecosystem, encoded directly into the kernel's own entry point
     * for exactly that reason.
     *
     * This project's own boot_entry has NEVER done this -- it assumes
     * SVC mode + masked interrupts as a given (true of the ARM
     * architectural reset state, and true of QEMU's own `-kernel`
     * boot by construction, but NOT verified against whatever real
     * GPU firmware's own handoff actually does). If firmware hands off
     * via anything other than a genuine CPU reset -- a plain branch
     * from firmware's own still-running context, which may have
     * interrupts enabled for its own purposes -- an IRQ or FIQ could
     * fire at literally the first instruction of this function, before
     * the vector table below is even copied, jumping to whatever
     * garbage already occupies address 0x00000000/0x18/0x1C at that
     * exact moment. This exact class of bug is invisible under QEMU
     * by construction (its own `-kernel` loader always starts from a
     * clean, fully-masked SVC-mode state), matching every other real-
     * hardware-only bug found this investigation.
     *
     * 2026-10-25 follow-up: the actual SVC-mode-force + vector-table-
     * copy code this comment originally introduced here now runs much
     * earlier -- immediately after the slot-index stash, before
     * RAW_DIAG_PUTC 'B'/SNAP_TIMER 0 above -- see that code's own
     * comment for why (closing the same class of risk this comment
     * already identified, just for a stage-0 branch-handoff rather
     * than only firmware's own). Left this comment here, where the
     * original investigation happened, rather than deleting it.
     *
     * Fixed the same way Linux's own macro does for a pre-Hyp-mode
     * core (its own "#else" branch, since ARM1176 has no Hyp mode to
     * check for): read CPSR, force mode=SVC and set both I and F mask
     * bits, unconditionally, as literally the first instructions this
     * function executes -- before even the vector-table copy, since
     * that copy itself must not be interruptible either. */

    /* Task #163 (first real-hardware boot, 2026-09-12): force a known-
     * clean cache/MMU/TLB/branch-predictor state before ANYTHING else
     * runs, including before the stack pointer is even set up below.
     *
     * This file's own header comment above claims real BCM2835
     * firmware hands off in "the same state" QEMU's raspi1ap model
     * does -- MMU/caches off. That is the standard, widely-assumed
     * convention, but "assumed" is exactly the word: every line in
     * this entire project has only ever executed under QEMU until
     * this task, which starts the emulated core from a genuinely
     * clean slate every single run by construction, and so could
     * never have caught a handoff-state mismatch even if one existed.
     * Every serious bare-metal ARM1176/ARMv6 bring-up guide treats
     * "don't trust the handoff state, force it clean yourself" as
     * mandatory boilerplate for exactly this reason -- real GPU
     * firmware's own ARM-core-touching code (voltage/clock setup,
     * security checks) is undocumented and can plausibly leave
     * caches/MMU/TLB/branch-predictor populated with stale entries
     * from ITS OWN execution, at physical addresses this kernel is
     * about to reuse for its own code and data.
     *
     * A stale I-cache entry at this kernel's own load address
     * (0x8000) would silently fetch WRONG instructions with no fault,
     * no diagnostic, and no way to ever reach uart_init() to report
     * anything -- indistinguishable from a hang. This is the leading
     * suspect for exactly that symptom on first real boot: the GPU's
     * own firmware demonstrably DOES read this kernel off the SD card
     * correctly (confirmed live via the ACT LED's own real SD-access
     * blink pattern), yet zero UART output was ever observed across
     * multiple verified-good adapters and multiple careful, freshly-
     * timed capture attempts -- a clean hang before uart_init() ever
     * runs fits that evidence exactly, and this exact class of bug is
     * invisible under QEMU by construction, never something this
     * project's own testing history could have exercised before now.
     *
     * r0 is free to clobber here (nothing meaningful in it yet). */
    mrc p15, 0, r0, c1, c0, 0   /* read SCTLR */
    bic r0, r0, #0x1000         /* clear I (icache enable) -- not
                                 * encodable as one immediate together
                                 * with the M/A/C bits below (ARM's
                                 * 8-bit-rotated immediate encoding
                                 * can't express both groups at once),
                                 * hence two bic instructions */
    bic r0, r0, #0x7            /* clear M (MMU), A (alignment fault
                                 * checking), C (dcache enable) */
    mcr p15, 0, r0, c1, c0, 0   /* write SCTLR back */
    mov r0, #0
    mcr p15, 0, r0, c7, c7, 0   /* invalidate I+D cache (ARMv6's
                                 * combined "Invalidate Both Caches") */
    mcr p15, 0, r0, c8, c7, 0   /* invalidate unified TLB */
    mcr p15, 0, r0, c7, c5, 6   /* invalidate branch predictor array */
    mcr p15, 0, r0, c7, c10, 4  /* data synchronization barrier */
    mcr p15, 0, r0, c7, c5, 4   /* flush prefetch buffer (ARMv6's own
                                 * instruction-barrier equivalent --
                                 * ARMv6 has no dedicated `isb`) */

    SNAP_TIMER 1   /* checkpoint 1: cache/MMU/TLB invalidation done */
    RAW_DIAG_PUTC 'D'   /* cache/MMU/TLB invalidated, SVC sp not yet set */

    ldr sp, =_stack_top

    mrs r0, cpsr
    bic r1, r0, #0x1F
    orr r1, r1, #0x12      /* IRQ mode */
    msr cpsr_c, r1
    ldr sp, =_irq_stack_top

    /* checkpoint 2 (round 2026-09-13, real-hardware investigation):
     * IRQ mode entered, sp_irq set. Split out from the old single
     * "mode-switching / stack setup done" checkpoint after the user
     * reported a live LED pattern (one short blink, then stuck ON for
     * ~2s, back when this was still LED-based) matching checkpoint 1
     * completing but something failing before the old checkpoint 2
     * ever fired -- narrowing down WHICH of the three mode switches
     * below was actually the problem, rather than guessing. */
    SNAP_TIMER 2

    /* Task #246 (RTOS true-compliance pass, 2026-09-18): FIQ mode --
     * same reasoning as IRQ above (entering with sp_fiq at its
     * reset-time garbage value is only harmless as long as nothing
     * ever takes an FIQ, true up to this round -- the FIQ vector
     * pointed at a crash handler). The timer tick is now routed to
     * FIQ (kernel/arch/armv6/fiq_entry.S), BCM2835's one real interrupt-priority
     * mechanism, giving it genuine hardware precedence over IRQ-level
     * work (UART RX) instead of both sharing one flat, non-prioritized
     * dispatch. Deliberately NOT given its own numbered SNAP_TIMER
     * checkpoint -- checkpoints 0-6 are consumed downstream (kernel_
     * main.vani's own boot_diag_get_checkpoint_N accessors); renumbering
     * them for one more mode-switch step is unnecessary churn this
     * change doesn't need. */
    bic r1, r0, #0x1F
    orr r1, r1, #0x11      /* FIQ mode */
    msr cpsr_c, r1
    ldr sp, =_fiq_stack_top

    bic r1, r0, #0x1F
    orr r1, r1, #0x17      /* Round 38: Abort mode -- same reasoning as
                             * IRQ above: entering Abort mode with sp_abt
                             * still at its reset-time value (likely 0,
                             * corrupting the vector table the instant a
                             * Data/Prefetch Abort fires) was harmless
                             * only because nothing before this round
                             * ever gave the CPU a reason to actually
                             * take one. This round's MMU work makes
                             * permission faults a real, expected event. */
    msr cpsr_c, r1
    ldr sp, =_abort_stack_top

    /* checkpoint 3 (round 2026-09-13): Abort mode entered, sp_abt set.
     * See checkpoint 2's own comment above. */
    SNAP_TIMER 3

    bic r1, r0, #0x1F
    orr r1, r1, #0x13      /* back to SVC mode */
    msr cpsr_c, r1
    ldr sp, =_stack_top    /* restore SVC's own sp (clobbered above) */

    /* checkpoint 4 (was checkpoint 2 before the 2026-09-13 split
     * above): back in SVC mode, sp restored -- mode-switching / stack
     * setup fully done */
    SNAP_TIMER 4

    /* QEMU's ELF loader does not clear .bss -- do it ourselves before
     * any vani code (which may rely on zero-initialized statics) runs. */
    ldr r0, =__bss_start
    ldr r1, =__bss_end
    mov r2, #0
clear_bss:
    cmp r0, r1
    bge clear_bss_done
    str r2, [r0]
    add r0, r0, #4
    b clear_bss
clear_bss_done:

    SNAP_TIMER 5   /* checkpoint 5 (was 3): .bss clear done */
    RAW_DIAG_PUTC 'E'   /* .bss cleared */

    /* Round 38: page table lives in .bss (mmu_init.S), so it must be
     * built AFTER clear_bss above, not before -- otherwise the zero
     * fill would wipe out every descriptor mmu_init just wrote. */
    bl mmu_init

    SNAP_TIMER 6   /* checkpoint 6 (was 4): mmu_init returned */
    RAW_DIAG_PUTC 'F'   /* mmu_init returned, about to call kernel_main */

    bl kernel_main

hang:
    /* kernel_main returned -- should never happen (it runs forever),
     * a sentinel if it somehow does. */
    b hang

/* Storage for the SNAP_TIMER checkpoints above. Deliberately .data, not
 * .bss -- see SNAP_TIMER's own comment: checkpoint 5 zeroes .bss, which
 * would wipe these if they lived there. link.ld places .data right
 * before __bss_start, so this is unaffected by that clear regardless of
 * which checkpoint fires first. */
.section ".data"
.align 4
.global boot_checkpoint_0
.global boot_checkpoint_1
.global boot_checkpoint_2
.global boot_checkpoint_3
.global boot_checkpoint_4
.global boot_checkpoint_5
.global boot_checkpoint_6
.global _boot_slot_index
boot_checkpoint_0: .word 0
boot_checkpoint_1: .word 0
boot_checkpoint_2: .word 0
boot_checkpoint_3: .word 0
boot_checkpoint_4: .word 0
boot_checkpoint_5: .word 0
boot_checkpoint_6: .word 0
/* Task #308 Phase 5: slot index stage-0 handed off in r0, stashed by
 * boot_entry's very first instructions above. 0 when this kernel was
 * loaded directly (QEMU -kernel, or any pre-stage0 card) rather than
 * chain-loaded -- kernel_slot_mark_boot_good() treats that as "slot A"
 * the same as a genuine stage-0 handoff would for an untouched card. */
_boot_slot_index: .word 0
.global boot_data_magic
boot_data_magic: .word 0xD47A1D0C   /* checked by boot_entry after the .data copy */

/* Getters for kernel_main.vani, matching usb_wifi_state.S's own
 * established extern-fn pattern exactly: return value in r0, r1=0 (no
 * error code needed here, but kept for calling-convention consistency
 * with every other extern fn this project calls from vani). */
.section ".text.boot_diag"
.global boot_diag_get_checkpoint_0
.global boot_diag_get_checkpoint_1
.global boot_diag_get_checkpoint_2
.global boot_diag_get_checkpoint_3
.global boot_diag_get_checkpoint_4
.global boot_diag_get_checkpoint_5
.global boot_diag_get_checkpoint_6
.global boot_diag_get_boot_slot_index
.global boot_diag_get_boot_reset_reason

/* Task #308 follow-up ("I need unattended debugging"/"reset reason"):
 * stage0 now packs TWO values into the r0 it hands off -- the slot
 * index in the low byte (unchanged meaning/callers from before), the
 * reset reason in the next byte up (see stage0_main.c's own final-
 * jump comment for the exact packing). Masking here, rather than
 * changing what _boot_slot_index itself stores, keeps every existing
 * caller of this getter (kernel_slot_mark_boot_good, in particular)
 * correct with no changes on their side. */
boot_diag_get_boot_slot_index:
    ldr r0, =_boot_slot_index
    ldr r0, [r0]
    and r0, r0, #0xFF
    mov r1, #0
    bx lr

boot_diag_get_boot_reset_reason:
    ldr r0, =_boot_slot_index
    ldr r0, [r0]
    mov r0, r0, lsr #8
    and r0, r0, #0xFF
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_0:
    ldr r0, =boot_checkpoint_0
    ldr r0, [r0]
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_1:
    ldr r0, =boot_checkpoint_1
    ldr r0, [r0]
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_2:
    ldr r0, =boot_checkpoint_2
    ldr r0, [r0]
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_3:
    ldr r0, =boot_checkpoint_3
    ldr r0, [r0]
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_4:
    ldr r0, =boot_checkpoint_4
    ldr r0, [r0]
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_5:
    ldr r0, =boot_checkpoint_5
    ldr r0, [r0]
    mov r1, #0
    bx lr

boot_diag_get_checkpoint_6:
    ldr r0, =boot_checkpoint_6
    ldr r0, [r0]
    mov r1, #0
    bx lr
