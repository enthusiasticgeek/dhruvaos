/* Dhruva Phase 3 -- tiny persistent SD-card state (ARM32).
 *
 * vani has no top-level global/static variables by design (see
 * kernel_main.vani's own header) -- kernel_main.vani's sdhost_init()
 * runs exactly once, but the RCA it publishes and the card's
 * addressing mode (SDSC/byte-addressed vs SDHC/block-addressed, from
 * the OCR's CCS bit) need to reach every later block read/write call,
 * including from a future GC/compaction task's own function body
 * (task #5) -- a separate entry point kernel_main's local variables
 * can't reach. Exactly the same shape of problem context_switch.S's
 * sp_table/current_task already solve for scheduler state, so this
 * follows the same small-.bss-plus-extern-accessor pattern rather
 * than inventing a second way to persist state across a vani call
 * boundary.
 */

.section ".bss"
.align 4
sd_rca:
    .word 0        /* published by CMD3, needed by every addressed
                     * command (CMD9/CMD7/CMD17/CMD24) from here on */
sd_is_sdhc:
    .word 0        /* 0 = SDSC (byte-addressed), 1 = SDHC/SDXC
                     * (block-addressed) -- from the OCR's CCS bit,
                     * valid only once ACMD41 reports busy=0 (ready) */
sd_is_4bit:
    .word 0        /* 30th SD round (2026-09-25): 1 once ACMD6 (SET_
                     * BUS_WIDTH, arg=2) has been confirmed accepted --
                     * gates whether SDHCFG_WIDE_EXT_BUS gets set on the
                     * read/write paths. See kernel_main.vani's own
                     * sdhost_init_at_speed comment for the full "why"
                     * (this board's own DT declares bus-width=4, real
                     * U-Boot auto-negotiates it, this driver never had). */
sd_drain_forced_fallback_count:
    .word 0        /* 42nd SD round, 4th follow-up (2026-09-27): set by
                     * sdhost_drain_fifo_to_buffer_impl's own r8 (see
                     * that function's own comment) right before every
                     * return. Deliberately NOT threaded back through
                     * the function's own i64 return value -- r0:r1 is
                     * the AAPCS 64-bit return-value pair for an i64
                     * result, so stuffing a diagnostic count into r1
                     * would silently corrupt every successful (0)
                     * return into a large nonzero 64-bit value the
                     * caller's own `== 0` checks would never match again.
                     * This file's own established small-.bss-plus-
                     * extern-accessor pattern (sd_rca/sd_is_sdhc/
                     * sd_is_4bit above) sidesteps that risk entirely. */

.section ".text"

/* Every function below that uses r4 or r5 as scratch now saves and
 * restores it (push/pop) -- not defensive filler, a fix for a real
 * bug: r4-r11 are callee-saved under AAPCS, and vani's generated
 * caller code keeps genuinely live values in them across calls on the
 * strength of that guarantee (confirmed directly in kernel_main's own
 * disassembly, which holds buffer pointers and later start_
 * multitasking's own arguments in r4-r9 across this exact block of
 * calls). Clobbering r4/r5 here without saving them doesn't corrupt
 * anything the compiler can see -- it corrupts values the compiler
 * has every right to assume survive untouched, which is a fundamentally
 * different, much harder to see class of bug than a wrong local
 * computation: the visible failure lands wherever that clobbered
 * register's value next gets used, often far away in unrelated code.
 * Here specifically, that meant a second consecutive SD read/write
 * cycle would run and report success individually, exactly as
 * expected, and the actual damage -- corrupted task-stack-pointer
 * arguments reaching start_multitasking -- wouldn't surface as a
 * crash until real preemption began running task code against those
 * bad pointers, well after the SD code had already finished and moved
 * on. Confirmed via `qemu-system-arm -d int,cpu_reset`: zero real
 * reset events logged despite the visible reboot, meaning this was
 * PC jumping back to _start from corrupted state, the same signature
 * boot/irq_entry.S's unrelated Phase 2 bug had -- and via bisection
 * showing one SD read/write cycle was always safe while a second one,
 * regardless of which block number either touched, reliably wasn't.
 *
 * Every function below is declared in kernel_main.vani as returning
 * `i64` -- a genuine 64-bit AAPCS return value, back in r0:r1 (low:
 * high), not just r0. Explicitly zeroing r1 before every `bx lr` here
 * is not defensive-programming filler: leaving it unset (whatever a
 * function happened to last use r1 for) is a real, reproducible bug
 * class, not just a theoretical ABI nicety -- see test_compare_buffers
 * below for the instance that actually manifested, corrupting a
 * caller's own multi-term boolean logic despite the caller's own code
 * and vani's compiler both being entirely correct. */
/* BUG found 38th SD round follow-up (2026-09-27), real-HW evidence:
 * sd_state_set(rca: i64, is_sdhc: i64) -- TWO i64 parameters means
 * AAPCS's 64-bit register-pair rule applies to BOTH, not just the
 * first: rca occupies r0:r1, so is_sdhc actually arrives in r2:r3,
 * not r1 as this function originally assumed. The original code read
 * r1 (rca's own unused, always-zero high word, since RCA fits in 32
 * bits) instead of r2 (is_sdhc's real value) -- silently storing 0
 * into sd_is_sdhc regardless of what was actually passed in, on
 * EVERY call, since this function was first written. This is the
 * IDENTICAL bug class already found and fixed once in this project
 * (boot/netif_state.S's own netif_set_slot_len, see that function's
 * own comment) -- that fix's own scope was per-file, so this second,
 * independent instance in a different file was never audited or
 * caught until a real-HW trace directly observed sd_is_sdhc reading
 * back 0 immediately after being set to 1 (picocom_20260927_084408.
 * log), which is impossible to explain from this function's own
 * source without exactly this register-pairing mistake. Confirmed by
 * an exhaustive sweep of every extern "C" fn in kernel_main.vani for
 * a second i64 parameter anywhere in the list -- these two functions
 * are the ONLY two in the entire codebase with this shape.
 *
 * Real consequence: sdhost_card_addr (kernel_main.vani) branches on
 * sd_state_get_is_sdhc() to choose SDHC block-addressing vs SDSC
 * byte-addressing for every single SD read/write CMD17/CMD24 argument
 * -- with is_sdhc silently always reading back 0, EVERY write/read on
 * an actual SDHC card (this card included, is_sdhc=1 confirmed from
 * the OCR's own CCS bit) has been sending byte-multiplied (block_num*
 * 512) arguments to a card that requires the raw block number,
 * addressing a wildly wrong location every time -- a very plausible
 * root cause for this project's whole multi-round CRC16/write-failure
 * saga, not just the 37th round's own specific finding. r12 (IP) used
 * as the address scratch register, matching netif_set_slot_len's own
 * convention, specifically so as not to further confuse which
 * register holds which argument while reading this fix. */
.global sd_state_set
sd_state_set:
    ldr r12, =sd_rca
    str r0, [r12]
    ldr r12, =sd_is_sdhc
    str r2, [r12]
    mov r0, #0
    mov r1, #0
    bx lr

.global sd_state_get_rca
sd_state_get_rca:
    ldr r0, =sd_rca
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global sd_state_get_is_sdhc
sd_state_get_is_sdhc:
    ldr r0, =sd_is_sdhc
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global sd_state_get_drain_forced_fallback_count
sd_state_get_drain_forced_fallback_count:
    ldr r0, =sd_drain_forced_fallback_count
    ldr r0, [r0]
    mov r1, #0
    bx lr

.global sd_state_set_is_4bit
sd_state_set_is_4bit:
    ldr r1, =sd_is_4bit
    str r0, [r1]
    mov r0, #0
    mov r1, #0
    bx lr

.global sd_state_get_is_4bit
sd_state_get_is_4bit:
    ldr r0, =sd_is_4bit
    ldr r0, [r0]
    mov r1, #0
    bx lr

/* void sdhost_drain_fifo_to_buffer(mut ref i64 buf, i64 word_count)
 * void sdhost_fill_fifo_from_buffer(mut ref i64 buf, i64 word_count)
 *
 * The one piece of Phase 3's SD driver vani genuinely can't express:
 * transferring raw 32-bit words between the SDDATA FIFO register and
 * an arbitrary caller-supplied buffer address. vani's mmio_read_u32/
 * mmio_write_u32 builtins take a literal i64 address, not a `mut ref
 * i64` handle -- there is no vani-level operation that turns a
 * reference into a plain integer address to feed them (by design,
 * same reasoning as every other raw-pointer gap this project has hit:
 * a first-class reference degrading to a bare address would break the
 * ownership model). So, same as context_switch.S's stack-frame
 * plumbing, this one small raw-memory loop lives in hand-written
 * assembly; the actual SD command/protocol logic (which only ever
 * needs plain scalar values) stays in kernel_main.vani, calling these
 * only for the FIFO-to-RAM leg of a transfer.
 *
 * word_count arrives in r2, NOT r1: this project's own established
 * AAPCS gotcha (see context_switch.S/task_sleep_ticks) is that a
 * 64-bit i64 argument needs an even-aligned register pair, and a
 * preceding `mut ref i64` (1 register, r0) leaves the next slot at
 * the ODD position r1 -- so the real ABI pads r1 and places word_count
 * at r2:r3 instead. Confirmed directly from the compiled callsite
 * disassembly (`mov r2, #128; mov r3, #0; bl ...`) after this exact
 * bug produced a genuinely erratic symptom: reading stale, unrelated
 * garbage out of r1 as the loop count -- sometimes small enough to
 * merely transfer the wrong number of words (silently, since QEMU's
 * SD emulation doesn't fail loudly on a short transfer), sometimes
 * large enough to spin for what looks exactly like an infinite hang.
 * Both symptoms, and their apparent sensitivity to unrelated code
 * changes elsewhere (different register allocation nearby just
 * happened to leave different garbage in r1), pointed at a genuine
 * calling-convention bug here rather than an SD-protocol one, once
 * actually checked against the disassembly instead of guessed at from
 * symptoms alone. */
