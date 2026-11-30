/* Stage-0 A/B kernel-slot loader -- C entry point.
 *
 * Phase 3: real attempt-counter/bootlimit/ready-flag/fallback logic,
 * plus a per-boot SHA-256 verification of the chosen slot's payload
 * before ever jumping into it (not just trusting the `ready` flag --
 * see this file's own sha256.c for why re-verifying on every boot,
 * not just once at upload time, is worth its cost here). Sequence:
 *   1. Read both slot-state ping-pong copies, pick the CRC-valid one
 *      with the higher generation (defaults to a fresh all-zero
 *      state if neither is valid -- a blank/corrupt card, handled
 *      the same way Phase 1/2 already did).
 *   2. Increment the chosen active slot's attempt_count.
 *   3. If attempt_count > bootlimit AND the OTHER slot is `ready`,
 *      flip active_slot to the other one and reset its counter to 0
 *      -- U-Boot's own bootcount/bootlimit/altbootcmd mechanism,
 *      combined with Android A/B's per-slot `ready` gate so a slot
 *      that was never successfully uploaded is never auto-selected.
 *   4. Write the updated record back to the STALE ping-pong block
 *      (bumped generation) before touching anything else -- so even
 *      if the chosen slot's payload turns out to be corrupt below,
 *      the NEXT boot already sees the incremented attempt (or the
 *      flip), rather than retrying the same bad choice forever.
 *   5. Load the (possibly just-flipped) active slot's payload and
 *      verify its SHA-256 against the recorded digest. A mismatch is
 *      treated exactly like a failed boot attempt already was in
 *      step 2/3 -- it does NOT get its own extra fallback attempt;
 *      the counter write in step 4 already accounted for this boot,
 *      so a persistently corrupt slot converges to the other slot
 *      within `bootlimit` reboots as a straightforward consequence,
 *      no special-case code needed here.
 *   6. Jump, passing r0 = active_slot (0 or 1).
 */

#define BLOCK_SIZE 512u
#define SLOT_STATE_BLOCK_A 9216u
#define SLOT_STATE_BLOCK_B 9217u
#define SLOT_A_BASE_BLOCK 10240u
#define SLOT_B_BASE_BLOCK 22528u
#define SLOT_SIZE_BYTES (12288u * 512u)
#define REAL_KERNEL_LOAD_ADDR 0x00200000u
#define DEFAULT_BOOTLIMIT 3u

/* TASK #353 (2026-10-12, found during task #352's own Phase 6
 * drilling): stage0 used to jump to the chosen slot with NOTHING
 * armed to recover it if that slot hangs before the real kernel's own
 * watchdog_kick() calls ever run (kernel/kernel_main.vani's own
 * hardware_is_real_hw_get(), fail-safe-off by default) -- exactly
 * the case for a deliberately-bad kernel (boot/badkernel/bad_entry.S,
 * a bare infinite self-branch) used to drill the auto-revert path,
 * and for any of the three real, QEMU-invisible hangs this same round
 * already found and fixed one level further in (mmu_init.S's page
 * table/missing ISB, this file's own missing pre-jump barrier). With
 * no one physically at the board, a hang here has NO recovery path at
 * all except a physical power cycle.
 *
 * REVISED 2026-11-21 (user: "auto detect qemu or real hw... this
 * should be true stage0 and kernel"): this used to be a compile-time
 * `#if STAGE0_PREJUMP_WATCHDOG_FOR_REAL_HARDWARE`, overridable via
 * build_stage0.sh's own STAGE0_CFLAGS -D (task #353 follow-up,
 * 2026-10-15) specifically to avoid a hand-edit-build-revert cycle on
 * the literal -- but that was still a second, separately-tracked
 * build variant someone has to remember to invoke. stage0_detect_
 * real_hardware() below replaces it with the same runtime mailbox
 * probe kernel_main.vani's hardware_is_real_hw_get() uses (GET_
 * FIRMWARE_REVISION, tag 0x00000001 -- QEMU's own real source,
 * hw/misc/bcm2835_property.c, answers this exact tag with an
 * unconditional hardcoded 346337 regardless of machine-model config;
 * real Pi firmware answers with its own genuine build revision
 * instead, so "exactly 346337" is a QEMU fingerprint, not a guess).
 * Same fail-safe direction as the kernel side: any mailbox timeout or
 * unexpected response also resolves to "not real" (0) -- QEMU's
 * raspi1ap still resets the WHOLE emulated machine IMMEDIATELY on the
 * very first PM_RSTC write regardless of timeout value (confirmed
 * against QEMU's own source), so a wrong "real" verdict here would
 * make every existing QEMU-driven regression test (phase4_milestone.py,
 * phase5_markbootgood_test.py, ...) immediately "reset" instead of
 * reaching PASS -- the exact failure mode this gate has always existed
 * to prevent, just now avoided by a verified runtime check instead of
 * a second binary nobody has to remember to build. */