/* TASK #163 FOLLOW-UP (2026-09-14), SUPERSEDED (30th SD round,
 * 2026-09-25): this loop originally polled SDEDM's FIFO-word-count
 * field once per WORD (reading the instant fill>=1), a deliberate
 * "correctness first" choice over matching Linux/U-Boot's own
 * per-burst polling -- reasonable-looking at the time, but never
 * actually exercised with a short transfer until this same round's
 * SCR read (ACMD51, 2 words) came back with a "shift register"
 * corruption pattern: byte[1]=0x00, which a real card's SCR can never
 * report (not even claiming mandatory 1-bit support). Re-reading
 * U-Boot's own real bcm2835_transfer_block_pio(is_read=true)
 * (drivers/mmc/bcm2835_sdhost.c) -- the function this driver's WRITE
 * path already had its own burst-read counterpart ported from
 * (25th-28th round) -- found the read side was NEVER actually
 * compared: `words = edm_fifo_fill(edm)`, gated on `words >=
 * min(SDDATA_FIFO_PIO_BURST(8), copy_words)` BEFORE reading anything,
 * then reads that many words back-to-back with ZERO intervening
 * polls. Reading the instant fill>=1 (this function's old behavior)
 * can grab a word from the FIFO before a word AFTER it in the same
 * burst has actually finished settling -- invisible for a 128-word
 * block read (task #217) where the FIFO's own refill cadence usually
 * makes "fill>=1" and "fill>=8" coincide anyway, glaringly visible
 * for a genuinely short 2-word transfer. Rewritten to match U-Boot's
 * own real gate and burst read exactly -- same structure as this
 * file's own sdhost_fill_fifo_from_buffer_impl (the write-side burst
 * fix), mirrored for reads. Bounded retry count (100000) on the gate
 * itself now, not per-word -- same "a wedged card can never hang the
 * caller forever" contract, applied once per burst instead of once
 * per word.
 *
 * 30th SD round follow-up (2026-09-25): masked via the exact same
 * syscall-trampoline treatment sdhost_fill_fifo_from_buffer_impl
 * already has (syscall #5, 21st round) -- real Linux's own upstream
 * bcm2835-sdhost.c (drivers/mmc/host/bcm2835-sdhost.c, fetched fresh,
 * a genuinely more authoritative source than U-Boot's own port of it)
 * wraps BOTH bcm2835_sdhost_read_block_pio and _write_block_pio in
 * local_irq_save/restore for their entire duration -- this driver's
 * write side already got that treatment, the read side never had, and
 * now matters more than before: this same round's burst-gate fix
 * (above) makes correctness depend on genuinely uninterrupted back-
 * to-back SDDATA reads within a burst, which an unmasked timer tick
 * landing mid-burst could violate. Renamed to _impl (real logic),
 * kernel_main.vani's own call site is untouched -- the plain name now
 * belongs to swi_entry.S's own new syscall #6 trampoline, same
 * migration shape as syscall #5. Retry cap dropped 100000 -> 1000,
 * matching _impl's own masked-loop-specific cap exactly (round 22's
 * WCET fix already established 1000 as the correct value for a masked
 * burst-gate poll -- reusing the shared 100000 here would reintroduce
 * the exact worst-case-masked-duration problem that round fixed). */
/* 42nd SD round (2026-09-27): folded CMD17 (READ_SINGLE_BLOCK) issuance
 * directly into this function, immediately before the mask+drain, to
 * close a real unmasked window this project's own disassembly-level
 * audit found: previously the caller issued CMD17 via the plain
 * (unmasked, USR-mode, preemptible) sdhost_cmd, THEN separately called
 * this SWI-trampolined function, which only started masking interrupts
 * AFTER its own trap dispatch overhead. Per the SD protocol, the card
 * begins streaming block data onto the DAT lines almost immediately
 * once the command's own R1 response lands (NEW_FLAG clearing) -- if
 * a timer tick or any other interrupt preempted the task anywhere in
 * that old gap (post-NEW_FLAG-clear, pre-cpsid), the FIFO could silently
 * overflow before this function's own masked drain loop ever ran a
 * single iteration. The 16-word FIFO's own real-time margin against
 * that is a straight function of bus width -- 4x tighter in 4-bit mode
 * than 1-bit, for the same clock -- which would explain exactly why
 * this project's own 1-bit-mode boots were reliable and 4-bit-mode
 * ones aren't: real U-Boot is single-threaded bare-metal bootloader
 * code with no scheduler and no competing interrupts at all during its
 * own SD access, so this exact gap can never matter for it regardless
 * of bus width, while DhruvaOS is a genuine preemptive RTOS. Signature
 * changed: buf/cmd_and_flags/arg (word_count is always 128 -- one
 * block -- at every real call site, so it's hardcoded below rather
 * than threaded through as a parameter no caller ever varies). New
 * return codes 2 (command NEW_FLAG poll timed out) and 3 (command
 * FAIL_FLAG set) added for the command phase, on top of the existing
 * 0 (success) / 1 (FIFO/FSM error mid-burst, round 41) already
 * returned by the unchanged drain logic below. The command-issue-and-
 * poll phase itself stays UNMASKED and keeps the same 1,000,000-
 * iteration cap sdhost_cmd already used -- masking that too would blow
 * this project's own already-measured WCET/schedulability budgets
 * (task #285) for no benefit, since the card hasn't started sending
 * data yet during the command-response phase; only the handoff from
 * "command done" to "FIFO service begins" needed to become gapless,
 * and it now is -- cpsid is the literal next instruction after the
 * FAIL_FLAG check passes, no function-call boundary in between. */
.global sdhost_drain_fifo_to_buffer_impl
sdhost_drain_fifo_to_buffer_impl:
    push {r4, r5, r6, r7, r8}  /* r4-r8 callee-saved (AAPCS) -- r8 added
                               * this round for the forced-fallback
                               * counter below; see the file-level note
                               * below on why r4-r7 aren't optional here */
    mov r4, r0                /* r4 = buf, preserved across the command
                               * phase below (r0-r3 are otherwise free
                               * scratch until the drain loop needs them) */
    mov r5, r1                /* r5 = cmd_and_flags */
    mov r6, r2                /* r6 = arg (CMD17's own argument, the
                               * already-computed card address) */
    /* 2026-11-29 multi-block (CMD18) support, as the write side:
     *   cmd_and_flags bit 31     = DATA-ONLY: command already issued,
     *                              just drain the next 128 words;
     *   cmd_and_flags bits 16-30 = block count for SDHBLC (0 means 1). */
    tst r5, #0x80000000
    bne sdhost_drain_data_only

    /* 42nd SD round, 5th follow-up (2026-09-27): per explicit user
     * direction to bundle every remaining identified gap into this
     * same round rather than testing them one at a time, adding the
     * two checks real U-Boot's own bcm2835_send_cmd/bcm2835_send_
     * command run before ANYTHING else -- both already present in the
     * diagnostic C port (boot/rpi1/uboot_sdhost_read.c's own checks 6
     * and its own "bcm2835_read_wait_sdcmd" comment) but never ported
     * into this production path until now. FSM-idle check first: the
     * controller's FSM must already be IDENTMODE/DATAMODE before a new
     * command is issued at all (STOP_TRANSMISSION's own real-U-Boot
     * exception doesn't apply -- CMD17/CMD24 are the only commands
     * that ever reach this function). */
    ldr r0, =0x20202034        /* SDEDM */
    ldr r1, [r0]
    and r1, r1, #0xF
    cmp r1, #0                  /* SDEDM_FSM_IDENTMODE */
    cmpne r1, #1                 /* SDEDM_FSM_DATAMODE */
    moveq r0, #0
    movne r0, #5                /* FSM not idle before command issued */
    bne sdhost_drain_cmd_exit

    /* bcm2835_read_wait_sdcmd -- wait for whatever the PREVIOUS command
     * was doing to genuinely finish before this one starts. In
     * practice this should already be true by the time this function
     * runs (the caller's own prior CMD16 already waited for its own
     * NEW_FLAG to clear) -- included anyway for exact fidelity to the
     * reference sequence rather than relying on that always holding. */
    ldr r0, =0x20202000         /* SDCMD */
    ldr r2, =1000000
sdhost_drain_prev_cmd_wait:
    ldr r1, [r0]
    tst r1, #0x8000
    beq sdhost_drain_prev_cmd_wait_done
    subs r2, r2, #1
    bne sdhost_drain_prev_cmd_wait
    mov r0, #6                  /* previous command's NEW_FLAG never
                               * cleared -- this function couldn't even
                               * start its own command */
    b sdhost_drain_cmd_exit
sdhost_drain_prev_cmd_wait_done:

    /* Command-issue phase, UNMASKED -- mirrors sdhost_cmd's own real
     * logic (kernel_main.vani) exactly: pre-clear any latched SDHSTS
     * error bits, SDHBCT/SDHBLC (bcm2835_prepare_data), SDARG, then
     * SDCMD|NEW_FLAG, poll for NEW_FLAG to clear. SDHBCT/SDHBLC moved
     * here this round (previously written by the caller, well before
     * this function's own SDHSTS-clear step -- a real, confirmed
     * divergence from real U-Boot's own sequencing, though shared
     * identically by the write side too and so not itself the read/
     * write differentiator; fixed anyway per "bundle every identified
     * gap" rather than leaving a known-real divergence in place).
     * Deliberately duplicated rather than calling sdhost_cmd itself --
     * this is raw asm with no AAPCS call boundary to cross, keeping
     * every instruction between "command done" and "cpsid" inline and
     * inspectable. */
    ldr r0, =0x20202020        /* SDHSTS */
    ldr r1, [r0]
    ands r2, r1, #0xF8         /* SDHSTS_ERROR_MASK */
    strne r1, [r0]

    ldr r0, =0x2020203C        /* SDHBCT */
    mov r1, #512
    str r1, [r0]
    ldr r0, =0x20202050        /* SDHBLC */
    mov r1, r5, lsr #16        /* block count (bit 31 clear here) */
    cmp r1, #0
    moveq r1, #1
    str r1, [r0]

    ldr r0, =0x20202004        /* SDARG */
    str r6, [r0]
    ldr r0, =0x20202000        /* SDCMD */
    mov r1, r5, lsl #16        /* SDCMD takes the low 16 bits only */
    mov r1, r1, lsr #16
    orr r1, r1, #0x8000        /* cmd_and_flags | NEW_FLAG */
    str r1, [r0]

    ldr r2, =1000000           /* same bound as sdhost_cmd's own poll cap */