#define MBOX_READ_REG   0x2000B880u
#define MBOX_STATUS_REG 0x2000B898u
#define MBOX_WRITE_REG  0x2000B8A0u
#define MBOX_FULL_BIT   0x80000000u
#define MBOX_EMPTY_BIT  0x40000000u
#define QEMU_FIRMWARE_REVISION_FINGERPRINT 346337u

static unsigned int stage0_mbox_probe_is_real_hardware(void) {
    static unsigned int mbox_buf[8] __attribute__((aligned(16)));
    volatile unsigned int *status_reg = (volatile unsigned int *)MBOX_STATUS_REG;
    volatile unsigned int *write_reg = (volatile unsigned int *)MBOX_WRITE_REG;
    volatile unsigned int *read_reg = (volatile unsigned int *)MBOX_READ_REG;
    unsigned int msg, i;

    mbox_buf[0] = 28;                   /* total size (bytes) */
    mbox_buf[1] = 0;                    /* request code */
    mbox_buf[2] = 0x00000001u;          /* tag: get firmware revision */
    mbox_buf[3] = 4;                    /* value buffer size */
    mbox_buf[4] = 0;                    /* tag req/resp code */
    mbox_buf[5] = 0;                    /* response word (VC fills this in) */
    mbox_buf[6] = 0;                    /* end tag */

    /* Same DMB-before-handoff reasoning as every other mailbox call in
     * this codebase (boot/governor_state.S's own header comment has
     * the full "why") -- a genuinely separate hardware bus master
     * reads this buffer via its own path. */
    __asm__ volatile ("mcr p15, 0, %0, c7, c10, 5" :: "r"(0) : "memory");

    msg = ((unsigned int)mbox_buf & ~0xFu) | 8u; /* channel 8: property tags */

    for (i = 0; i < 100000u; i = i + 1) {
        if ((*status_reg & MBOX_FULL_BIT) == 0) {
            break;
        }
    }
    if (i == 100000u) {
        return 0u; /* timed out -- fail-safe: treat as not real */
    }

    *write_reg = msg;
    __asm__ volatile ("mcr p15, 0, %0, c7, c10, 5" :: "r"(0) : "memory");

    for (i = 0; i < 100000u; i = i + 1) {
        if (((*status_reg & MBOX_EMPTY_BIT) == 0) && (*read_reg == msg)) {
            break;
        }
    }
    if (i == 100000u) {
        return 0u; /* timed out -- fail-safe: treat as not real */
    }

    if (mbox_buf[1] != 0x80000000u) {
        return 0u; /* overall call itself failed -- fail-safe: treat as not real */
    }
    return (mbox_buf[5] != QEMU_FIRMWARE_REVISION_FINGERPRINT) ? 1u : 0u;
}

/* Probes once (the mailbox round trip costs real time -- no reason to
 * repeat it across this file's 3 call sites), caches the result. */
static unsigned int stage0_detect_real_hardware(void) {
    static unsigned int done = 0;
    static unsigned int result = 0;
    if (!done) {
        result = stage0_mbox_probe_is_real_hardware();
        done = 1;
    }
    return result;
}

/* 2026-10-24 follow-up (real-HW SHA-mismatch halt investigation): this
 * used to be armed exactly once, right before the final jump -- it
 * only ever covered a hang in the JUMPED-TO kernel, never any failure
 * inside stage0_main() itself. Every stage0_fault() call site (SD init
 * failure, missing/corrupt slot-state, invalid length, a real SD read
 * failure, or a SHA-256 mismatch -- this file's own header comment's
 * step 5 already notes a mismatch is "treated exactly like a failed
 * boot attempt") used to halt with `for(;;){}` and NOTHING armed,
 * because the attempt_count/bootlimit write-back in step 4 already
 * happens BEFORE any of those checks -- so the one thing missing for
 * every one of them to converge to the other slot automatically,
 * exactly like a hung kernel already does, was a reset. Now called at
 * the very top of stage0_main() (covering SD init + both slot-state
 * reads) and re-armed again right before the kernel block-read loop
 * and right before the SHA-256 compute -- same "kick at every real
 * phase boundary instead of guessing one combined worst-case" lesson
 * kernel_main.vani's own watchdog_kick() history already learned the
 * hard way (see WATCHDOG_ENABLE_FOR_REAL_HARDWARE's 2->10 second
 * widening comment there), applied here from the start instead of
 * discovering each gap one real-HW boot at a time.
 *
 * Same BCM2835 PM_WDOG/PM_RSTC register protocol as kernel_main.vani's
 * own watchdog_arm (PM_RSTC=0x2010001C, PM_WDOG=0x20100024, password
 * 0x5A000000 required in the top byte of every write to either
 * register or the write is silently ignored, ticks run at a fixed
 * 65536Hz independent of any scheduler tick period) -- reusing the
 * exact proven sequence, not re-deriving it. 15 seconds (983040 =
 * 15<<16 ticks) is comfortably under the register's own 0xFFFFF-tick
 * (~16s) ceiling -- generous margin above the ~200ms this file's own
 * real-HW logs show boot.S's prologue + mmu_init + sdhost_init take,
 * and (new) each of the SD-block-read-loop and SHA-256-compute phases
 * individually, even though none of those three has been directly
 * measured on real hardware yet -- the same honest gap this comment's
 * own prior version had for the original single phase it covered,
 * closed the same way: re-arming per phase means a real measurement
 * proving one phase needs more than 15s only requires widening that
 * phase's own window, not re-deriving a new combined ceiling. */
#define PM_RSTC 0x2010001Cu
#define PM_WDOG 0x20100024u
static void stage0_arm_watchdog(void) {
    volatile unsigned int *rstc = (volatile unsigned int *)PM_RSTC;
    volatile unsigned int *wdog = (volatile unsigned int *)PM_WDOG;
    unsigned int password = 0x5A000000u;
    unsigned int wrcfg_clr = 0xFFFFFFCFu;
    unsigned int wrcfg_full_reset = 0x00000020u;
    unsigned int fifteen_seconds_in_ticks = 983040u; /* 15 << 16 */
    unsigned int cur;
    *wdog = password | (fifteen_seconds_in_ticks & 0xFFFFFu);
    /* 2026-10-23 audit (same class as the UART overrun-clear fix in
     * kernel_main.vani): `volatile` here only orders the compiler,
     * not the hardware -- this peripheral region is Shareable
     * Device memory, not Strongly Ordered. Negligible real risk
     * (PM_WDOG/PM_RSTC are independent registers and the watchdog
     * fires asynchronously seconds later regardless), added for
     * consistency with every other MMIO write-then-cross-register-
     * access site fixed this round. */
    __asm__ volatile ("mcr p15, 0, %0, c7, c10, 4" :: "r"(0) : "memory");
    cur = *rstc;
    *rstc = password | (cur & wrcfg_clr) | wrcfg_full_reset;
    __asm__ volatile ("mcr p15, 0, %0, c7, c10, 4" :: "r"(0) : "memory");
}

extern void u_putc(char c);
extern void u_puts(const char *s);
extern void u_hex32(unsigned int v);
extern int stage0_sd_init(void);
extern int stage0_sd_read_block(unsigned int block_num, void *buf);
extern int stage0_sd_write_block(unsigned int block_num, const void *buf);

struct sha256_ctx { unsigned int h[8]; unsigned char buf[64]; unsigned int buf_len; unsigned long long total_len; };
extern void sha256_init(struct sha256_ctx *ctx);
extern void sha256_update(struct sha256_ctx *ctx, const unsigned char *data, unsigned int len);
extern void sha256_finalize(struct sha256_ctx *ctx, unsigned char out[32]);

/* Standard IEEE 802.3 / zlib CRC32 (reflected, poly 0xEDB88320),
 * bit-by-bit -- matches test/kernel_slot_layout.py's zlib.crc32
 * exactly, needed since this record crosses the host-tool/stage-0
 * boundary and must use the identical algorithm on both sides. Runs
 * once per boot over a 96-byte record; a table-based version would
 * only save microseconds nobody will ever notice here. */
static unsigned int crc32_bytes(const unsigned char *data, unsigned int len) {
    unsigned int crc = 0xFFFFFFFFu;
    unsigned int i, j;
    for (i = 0; i < len; i = i + 1) {
        crc = crc ^ data[i];
        for (j = 0; j < 8; j = j + 1) {
            if (crc & 1u) {
                crc = (crc >> 1) ^ 0xEDB88320u;
            } else {
                crc = crc >> 1;
            }
        }
    }
    return crc ^ 0xFFFFFFFFu;
}

static unsigned int read_u32_le(const unsigned char *buf, unsigned int off) {
    return (unsigned int)buf[off]
         | ((unsigned int)buf[off + 1] << 8)
         | ((unsigned int)buf[off + 2] << 16)
         | ((unsigned int)buf[off + 3] << 24);
}

static void write_u32_le(unsigned char *buf, unsigned int off, unsigned int v) {
    buf[off] = (unsigned char)v;
    buf[off + 1] = (unsigned char)(v >> 8);
    buf[off + 2] = (unsigned char)(v >> 16);
    buf[off + 3] = (unsigned char)(v >> 24);
}