sdhost_drain_cmd_poll:
    ldr r1, [r0]
    tst r1, #0x8000
    beq sdhost_drain_cmd_poll_done
    subs r2, r2, #1
    bne sdhost_drain_cmd_poll
    mov r0, #2                 /* command NEW_FLAG poll timed out */
    b sdhost_drain_cmd_exit
sdhost_drain_cmd_poll_done:
    tst r1, #0x4000            /* FAIL_FLAG */
    moveq r0, #0
    movne r0, #3               /* command FAIL_FLAG set */
    bne sdhost_drain_cmd_exit

    /* Pre-PIO SDHSTS check (real U-Boot's own bcm2835_transmit leading
     * check, round 41's "check 7") -- folded in here, right before the
     * mask, instead of a separate post-return check the caller used to
     * do: with the command-issue-to-drain gap now closed, doing this
     * check any later would just be reading the same register one
     * function-call-boundary further away for no benefit. */
    ldr r0, =0x20202020         /* SDHSTS */
    ldr r1, [r0]
    tst r1, #0xF8               /* SDHSTS_ERROR_MASK */
    moveq r0, #0
    movne r0, #4                /* pre-PIO SDHSTS already shows an error */
    bne sdhost_drain_cmd_exit

    /* SUCCESS: command issued cleanly. 42nd SD round, 6th follow-up
     * (2026-09-27): restructured per direct real-HW confirmation -- the
     * forced-fallback counter (r8 below) fired on the MAJORITY of
     * bursts (up to 9 of 16 per block) even after bumping the masked
     * wait cap 400->700, immediately preceding every single observed
     * FIFO_ERROR with zero exceptions across a full log. Bumping the
     * cap further only trades more masked (interrupt-disabled) time for
     * the same fundamental problem: real SD card read latency on this
     * hardware is genuinely more variable than any BOUNDED masked wait
     * can safely accommodate, and the old "give up and force a read
     * anyway" fallback was fabricating data from a FIFO that genuinely
     * wasn't ready -- the direct, confirmed cause of every FIFO_ERROR.
     *
     * Fix: only mask what round 30's own original masking was actually
     * for -- "genuinely uninterrupted back-to-back SDDATA reads within
     * a burst" (that round's own words). The WAIT for the FIFO to fill
     * never needed protection; reads already in the FIFO can only sit
     * there or grow, never shrink, while unmasked and unread, so a
     * delay before draining them can't corrupt anything. Restructured
     * so the wait now runs fully UNMASKED with a generous cap (matching
     * sdhost_cmd's own established 1,000,000-iteration "a wedged card
     * can never hang the caller forever" convention, not the old
     * masked-loop-specific reduced cap), and `cpsid`/`cpsie` now wrap
     * ONLY the actual 8-word burst copy, individually, 16 times per
     * block instead of once for the whole transfer. This removes the
     * forced-stale-read fallback entirely -- a burst either genuinely
     * becomes ready (patiently, unmasked) or a genuine FSM/SDHSTS error
     * is caught and reported, never a fabricated result -- and each
     * individual masked window shrinks to just the copy itself (8
     * loads + 8 DMBs + 8 stores), a large WCET improvement over the
     * old single-mask-for-the-whole-loop design on top of the
     * correctness fix. Every exit point below is now reached with
     * interrupts already unmasked (either before that iteration's own
     * mask ever begins, or after its own unmask already ran) -- no
     * exit path needs to restore a saved CPSR anymore. */
sdhost_drain_data_only:
    mov r0, r4                 /* r0 = buf, restored for the drain loop */
    mov r4, #128               /* r4 = word_count remaining (always one
                               * 512-byte block at every real call site) */
    mov r8, #0                 /* count of bursts where even the
                               * generous unmasked wait below was
                               * exhausted -- now a genuinely pathological
                               * signal (card truly stuck), not "gave up
                               * early," since nothing is fabricated
                               * anymore on this path either (falls
                               * through to the same genuine-error exit
                               * as the FSM/SDHSTS check). */
    ldr r6, =0x20202034        /* SDEDM */
sdhost_drain_loop:
    cmp r4, #0
    beq sdhost_drain_done
    ldr r5, =1000000           /* UNMASKED wait cap -- matches sdhost_
                               * cmd's own established bound exactly.
                               * Safe to be this generous specifically
                               * BECAUSE nothing is masked during this
                               * wait anymore -- see this function's own
                               * header comment above for the full "why". */
sdhost_drain_poll:
    ldr r2, [r6]
    mcr p15, 0, r1, c7, c10, 5 /* 32nd SD round: DMB after the SDEDM
                               * read, matching U-Boot's own readl()
                               * (arch/arm/include/asm/io.h: `__v =
                               * __arch_getl(c); __iormb(); return
                               * __v;`) -- confirmed via disassembly
                               * that U-Boot's own bcm2835_transfer_
                               * block_pio carries this on every single
                               * EDM/SDDATA access, this loop had none.
                               * r1 is free here (not live until the
                               * burst section below). See boot/
                               * context_switch.S's mem_barrier() for
                               * the same instruction used elsewhere in
                               * this project. */
    mov r1, r2                /* 41st SD round (2026-09-27): save the
                               * RAW edm value (before it's shifted into
                               * a fill count below) so the new FSM
                               * check just below can still read it. r1
                               * stays free for this until it's
                               * overwritten by an actual SDDATA word in
                               * sdhost_drain_burst -- safe, since the
                               * FSM check below always resolves one way
                               * or another before this loop ever
                               * reaches that point. */
    mov r2, r2, lsr #4
    and r2, r2, #0x1F        /* r2 = current FIFO word count (fill) */
    mov r7, #8               /* SDDATA_FIFO_PIO_BURST, matching
                               * U-Boot's own real constant exactly */
    cmp r7, r4
    movgt r7, r4              /* r7 = burst_words = min(8, remaining) */
    cmp r2, r7
    bge sdhost_drain_have_enough
    /* 41st SD round (2026-09-27): real U-Boot's own bcm2835_transfer_
     * block_pio has an FSM-state sanity check INSIDE this exact poll --
     * the instant the FSM leaves a valid read state (READDATA/READWAIT/
     * READCRC) while still waiting for fill, it reads SDHSTS right then
     * and bails immediately on a genuine error, rather than blindly
     * retrying. */
    and r2, r1, #0xF          /* r2 = fsm state from the saved raw edm */
    cmp r2, #2                 /* SDEDM_FSM_READDATA */
    cmpne r2, #4                /* SDEDM_FSM_READWAIT */
    cmpne r2, #5                 /* SDEDM_FSM_READCRC */
    beq sdhost_drain_fsm_retry     /* still a valid read state -- keep
                               * polling via the existing retry-cap logic
                               * below, exactly as before */
    ldr r2, =0x20202020        /* SDHSTS */
    ldr r2, [r2]
    tst r2, #0xF8               /* SDHSTS_ERROR_MASK, matches real
                               * U-Boot's own check exactly */
    beq sdhost_drain_fsm_retry    /* FSM transient but no error latched
                               * yet -- matches U-Boot's own bare
                               * `continue` for this case */
    b sdhost_drain_fifo_error       /* genuine error -- unmasked here
                               * (this whole wait phase always is now),
                               * no CPSR to restore */
sdhost_drain_fsm_retry:
    subs r5, r5, #1
    bne sdhost_drain_poll
    add r8, r8, #1             /* even the generous unmasked cap
                               * exhausted -- genuinely pathological,
                               * not "gave up early"; treat exactly like
                               * the FSM/SDHSTS error case below rather
                               * than fabricating a read */
    b sdhost_drain_fifo_error
sdhost_drain_have_enough:
    cmp r2, r4
    movgt r2, r4               /* actual burst size = min(fill, remaining)
                               * -- NOT clamped to burst_words, matching
                               * U-Boot's own real semantics: the gate
                               * only decides READINESS, the burst
                               * itself drains everything available */
    sub r4, r4, r2
    ldr r3, =0x20202040      /* SDDATA */
    mrs r12, cpsr              /* mask ONLY for the actual burst copy --
                               * see this function's own header comment
                               * above for the full "why" */
    cpsid if
sdhost_drain_burst:
    ldr r1, [r3]
    mcr p15, 0, r7, c7, c10, 5 /* 32nd SD round: DMB after the SDDATA
                               * read, matching U-Boot's readl() again
                               * -- r7's burst_words role is already
                               * done by this point (same "safe to
                               * reuse" reasoning as this file's own
                               * write-side burst loop), free to use as
                               * the DMB's SBZ operand. The following
                               * str is a normal-memory buffer write,
                               * not a peripheral access, so it needs
                               * no barrier of its own. */
    str r1, [r0], #4
    subs r2, r2, #1
    bne sdhost_drain_burst
    msr cpsr_c, r12            /* unmask again immediately -- the wait
                               * for the NEXT burst (if any) runs
                               * unmasked too, back at the loop top */
    b sdhost_drain_loop
sdhost_drain_done:
    ldr r1, =sd_drain_forced_fallback_count
    str r8, [r1]
    pop {r4, r5, r6, r7, r8}
    mov r0, #0
    mov r1, #0
    bx lr
sdhost_drain_fifo_error:
    /* 41st SD round (2026-09-27): distinguishable non-zero return so
     * the caller (sdhost_read_block_once) can tell "genuine FSM/SDHSTS
     * error or a truly pathological wait, bailed out early" apart from
     * normal completion. The buffer beyond whatever was already
     * drained is left unfilled/stale; the caller already treats any
     * non-zero SDHSTS error as a failed read regardless. Reached only
     * from the unmasked wait phase -- no CPSR to restore. */
    ldr r1, =sd_drain_forced_fallback_count
    str r8, [r1]
    pop {r4, r5, r6, r7, r8}
    mov r0, #1
    mov r1, #0
    bx lr