/* 2026-11-08 (SD-wedge/crash-loop investigation follow-up): PM_RSTS is
 * PM_RSTC's sibling status register (same BCM2835 PM block, one word
 * apart -- 0x2010001C/0x20100020/0x20100024 are PM_RSTC/PM_RSTS/PM_WDOG
 * in that order), read-only here, no password needed. Its even-numbered
 * "partition" bits only ever get SET by a prior PM_RSTC write (ours or
 * the firmware's) -- a real power-on/brown-out clears the whole PM
 * block, including this register, back to 0, since it lives in the
 * core power domain that a brown-out actually removes power from. So a
 * nonzero value here means SOME software PM_RSTC write happened before
 * this boot (this project's own watchdog, when armed, or the firmware's
 * own reset-to-partition convention); an all-zero value is consistent
 * with a genuine power-on/brown-out, which this codebase previously had
 * no way to distinguish from a software-triggered reset at all (see
 * project_dhruva_sd_wedge_sentinel_correlation_2026_10_18's own "NEW
 * DATA POINT" entry -- this read is that entry's recommended next
 * diagnostic step). Diagnostic only: printed, not acted on -- the
 * existing attempt_count/bootlimit/last_reset_reason heuristic below is
 * unchanged by this. */
#define PM_RSTS 0x20100020u
static unsigned int stage0_read_pm_rsts(void) {
    volatile unsigned int *rsts = (volatile unsigned int *)PM_RSTS;
    return *rsts;
}

/* Task #308 follow-up ("I need unattended debugging"/"reset reason"):
 * REASON_* values for last_reset_reason below -- see test/kernel_
 * slot_layout.py's own matching struct comment for the on-disk byte
 * offset. Backward-compatible: an old record's zeroed reserved byte
 * already decodes as REASON_POWER_ON. */
#define REASON_POWER_ON 0u
#define REASON_CLEAN_REBOOT 1u
#define REASON_WATCHDOG_OR_HANG 2u
#define REASON_AUTO_FALLBACK 3u

struct slot_state {
    unsigned int generation;
    unsigned char active_slot;
    unsigned char preferred_slot;
    unsigned char last_reset_reason;
    unsigned int attempt_count;
    unsigned int bootlimit;
    unsigned char slot_a_ready;
    unsigned char slot_b_ready;
    unsigned int slot_a_len;
    unsigned int slot_b_len;
    unsigned char slot_a_sha256[32];
    unsigned char slot_b_sha256[32];
};

/* Parses+validates one 512-byte slot-state block (magic + CRC32 over
 * bytes 0..95, exact layout matching test/kernel_slot_layout.py's
 * _STRUCT_FMT). Returns 1 if valid (fills *out), 0 otherwise. */
static int parse_slot_state(const unsigned char *raw, struct slot_state *out) {
    unsigned int magic = read_u32_le(raw, 0);
    unsigned int crc_stored = read_u32_le(raw, 96);
    unsigned int crc_actual;
    int i;
    if (magic != 0x44485342u) return 0;
    crc_actual = crc32_bytes(raw, 96);
    if (crc_actual != crc_stored) return 0;

    out->generation = read_u32_le(raw, 4);
    out->active_slot = raw[8];
    out->preferred_slot = raw[9];
    out->last_reset_reason = raw[10];
    out->attempt_count = read_u32_le(raw, 12);
    out->bootlimit = read_u32_le(raw, 16);
    out->slot_a_ready = raw[20];
    out->slot_b_ready = raw[21];
    out->slot_a_len = read_u32_le(raw, 24);
    out->slot_b_len = read_u32_le(raw, 28);
    for (i = 0; i < 32; i = i + 1) {
        out->slot_a_sha256[i] = raw[32 + i];
        out->slot_b_sha256[i] = raw[64 + i];
    }
    return 1;
}

/* Serializes *s into a fresh 512-byte block (zero-padded past byte
 * 100), computing the CRC32 over the resulting bytes 0..95 -- the
 * write-side mirror of parse_slot_state, matching test/kernel_slot_
 * layout.py's pack_state byte-for-byte. */
static void build_slot_state(const struct slot_state *s, unsigned char *out) {
    unsigned int crc;
    int i;
    for (i = 0; i < (int)BLOCK_SIZE; i = i + 1) out[i] = 0;
    write_u32_le(out, 0, 0x44485342u);
    write_u32_le(out, 4, s->generation);
    out[8] = s->active_slot;
    out[9] = s->preferred_slot;
    out[10] = s->last_reset_reason;
    write_u32_le(out, 12, s->attempt_count);
    write_u32_le(out, 16, s->bootlimit);
    out[20] = s->slot_a_ready;
    out[21] = s->slot_b_ready;
    write_u32_le(out, 24, s->slot_a_len);
    write_u32_le(out, 28, s->slot_b_len);
    for (i = 0; i < 32; i = i + 1) {
        out[32 + i] = s->slot_a_sha256[i];
        out[64 + i] = s->slot_b_sha256[i];
    }
    crc = crc32_bytes(out, 96);
    write_u32_le(out, 96, crc);
}

void stage0_fault(unsigned int code) {
    u_puts("\nstage0: FATAL, halting (code=0x");
    u_hex32(code);
    u_puts(")\n");
    for (;;) { }
}

/* BUG FOUND 2026-11-09 (real-HW board-hang incident) -- see this
 * function's own call sites below for the full "why": stage0_sd_
 * read_block has no retry of its own (a single transient CMD17 FAIL/
 * FIFO-timeout/FSM-timeout/SDHSTS-error is an immediate, unretried
 * -9), and every caller in this file used to treat that -9 as
 * immediately fatal (or, for the slot-state reads, immediately fell
 * back to the OTHER copy/a fresh blank state -- not wrong exactly, but
 * needlessly pessimistic for a condition a bare reinit-and-retry
 * clears most of the time on real hardware, per kernel_main.vani's own
 * much more battle-tested sdhost_read_block). 3 attempts, re-running
 * stage0_sd_init() (full card reinit, already proven safe to call
 * repeatedly) between failures -- no backoff/speed-stepping, this
 * loader has no clock-speed concept to step down unlike sdhost_init_
 * at_speed. Returns the last attempt's own result code (0 or -9). */
/* BUG FOUND 2026-11-09 (live real-HW retest, same day, right after
 * this function's own first deployment): the FIRST version of this
 * retry loop never re-armed the watchdog between attempts -- the
 * outer load loop's own re-arm only fires every 512 blocks (~every
 * 256KiB), not on every iteration, so a single block whose OWN retry
 * ladder runs long (stage0_sd_init() is a full card reinit; a
 * genuinely wedged FIFO can burn through stage0_sd_read_block's own
 * 20-million-iteration room_wait_iters busy-spin for real, non-
 * trivial wall-clock time) could spend more than the watchdog's 15s
 * window entirely INSIDE this one retry loop, between re-arm
 * checkpoints -- the watchdog would then fire and reset the board
 * PRECISELY BECAUSE this retry logic was given more total time-at-
 * risk without more watchdog coverage to match, the opposite of what
 * a resilience fix should do. Confirmed live: adding this retry loop
 * made a previously-recoverable-in-practice stall into a reproducible
 * reset-into-stuck-reload loop on the very next real-HW test. Re-arm
 * before every attempt (including the first -- matches the outer
 * loop's own "kick before risk" ordering, not "kick after already
 * spending time"), not just between them. */
static int stage0_sd_read_block_retry(unsigned int block_num, void *buf) {
    int rc = -9;
    int attempt;
    for (attempt = 0; attempt < 3 && rc != 0; attempt = attempt + 1) {
        if (stage0_detect_real_hardware()) {
            stage0_arm_watchdog();
        }
        if (attempt > 0) {
            stage0_sd_init();
        }
        rc = stage0_sd_read_block(block_num, buf);
    }
    return rc;
}