sdhost_drain_cmd_exit:
    /* 42nd SD round: command phase (timeout, r0=2, or FAIL_FLAG, r0=3)
     * never reached the mask -- cpsr_c was never saved into r12 on this
     * path, so it must NOT be restored here (would corrupt the caller's
     * own CPSR with whatever garbage happened to be in r12 at entry).
     * r8 was never initialized on this path (it's set up only after the
     * mask below succeeds) -- explicitly zeroing the diagnostic word
     * instead of storing r8's own garbage value, so a stale nonzero
     * count from a PRIOR successful call can never be misread as
     * belonging to this one. */
    mov r2, #0
    ldr r1, =sd_drain_forced_fallback_count
    str r2, [r1]
    pop {r4, r5, r6, r7, r8}
    mov r1, #0
    bx lr

/* 30th SD round follow-up (2026-09-25): the ORIGINAL version of this
 * function (per-word poll, reading as soon as fill>=1) showed the
 * SCR's two words arriving with a "shift register" corruption
 * signature -- byte[1] came back 0x00 where a real card's SCR can
 * never report that (not even claiming mandatory 1-bit support).
 * Re-read U-Boot's OWN real bcm2835_transfer_block_pio(is_read=true)
 * (drivers/mmc/bcm2835_sdhost.c) -- the function this project's write
 * path already ported the BURST-write half of (25th-28th round), but
 * never compared the READ half against: for reads, `words =
 * edm_fifo_fill(edm)` and the gate is `if (words < burst_words)
 * continue;` where `burst_words = min(SDDATA_FIFO_PIO_BURST, copy_
 * words)` -- for a 2-word transfer, burst_words=2, meaning U-Boot's
 * real code requires BOTH words to already be sitting in the FIFO
 * simultaneously before reading EITHER one, then reads them back-to-
 * back with ZERO intervening polls. This project's own sdhost_drain_
 * fifo_to_buffer (used for every real-HW read this whole project has
 * ever done, including the 128-word block reads task #217 validated)
 * reads the FIRST word the INSTANT fill>=1 -- structurally the exact
 * same per-word-vs-per-burst gap the original CMD24 write wedge
 * turned out to be (25th round), just never exposed before because a
 * 128-word transfer's own FIFO refill cadence made "fill>=1" and
 * "fill>=8" coincide often enough in practice; a genuinely short
 * (2-word) transfer is the first thing in this whole investigation to
 * expose it on the read side. Rewritten to match U-Boot's own real
 * gate exactly: single poll for fill>=2, then two back-to-back SDDATA
 * reads with NO diagnostic calls (or anything else) between them --
 * only printed afterward, so the diagnostic itself can't perturb the
 * burst timing being tested.
 * i64 sd_scr_drain_diag(mut ref i64 buf) */
.global sd_scr_drain_diag
sd_scr_drain_diag:
    push {r4, r5, r6, r7, r8, r9, lr}
    mov r4, r0                /* r4 = buffer pointer */
    ldr r6, =0x20202034       /* SDEDM */
    ldr r5, =100000           /* bounded poll-for-both-words retry cap */
sd_scr_diag_poll:
    ldr r0, [r6]
    mcr p15, 0, r2, c7, c10, 5 /* 32nd SD round: DMB after the SDEDM
                               * read, matching U-Boot's readl() -- see
                               * sdhost_drain_fifo_to_buffer_impl's own
                               * matching comment for the full
                               * rationale. r2 unused until the diag
                               * prints below, safe as scratch. */
    mov r1, r0, lsr #4
    and r1, r1, #0x1F         /* r1 = current FIFO word count */
    cmp r1, #2                /* need BOTH words ready, matching
                               * U-Boot's own burst_words=min(8,2)=2 */
    bge sd_scr_diag_ready
    subs r5, r5, #1
    bne sd_scr_diag_poll
    /* retry cap exhausted -- proceed anyway with whatever's there
     * rather than hang forever, matching this project's own
     * established "give up and continue" contract elsewhere
     * (sdhost_fill_fifo_from_buffer_impl); r1 (fill<2) still gets
     * printed below so this is visible in the log, not silent. */
sd_scr_diag_ready:
    mov r8, r1                /* r8 = fill count AT THE GATE -- 33rd SD
                               * round (2026-09-26): the new pre-poll
                               * immediate SDEDM read added last round
                               * showed fill=8 INSTANTLY, before any
                               * polling, for a transfer that's only
                               * ever 2 words. This function used to
                               * hardcode exactly 2 word reads
                               * regardless of the real fill count,
                               * leaving up to 6 words behind in the
                               * FIFO -- silently available to whatever
                               * command runs next (the 8-block sweep's
                               * own write to block 2100 immediately
                               * follows in the same init sequence).
                               * Now drains and prints EVERY word the
                               * hardware actually reports: (1) shows
                               * the full FIFO content for the first
                               * time in this whole investigation,
                               * (2) leaves the FIFO genuinely empty
                               * afterward instead of silently carrying
                               * leftover words into the next command. */
    cmp r8, #16
    movgt r8, #16              /* defensive clamp -- physical FIFO is
                               * 16 words max (already masked to 5 bits
                               * above; this just keeps the loop bound
                               * sane regardless) */
    ldr r7, =0x20202040       /* SDDATA */
    mov r9, #0                /* r9 = word index / loop counter */
    /* RTOS audit fix (2026-10-18): wrap the ENTIRE per-word diagnostic
     * dump below (hardware reads + prints) in the same ceiling-0 lock
     * uart_puts (kernel_main.vani) uses around its own composite multi-
     * call lines. sdhost_diag_puts/_putc, unlike uart_puts, never took
     * any lock across their own composite output -- a timer-tick-
     * driven scheduler switch landing BETWEEN any two of this loop's
     * per-word sdhost_diag_* calls could let a DIFFERENT task's own
     * uart_puts-based print interleave character-by-character with
     * this one's. Confirmed live (2026-10-17/18 real-HW session, task
     * #357 follow-up): this exact function's own "SD DIAG: SCR
     * word..." output came out with its leading "SD DIAG: " missing,
     * immediately followed by a resume_pc_sentinel_check halt -- the
     * same symptom this project's own sched_diag_putc comment already
     * attributes to this bug class ("a background task's own 'SD
     * DIAG: ...' print came out merged with fragments of something
     * else mid-line"). uart_pio_busy (uart_tx_ring_state.S) already
     * closed the FIQ-vs-task half of this same race; this is the
     * TASK-vs-TASK half. Uses current_eff_prio()'s save / dhruva_prio_
     * unlock(saved) restore shape, matching uart_puts exactly, not a
     * hardcoded restore value -- this function is reachable from
     * sdhost_init()'s own retry path (kernel_main.vani:8072/8430)
     * while some OUTER lock may already be held, and the saved value
     * correctly restores whatever ceiling was actually in effect on
     * entry (today's dhruva_prio_unlock_impl nesting-depth fix, same
     * audit, makes this safe even if it is). r6 (SDEDM poll address)
     * is dead by this point -- the poll above is done -- so it holds
     * saved_prio across the loop instead; r8/r9 (fill count, loop
     * index) are explicitly pushed/popped around the two setup calls
     * rather than trusting the SWI trap's register preservation
     * implicitly, given this file's own documented history of callee-
     * saved-register bugs (feedback_aapcs_callee_saved_registers_asm).
     */
    push {r8, r9}
    bl current_eff_prio
    mov r6, r0
    mov r0, #0
    bl dhruva_prio_lock
    pop {r8, r9}