void stage0_main(void) {
    static unsigned char block_buf[BLOCK_SIZE];
    struct slot_state a_state, b_state, chosen;
    int have_a, have_b, have_chosen;
    unsigned int stale_block;
    unsigned int base_block, len_bytes, nblocks, i;
    unsigned char *dest;
    unsigned char *expect_sha256;
    int rc;

    u_puts("\nstage0: A/B kernel-slot loader starting\n");

    u_puts("stage0: PM_RSTS=0x");
    u_hex32(stage0_read_pm_rsts());
    u_puts(" (nonzero implies a prior software PM_RSTC write; all-zero is consistent with a real power-on/brown-out)\n");

    if (stage0_detect_real_hardware()) {
        stage0_arm_watchdog();
    }

    rc = stage0_sd_init();
    if (rc != 0) {
        u_puts("stage0: SD init failed, stage=");
        u_hex32((unsigned int)rc);
        u_puts("\n");
        stage0_fault(0xDEAD0001u);
    }

    rc = stage0_sd_read_block_retry(SLOT_STATE_BLOCK_A, block_buf);
    have_a = (rc == 0) && parse_slot_state(block_buf, &a_state);
    rc = stage0_sd_read_block_retry(SLOT_STATE_BLOCK_B, block_buf);
    have_b = (rc == 0) && parse_slot_state(block_buf, &b_state);

    have_chosen = 0;
    stale_block = SLOT_STATE_BLOCK_B;
    if (have_a && have_b) {
        if (a_state.generation >= b_state.generation) {
            chosen = a_state;
            stale_block = SLOT_STATE_BLOCK_B;
        } else {
            chosen = b_state;
            stale_block = SLOT_STATE_BLOCK_A;
        }
        have_chosen = 1;
    } else if (have_a) {
        chosen = a_state;
        stale_block = SLOT_STATE_BLOCK_B;
        have_chosen = 1;
    } else if (have_b) {
        chosen = b_state;
        stale_block = SLOT_STATE_BLOCK_A;
        have_chosen = 1;
    }

    if (!have_chosen) {
        u_puts("stage0: no valid slot-state record found (blocks ");
        u_hex32(SLOT_STATE_BLOCK_A);
        u_puts("/");
        u_hex32(SLOT_STATE_BLOCK_B);
        u_puts(") -- fresh/corrupt card, nothing to boot\n");
        stage0_fault(0xDEAD0002u);
    }

    /* Task #308 follow-up ("I need unattended debugging"/"reset
     * reason"): capture the record's state exactly as read, BEFORE
     * this boot's own increment/fallback logic touches it, so the
     * reason computed below reflects what actually happened to the
     * PREVIOUS boot of this slot, not this one. prior_attempt_count
     * > 0 means the previous boot never reached kernel_slot_mark_
     * boot_good() (which always resets it to 0 on success) --
     * i.e. it was interrupted, by a hang+watchdog, a crash, or a raw
     * power loss, never a clean exit. prior_reason carries forward
     * whatever the kernel's own `reboot` shell command may have just
     * written right before resetting (REASON_CLEAN_REBOOT) -- the one
     * case prior_attempt_count alone can't distinguish, since a
     * deliberate reboot after a fully healthy boot also has
     * attempt_count==0. */
    unsigned int prior_attempt_count = chosen.attempt_count;
    unsigned char prior_reason = chosen.last_reset_reason;

    /* Step 2/3: increment the current active slot's attempt counter;
     * flip to the other slot if it's exhausted the bootlimit and the
     * other slot is ready. */
    chosen.attempt_count = chosen.attempt_count + 1;
    u_puts("stage0: active_slot=");
    u_putc(chosen.active_slot == 0 ? 'A' : 'B');
    u_puts(" attempt_count=");
    u_hex32(chosen.attempt_count);
    u_puts(" bootlimit=");
    u_hex32(chosen.bootlimit ? chosen.bootlimit : DEFAULT_BOOTLIMIT);
    u_puts("\n");

    int fell_back = 0;
    {
        unsigned int bootlimit = chosen.bootlimit ? chosen.bootlimit : DEFAULT_BOOTLIMIT;
        if (chosen.attempt_count > bootlimit) {
            unsigned char other_ready = (chosen.active_slot == 0) ? chosen.slot_b_ready : chosen.slot_a_ready;
            if (other_ready) {
                u_puts("stage0: bootlimit exceeded, falling back to slot ");
                chosen.active_slot = (chosen.active_slot == 0) ? 1 : 0;
                u_putc(chosen.active_slot == 0 ? 'A' : 'B');
                u_puts("\n");
                chosen.attempt_count = 0;
                fell_back = 1;
            } else {
                u_puts("stage0: bootlimit exceeded but other slot not ready, retrying active slot anyway\n");
            }
        }
    }

    /* Task #308 follow-up: decide this boot's own reset reason, for
     * the NEXT kernel boot to read back (see the "resetreason" shell
     * command, kernel_main.vani) -- precedence matches how
     * informative each case is: an auto-fallback is always worth
     * flagging even if it happens to follow a clean reboot (which
     * can't itself explain exhausting bootlimit); a clean reboot only
     * "counts" once, consumed here so the NEXT-next boot defaults
     * back to power-on rather than claiming every future boot was
     * also a clean reboot. */
    if (fell_back) {
        chosen.last_reset_reason = REASON_AUTO_FALLBACK;
    } else if (prior_reason == REASON_CLEAN_REBOOT) {
        chosen.last_reset_reason = REASON_CLEAN_REBOOT;
    } else if (prior_attempt_count > 0) {
        chosen.last_reset_reason = REASON_WATCHDOG_OR_HANG;
    } else {
        chosen.last_reset_reason = REASON_POWER_ON;
    }

    chosen.generation = chosen.generation + 1;

    build_slot_state(&chosen, block_buf);
    rc = stage0_sd_write_block(stale_block, block_buf);
    if (rc != 0) {
        u_puts("stage0: WARNING slot-state write-back failed (block ");
        u_hex32(stale_block);
        u_puts("), continuing anyway\n");
    }

    /* 2026-11-30: load + verify, with ONE immediate fallback. If the active
     * slot fails its length, read or SHA-256 check and the other slot is
     * ready, mark the failed slot not-ready, persist that, and boot the
     * other slot in this same pass -- instead of halting and letting the
     * watchdog burn the whole boot limit first (seen on real HW 2026-11-30:
     * a half-overwritten slot cost three dead boots). */
    {
    int load_try;
    for (load_try = 0; load_try < 2; load_try = load_try + 1) {
    unsigned int fail = 0u;
    if (chosen.active_slot == 0) {
        base_block = SLOT_A_BASE_BLOCK;
        len_bytes = chosen.slot_a_len;
        expect_sha256 = chosen.slot_a_sha256;
    } else {
        base_block = SLOT_B_BASE_BLOCK;
        len_bytes = chosen.slot_b_len;
        expect_sha256 = chosen.slot_b_sha256;
    }

    if (len_bytes == 0 || len_bytes > SLOT_SIZE_BYTES) {
        u_puts("stage0: active slot has invalid recorded length\n");
        fail = 0xDEAD0003u;
    }

    if (fail == 0u) {
    u_puts("stage0: loading len=0x");
    u_hex32(len_bytes);
    u_puts("\n");

    if (stage0_detect_real_hardware()) {
        stage0_arm_watchdog();
    }

    /* 2026-10-24 follow-up (real-HW reboot-loop found live, same day as
     * the fix below's own predecessor): arming once before this loop
     * and once before the SHA-256 compute, each with a single fixed
     * 15-second budget, was the SAME "guess one combined worst-case"
     * mistake kernel_main.vani's own watchdog_kick() history already
     * made and fixed once (see stage0_arm_watchdog's own comment) --
     * just one level more specific this time: a real-HW boot with this
     * exact fix armed came back attempt_count climbing every few
     * seconds, dying silently after "loading len=..." with NO error
     * ever printed (not a stage0_fault() -- those always print first),
     * which only fits the watchdog itself firing mid-read/mid-hash,
     * before either phase could finish OR legitimately fail with a
     * message. Neither phase's real duration on this hardware has
     * ever been directly measured (this file's own prior comment
     * already admitted that gap) -- rather than guess a second,
     * larger number and risk being wrong again, re-arm every 512
     * blocks (256KiB) here and every chunk in the SHA-256 loop below,
     * so no single uninterrupted stretch between kicks depends on a
     * guess about total throughput at all, the same fix shape as
     * kernel_main.vani's own many watchdog_kick() call sites threaded
     * through its own long phases rather than one upfront arm. */
    nblocks = (len_bytes + BLOCK_SIZE - 1u) / BLOCK_SIZE;
    dest = (unsigned char *)REAL_KERNEL_LOAD_ADDR;
    for (i = 0; i < nblocks; i = i + 1) {
        if (stage0_detect_real_hardware()) {
            if ((i & 511u) == 0u) {
                stage0_arm_watchdog();
            }
        }
        /* See stage0_sd_read_block_retry's own header comment for the
         * full "why" -- this exact, unretried call was what a real
         * board actually hit mid-session, halting with no recovery
         * path short of a physical power cycle. */
        rc = stage0_sd_read_block_retry(base_block + i, block_buf);
        if (rc != 0) {
            u_puts("stage0: read failed at block offset ");
            u_hex32(i);
            u_puts("\n");
            fail = 0xDEAD0004u;
            break;
        }
        {
            unsigned int b;
            for (b = 0; b < BLOCK_SIZE; b = b + 1) {
                dest[b] = block_buf[b];
            }
        }
        dest = dest + BLOCK_SIZE;
    }

    if (stage0_detect_real_hardware()) {
        stage0_arm_watchdog();
    }

    }
    if (fail == 0u) {
        struct sha256_ctx ctx;
        unsigned char actual[32];
        int match;
        unsigned int sha_chunk = 262144u; /* 256KiB -- see this block's
                                            * own re-arm comment above;
                                            * sha256_update is a real
                                            * streaming/incremental API
                                            * (sha256_finalize's own
                                            * padding already calls it
                                            * multiple times), so
                                            * chunking the real payload
                                            * through it here changes
                                            * nothing about the digest,
                                            * only how often this loop
                                            * gets a chance to re-arm. */
        unsigned int sha_off = 0u;
        sha256_init(&ctx);
        while (sha_off < len_bytes) {
            unsigned int this_len = len_bytes - sha_off;
            if (this_len > sha_chunk) {
                this_len = sha_chunk;
            }
            if (stage0_detect_real_hardware()) {
                stage0_arm_watchdog();
            }
            sha256_update(&ctx, (const unsigned char *)(unsigned long)(REAL_KERNEL_LOAD_ADDR + sha_off), this_len);
            sha_off = sha_off + this_len;
        }
        sha256_finalize(&ctx, actual);
        match = 1;
        for (i = 0; i < 32; i = i + 1) {
            if (actual[i] != expect_sha256[i]) { match = 0; break; }
        }
        if (!match) {
            u_puts("stage0: payload SHA-256 mismatch, refusing to jump\n");
            fail = 0xDEAD0006u;
        }
    }

    if (fail == 0u) {
        break;
    }
    {
        unsigned char other_ready = (chosen.active_slot == 0) ? chosen.slot_b_ready : chosen.slot_a_ready;
        if (load_try == 0 && other_ready) {
            u_puts("stage0: slot ");
            u_putc(chosen.active_slot == 0 ? 'A' : 'B');
            u_puts(" failed verification, falling back to slot ");
            u_putc(chosen.active_slot == 0 ? 'B' : 'A');
            u_puts(" now\n");
            if (chosen.active_slot == 0) {
                chosen.slot_a_ready = 0;
            } else {
                chosen.slot_b_ready = 0;
            }
            chosen.active_slot = (chosen.active_slot == 0) ? 1 : 0;
            chosen.attempt_count = 0;
            chosen.last_reset_reason = REASON_AUTO_FALLBACK;
            chosen.generation = chosen.generation + 1;
            /* the record written above is now the newest; put this update
             * in the OTHER (older) state block */
            stale_block = (stale_block == SLOT_STATE_BLOCK_A) ? SLOT_STATE_BLOCK_B : SLOT_STATE_BLOCK_A;
            build_slot_state(&chosen, block_buf);
            if (stage0_sd_write_block(stale_block, block_buf) != 0) {
                u_puts("stage0: WARNING fallback slot-state write failed, continuing\n");
            }
            continue;
        }
    }
    stage0_fault(fail);
    }
    }

    /* TASK #352 FIX (2026-10-12, real-HW dress rehearsal): a fresh
     * multi-boot real-HW capture after the mmu_init.S ISB fix showed a
     * NEW failure mode, distinct from (and earlier than) the mmu_init
     * hang this same investigation already fixed twice: some boots
     * now hang with ZERO UART output at all -- not even boot.S's own
     * very first RAW_DIAG_PUTC('A') -- immediately after this
     * function's own "verified, jumping to 0x00200000" line, which
     * DOES print successfully every time. That boundary is exactly
     * where this function stops controlling memory (the block-copy
     * loop above, writing the just-read kernel payload byte-for-byte
     * into RAM at REAL_KERNEL_LOAD_ADDR) and starts trusting it (the
     * jump below, fetching instructions from that same address) --
     * with NO barrier of any kind between the two, unlike every other
     * place in this codebase that writes code/tables it's about to
     * rely on (stage0_entry.S's own defensive invalidate above;
     * mmu_init.S's SCTLR-enable ISB fix, same commit series). Real
     * bootloaders universally insert exactly this barrier before
     * jumping into freshly-loaded code (U-Boot's own `bootm`/`go`,
     * the Linux zImage decompressor) -- its absence here was a real
     * gap, not a defensive guess. QEMU's TCG core has no write-buffer
     * or instruction-prefetch model at all, so a race between the
     * last written byte actually reaching memory and the CPU fetching
     * from that same address as code is invisible under every one of
     * this session's QEMU-verified tests by construction -- same
     * class of QEMU-vs-real-HW divergence as the two fixes before it,
     * which also explains why this only ever showed up intermittently
     * on real hardware, never in QEMU.
     *
     * Same instruction sequence as stage0_entry.S's own defensive
     * invalidate (that file's own comment for why each one matters):
     * DSB (drain the write buffer -- the actual fix for this specific
     * race), then I+D cache invalidate, TLB invalidate, branch-
     * predictor invalidate, and ISB (flush prefetch buffer) -- belt
     * and suspenders, not just the one instruction theoretically
     * required, matching this project's own established convention
     * for "about to trust memory state I'm not certain is settled". */
    __asm__ volatile (
        "mov r0, #0\n"
        "mcr p15, 0, r0, c7, c10, 4\n"
        "mcr p15, 0, r0, c7, c7, 0\n"
        "mcr p15, 0, r0, c8, c7, 0\n"
        "mcr p15, 0, r0, c7, c5, 6\n"
        "mcr p15, 0, r0, c7, c10, 4\n"
        "mcr p15, 0, r0, c7, c5, 4\n"
        ::: "r0", "memory"
    );

    u_puts("stage0: verified, jumping to 0x00200000\n");

    if (stage0_detect_real_hardware()) {
        stage0_arm_watchdog();
    }

    {
        /* Task #308 follow-up: pack the reset reason into the upper
         * byte of the r0 handoff, slot index unchanged in the low
         * byte -- boot/rpi1/boot.S's own getter masks each back out
         * separately (see its own comment). */
        void (*entry)(unsigned int) = (void (*)(unsigned int))REAL_KERNEL_LOAD_ADDR;
        entry(((unsigned int)chosen.last_reset_reason << 8) | (unsigned int)chosen.active_slot);
    }

    /* Never reached -- entry() does not return. */
    stage0_fault(0xDEAD0005u);
}