sd_scr_diag_drain_loop:
    cmp r9, r8
    bge sd_scr_diag_done
    ldr r1, [r7]               /* read next word, back-to-back with
                               * the rest of this burst, matching
                               * U-Boot's own real semantics */
    mcr p15, 0, r2, c7, c10, 5 /* DMB after each read, matching
                               * readl() -- same rationale as this
                               * function's own 32nd-round comment
                               * history above */
    cmp r9, #0
    streq r1, [r4]             /* word 0 -> caller's buffer, unchanged
                               * -- sd_scr_dump_and_check_4bit still
                               * only ever looks at the first 8 bytes */
    cmp r9, #1
    streq r1, [r4, #4]         /* word 1 -> caller's buffer */

    /* REAL-HW BUG, found+fixed 2026-10-18 (task #357 follow-up): this
     * loop's own per-word print (7 sdhost_diag_* calls, ~60 chars) used
     * to run for EVERY word up to the real fill count (up to 16) --
     * confirmed live, repeatedly, on real hardware: a non-trivial fill
     * count produces a 400+ character composite dump that overflows
     * the shared UART TX ring (64 bytes) plus the hardware FIFO (16
     * bytes) long before 115200 baud can drain it, silently losing
     * most of the message (e.g. its own "SD DIAG: " prefix) -- NOT a
     * race (this call chain can run single-threaded, interrupts
     * masked, well before start_multitasking ever hands off, so a
     * scheduler-side fix can't help). Tried making the underlying
     * write path itself loss-proof (ring retry, then a direct blocking
     * write with uart_pio_busy) -- both caused a real, 100% reproducible
     * QEMU regression (phase4_milestone.py: tlsecho onward failing via
     * resume_pc_sentinel_check, true_lr=0) that extensive register/
     * logic tracing never explained, and that does NOT reproduce on
     * the unmodified baseline (confirmed 3/3 clean re-runs there) --
     * so neither shipped. This is the deliberately simpler fix
     * instead: cap how many words actually get PRINTED to 1 (comfortably
     * under the ~79-byte combined ring+FIFO capacity on its own, with
     * real transmission time elapsing between calls on top of that),
     * while still READING AND DRAINING every word the hardware reports
     * exactly as before -- the print loop below is purely cosmetic
     * (one sample value is already sufficient evidence the diagnostic
     * fired), but draining the full FIFO is load-bearing (round 33's
     * own fix: leftover undrained words were silently available to
     * whatever SD command ran next). */
    cmp r9, #0
    bgt sd_scr_diag_skip_print
    ldr r0, =sd_scr_diag_lbl_word
    bl sdhost_diag_puts
    mov r0, r9
    bl sdhost_diag_put_hex1
    ldr r0, =sd_scr_diag_lbl_fill
    bl sdhost_diag_puts
    mov r0, r8
    bl sdhost_diag_put_hex32   /* 33rd SD round: put_hex1 truncates to
                               * a single nibble -- fill can now
                               * legitimately reach 16 (this function's
                               * own new defensive clamp), which would
                               * misdisplay as "0" with put_hex1. Full
                               * 32-bit print removes the ambiguity. */
    ldr r0, =sd_scr_diag_lbl_data
    bl sdhost_diag_puts
    mov r0, r1
    bl sdhost_diag_put_hex32
    mov r0, #10
    bl sdhost_diag_putc
sd_scr_diag_skip_print:

    add r9, r9, #1
    b sd_scr_diag_drain_loop
sd_scr_diag_done:
    push {r8, r9}
    mov r0, r6
    bl dhruva_prio_unlock
    pop {r8, r9}
    pop {r4, r5, r6, r7, r8, r9, lr}
    mov r0, #0
    mov r1, #0
    bx lr

.section ".rodata"
sd_scr_diag_lbl_word:
    .asciz "SD DIAG: SCR word "
sd_scr_diag_lbl_fill:
    .asciz " fifo_fill=0x"
sd_scr_diag_lbl_data:
    .asciz " SDDATA=0x"
.section ".text"

/* 20th/21st SD round (2026-09-24): renamed from the bare
 * sdhost_fill_fifo_from_buffer to _impl and given the exact dhruva_
 * prio_lock_impl treatment (boot/context_switch.S) -- `mrs r12,cpsr;
 * cpsid if` at entry, `msr cpsr_c,r12` before return -- for the real
 * structural gap found comparing this loop against Linux's own
 * bcm2835_sdhost_write_block_pio: Linux wraps its entire PIO write-
 * block loop in local_irq_save/restore, this loop never masked
 * anything. A first attempt called `cpsid if`/`cpsie if` directly from
 * this function while it was still reachable straight from USR-mode
 * task code -- exactly the same UNPREDICTABLE-instruction mistake
 * dhruva_prio_lock/_unlock's own history already made once (see that
 * function's header comment, "FIRST FIX ATTEMPT (reverted)") -- caught
 * by a live QEMU regression (eval/ping/ifconfig/tcpecho/etc. all newly
 * broken), reverted, and fixed the same way that one was: routed
 * through a real SWI trap (syscall #5, boot/swi_entry.S) so the mask/
 * restore genuinely happens in SVC mode. The trampoline below keeps
 * the plain sdhost_fill_fifo_from_buffer name and signature unchanged
 * -- every existing vani-side call site (kernel_main.vani) needed ZERO
 * changes, exactly like dhruva_prio_lock's own migration. r12 is
 * caller-saved scratch under AAPCS -- no push/pop needed for it, same
 * as dhruva_prio_lock_impl. */
/* Task #285 (2026-09-25, 22nd SD round): retry cap for THIS masked
 * loop only, deliberately much smaller than the shared 100000 constant
 * every other per-word poll in this file still uses (sdhost_drain_
 * fifo_to_buffer/sdhost_fill_fifo_from_buffer_diag, both genuinely
 * unmasked -- a slow poll there just costs one task some extra
 * (interruptible) time, never blocks the whole system). A live,
 * measured self-test (kernel_main.vani's sd_fill_poll_body_wcet_
 * measure_self_test) found this loop's own real per-iteration cost --
 * 0.327us -- and multiplied it out against the ORIGINAL 100000-
 * iteration cap: 128 words x 100000 retries x 0.327us = ~4.19
 * SECONDS of IRQ+FIQ masked in the genuinely-wedged-FIFO worst case,
 * the exact scenario this entire SD-wedge saga has been about. During
 * that whole window neither task #271's WCET-eviction nor task #269's
 * stuck-task watchdog can fire -- both depend on the very timer tick
 * this loop masks -- so the one mechanism built specifically to catch
 * a hung critical section is itself disabled for the duration of the
 * worst case it would most need to catch. 100000 was tuned for this
 * loop's ORIGINAL unmasked calling convention, where an occasional long
 * wait only cost the calling task itself, never the whole machine --
 * that assumption stopped holding the moment task #284 masked the
 * loop, and nothing revisited the cap's own real cost until this
 * round's measurement.
 *
 * 1000 chosen to land this loop's own new worst case (128 x 1000 x
 * 0.327us = ~41.9ms) under this project's own largest ALREADY-
 * schedulability-checked blocking term (LOW's 49.906ms ceiling-0
 * critical section, test/schedulability_analysis.py) -- reusing an
 * already-validated tolerance instead of inventing a new one. Still
 * roughly 100-1000x more headroom than any per-word retry count ever
 * actually observed in this saga's own real-HW/QEMU logs (every
 * healthy FIFO check has always succeeded within a handful of
 * iterations) -- this does not change the retry loop's own pre-
 * existing "give up and write anyway, let the post-transfer SDHSTS
 * error check catch it" contract (this function's own file-level
 * comment, unchanged since 2026-09-14), only how long it waits before
 * falling back on that already-existing safety net. */
/* 25th SD round (2026-09-25): THE ACTUAL ROOT CAUSE, found by real-HW
 * comparison against a WORKING reference driver on THIS exact board
 * (task #284's own IRQ-masking fix, ruled out by real-HW retest, led
 * directly here -- see docs/TODO.md's own "24th SD round" for the full
 * story: built U-Boot for this exact BCM2835/Pi-1B target, added
 * matching SDCMD/SDARG/SDHBCT/SDHBLC/SDHSTS/SDEDM checkpoints to its
 * own bcm2835_sdhost.c write path -- the SAME controller, confirmed by
 * matching bus address -- and captured a REAL successful write trace
 * for the first time in this entire saga).
 *
 * The direct comparison at the exact same checkpoint ("post-PIO",
 * immediately after the software fill loop finishes writing every
 * word, before waiting for transfer completion) is unambiguous:
 *   DhruvaOS (EVERY real-HW attempt, all 24 prior rounds): SDEDM=
 *     0x...803, FSM=WRITEDATA(3) -- stuck, never progresses.
 *   U-Boot's own real, successful write, same checkpoint: SDEDM=
 *     0x...807, FSM=WRITEWAIT1(7) -- the hardware has ALREADY
 *     autonomously started leaving WRITEDATA on its own, no software
 *     intervention, by the time the fill loop returns.
 * FSM=WRITEDATA itself was never the bug -- it's the NORMAL state
 * during active transfer (U-Boot's own successful trace shows it
 * repeatedly too, in every mid-transfer burst). The bug is that
 * DhruvaOS's own transfer never triggers the hardware's own natural
 * WRITEDATA-to-WRITEWAIT1 exit the way U-Boot's does.
 *
 * The one structural difference between the two loops: U-Boot's own
 * bcm2835_transfer_block_pio (confirmed directly in its source,
 * drivers/mmc/bcm2835_sdhost.c) polls SDEDM ONCE per available-room
 * check, then writes MULTIPLE words back-to-back with ZERO
 * intervening register reads (room = SDDATA_FIFO_WORDS(16) -
 * fifo_fill(edm); words = min(room, copy_words); tight write loop).
 * This function's own PREVIOUS version polled SDEDM before EVERY
 * SINGLE word, even when the FIFO obviously still had room -- 128
 * separate MMIO reads interleaved between the 128 SDDATA writes for
 * one block, every one of them a real bus transaction on real
 * silicon, where U-Boot's own reference has none between words in
 * the same burst. The working theory, well-supported but not yet
 * independently proven beyond this real-HW comparison: the controller
 * needs the LAST few words of a block written in a tight, minimal-
 * gap cadence for its own internal FSM to correctly recognize "block
 * complete" and leave WRITEDATA on its own -- DhruvaOS's own per-word
 * polling overhead, even though individually small, was apparently
 * enough gap to prevent that recognition from ever firing.
 *
 * Fixed by restructuring to match: poll SDEDM once per burst (room =
 * 16 - fill), clamp to remaining word count, write that many words
 * back-to-back with no polling in between, repeat. Bounded retry (see
 * this function's own header comment above for why 1000, not the
 * shared 100000) still applies per burst-readiness-check, not per
 * word -- if the retry cap is ever exhausted (room stays 0), forces
 * a 1-word burst to guarantee forward progress, preserving this
 * function's own established "give up and write anyway, let the
 * post-transfer SDHSTS check catch it" contract exactly. r7 is a new
 * callee-saved scratch register for the burst word-counter, pushed/
 * popped alongside r4-r6 as before. */
/* 42nd SD round (2026-09-27): folded CMD24 (WRITE_BLOCK) issuance
 * directly into this function, immediately before the mask+fill -- the
 * write-side counterpart of sdhost_drain_fifo_to_buffer_impl's own
 * identical change; see that function's own header comment for the
 * full "why" (real disassembly-level audit found an unmasked window
 * between "command's own NEW_FLAG clears" and "this function's own
 * cpsid actually executes", during which the controller's FSM already
 * expects the first FIFO word -- a timer tick landing there could
 * leave the controller waiting past its own internal timeout, 4x more
 * likely to matter in 4-bit mode than 1-bit for the same clock). Same
 * signature change (buf/cmd_and_flags/arg, word_count hardcoded to 128)
 * and same new return codes (2=command timeout, 3=FAIL_FLAG) on top of
 * the existing 0/1 from the unchanged fill logic below. */
.global sdhost_fill_fifo_from_buffer_impl
sdhost_fill_fifo_from_buffer_impl:
    push {r4, r5, r6, r7, r8, r9}
    mov r4, r0                /* r4 = buf, preserved across the command
                               * phase below */
    mov r5, r1                /* r5 = cmd_and_flags */
    mov r6, r2                /* r6 = arg (CMD24's own argument) */
    /* 2026-11-29 multi-block (CMD25) support, after Linux bcm2835-sdhost
     * (rpi-6.6.y) PIO writes: IRQs masked per BLOCK only.
     *   cmd_and_flags bit 31     = DATA-ONLY: the command was already
     *                              issued; just feed the next 128 words.
     *   cmd_and_flags bits 16-30 = block count for SDHBLC (0 means 1).
     * r8 = data-only flag; r9 = TIMER_CLO when the masked fill began. */
    mov r8, r5, lsr #31
    cmp r8, #0
    bne sdhost_fill_data_only

    /* 42nd SD round, 5th follow-up -- see sdhost_drain_fifo_to_
     * buffer_impl's own identical block for the full rationale (bundled
     * into both read and write this round per explicit user direction).
     * FSM-idle check first. */
    ldr r0, =0x20202034        /* SDEDM */
    ldr r1, [r0]
    and r1, r1, #0xF
    cmp r1, #0                  /* SDEDM_FSM_IDENTMODE */
    cmpne r1, #1                 /* SDEDM_FSM_DATAMODE */
    moveq r0, #0
    movne r0, #5                /* FSM not idle before command issued */
    bne sdhost_fill_cmd_exit

    /* bcm2835_read_wait_sdcmd -- wait for the previous command to
     * genuinely finish. */
    ldr r0, =0x20202000         /* SDCMD */
    ldr r2, =1000000
sdhost_fill_prev_cmd_wait:
    ldr r1, [r0]
    tst r1, #0x8000
    beq sdhost_fill_prev_cmd_wait_done
    subs r2, r2, #1
    bne sdhost_fill_prev_cmd_wait
    mov r0, #6                  /* previous command's NEW_FLAG never
                               * cleared */
    b sdhost_fill_cmd_exit
sdhost_fill_prev_cmd_wait_done:

    /* Command-issue phase, UNMASKED -- see sdhost_drain_fifo_to_
     * buffer_impl's own identical block for the full rationale.
     * SDHBCT/SDHBLC moved here this round, matching real U-Boot's own
     * bcm2835_prepare_data position exactly (previously written by the
     * caller, well before this function's own SDHSTS-clear). */
    ldr r0, =0x20202020        /* SDHSTS */
    ldr r1, [r0]
    ands r2, r1, #0xF8         /* SDHSTS_ERROR_MASK */
    strne r1, [r0]

    ldr r0, =0x2020203C        /* SDHBCT */
    mov r1, #512
    str r1, [r0]
    ldr r0, =0x20202050        /* SDHBLC */
    mov r1, r5, lsr #16        /* block count (bit 31 is clear here) */
    cmp r1, #0
    moveq r1, #1
    str r1, [r0]

    ldr r0, =0x20202004        /* SDARG */
    str r6, [r0]
    ldr r0, =0x20202000        /* SDCMD */
    mov r1, r5, lsl #16        /* SDCMD takes the low 16 bits only */
    mov r1, r1, lsr #16
    orr r1, r1, #0x8000        /* cmd_and_flags | NEW_FLAG */
    str r1, [r0]

    ldr r2, =1000000
sdhost_fill_cmd_poll:
    ldr r1, [r0]
    tst r1, #0x8000
    beq sdhost_fill_cmd_poll_done
    subs r2, r2, #1
    bne sdhost_fill_cmd_poll
    mov r0, #2                 /* command NEW_FLAG poll timed out */
    b sdhost_fill_cmd_exit
sdhost_fill_cmd_poll_done:
    tst r1, #0x4000            /* FAIL_FLAG */
    moveq r0, #0
    movne r0, #3               /* command FAIL_FLAG set */
    bne sdhost_fill_cmd_exit

    /* Pre-PIO SDHSTS check -- see sdhost_drain_fifo_to_buffer_impl's
     * own identical block for the full rationale. */
    ldr r0, =0x20202020         /* SDHSTS */
    ldr r1, [r0]
    tst r1, #0xF8               /* SDHSTS_ERROR_MASK */
    moveq r0, #0
    movne r0, #4                /* pre-PIO SDHSTS already shows an error */
    bne sdhost_fill_cmd_exit

    /* SUCCESS: mask and start filling with zero gap. */
sdhost_fill_data_only:
    mrs r12, cpsr
    cpsid if
    ldr r9, =0x20003004        /* TIMER_CLO */
    ldr r9, [r9]
    mov r0, r4                 /* r0 = buf, restored for the fill loop */
    mov r4, #128               /* r4 = word_count remaining */
    ldr r6, =0x20202034      /* SDEDM */
sdhost_fill_loop:
    cmp r4, #0
    beq sdhost_fill_done
    ldr r5, =400             /* bounded burst-readiness retry cap,
                               * MASKED-loop-specific (see this function's
                               * own header comment above for why this is
                               * far below the shared 100000 every other
                               * per-word poll in this file still uses) --
                               * gates finding ANY room for the next
                               * burst, not a single word. REDUCED from
                               * 1000 to 400 in the 32nd SD round -- see
                               * sdhost_drain_fifo_to_buffer_impl's own
                               * matching comment above for the full
                               * DMB-overhead/schedulability rationale
                               * (same measured per-iteration cost,
                               * same 49.906ms budget, same math). */
sdhost_fill_poll:
    ldr r2, [r6]
    mcr p15, 0, r1, c7, c10, 5 /* 32nd SD round: DMB after the SDEDM
                               * read, matching U-Boot's readl() -- see
                               * sdhost_drain_fifo_to_buffer_impl's own
                               * matching comment above for the full
                               * rationale. */
    mov r1, r2                 /* 41st SD round follow-up (2026-09-27):
                               * save the RAW edm value (before it's
                               * turned into a room count below) for the
                               * new FSM check just below -- r1 is free
                               * for this the whole way to sdhost_fill_
                               * burst, where it's overwritten by the DMB
                               * SBZ operand again (never a real data
                               * value in this function; r3 carries the
                               * actual word to write). */
    mov r2, r2, lsr #4
    and r2, r2, #0x1F        /* r2 = current FIFO fill count */
    rsb r2, r2, #16          /* r2 = room = SDDATA_FIFO_WORDS(16) - fill,
                               * matching U-Boot's own bcm2835_sdhost.c
                               * (confirmed identical constant) */
    mov r7, #8                /* SDDATA_FIFO_PIO_BURST -- 30th SD round:
                               * this function's own gate used to be
                               * `room > 0` (proceed with ANY nonzero
                               * room), looser than U-Boot's real gate.
                               * Found by direct comparison after fixing
                               * the exact same read-side gap in
                               * sdhost_drain_fifo_to_buffer this same
                               * round -- U-Boot's real write gate is
                               * `room < min(SDDATA_FIFO_PIO_BURST(8),
                               * copy_words)`, the SAME strict threshold
                               * as reads, not just `room==0`. This
                               * production write path (used by every
                               * real DharaFS write, not just the 28th
                               * round's C-port diagnostic sweep, which
                               * already had this exact gate correct)
                               * never got the same correction. */
    cmp r7, r4
    movgt r7, r4              /* r7 = burst_words = min(8, remaining) */
    cmp r2, r7
    bge sdhost_fill_have_room
    /* 41st SD round follow-up (2026-09-27): write-side counterpart of
     * the FSM-during-poll check just added to sdhost_drain_fifo_to_
     * buffer_impl (real U-Boot's own bcm2835_transfer_block_pio has
     * ONE shared check covering both directions -- see that function's
     * own header comment for the full "why" and the real-HW-log
     * evidence). Requested explicitly so the write path carries the
     * same protection before the next real-HW round, rather than
     * leaving an asymmetric gap now that both sides are otherwise
     * identical. Purely defensive: in the success case the FSM never
     * leaves a valid write state here, so this can never fire on a
     * transfer that already works -- it only changes behavior on a
     * genuine mid-burst error, from "silently force a stale write" to
     * "bail out immediately with a distinguishable error". */
    and r2, r1, #0xF          /* r2 = fsm state from the saved raw edm */
    cmp r2, #3                  /* SDEDM_FSM_WRITEDATA */
    cmpne r2, #6                 /* SDEDM_FSM_WRITECRC */
    cmpne r2, #7                  /* SDEDM_FSM_WRITEWAIT1 */
    cmpne r2, #0xA                 /* SDEDM_FSM_WRITESTART1 */
    cmpne r2, #0xB                  /* SDEDM_FSM_WRITESTART2 */
    cmpne r2, #0xD                   /* SDEDM_FSM_WRITEWAIT2 */
    beq sdhost_fill_fsm_retry          /* still a valid write state --
                               * keep polling via the existing retry-cap
                               * logic below, exactly as before */
    ldr r2, =0x20202020        /* SDHSTS */
    ldr r2, [r2]
    tst r2, #0xF8               /* SDHSTS_ERROR_MASK, matches real
                               * U-Boot's own check exactly */
    beq sdhost_fill_fsm_retry    /* FSM transient but no error latched
                               * yet -- matches U-Boot's own bare
                               * `continue` for this case */
    b sdhost_fill_fifo_error       /* genuine error mid-burst -- bail
                               * out now instead of forcing a stale
                               * write after the retry cap exhausts */
sdhost_fill_fsm_retry:
    subs r5, r5, #1
    bne sdhost_fill_poll
    /* Data-only (multi-block) mode never forces a write into a full FIFO:
     * the controller may be holding for the card's busy between blocks,
     * so keep polling (as Linux does) but give up after 2 ms masked,
     * returning 11 -- the caller falls back to single-block writes. */
    cmp r8, #0
    beq sdhost_fill_force_one
    ldr r5, =0x20003004
    ldr r5, [r5]
    sub r5, r5, r9
    /* While the block has NOT started on the bus -- at most one FIFO's
     * worth (16 words) written, i.e. r4 >= 112 remaining -- no underrun is
     * possible: the card is still busy from the previous block (seen up to
     * ~17 ms on real HW). Wait up to 30 ms for that. Once data moves the
     * bound stays 2 ms. */
    cmp r4, #112
    ldrhs r3, =30000
    ldrlo r3, =2000
    cmp r5, r3
    bhs sdhost_fill_stall_error
    ldr r5, =400
    b sdhost_fill_poll
sdhost_fill_force_one:
    mov r2, #1                /* retry cap exhausted -- force a 1-word
                               * burst rather than spin forever, matching
                               * this function's own pre-existing "give up
                               * and write anyway" contract exactly */
sdhost_fill_have_room:
    cmp r2, r4
    movgt r2, r4              /* actual burst size = min(room, remaining)
                               * -- NOT clamped to burst_words, matching
                               * U-Boot's own real semantics: the gate
                               * only decides READINESS, the burst
                               * itself writes everything there's room
                               * for */
    sub r4, r4, r2
    ldr r7, =0x20202040      /* SDDATA -- r7's burst_words role is done,
                               * safe to reuse */
sdhost_fill_burst:
    ldr r3, [r0], #4
    mcr p15, 0, r1, c7, c10, 5 /* 32nd SD round: DMB BEFORE the SDDATA
                               * write, matching U-Boot's own writel()
                               * (arch/arm/include/asm/io.h: `__iowmb();
                               * __arch_putl(v,c);`) -- barrier-then-
                               * store, the opposite ordering from the
                               * read side, and the reason this driver's
                               * own 0x20000000-0x20FFFFFF peripheral
                               * mapping (Shareable Device, boot/mmu_
                               * init.S) can't skip it the way Strongly
                               * Ordered memory could: posted writes to
                               * DIFFERENT registers aren't guaranteed
                               * to land in issue order without this.
                               * The preceding ldr is a normal-memory
                               * buffer read, needs no barrier. */
    str r3, [r7]
    subs r2, r2, #1
    bne sdhost_fill_burst
    b sdhost_fill_loop
sdhost_fill_done:
    msr cpsr_c, r12
    pop {r4, r5, r6, r7, r8, r9}
    mov r0, #0
    mov r1, #0
    bx lr
sdhost_fill_fifo_error:
    /* 41st SD round follow-up (2026-09-27): distinguishable non-zero
     * return, mirroring sdhost_drain_fifo_to_buffer_impl's own new
     * error exit -- see that function's own comment for the full
     * rationale. The buffer's remaining unwritten words are simply
     * never sent; the caller already treats any non-zero SDHSTS error
     * as a failed write regardless. */
    msr cpsr_c, r12
    pop {r4, r5, r6, r7, r8, r9}
    mov r0, #1
    mov r1, #0
    bx lr
sdhost_fill_stall_error:
    msr cpsr_c, r12
    pop {r4, r5, r6, r7, r8, r9}
    mov r0, #11
    mov r1, #0
    bx lr
sdhost_fill_cmd_exit:
    /* 42nd SD round: command phase (timeout, r0=2, or FAIL_FLAG, r0=3)
     * never reached the mask -- cpsr_c was never saved into r12 on this
     * path, so it must NOT be restored here. */
    pop {r4, r5, r6, r7, r8, r9}
    mov r1, #0
    bx lr

/* REMOVED (2026-10-11): sdhost_fill_fifo_from_buffer_diag,
 * sdhost_diag_dump_regs_pre_cmd24/post_cmd24, and sdhost_diag_dump_regs_body
 * -- the round-19/25 SD-wedge-investigation register-dump helpers, called
 * only from kernel_main.vani call sites already removed (the use_write_diag/
 * use_read_diag block-range early-returns applied to every real block, not
 * just the closed investigation's 8-block sweep -- see sdhost_read_block_once/
 * sdhost_write_block_once's own kernel_main.vani comments for the real-HW
 * evidence). sdhost_diag_putc/_puts/_put_hex1/_put_hex32 below are still used
 * by other, live diagnostics and are kept. */


/* void sdhost_diag_putc(r0=char).
 *
 * FIX (2026-09-28, real Pi 1B hardware): used to poll TXFF and strb
 * straight to UART_DR itself, same as context_switch.S's own sched_
 * diag_putc -- bypassing uart_tx_ring's shared per-byte critical
 * section entirely. SD diagnostics aren't boot-only: task_e/GC's own
 * background dharafs_compact calls can reach real SD retry/diagnostic
 * prints during live multitasking too, so this had the exact same
 * real-HW-only interleaving-corruption exposure sched_diag_putc's own
 * (much longer) comment documents -- see that comment for the full
 * root-cause writeup. Fixed the same way: route through uart_tx_ring_
 * push_and_drain_impl (boot/uart_tx_ring_state.S, .global, pure
 * ring+hardware manipulation, no scheduler involvement) instead of
 * writing to hardware directly. */
/* SELF-CAUGHT BUG (same round, before real-HW retest): see context_
 * switch.S's own sched_diag_putc comment for the full writeup -- the
 * identical issue exists here: sdhost_diag_put_hex32's loop relies on
 * r2/r3 surviving across this call, which uart_tx_ring_push_and_
 * drain_impl clobbers as ordinary AAPCS scratch. Preserve r0-r3
 * explicitly so this function stays a true no-op on every register
 * from the caller's point of view. */
sdhost_diag_putc:
    push {r0-r3, lr}
    bl uart_txq_push_impl          /* 2026-12-01: TX queue (boot/uart_txq.S) */
    mrs r0, cpsr
    tst r0, #0x80                  /* IRQs masked (fatal / halt paths): no TX */
    blne uart_txq_flush_sync       /* interrupt will come -- drain by polling */
    pop {r0-r3, lr}
    bx lr

/* void sdhost_diag_puts(r0=&nul-terminated string) -- blocking. */
sdhost_diag_puts:
    push {r0, lr}
    mov r3, r0
sdhost_diag_puts_loop:
    ldrb r0, [r3], #1
    cmp r0, #0
    beq sdhost_diag_puts_done
    push {r3}
    bl sdhost_diag_putc
    pop {r3}
    b sdhost_diag_puts_loop
sdhost_diag_puts_done:
    pop {r0, lr}
    bx lr

/* void sdhost_diag_put_hex1(r0=value 0-15) -- one hex digit, blocking. */
sdhost_diag_put_hex1:
    push {r0, lr}
    and r0, r0, #0xF
    cmp r0, #9
    addgt r0, r0, #('A' - 10 - '0')
    add r0, r0, #'0'
    bl sdhost_diag_putc
    pop {r0, lr}
    bx lr

/* void sdhost_diag_put_hex32(r0=value) -- 8 hex digits, blocking. */
sdhost_diag_put_hex32:
    push {r0-r3, lr}
    mov r3, #8
    mov r2, r0
sdhost_diag_put_hex32_loop:
    mov r0, r2, lsr #28
    bl sdhost_diag_put_hex1
    mov r2, r2, lsl #4
    subs r3, r3, #1
    bne sdhost_diag_put_hex32_loop
    pop {r0-r3, lr}
    bx lr

/* TEST-ONLY (round-trip verification for task #3, not part of the
 * driver proper): fill a buffer with a byte pattern (index & 0xFF),
 * and compare two buffers byte-for-byte.
 * void test_fill_pattern(mut ref i64 buf, i64 byte_count)
 * i64 test_compare_buffers(mut ref i64 a, mut ref i64 b, i64 byte_count)
 *   -- returns 0 if identical, else the 1-based index of the first
 *      mismatch. byte_count arrives in r2 here too (same one-ref-then-
 *      one-i64 shape as the FIFO helpers above) -- test_compare_buffers
 *      below doesn't need this note since ITS byte_count follows TWO
 *      single-register refs, landing at the already-even r2 with no
 *      padding. */
.global test_fill_pattern
test_fill_pattern:
    push {r4}
    mov r4, #0
test_fill_loop:
    cmp r4, r2
    beq test_fill_done
    and r3, r4, #0xFF
    strb r3, [r0, r4]
    add r4, r4, #1
    b test_fill_loop
test_fill_done:
    pop {r4}
    mov r0, #0
    mov r1, #0
    bx lr

/* This is the function whose missing `mov r1, #0` actually broke a
 * caller once, not just a latent risk like the others in this file:
 * with `b` (this fn's own second argument) still sitting in r1 at
 * either return point below, a caller's OWN correct 3-term `(x!=0) ||
 * (y!=0) || (z!=0)` -- where z is this function's return value --
 * saw z's high word as a live heap pointer instead of 0, made the
 * full 64-bit z nonzero even though the intended (truncated, 32-bit)
 * "0 or a 1-based mismatch index" value was genuinely 0, and forced
 * the whole OR chain true. Every symptom this produced (an aggregate
 * pass/fail flag reading true despite every individual check printing
 * 0, and the failure disappearing the instant the term selecting THIS
 * function's return value was dropped from the boolean expression
 * during bisection) pointed at the boolean-chain codegen itself before
 * the actual cause -- an ABI violation one call away -- was checked
 * directly against the disassembly. Two real bugs stacked in the same
 * investigation: the AAPCS argument-register-pairing note on
 * sdhost_drain_fifo_to_buffer above, found first, then this AAPCS
 * return-register one, found only because fixing the first wasn't
 * enough to make the round-trip test's aggregate result trustworthy. */
.global test_compare_buffers
test_compare_buffers:
    push {r4, r5}
    mov r3, #0
test_cmp_loop:
    cmp r3, r2
    beq test_cmp_equal
    ldrb r4, [r0, r3]
    ldrb r5, [r1, r3]
    cmp r4, r5
    bne test_cmp_mismatch
    add r3, r3, #1
    b test_cmp_loop
test_cmp_mismatch:
    add r0, r3, #1
    pop {r4, r5}
    mov r1, #0
    bx lr
test_cmp_equal:
    pop {r4, r5}
    mov r0, #0
    mov r1, #0
    bx lr

/* 30th SD round (2026-09-25) TEMPORARY DIAGNOSTIC: dumps the first 16
 * bytes of a buffer as space-separated hex, to see the EXACT byte
 * values around an early mismatch_at report from test_compare_buffers
 * -- the first time in this entire saga a write has succeeded far
 * enough for a content mismatch (as opposed to a protocol wedge) to
 * be the thing worth looking at. void test_dump16(mut ref i64 buf) */
.global test_dump16
test_dump16:
    push {r4, r5, lr}
    mov r4, r0
    mov r5, #0
test_dump16_loop:
    cmp r5, #16
    beq test_dump16_done
    ldrb r0, [r4, r5]
    lsr r0, r0, #4
    bl sdhost_diag_put_hex1
    ldrb r0, [r4, r5]
    bl sdhost_diag_put_hex1
    mov r0, #' '
    bl sdhost_diag_putc
    add r5, r5, #1
    b test_dump16_loop
test_dump16_done:
    mov r0, #10
    bl sdhost_diag_putc
    pop {r4, r5, lr}
    mov r0, #0
    mov r1, #0
    bx lr

/* 30th SD round (2026-09-25) TEMPORARY DIAGNOSTIC: prints the 8-byte
 * SCR (SD CARD Configuration Register, ACMD51) as hex, then decodes
 * whether the card itself reports 4-bit bus support -- real U-Boot's
 * own sd_get_capabilities (drivers/mmc/mmc.c) checks scr[0] &
 * SD_DATA_4BIT (bit 18 of the FIRST big-endian 32-bit word) before
 * ever attempting ACMD6, gating a real-HW switch attempt on the
 * card's own reported capability instead of assuming every card
 * supports it. SCR is transmitted MSB-first on the wire (big-endian),
 * so byte[0] is the most-significant byte of word0 -- this function
 * reassembles it that way explicitly rather than treating the 8
 * received bytes as two little-endian machine words.
 * i64 sd_scr_dump_and_check_4bit(mut ref i64 buf) -- returns 1 if the
 * card's own SCR reports 4-bit support, 0 otherwise. */
.global sd_scr_dump_and_check_4bit
sd_scr_dump_and_check_4bit:
    push {r4, r5, r6, lr}
    mov r4, r0
    /* RTOS audit fix (2026-10-18): same fix and rationale as sd_scr_
     * drain_diag's own header comment above -- wrap this function's
     * composite "SD DIAG: SCR=..." dump in the same ceiling-0 lock
     * uart_puts uses, closing the task-vs-task interleaving gap. r5/r6
     * are both free until the reassembly logic below the print loop,
     * so r6 holds saved_prio here; no r8/r9 in play in this function. */
    bl current_eff_prio
    mov r6, r0
    mov r0, #0
    bl dhruva_prio_lock
    ldr r0, =sd_scr_label
    bl sdhost_diag_puts
    mov r5, #0
sd_scr_dump_loop:
    /* REAL-HW BUG, found 2026-10-18 (task #357 follow-up, continued):
     * this loop's own 8-byte hex dump, printed right after sd_scr_
     * drain_diag's own already-capped (6e47a69) 1-word line, still
     * pushed the COMBINED output just over the real UART ring+FIFO's
     * ~79-byte capacity on real hardware -- confirmed live: the SAME
     * SENTINEL corruption recurred even with that earlier cap in
     * place. Capped to 2 bytes here, same minimal shape as 6e47a69's
     * own fix (a loop-bound constant only, no new calls/branches --
     * two earlier attempts to gate this print via extra log_state_
     * get_mask() calls instead each caused an unrelated, unexplained
     * QEMU regression in this exact function, so this deliberately
     * avoids adding any new instructions here). The reassembly logic
     * below reads buf[0..3] directly via r4, independent of r5, so
     * this is purely a print-volume change. */
    cmp r5, #2
    beq sd_scr_dump_done
    ldrb r0, [r4, r5]
    lsr r0, r0, #4
    bl sdhost_diag_put_hex1
    ldrb r0, [r4, r5]
    bl sdhost_diag_put_hex1
    mov r0, #' '
    bl sdhost_diag_putc
    add r5, r5, #1
    b sd_scr_dump_loop
sd_scr_dump_done:
    mov r0, #10
    bl sdhost_diag_putc
    mov r0, r6
    bl dhruva_prio_unlock

    /* Reassemble word0 big-endian: byte[0]<<24 | byte[1]<<16 |
     * byte[2]<<8 | byte[3]. */
    ldrb r0, [r4, #0]
    lsl r0, r0, #24
    ldrb r6, [r4, #1]
    lsl r6, r6, #16
    orr r0, r0, r6
    ldrb r6, [r4, #2]
    lsl r6, r6, #8
    orr r0, r0, r6
    ldrb r6, [r4, #3]
    orr r0, r0, r6

    /* SD_DATA_4BIT = bit 18 (0x00040000). */
    ldr r6, =0x00040000
    tst r0, r6
    moveq r0, #0
    movne r0, #1
    pop {r4, r5, r6, lr}
    mov r1, #0
    bx lr

.section ".rodata"
sd_scr_label:
    .asciz "SD DIAG: SCR="
.section ".text"

/* ROUND 2026-09-17 (real-hardware investigation): task #215. Real
 * Linux's bcm2835_set_clock (drivers/mmc/host/bcm2835.c) computes
 * SDCDIV from host->max_clk, which it gets via clk_get_rate() on the
 * SD core clock -- NOT a hardcoded constant. U-Boot's own
 * bcm2835_sdhost driver confirms the same shape from a bare-metal
 * context specifically: host->max_clk = bcm2835_get_mmc_clock(
 * BCM2835_MBOX_CLOCK_ID_CORE), i.e. the exact same VideoCore mailbox
 * GET_CLOCK_RATE property tag this file's sibling governor_state.S
 * already uses for SET_CLOCK_RATE (ARM clock, id 3) -- this is CORE
 * clock, id 4, read instead of written. Confirmed the property-tag ID
 * values (GET_CLOCK_RATE = 0x00030002, clock id 4 = CORE) against the
 * same class of reference governor_state.S's own header comment
 * already cites (the mailbox protocol itself, verified there against
 * QEMU's hw/misc/bcm2835_property.c) -- GET_CLOCK_RATE, unlike
 * SET_CLOCK_RATE, is NOT marked NYI in QEMU's property handler, so
 * this call gets a real (QEMU-modeled) answer under emulation too,
 * not just on real hardware.
 *
 * i64 sdhost_get_core_clock_hz() -- returns the CORE clock rate in Hz
 * on success, 0 if the mailbox call timed out or reported failure (the
 * 0 return is deliberately indistinguishable from "a real 0 Hz clock,"
 * which cannot happen for CORE on this SoC -- callers should treat 0
 * as "mailbox query failed, fall back to a conservative assumption,"
 * not as a literal clock rate). Same bounded-poll, no-hang-forever
 * discipline as governor_apply_freq_mhz below it in the sibling file. */
.section ".bss"
.align 4
sdhost_clock_mbox_buf:
    .space 32    /* 8 words -- GET_CLOCK_RATE's value buffer is only
                   * 8 bytes (clock id + rate, no third "skip turbo"
                   * word like SET_CLOCK_RATE uses), so this whole
                   * request is one word shorter than governor_
                   * apply_freq_mhz's own SET_CLOCK_RATE buffer. */

.section ".text"
.global sdhost_get_core_clock_hz
sdhost_get_core_clock_hz:
    stmdb sp!, {r4-r8, lr}

    ldr r4, =sdhost_clock_mbox_buf

    mov r7, #32
    str r7, [r4, #0]                 /* buf[0]: total size (bytes) */
    mov r7, #0
    str r7, [r4, #4]                 /* buf[1]: request code */
    ldr r7, =0x00030002
    str r7, [r4, #8]                 /* buf[2]: tag = get clock rate */
    mov r7, #8
    str r7, [r4, #12]                /* buf[3]: value buffer size */
    mov r7, #0
    str r7, [r4, #16]                /* buf[4]: tag req/resp code */
    mov r7, #4
    str r7, [r4, #20]                /* buf[5]: clock id (4 = CORE) */
    mov r7, #0
    str r7, [r4, #24]                /* buf[6]: rate in Hz (response) */
    str r7, [r4, #28]                /* buf[7]: end tag */

    /* Same real DMB-before-mailbox-write requirement governor_apply_
     * freq_mhz's own comment explains in full -- a genuinely separate
     * bus master reads this buffer via its own path. */
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 5

    mov r8, r4
    bic r8, r8, #0xF
    orr r8, r8, #8                   /* channel 8: property tags */

    ldr r6, =0x2000B898              /* MAILBOX_STATUS */
    ldr r5, =100000                  /* bounded-poll iteration cap */

    mov r0, #0
sgcc_wait_write:
    ldr r1, [r6]
    tst r1, #0x80000000              /* FULL */
    beq sgcc_write_ready
    add r0, r0, #1
    cmp r0, r5
    blt sgcc_wait_write
    mov r0, #0                       /* timed out -- 0 = "query failed" */
    mov r1, #0
    ldmia sp!, {r4-r8, lr}
    bx lr

sgcc_write_ready:
    ldr r1, =0x2000B8A0              /* MAILBOX_WRITE */
    str r8, [r1]
    /* 2026-10-23 audit (same class as the UART overrun-clear fix):
     * explicit barrier before polling MAILBOX_STATUS -- see
     * boot/fb_state.S's own matching comment for the full "why". */
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 5       /* DMB */

    mov r0, #0
sgcc_wait_read:
    ldr r1, [r6]
    tst r1, #0x40000000              /* EMPTY */
    bne sgcc_read_not_ready
    ldr r2, =0x2000B880              /* MAILBOX_READ */
    ldr r2, [r2]
    cmp r2, r8                       /* is this response ours? */
    beq sgcc_got_response
sgcc_read_not_ready:
    add r0, r0, #1
    cmp r0, r5
    blt sgcc_wait_read
    mov r0, #0                       /* timed out */
    mov r1, #0
    ldmia sp!, {r4-r8, lr}
    bx lr

sgcc_got_response:
    ldr r2, [r4, #4]                 /* buf[1]: overall response code */
    ldr r3, =0x80000000
    cmp r2, r3
    bne sgcc_failed                  /* VideoCore reported failure */
    ldr r0, [r4, #24]                /* buf[6]: rate in Hz */
    mov r1, #0
    ldmia sp!, {r4-r8, lr}
    bx lr
sgcc_failed:
    mov r0, #0
    mov r1, #0
    ldmia sp!, {r4-r8, lr}
    bx lr
