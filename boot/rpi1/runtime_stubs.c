/* Dhruva Phase 0 -- minimal freestanding C-ABI runtime stubs.
 *
 * Not driver or OS code -- glue satisfying an assumption baked into
 * vani's own generated runtime-support code, which expects a hosted
 * libc underneath it: str_len_bytes() calls strlen(), and the
 * compiler-inserted bounds-check panic path (__intent_trap) calls
 * dprintf()+exit(). On a target with no libc at all, those three
 * symbols must exist or nothing links -- same category of unavoidable
 * exception as boot.S, not a "from scratch in vani" violation, since
 * vani itself can't express a C-ABI varargs function.
 */

typedef unsigned long size_t;

size_t strlen(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

/* Phase 4 task #10 -- pulled in transitively: linking -lgcc for
 * __aeabi_ldivmod (ARMv6 has no hardware integer divide, needed once
 * the expression evaluator started dividing i64s) drags in libgcc's
 * unwind-arm.o as a side effect of static-archive linking granularity,
 * which references memcpy from its (dead-code-for-us) exception-
 * propagation path. Same category as strlen/dprintf/exit above: a
 * hosted-libc assumption baked into code we didn't write, not
 * something to route around. */
void *memcpy(void *dst, const void *src, size_t n) {
    unsigned char *d = (unsigned char*)dst;
    const unsigned char *s = (const unsigned char*)src;
    size_t i = 0;
    while (i < n) {
        d[i] = s[i];
        i = i + 1;
    }
    return dst;
}

/* Raw MMIO UART output -- same PL011 register addresses/protocol as
 * dhruva_oom_puts below. Declared here (ahead of their real
 * definitions later in this file) so dprintf() can use them; this
 * needs to work even if vani's own generated code is in a state too
 * corrupted to trust calling back into (matches boot/rpi1/vectors.S's
 * fault handlers and dhruva_oom_puts's own reasoning). */
static void dhruva_dprintf_putc(char c) {
    volatile unsigned int *uart_fr = (volatile unsigned int *)0x20201018;
    volatile unsigned int *uart_dr = (volatile unsigned int *)0x20201000;
    while ((*uart_fr) & 0x20) {
        /* wait while TX FIFO full (FR bit 5) */
    }
    *uart_dr = (unsigned int)(unsigned char)c;
}

extern long long uart_txq_flush_sync(void);
static void dhruva_dprintf_puts(const char *s) {
    (void)uart_txq_flush_sync();   /* 2026-12-01: send what the TX queue still holds first */
    while (*s != '\0') {
        dhruva_dprintf_putc(*s);
        s = s + 1;
    }
}

static void dhruva_dprintf_put_i64(long long v) {
    char digits[24];
    int n = 0;
    unsigned long long uv;
    if (v < 0) {
        dhruva_dprintf_putc('-');
        uv = (unsigned long long)(-v);
    } else {
        uv = (unsigned long long)v;
    }
    if (uv == 0) {
        dhruva_dprintf_putc('0');
        return;
    }
    while (uv > 0) {
        digits[n] = (char)('0' + (uv % 10));
        uv = uv / 10;
        n = n + 1;
    }
    while (n > 0) {
        n = n - 1;
        dhruva_dprintf_putc(digits[n]);
    }
}

/* BUG found via the round-61 "long-running computation stalls
 * permanently" investigation (2026-08-30): this was previously a
 * total no-op, so EVERY compiler-inserted runtime safety trap
 * (__intent_trap -- array-bounds check, checked-arithmetic overflow,
 * division by zero, shift-range, and custom `assert "msg"` failures;
 * see vani-compiler's ssa_backend_llvm.rs) printed nothing at all
 * before exit()'s own `while(1){}` halt loop, making every one of
 * those traps look like an unexplained permanent freeze instead of a
 * diagnosable panic. __intent_trap only ever calls
 * `dprintf(2, <fixed message string, already newline-terminated>)`
 * with zero variadic args; the one other real call site
 * (`intent_assert_fail`, for a custom assert message) calls
 * `dprintf(2, "assertion failed: %s\n", <msg ptr>)` -- exactly one
 * `%s`. This handles both shapes (plus %d/%lld as cheap insurance for
 * any future call site) without pulling in a hosted vsnprintf; it
 * does not need to be a general-purpose printf. */
int dprintf(int fd, const char *fmt, ...) {
    (void)fd;
    __builtin_va_list ap;
    __builtin_va_start(ap, fmt);
    while (*fmt != '\0') {
        if (*fmt == '%' && *(fmt + 1) != '\0') {
            fmt = fmt + 1;
            if (*fmt == 's') {
                const char *s = __builtin_va_arg(ap, const char *);
                dhruva_dprintf_puts(s);
            } else if (*fmt == 'd' || *fmt == 'l') {
                /* Accept %d, %ld, %lld -- all read as a 64-bit value;
                 * on this ABI va_arg for any integer type narrower
                 * than the register width is still promoted/read as
                 * a full word, and every real caller in this codebase
                 * only ever passes i64/int64_t. */
                while (*fmt == 'l') {
                    fmt = fmt + 1;
                }
                long long v = __builtin_va_arg(ap, long long);
                dhruva_dprintf_put_i64(v);
            } else {
                dhruva_dprintf_putc('%');
                dhruva_dprintf_putc(*fmt);
            }
        } else {
            dhruva_dprintf_putc(*fmt);
        }
        fmt = fmt + 1;
    }
    __builtin_va_end(ap);
    return 0;
}

/* TASK #352/#353 FOLLOW-UP (2026-10-12): a real-HW "integer overflow
 * in u32 add" panic fired live during this round's own Phase 6
 * drilling (kernelslot status, real board, idle shell after DHCP) --
 * __intent_trap's own dprintf(2, msg) above already prints WHICH
 * overflow class fired, but with the message string deduplicated
 * across all ~215 call sites of this exact kind in kernel_main.vani
 * (confirmed via build/kernel_main.ll: one shared
 * @.msg.ovf.u32.add global, all call sites emit the identical
 * pointer), that single line can't say WHICH one. Static analysis of
 * all 215 candidates without a live repro or debugger wasn't
 * conclusive enough to safely guess-fix one blind.
 *
 * FIRST VERSION of this fix (same commit series) printed the raw `lr`
 * register here and was WRONG -- confirmed by a real repro landing at
 * the same address (0x00206EC8) every time, and `objdump -d` against
 * the exact deployed binary showing why: @__intent_trap's own LLVM IR
 * says `alwaysinline`, but this build does NOT actually inline it --
 * it's a real, single shared function (confirmed: `nm` gives it its
 * own symbol, called via plain `bl __intent_trap` from every site).
 * `lr` at exit()'s own entry is therefore always just "the return
 * address right after __intent_trap's OWN `bl exit`" -- constant,
 * telling nothing about which of the 215 call sites actually fired.
 *
 * The real answer is one frame further up: __intent_trap's prologue
 * (`push {fp, lr}`, confirmed via objdump) saves ITS OWN incoming lr
 * -- the actual overflow call site -- on its stack frame, 4 bytes
 * above where it set its own sp. exit() never disturbs that frame
 * (its own prologue only pushes further below); its own `fp` (set by
 * its prologue's `add fp, sp, #4`, also confirmed via objdump) sits
 * exactly 4 bytes below __intent_trap's own post-push sp. Working
 * through the arithmetic once, concretely, rather than guessing a
 * second time: __intent_trap's post-push sp = exit()'s own fp + 4;
 * __intent_trap's saved lr lives at (that sp) + 4 = exit()'s fp + 8.
 * That is the address actually read below. */
/* 2026-11-16 real-HW incident: a real panic here (an out-of-bounds
 * bounds-check trap, now fixed at its own source -- see kernel_main.
 * vani's wifi_heap_to_fixed256 callers) left the board completely
 * unresponsive to UART for several minutes with no auto-recovery, even
 * though kernel_main.vani's own periodic watchdog_kick() calls (gated
 * by WATCHDOG_ENABLE_FOR_REAL_HARDWARE) should have left a 15-second
 * countdown already running right up to the crash. The exact reason
 * that countdown never fired was not conclusively found (every
 * register/address/protocol involved matches Linux's own bcm2835_wdt
 * driver exactly, confirmed line-for-line) -- but relying ENTIRELY on
 * "whatever the last periodic kick from normal, now-abandoned vani
 * code happened to arm" is fragile by construction: it depends on
 * nothing having gone wrong anywhere in that call chain, for an event
 * (a panic) that by definition means something already has. This
 * halt loop is the one place EVERY possible panic in this whole kernel
 * funnels through, so it's also the one place a LAST, independent,
 * minimal recovery attempt can cover every panic uniformly rather than
 * depending on each panic site's own surrounding code having kicked
 * recently enough.
 *
 * Duplicates watchdog_arm's own PM_WDOG/PM_RSTC register protocol
 * directly in C (same reasoning as dhruva_dprintf_putc's own raw UART
 * access above: this must work even when vani's own generated code is
 * in a state too corrupted to trust calling back into) rather than
 * calling the vani-side watchdog_arm, with a SHORT 2-second timeout --
 * once a panic has already happened there is no boot-phase grace
 * period left to protect, so faster recovery is strictly better than
 * the 15-second budget normal operation needs.
 *
 * REVISED 2026-11-21 (user: "auto detect qemu or real hw... so you
 * dont have to track manually"): used to be gated by a -D compile flag
 * (EXIT_WATCHDOG_ARM_FOR_REAL_HARDWARE, build.sh's own
 * ${RUNTIME_STUBS_CFLAGS:-} and build_real_hw.sh's own matching
 * STAGE0_CFLAGS convention), specifically BECAUSE this plain C file
 * had no visibility into kernel_main.vani's own WATCHDOG_ENABLE_FOR_
 * REAL_HARDWARE constant. That's no longer the blocker: the detection
 * now lives in boot/hwdetect_state.S, a separate assembly translation
 * unit this file already links against, so a plain `extern` call
 * works across that boundary same as any other cross-TU C call. QEMU's
 * raspi1ap still resets the whole emulated machine immediately on ANY
 * PM_RSTC write (unchanged reason this must still default OFF under
 * QEMU) -- hardware_is_real_hw_get() reads a flag kernel_main.vani set
 * once, early in boot, from a verified-against-QEMU's-real-source
 * mailbox probe (see that call site's own comment), fail-safe to 0
 * (don't arm) on any doubt. */
extern unsigned int hardware_is_real_hw_get(void);

/* 2026-11-27: set once a panic/FATAL has armed its last-resort reset.
 * watchdog_kick() (kernel_main.vani) checks it and stops kicking: tasks
 * run in USR mode, where the halting task cannot mask interrupts, so the
 * scheduler kept running the OTHER tasks -- 74 watchdog_kick() call sites,
 * each re-arming 15 s -- and the 2 s reset never fired (two real-HW halts,
 * 2026-11-16 panic and 2026-11-27 out-of-memory FATAL, neither recovered). */
static volatile unsigned int dhruva_fatal_halt_flag = 0;
long dhruva_fatal_halt_get(void) { return (long)dhruva_fatal_halt_flag; }

static void exit_panic_watchdog_arm(void) {
    dhruva_fatal_halt_flag = 1;
    volatile unsigned int *pm_rstc = (volatile unsigned int *)0x2010001C;
    volatile unsigned int *pm_wdog = (volatile unsigned int *)0x20100024;
    unsigned int pm_password = 0x5A000000u;
    unsigned int wrcfg_clr = 0xFFFFFFCFu;
    unsigned int wrcfg_full_reset = 0x00000020u;
    unsigned int two_seconds_in_ticks = 2u << 16; /* 65536 Hz, same tick rate as watchdog_arm's own header comment */
    unsigned int cur;

    *pm_wdog = pm_password | (two_seconds_in_ticks & 0xFFFFFu);
    cur = *pm_rstc;
    *pm_rstc = pm_password | (cur & wrcfg_clr) | wrcfg_full_reset;
}

/* 2026-11-28: callable from asm (swi_entry's privileged-SWI guard). */
void dhruva_panic_watchdog_arm_public(void) { exit_panic_watchdog_arm(); }

static void dhruva_halt_forever(void);   /* defined with dhruva_crit_enter, below */

void exit(int code) {
    (void)code;
    unsigned int exit_fp;
    __asm__ volatile ("mov %0, fp" : "=r" (exit_fp));
    unsigned int real_lr = *(unsigned int *)(exit_fp + 8);
    dhruva_dprintf_puts("panic caller LR=0x");
    {
        int shift = 28;
        while (shift >= 0) {
            unsigned int nib = (real_lr >> shift) & 0xF;
            char c = (nib < 10) ? (char)('0' + nib) : (char)('A' + (nib - 10));
            dhruva_dprintf_putc(c);
            shift = shift - 4;
        }
    }
    dhruva_dprintf_putc('\n');
    if (hardware_is_real_hw_get()) {
        dhruva_dprintf_puts("panic: arming a last-resort 2s watchdog reset before halting\n");
        exit_panic_watchdog_arm();
    }
    dhruva_halt_forever();
    while (1) {
        /* halt -- there is no OS to return to (unless the watchdog
         * arm above fires first on a real-HW build) */
    }
}

/* Dhruva Phase 1 -- minimal bump allocator for task stacks.
 *
 * Returns a genuine pointer -- corrected 2026-08-25. Earlier versions
 * returned a plain `long` out of a wrong assumption that vani's extern
 * "C" FFI couldn't carry raw pointer types across the boundary at all;
 * disproven by testing the actual LLVM IR, where `mut ref i64` lowers to
 * plain `i64*`, exactly the pointer-sized ABI slot this function's
 * result was already occupying either way. `void*` is the honest C-side
 * type for what this actually is now that the vani side calls it what
 * it is instead of routing it through a same-width integer.
 *
 * Deliberately a bump allocator, never freed -- matches the
 * architecture doc's Phase 1 call for a fixed-block allocator, not a
 * general heap: task stacks are allocated once at boot and live for
 * the process's whole lifetime.
 *
 * BUG (round 10 audit, 2026-08-27): 64KB was a Phase 1 guess, never
 * tied to any real hardware constraint -- QEMU's raspi1ap model (and
 * the real Pi 1 Model B it emulates) has 512MB of actual RAM; nothing
 * about this bare-metal image needs the heap capped this tight. It
 * quietly crept up over many rounds of self-tests and task-stack
 * growth until round 9's DHCP client (dhcp_self_test alone allocates
 * over a dozen buffers, boot-time-only but never freed like everything
 * else here) pushed measured usage to 65352/65536 bytes -- only 184
 * bytes of margin -- and round 10's own added dhcp_nak_self_test
 * tipped it over: task_e's first scheduled run allocates its own
 * ~1520 bytes of persistent scratch (gc_buf/compact_buf/
 * compact_path_buf/compact_data_buf, see kernel_main.vani), which
 * dhruva_alloc_bytes correctly returned null for once the heap was
 * exhausted -- and that null pointer got written through with no
 * check, corrupting memory and reproducing this project's own
 * previously-documented heap-exhaustion crash signature (PC landing
 * back at _start) via a new path. Found via phase4_milestone.py
 * showing 12 boot banners instead of 1 -- a genuine reboot loop, not
 * the settle-time timing flake this project has hit before. Fixed by
 * actually sizing the heap to the real constraint (there isn't one
 * worth worrying about at this image's scale) instead of continuing
 * to shave bytes off self-test buffers every time a new feature nudges
 * the total over some arbitrary line -- see kernel_main.vani's new
 * heap_usage_self_test for the permanent early-warning check this
 * fix added so a future round hits a loud, graded self-test failure
 * instead of a silent, hard-to-diagnose reboot loop. */
/* Round 68: 256KB -> 768KB. task_f's real stack (kernel_main.vani's
 * own stack_f_bytes, carved out of this same heap) had to grow past
 * what the old 256KB budget could accommodate with any real headroom
 * left -- see kernel_main.vani's own comment at stack_f_bytes for the
 * full "why". Comfortably affordable: this whole heap lives inside
 * mmu_init.S's one 1MB read-write section (0x00100000-0x001FFFFF)
 * alongside a handful of small .bss globals -- 768KB leaves ~256KB of
 * that section for everything else, nowhere close to the boundary. */
#define DHRUVA_HEAP_BYTES (768 * 1024)
static unsigned char dhruva_heap[DHRUVA_HEAP_BYTES];
static unsigned long dhruva_heap_used = 0;
/* Round 51: total number of dhruva_alloc_bytes calls so far (distinct
 * from dhruva_heap_used, which tracks BYTES) -- a cheap, always-
 * available "how many permanent allocations has this boot made"
 * counter for kernel_main.vani's `diagnose` command. */
static unsigned long dhruva_alloc_count = 0;
/* Round 51: fault-injection countdown for exercising the OOM-fatal
 * path (dhruva_oom_fatal below) deterministically under QEMU, rather
 * than only via the host harness's synthetic constructions (see
 * test/host_harness/) or genuine, hard-to-reproduce exhaustion. 0
 * means disarmed (the default -- production behavior is completely
 * unaffected unless a caller explicitly arms this). When armed to N,
 * the Nth subsequent dhruva_alloc_bytes call fails via dhruva_oom_
 * fatal regardless of whether real heap space remains -- a real,
 * unrecoverable halt, same as genuine exhaustion, deliberately not a
 * softer "return null" simulation, since round 45's whole point was
 * that a softer failure mode doesn't exist for this allocator. */
static unsigned long dhruva_fault_inject_alloc_countdown = 0;

/* BUG (Phase 4 task #9, found via a real crash-and-reboot loop only
 * visible under an event-driven interactive test, not a sleep-timed
 * one -- see test/shell_interactive_check.py's header): this bump
 * pointer's read-modify-write of dhruva_heap_used had no locking at
 * all. Harmless for as long as only one preemptible task ever called
 * this at real runtime (task_e/GC, Phase 3) -- every other caller was
 * kernel_main's own single-threaded setup, before start_multitasking
 * hands off to the scheduler. Once task_f (the shell) became a SECOND
 * independently-scheduled task that also calls this during normal
 * multitasking, the two could race: the timer tick can preempt this
 * function between reading dhruva_heap_used and writing its updated
 * value back, and if the task it switches to also calls this before
 * the first one resumes, both compute the same `aligned_used` and get
 * back OVERLAPPING pointers into the same heap region -- silent
 * corruption the instant either side writes through its "own" buffer,
 * observed as sporadic crashes (PC landing back at _start, the same
 * signature as every other memory-corruption bug this project has
 * hit) a few shell commands into a session, once GC's periodic wake
 * finally landed inside this window. Single-core bare metal, so a
 * short IRQ-disable around just the bookkeeping (not the zero-fill,
 * which only ever touches this call's own now-exclusive region) is
 * sufficient -- no real critical-section primitive needed.
 *
 * SECOND BUG in the first fix attempt: unconditionally re-enabling
 * IRQs (`cpsie i`) on the way out silently broke kernel_main's own
 * boot-time invariant that interrupts stay masked for the whole of
 * its single-threaded setup, only turning on via start_multitasking's
 * own deliberate final CPSR restore. kernel_main calls this function
 * many times during that setup (sd_buf, task stacks, ...), so the
 * very first call would have flipped IRQs on early -- long before
 * start_multitasking had finished writing sp_table/eff_prio_table/
 * current_task -- letting the timer tick (and, once uart_rx_irq_init
 * ran, UART RX too) preempt into a scheduler with half-built state.
 * Exactly the kind of bug that looks like pure flakiness: sometimes
 * the race window is missed and everything looks fine, sometimes it
 * corrupts scheduling and the whole system goes silent forever. Save
 * and restore the real prior state instead of forcing it back on. */
/* Memory-safety hardening pass (2026-08-29): dhruva_alloc_bytes
 * returning NULL on exhaustion was never actually a safe contract --
 * see this function's own BUG comment above documenting the exact
 * corruption that happened the one time this project hit it for real
 * (round 10): a caller wrote straight through the returned null with
 * no check, corrupting low memory (the vector table lives at address
 * 0). None of the 218 real call sites across kernel_main.vani check
 * for null today either, and most of them are one-time boot-time
 * scratch-buffer/self-test allocations with no sensible "try again
 * smaller" recovery path anyway -- adding 218 individual null checks
 * would be more code for less robustness than making the ONE place
 * that actually detects exhaustion incapable of handing back an
 * unchecked value at all.
 *
 * This makes exhaustion a loud, diagnosable, immediate halt instead --
 * matching this project's own established "trap, don't corrupt
 * silently" convention already used for checked arithmetic (vani's
 * default +/-/* overflow traps) and hardware faults (boot/rpi1/
 * vectors.S's fault_data_abort/fault_prefetch_abort, boot/rpi4/
 * vectors.S's aarch64_fault_common) -- out-of-memory is exactly the
 * same class of condition: unrecoverable at this layer, and far
 * better surfaced immediately with real diagnostic data than left to
 * manifest later as unexplained corruption. heap_usage_self_test's
 * own boot-time 16KB-headroom canary is the thing that should catch
 * this in practice, every time -- this halt is the backstop for
 * whatever that canary doesn't (a runtime code path allocating far
 * more than boot-time self-tests account for), not the primary
 * defense. Raw MMIO UART output here (not a call into vani) matches
 * boot/rpi1/vectors.S's own fault handlers -- this needs to work even
 * if vani's own generated code is in a state too corrupted to trust
 * calling back into. */
static void dhruva_oom_putc(char c) {
    volatile unsigned int *uart_fr = (volatile unsigned int *)0x20201018;
    volatile unsigned int *uart_dr = (volatile unsigned int *)0x20201000;
    while ((*uart_fr) & 0x20) {
        /* wait while TX FIFO full (FR bit 5) */
    }
    *uart_dr = (unsigned int)(unsigned char)c;
}

static void dhruva_oom_puts(const char *s) {
    (void)uart_txq_flush_sync();   /* 2026-12-01: send what the TX queue still holds first */
    while (*s != '\0') {
        dhruva_oom_putc(*s);
        s = s + 1;
    }
}

static void dhruva_oom_put_u64(unsigned long long v) {
    char digits[24];
    int n = 0;
    if (v == 0) {
        dhruva_oom_putc('0');
        return;
    }
    while (v > 0) {
        digits[n] = (char)('0' + (v % 10));
        v = v / 10;
        n = n + 1;
    }
    while (n > 0) {
        n = n - 1;
        dhruva_oom_putc(digits[n]);
    }
}

/* 2026-11-27: mode-aware critical sections. `cpsid` is a NO-OP in USR mode,
 * and DhruvaOS tasks run in USR mode -- so the old `mrs cpsr; cpsid i`
 * brackets were not atomic when a task called them (two tasks allocating
 * at once could be handed the same memory), and they masked IRQ only, not
 * the FIQ that drives the scheduler tick. Privileged callers mask I+F
 * directly; USR callers go through SWI #9/#10 (boot/swi_entry.S), which
 * set/clear I+F in the task's saved CPSR so it resumes genuinely masked. */
extern unsigned long dhruva_swi_crit_enter(void);
extern void dhruva_swi_crit_exit(unsigned long token);
extern void dhruva_swi_fatal_halt(void);
static inline int dhruva_in_usr_mode(void) {
    unsigned long c;
    __asm__ volatile ("mrs %0, cpsr" : "=r"(c));
    return (c & 0x1FUL) == 0x10UL;
}
unsigned long dhruva_crit_enter(void) {
    if (dhruva_in_usr_mode()) {
        return dhruva_swi_crit_enter();
    }
    unsigned long c;
    __asm__ volatile ("mrs %0, cpsr\n\tcpsid if" : "=r"(c) :: "memory");
    return c & 0xC0UL;
}
void dhruva_crit_exit(unsigned long token) {
    if (dhruva_in_usr_mode()) {
        dhruva_swi_crit_exit(token);
        return;
    }
    unsigned long c;
    __asm__ volatile ("mrs %0, cpsr" : "=r"(c));
    c = (c & ~0xC0UL) | (token & 0xC0UL);
    __asm__ volatile ("msr cpsr_c, %0" :: "r"(c) : "memory");
}
/* Final halt for panic/FATAL: from a USR task, `while(1)` let the scheduler
 * keep running every other task; halting in SVC with I+F masked stops the
 * machine so the armed watchdog actually fires. */
static void dhruva_halt_forever(void) {
    if (dhruva_in_usr_mode()) {
        dhruva_swi_fatal_halt();
    }
    __asm__ volatile ("cpsid if" ::: "memory");
    while (1) {
    }
}

static void dhruva_oom_fatal(unsigned long requested, unsigned long used, int injected) {
    /* BUG (found via round 51's own fault-injection testing -- live
     * QEMU verification, not just code review, is what actually
     * caught this): every caller reaches this function with interrupts
     * already re-enabled (dhruva_alloc_bytes restores its saved CPSR
     * before calling in), so the `while(1)` below only ever froze the
     * ONE calling task -- the scheduler's own timer tick kept firing,
     * and every OTHER task kept running normally, completely
     * contradicting this function's own "Halting" diagnostic text and
     * round 45's original documented intent (an unrecoverable,
     * whole-system halt, matching boot/rpi1/vectors.S's fault_data_
     * abort/fault_prefetch_abort -- both of which halt correctly only
     * because ARM's own exception entry automatically disables IRQ,
     * and neither handler ever re-enables it). Disabling IRQ here
     * explicitly, unconditionally, regardless of what state a future
     * caller leaves CPSR in, makes this function safe by construction
     * rather than by caller discipline. */
    __asm__ volatile ("cpsid i" ::: "memory");
    dhruva_oom_puts("\nFATAL: dhruva_alloc_bytes out of memory -- requested ");
    dhruva_oom_put_u64((unsigned long long)requested);
    dhruva_oom_puts(" bytes, ");
    dhruva_oom_put_u64((unsigned long long)used);
    dhruva_oom_puts(" of ");
    dhruva_oom_put_u64((unsigned long long)DHRUVA_HEAP_BYTES);
    if (injected) {
        dhruva_oom_puts(" already used. This is a DELIBERATELY INJECTED"
                         " fault (dhruva_fault_inject_alloc_arm), not"
                         " genuine exhaustion -- real heap space may"
                         " still remain. Halting anyway, exactly as a"
                         " real exhaustion would, to exercise this"
                         " path's actual behavior.\n");
    } else {
        dhruva_oom_puts(" already used. Halting -- heap_usage_self_test's own"
                         " boot-time headroom check should have caught this"
                         " before it ever reached here; if it fires here"
                         " instead, some runtime code path is allocating far"
                         " more than boot-time self-tests account for.\n");
    }
    /* BUG FOUND 2026-11-16 (real board hang, confirmed never recovered):
     * this halt is a raw `while(1)`, completely independent of exit()'s
     * own halt loop below -- the watchdog-arm fix added to exit() (see
     * that function's own header comment, now runtime-gated by
     * hardware_is_real_hw_get() same as here) never executes for an OOM
     * halt reached straight from dhruva_alloc_bytes, which is exactly
     * what happened: a real heap-exhaustion FATAL hung the board for
     * 90+ seconds with no recovery, requiring a physical power cycle.
     * Same fix, same gate, called directly here instead of relying on
     * every possible halt path remembering to route through exit()
     * first. */
    if (hardware_is_real_hw_get()) {
        dhruva_oom_puts("FATAL: arming a last-resort 2s watchdog reset before halting\n");
        exit_panic_watchdog_arm();
    }
    dhruva_halt_forever();
    while (1) {
        /* halt -- there is no safe way to continue with a request this
         * function could not satisfy (unless the watchdog arm above
         * fires first on a real-HW build) */
    }
}

/* Round 51: arms/disarms the fault-injection countdown above. after_n
 * <= 0 disarms it. Not itself gated behind any "dev build only" flag
 * -- this project has no compile-time feature-flag mechanism (see
 * docs/TODO.md's own note on that), and the countdown defaults to 0
 * (disarmed), so production behavior is unaffected unless a caller
 * explicitly calls this. */
long long dhruva_fault_inject_alloc_arm(long long after_n) {
    /* Returns a real 64-bit value end to end, matching vani's own
     * `-> i64` extern declaration -- see dhruva_heap_used_bytes's own
     * comment a few lines below for the exact ABI mismatch bug class
     * (a 32-bit `void`/`long` C return silently truncating a real i64
     * caller expects in the r0:r1 register pair) this avoids repeating. */
    dhruva_fault_inject_alloc_countdown = (after_n > 0) ? (unsigned long)after_n : 0;
    return 0;
}

long long dhruva_alloc_count_get(void) {
    return (long long)dhruva_alloc_count;
}

void *dhruva_alloc_bytes(long n) {
    unsigned long need = (unsigned long)n;
    unsigned long crit = dhruva_crit_enter();

    /* Round 51 fault injection -- checked BEFORE the real exhaustion
     * check below, so it can fire deterministically even when genuine
     * heap space remains. Disarmed (0) by default; see dhruva_fault_
     * inject_alloc_arm's own comment. */
    int injected_fault = 0;
    if (dhruva_fault_inject_alloc_countdown > 0) {
        dhruva_fault_inject_alloc_countdown = dhruva_fault_inject_alloc_countdown - 1;
        if (dhruva_fault_inject_alloc_countdown == 0) {
            injected_fault = 1;
        }
    }
    if (injected_fault) {
        /* Deliberately do NOT restore saved_cpsr here -- IRQ stays
         * disabled (already masked by the cpsid i at function entry)
         * all the way into dhruva_oom_fatal's own halt loop, with no
         * gap where a timer tick could sneak in a task switch before
         * its own belt-and-suspenders cpsid i runs. See dhruva_oom_
         * fatal's own comment for the bug this fixes. */
        unsigned long used_at_failure = dhruva_heap_used;
        dhruva_oom_fatal(need, used_at_failure, 1);
        /* unreachable -- dhruva_oom_fatal never returns */
    }

    unsigned long aligned_used = (dhruva_heap_used + 7UL) & ~7UL;
    if (aligned_used + need > DHRUVA_HEAP_BYTES) {
        /* Same reasoning as the injected-fault branch above. */
        unsigned long used_at_failure = dhruva_heap_used;
        dhruva_oom_fatal(need, used_at_failure, 0);
        /* unreachable -- dhruva_oom_fatal never returns */
    }
    unsigned char *p = dhruva_heap + aligned_used;
    dhruva_heap_used = aligned_used + need;
    dhruva_alloc_count = dhruva_alloc_count + 1;
    dhruva_crit_exit(crit);
    unsigned long i = 0;
    while (i < need) {
        p[i] = 0;
        i = i + 1;
    }
    return (void*)p;
}

/* Round 76 -- per-task stack guard pages (docs/RTOS_GAP_ANALYSIS.md's
 * "No per-task memory or stack protection" gap, directly motivated by
 * a real stack overflow this project found: a 512-byte task stack
 * silently corrupted adjacent heap memory and crashed somewhere else,
 * minutes later, with a misleading fault address, rather than
 * faulting at the moment of overflow -- see boot/mmu_init.S's own
 * mmu_l2_table_data comment for the full page-table-granularity
 * design this builds on).
 *
 * Same bump-allocator shape as dhruva_alloc_bytes above, but: rounds
 * the CURRENT position up to the next real 4KB page boundary (using
 * the ABSOLUTE address, dhruva_heap's own base + offset -- the static
 * array itself has no guaranteed alignment from the linker, so
 * aligning the offset alone would not reliably land on a real page
 * boundary), reserves one FULL page there as a guard (never returned
 * to the caller, and never written to -- deliberately left exactly as
 * boot.S's own clear_bss left it, since it's about to become
 * inaccessible anyway), then allocates the actual requested stack
 * bytes immediately after. mmu_guard_page_install (boot/mmu_init.S)
 * marks that one page invalid in the live page table before this
 * function returns, so a downward-growing stack overflowing past its
 * own allocation takes a real, immediate Data Abort at the exact
 * moment of overflow instead of silently corrupting whatever
 * allocation happened to come next.
 *
 * Deliberately a SEPARATE function from dhruva_alloc_bytes, not a
 * flag on it: only task stacks get this treatment (218+ other call
 * sites across kernel_main.vani allocate ordinary scratch buffers,
 * where a guard page per allocation would burn 4KB-per-call worth of
 * heap for no real benefit -- a scratch buffer overrunning its own
 * bounds is a very different, and differently-caught, class of bug
 * than a task's entire call stack overflowing). Costs up to one wasted
 * page (4095 bytes) of alignment padding plus one full guard page
 * (4096 bytes) per call -- affordable at this project's own 768KB
 * heap scale for the handful of task stacks actually allocated (6
 * fixed + a few dynamic), not something every one of the hundreds of
 * small scratch allocations should pay. */
extern void mmu_guard_page_install(unsigned long addr);

/* 2026-11-27 (option B): data caching for task-stack pages only.
 * dhruva_stack_cache_set_impl runs privileged (SWI #8, boot/swi_entry.S;
 * the shell is a USR-mode task, where CP15 writes are undefined).
 * Order matters: turning ON, mark the pages cacheable and only then
 * enable SCTLR.C; turning OFF, disable SCTLR.C with a full
 * clean+invalidate first, so no dirty line is ever left behind a page
 * that has become non-cacheable. */
static unsigned long dhruva_stack_cache_on = 0;
extern unsigned long mmu_task_domains_set_cacheable(unsigned long on);
extern void dcache_enable_seq(void);
extern void dcache_disable_seq(void);

long dhruva_stack_cache_set_impl(long on) {
    unsigned long saved_cpsr;
    unsigned long pages;
    __asm__ volatile ("mrs %0, cpsr\n\tcpsid if" : "=r"(saved_cpsr) :: "memory");
    if (on) {
        pages = mmu_task_domains_set_cacheable(1UL);
        if (!dhruva_stack_cache_on) dcache_enable_seq();
        dhruva_stack_cache_on = 1UL;
    } else {
        if (dhruva_stack_cache_on) dcache_disable_seq();
        pages = mmu_task_domains_set_cacheable(0UL);
        dhruva_stack_cache_on = 0UL;
    }
    __asm__ volatile ("msr cpsr_c, %0" :: "r"(saved_cpsr) : "memory");
    return (long)pages;
}

long dhruva_stack_cache_get(void) { return (long)dhruva_stack_cache_on; }

/* 2026-11-27: persistent per-call-site scratch. Runtime paths that called
 * dhruva_alloc_bytes on EVERY call (this allocator never frees) leaked heap
 * on every use: critical-config reads/writes (every tlsd accept, kernel-
 * upload, wifi join), USB mass-storage block I/O, BLE GATT/L2CAP polls, DNS,
 * several shell commands. Each such call site now owns a fixed slot id:
 * allocated once on first use, zeroed on every use (callers may rely on
 * the zero-filled memory a fresh bump allocation gave them). Every slot's
 * site runs from a single task context, so a slot is never shared by two
 * concurrent callers. Arguments are long long: vani passes i64 in register
 * pairs. */
#define DHRUVA_SCRATCH_SLOTS 96
static void *dhruva_scratch_ptr[DHRUVA_SCRATCH_SLOTS];
static long long dhruva_scratch_len[DHRUVA_SCRATCH_SLOTS];
extern void *dhruva_alloc_bytes(long n);
void *dhruva_scratch_slot(long long id, long long n) {
    if (id < 0 || id >= DHRUVA_SCRATCH_SLOTS || n <= 0) {
        return dhruva_alloc_bytes((long)n);   /* out of range: old behavior */
    }
    unsigned long crit = dhruva_crit_enter();
    if (dhruva_scratch_ptr[id] == 0 || n > dhruva_scratch_len[id]) {
        dhruva_scratch_ptr[id] = dhruva_alloc_bytes((long)n);
        dhruva_scratch_len[id] = n;
    }
    dhruva_crit_exit(crit);
    unsigned char *p = (unsigned char *)dhruva_scratch_ptr[id];
    for (long long i = 0; i < n; i++) p[i] = 0;
    return dhruva_scratch_ptr[id];
}

/* 2026-11-27: DharaFS media-key state: 0 = not derived, 1 = derived
 * (production key), 2 = encryption self-check's fixed test key loaded. */
static volatile unsigned int dharafs_media_key_state_v = 0;
long dharafs_media_key_state_get(void) { return (long)dharafs_media_key_state_v; }
long dharafs_media_key_state_set(long v) { dharafs_media_key_state_v = (unsigned int)v; return 0; }

/* 2026-11-28: critical-config table cache (valid flag + the generation the
 * cached table was loaded at) and the lazily decrypted WiFi password. */
static volatile unsigned int critconfig_cache_valid_v = 0;
static volatile long long critconfig_cache_gen_v = -1;
long critconfig_cache_valid_get(void) { return (long)critconfig_cache_valid_v; }
long critconfig_cache_valid_set(long v) { critconfig_cache_valid_v = (unsigned int)v; return 0; }
long long critconfig_cache_gen_get(void) { return critconfig_cache_gen_v; }
long critconfig_cache_gen_set(long long g) { critconfig_cache_gen_v = g; return 0; }
static volatile unsigned int wifi_pw_loaded_v = 0;
long wifi_pw_loaded_get(void) { return (long)wifi_pw_loaded_v; }
long wifi_pw_loaded_set(long v) { wifi_pw_loaded_v = (unsigned int)v; return 0; }

void *dhruva_alloc_stack_guarded(long n) {
    unsigned long need = (unsigned long)n;
    unsigned long crit = dhruva_crit_enter();

    unsigned long base = (unsigned long)dhruva_heap;
    unsigned long cur_abs = base + dhruva_heap_used;
    unsigned long aligned_abs = (cur_abs + 4095UL) & ~4095UL;
    unsigned long guard_offset = aligned_abs - base;
    unsigned long usable_offset = guard_offset + 4096UL;

    if (usable_offset + need > DHRUVA_HEAP_BYTES) {
        unsigned long used_at_failure = dhruva_heap_used;
        dhruva_oom_fatal(need, used_at_failure, 0);
        /* unreachable -- dhruva_oom_fatal never returns */
    }
    unsigned char *guard_ptr = dhruva_heap + guard_offset;
    unsigned char *usable_ptr = dhruva_heap + usable_offset;
    dhruva_heap_used = usable_offset + need;
    dhruva_alloc_count = dhruva_alloc_count + 1;
    dhruva_crit_exit(crit);

    mmu_guard_page_install((unsigned long)guard_ptr);
    unsigned long i = 0;
    while (i < need) {
        usable_ptr[i] = 0;
        i = i + 1;
    }
    return (void*)usable_ptr;
}

/* Round 192 -- true CROSS-TASK memory isolation, on top of round 76's
 * own guard pages above (which only catch a task overflowing its OWN
 * stack; this catches a bug touching ANOTHER task's stack via any
 * other route). See boot/mmu_init.S's mmu_l2_table_task_domains
 * comment for the full ARMv6-domain design this implements the
 * allocation side of.
 *
 * Unlike dhruva_alloc_stack_guarded above, this does NOT bump-allocate
 * from the shared dhruva_heap at all -- each task_index (0-14) gets
 * its own WHOLE dedicated 1MB physical region (0x00A00000 +
 * task_index*0x100000), so there is no shared mutable bump pointer to
 * race on and no interrupt-masking needed here the way the general
 * heap allocator requires. Guard page always at the domain's own
 * offset 0, stack immediately after at offset 0x1000 -- a task only
 * ever gets ONE stack, ever (no task-deletion/reuse API exists yet,
 * same limitation dhruva_alloc_stack_guarded's own header already
 * notes), so there's no bump-within-the-domain need either.
 *
 * BUG caught live (round 192's own first real-multitasking test): both
 * parameters are `unsigned long` (32-bit on this ILP32 target),
 * DELIBERATELY not `i64` on the vani side either, despite `n` being a
 * byte count that might look like it "should" be i64 to match
 * dhruva_alloc_stack_guarded's own single-i64-parameter signature
 * above. A first version used `(n: i64, task_index: i64)` on the vani
 * extern with `(long n, long task_index)` here -- AAPCS places a
 * 64-bit argument in an aligned register PAIR, so vani passed n in
 * r0:r1 and task_index in r2:r3, but this C signature (two plain
 * 32-bit `long`s, no pairing) read its second parameter from r1, not
 * r2 -- i.e. n's own (always-zero) upper 32 bits, not task_index at
 * all. Every call site silently computed task_index=0 regardless of
 * what was actually passed, so every task's stack landed in domain
 * 1 -- confirmed live via a temporary diagnostic print
 * (mutex_high_stack, meant for domain 9, came back byte-identical to
 * stack_a's own domain-1 address). Exactly the register-pairing
 * gotcha this project's own accessor-file convention already warns
 * about (see dharafs_buf.S's file comment) -- missed here because it
 * was the FUNCTION SIGNATURE, not a `.S` file's hand-written register
 * access, that needed the same discipline applied to it. */
extern void mmu_guard_page_install_domain(unsigned long addr, unsigned long task_index);

void *dhruva_alloc_stack_domain(unsigned long n, unsigned long task_index) {
    unsigned long need = n;

    if (task_index > 14) {
        /* Task index 15 (MAX_TASKS-1): no 16th ARMv6 domain available
         * (domain 0 is reserved for kernel/shared) -- honest, currently
         * -inert fallback to the old shared, unprotected allocation
         * rather than doing something wrong with an out-of-range
         * domain number. This project's real usage today (6 fixed + a
         * handful of dynamic tasks) never reaches index 15. */
        return dhruva_alloc_stack_guarded(n);
    }

    unsigned long domain_base = 0x00A00000UL + ((unsigned long)task_index) * 0x00100000UL;
    unsigned long guard_addr = domain_base;
    unsigned char *usable_ptr = (unsigned char *)(domain_base + 4096UL);

    if (need + 4096UL > 0x00100000UL) {
        /* Defense in depth, not a real constraint -- every actual task
         * stack in this project (512B-4KB) is nowhere close to this
         * domain's own full 1MB-minus-one-guard-page capacity. */
        dhruva_oom_fatal(need, 0, 0);
        /* unreachable -- dhruva_oom_fatal never returns */
    }

    mmu_guard_page_install_domain(guard_addr, (unsigned long)task_index);

    unsigned long i = 0;
    while (i < need) {
        usable_ptr[i] = 0;
        i = i + 1;
    }
    return (void *)usable_ptr;
}

/* Task #253 (RTOS true-compliance pass, 2026-09-18): USR-mode task
 * stack allocator -- same per-task-domain design as dhruva_alloc_
 * stack_domain above (own dedicated 1MB region, own guard page, no
 * shared bump pointer to race on), but placed at a DIFFERENT fixed
 * offset (0x00080000, 512KB into the domain) than the existing SVC-
 * side stack (offset 0x1000) -- the two stacks for the same task
 * coexist in the SAME 1MB domain (still isolated from every OTHER
 * task's own domain exactly as before, round 192's own guarantee is
 * completely unaffected by this), just at safely separated offsets
 * within it: this project's real stack sizes (512B-4KB) leave over
 * 1000KB of genuinely unused headroom in every domain, comfortably
 * wide margin between the two regions with no risk of the SVC-side
 * stack (which grows DOWN from its own top) ever colliding with this
 * one. Only task_index 3 (IDLE, is_usr_mode_task's own only USR-mode
 * entry today) has any real caller -- the >14 guard mirrors dhruva_
 * alloc_stack_domain's own honest, currently-inert fallback for
 * task_index 15 (no 16th domain exists), kept for the same reason:
 * this function's own real usage today never reaches it, but silently
 * doing something wrong with an out-of-range domain number would be
 * worse than a documented, currently-unexercised fallback. */
void *dhruva_alloc_usrstack_domain(unsigned long n, unsigned long task_index) {
    unsigned long need = n;

    if (task_index > 14) {
        return dhruva_alloc_stack_guarded(n);
    }

    unsigned long domain_base = 0x00A00000UL + ((unsigned long)task_index) * 0x00100000UL;
    unsigned long guard_addr = domain_base + 0x00080000UL;
    unsigned char *usable_ptr = (unsigned char *)(guard_addr + 4096UL);

    if (need + 0x00081000UL > 0x00100000UL) {
        /* Defense in depth, not a real constraint -- see dhruva_alloc_
         * stack_domain's own identical comment; this function's own
         * offset (512KB in, not 0) leaves even less theoretical
         * headroom (~448KB) than that one, still wildly more than any
         * real stack size this project uses. */
        dhruva_oom_fatal(need, 0, 0);
        /* unreachable -- dhruva_oom_fatal never returns */
    }

    mmu_guard_page_install_domain(guard_addr, (unsigned long)task_index);

    unsigned long i = 0;
    while (i < need) {
        usable_ptr[i] = 0;
        i = i + 1;
    }
    return (void *)usable_ptr;
}

/* Backs kernel_main.vani's heap_usage_self_test -- a permanent
 * early-warning canary added by the same round-10 fix that resized
 * this heap, so a future round eating back into the new headroom
 * fails loudly at boot instead of reproducing this exact bug again
 * as a silent reboot loop.
 *
 * BUG (round 30 audit, found via live-testing scrutiny of the boot
 * log, not this self-test's own PASS/FAIL count -- the same "read the
 * actual output, don't just trust a name" discipline that caught
 * round 26's ARP-cache bug): this returned plain `long`, which is
 * 32-bit under this target's AAPCS (arm-none-eabi ILP32), but vani's
 * own extern declaration (kernel_main.vani line ~33) says `-> i64`, a
 * genuine 64-bit return. AAPCS returns a 64-bit value in the r0:r1
 * register pair; a 32-bit `long` return only ever populates r0,
 * leaving r1 as whatever was left over from a prior call. Every
 * caller reading this as a real i64 got a huge, non-deterministic
 * garbage value in the high 32 bits (heap_usage_self_test's own boot
 * print showed something like "used=572811198400528" instead of the
 * real, entirely reasonable ~67600) -- silently printing "(FAIL,
 * expect headroom >= 16384)" at every single boot since this function
 * was introduced (round 10), never noticed because attention went to
 * self-tests' PASS/FAIL counts, not this one line's own literal text.
 * Fixed by actually returning a 64-bit value end to end, matching
 * vani's declared i64 rather than silently truncating across the FFI
 * boundary. */
long long dhruva_heap_used_bytes(void) {
    return (long long)dhruva_heap_used;
}

/* dev==2 block-device backend is host-harness-only (see kernel_main.
 * vani's own comment on dharafs_block_read/dharafs_block_write and
 * host_virtual_disk_read/write) -- dharafs_state_get_block_dev() is
 * never set to 2 anywhere in real bare-metal code, so these two
 * symbols exist purely to satisfy the linker and should never
 * actually be called on real hardware. Return -1 (the same "I/O
 * error" convention sdhost_read_block/write_block and usb_msd_
 * read10/write10 already use) rather than silently succeeding or
 * touching real memory, so that if this ever *did* get reached via
 * some future bug, it fails loudly instead of pretending to work. */
long long host_virtual_disk_read(long long block_num, void *buf) {
    (void)block_num;
    (void)buf;
    return -1;
}

long long host_virtual_disk_write(long long block_num, void *buf) {
    (void)block_num;
    (void)buf;
    return -1;
}


/* 2026-11-28: kernel-upload-over-network profile counters (see
 * kernelupload_net_inner's summary line). Index meanings live there. */
static volatile unsigned int kuprof_v[16];
long kuprof_add(long i, long v) { if (i >= 0 && i < 16) kuprof_v[i] += (unsigned int)v; return 0; }
long kuprof_get(long i) { return (i >= 0 && i < 16) ? (long)kuprof_v[i] : 0; }
long kuprof_reset(void) { for (int i = 0; i < 16; i++) kuprof_v[i] = 0; return 0; }

/* i64-returning helpers return long long: a 32-bit long leaves r1
 * undefined and vani reads r0:r1 as the i64.
 * 2026-11-29: multi-block SD write batch (CMD25). SD_MB_MAX 512-byte
 * blocks, word aligned for the FIFO fill. Plus fast copy helpers so the
 * kernel-upload path stops moving every byte through two calls. */
#define SD_MB_MAX 16
static unsigned int sd_mb_buf[SD_MB_MAX * 128] __attribute__((aligned(32)));
static unsigned int sd_mb_rbuf[128] __attribute__((aligned(32)));
void *sd_mb_block(long i) { if (i < 0 || i >= SD_MB_MAX) i = 0; return &sd_mb_buf[i * 128]; }
/* one 256-byte half of batch block i (h = 0 or 1), for in-place SHA */
void *sd_mb_half(long i, long h) { if (i < 0 || i >= SD_MB_MAX) i = 0; return ((unsigned char *)&sd_mb_buf[i * 128]) + (h ? 256 : 0); }
void *sd_mb_rbuf_get(void) { return sd_mb_rbuf; }
long sd_mb_max(void) { return SD_MB_MAX; }
long long dh_memcpy_off(void *dst, long dst_off, const void *src, long src_off, long n)
{
    unsigned char *d = (unsigned char *)dst + dst_off;
    const unsigned char *s = (const unsigned char *)src + src_off;
    for (long i = 0; i < n; i++) d[i] = s[i];
    return 0;
}
/* 2026-11-29: typed views into a heap buffer (vani `mut ref [u8; N]`), so
 * fixed-array crypto cores read heap data in place instead of through
 * per-byte copies. The callee reads only its length argument's bytes. */
void *heap_view256(void *base, long off) { return (unsigned char *)base + off; }
void *heap_view64(void *base, long off) { return (unsigned char *)base + off; }
long long dh_copy_from_arr(void *dst, long off, const void *src, long n)
{
    unsigned char *d = (unsigned char *)dst + off;
    const unsigned char *s = src;
    for (long i = 0; i < n; i++) d[i] = s[i];
    return 0;
}
long long dh_memcmp_off(const void *a, const void *b, long n)
{
    const unsigned char *x = a, *y = b;
    for (long i = 0; i < n; i++) if (x[i] != y[i]) return i + 1;
    return 0;
}
static volatile unsigned int sd_mb_enabled_v = 1;   /* verified on real HW 2026-11-29 */
/* the data clock the card was last initialized at (sdhost_init_at_speed) */
static volatile long long sd_cur_hz_v = 0;
long long sd_cur_hz_get(void) { return sd_cur_hz_v; }
long long sd_cur_hz_set(long long v) { sd_cur_hz_v = v; return 0; }
static volatile unsigned int sd_mb_stat_v[8];
long sd_mb_enabled_get(void) { return (long)sd_mb_enabled_v; }
long long sd_mb_enabled_set(long v) { sd_mb_enabled_v = (unsigned int)v; return 0; }
long sd_mb_stat_get(long i) { return (i >= 0 && i < 8) ? (long)sd_mb_stat_v[i] : 0; }
long long sd_mb_stat_add(long i, long v) { if (i >= 0 && i < 8) sd_mb_stat_v[i] += (unsigned int)v; return 0; }
long long sd_mb_stat_max(long i, long v) { if (i >= 0 && i < 8 && (unsigned int)v > sd_mb_stat_v[i]) sd_mb_stat_v[i] = (unsigned int)v; return 0; }
long long sd_mb_stat_reset(void) { for (int i = 0; i < 8; i++) sd_mb_stat_v[i] = 0; return 0; }

/* 2026-11-28: DharaFS next_seq at the end of the last compaction pass that
 * left the log fully compacted; a new pass starts only once it moves. */
static volatile unsigned int dharafs_compact_clean_seq_v = 0;
static volatile unsigned int dharafs_compact_clean_valid_v = 0;
long dharafs_compact_clean_seq_get(void) { return (long)dharafs_compact_clean_seq_v; }
long dharafs_compact_clean_valid_get(void) { return (long)dharafs_compact_clean_valid_v; }
long dharafs_compact_clean_mark(long seq) { dharafs_compact_clean_seq_v = (unsigned int)seq; dharafs_compact_clean_valid_v = 1; return 0; }

/* 2026-11-28: work deferred until the DharaFS background recovery scan
 * completes (lookups during the scan can return a false "not found"). */
static volatile unsigned int post_recovery_pending_v = 0;
long post_recovery_pending_get(void) { return (long)post_recovery_pending_v; }
long post_recovery_pending_set(long v) { post_recovery_pending_v = (unsigned int)v; return 0; }

/* 2026-11-28: governor utilization window (idle-task run ticks + tick). */
static volatile unsigned int gov_util_idle_v = 0, gov_util_tick_v = 0, gov_util_valid_v = 0;
long gov_util_idle_get(void) { return (long)gov_util_idle_v; }
long gov_util_tick_get(void) { return (long)gov_util_tick_v; }
long gov_util_valid_get(void) { return (long)gov_util_valid_v; }
long gov_util_mark(long idle, long tick) { gov_util_idle_v = (unsigned int)idle; gov_util_tick_v = (unsigned int)tick; gov_util_valid_v = 1; return 0; }
static volatile unsigned int gov_util_busy_pct_v = 0;
long gov_util_busy_pct_get(void) { return (long)gov_util_busy_pct_v; }
long gov_util_busy_pct_set(long v) { gov_util_busy_pct_v = (unsigned int)v; return 0; }

static volatile unsigned int dharafs_stale_index_count_v = 0;
long dharafs_stale_index_count_bump(void) { dharafs_stale_index_count_v++; return 0; }
long dharafs_stale_index_count_get(void) { return (long)dharafs_stale_index_count_v; }

/* 2026-11-28: WiFi TX CCMP offload (switch + one-shot descriptor sec type). */
/* 2026-11-29: TX CCMP offload defaults ON (verified on real HW: software
 * CCMP 54.6 s -> 0.23 s per 4 MB upload). The TX path also requires
 * wifi_hwcrypt_on (keys really in the chip's CAM), so QEMU and pre-key
 * frames keep using software CCMP. */
static volatile unsigned int wifi_txhw_v = 1, wifi_tx_sectype_next_v = 0;
long wifi_txhw_get(void) { return (long)wifi_txhw_v; }
long wifi_txhw_set(long v) { wifi_txhw_v = (unsigned int)v; return 0; }
long wifi_tx_sectype_next_get(void) { return (long)wifi_tx_sectype_next_v; }
long wifi_tx_sectype_next_set(long v) { wifi_tx_sectype_next_v = (unsigned int)v; return 0; }

/* 2026-11-28: WiFi bulk-IN liveness (stall detector in task_e). */
static volatile unsigned int wifi_bulkin_ok_v = 0, wifi_rxs_last_c_v = 0, wifi_rxs_last_t_v = 0, wifi_rxs_recov_v = 0;
long wifi_bulkin_ok_bump(void) { wifi_bulkin_ok_v++; return 0; }
long wifi_bulkin_ok_get(void) { return (long)wifi_bulkin_ok_v; }
long wifi_rxs_last_c_get(void) { return (long)wifi_rxs_last_c_v; }
long wifi_rxs_last_t_get(void) { return (long)wifi_rxs_last_t_v; }
long wifi_rxs_mark(long c, long t) { wifi_rxs_last_c_v = (unsigned int)c; wifi_rxs_last_t_v = (unsigned int)t; return 0; }
long wifi_rxs_recov_bump(void) { wifi_rxs_recov_v++; return 0; }
long wifi_rxs_recov_get(void) { return (long)wifi_rxs_recov_v; }

/* 2026-11-28: per-TID unicast CCMP replay counters (IEEE 802.11-2016
 * 12.5.3.4.4): TIDs 0..15 for QoS data, slot 16 for non-QoS. One shared
 * counter dropped legitimately reordered frames from different access
 * categories (EAPOL on the voice queue arrives with a lower PN than
 * best-effort data already received) as replays. */
static unsigned char wifi_rx_tid_pn_v[17][8];
static volatile unsigned char wifi_rx_tid_valid_v[17];
void *wifi_rx_tid_pn_ptr(long long tid) { return wifi_rx_tid_pn_v[(tid < 0 || tid > 16) ? 16 : tid]; }
long wifi_rx_tid_valid_get(long long tid) { return (tid < 0 || tid > 16) ? 0 : (long)wifi_rx_tid_valid_v[tid]; }
long wifi_rx_tid_valid_set(long long tid, long v) { if (tid >= 0 && tid <= 16) wifi_rx_tid_valid_v[tid] = (unsigned char)v; return 0; }
long wifi_rx_tid_reset(void) { for (int i = 0; i < 17; i++) { wifi_rx_tid_valid_v[i] = 0; for (int j = 0; j < 8; j++) wifi_rx_tid_pn_v[i][j] = 0; } return 0; }

static volatile unsigned int wifi_replay_log_n_v = 0;
long wifi_replay_log_bump(void) { return (long)(wifi_replay_log_n_v++); }


/* ===== 2026-11-28: per-device key root (BCM2835 customer OTP) =========
 * VideoCore property mailbox (channel 8). Generic call on a 16-byte-aligned
 * buffer; same register sequence the governor/hwdetect asm already uses.
 * Customer OTP = 8 x 32-bit one-time-programmable fuse words (tags
 * 0x00030021 get / 0x00038021 set). Writing them is PERMANENT.
 * Under QEMU (no customer OTP model) a RAM stand-in is used so the full
 * provision/derive/migrate flow can be tested; it never touches hardware. */
static volatile unsigned int vc_buf[32] __attribute__((aligned(16)));
static unsigned int devkey_fake_otp[8];
static unsigned int devkey_fake_serial[2] = { 0x12345678u, 0x9abcdef0u };

static long long vc_prop_call(void) {
    volatile unsigned int *status = (volatile unsigned int *)0x2000B898u;
    volatile unsigned int *rd = (volatile unsigned int *)0x2000B880u;
    volatile unsigned int *wr = (volatile unsigned int *)0x2000B8A0u;
    unsigned int addr = ((unsigned int)(unsigned long)vc_buf & ~0xFu) | 8u;
    __asm__ volatile("mcr p15, 0, %0, c7, c10, 5" :: "r"(0) : "memory");   /* DMB */
    for (long i = 0; i < 1000000 && (*status & 0x80000000u); i++) { }
    if (*status & 0x80000000u) return -1;
    *wr = addr;
    for (long n = 0; n < 4; n++) {
        long i = 0;
        while (i < 2000000 && (*status & 0x40000000u)) i++;
        if (*status & 0x40000000u) return -1;
        if (*rd == addr) {
            __asm__ volatile("mcr p15, 0, %0, c7, c10, 5" :: "r"(0) : "memory");
            return vc_buf[1] == 0x80000000u ? 0 : -1;
        }
    }
    return -1;
}

/* out: 8 bytes (serial, little-endian words). 0 on success. */
long long devkey_serial_read(unsigned char *out) {
    unsigned int w0, w1;
    if (hardware_is_real_hw_get() != 1) { w0 = devkey_fake_serial[0]; w1 = devkey_fake_serial[1]; }
    else {
        vc_buf[0] = 32; vc_buf[1] = 0; vc_buf[2] = 0x00010004u; vc_buf[3] = 8; vc_buf[4] = 0;
        vc_buf[5] = 0; vc_buf[6] = 0; vc_buf[7] = 0;
        if (vc_prop_call() != 0) return -1;
        w0 = vc_buf[5]; w1 = vc_buf[6];
    }
    for (int i = 0; i < 4; i++) { out[i] = (unsigned char)(w0 >> (8 * i)); out[4 + i] = (unsigned char)(w1 >> (8 * i)); }
    return 0;
}

/* out: 32 bytes (customer OTP rows 0..7). 0 on success. */
long long devkey_otp_read(unsigned char *out) {
    unsigned int w[8];
    if (hardware_is_real_hw_get() != 1) { for (int i = 0; i < 8; i++) w[i] = devkey_fake_otp[i]; }
    else {
        vc_buf[0] = 64;   /* 16 words: hdr(2) tag(3) start,count(2) values(8) end(1) */ vc_buf[1] = 0; vc_buf[2] = 0x00030021u; vc_buf[3] = 8 + 4 * 8; vc_buf[4] = 0;
        vc_buf[5] = 0; vc_buf[6] = 8;
        for (int i = 0; i < 8; i++) vc_buf[7 + i] = 0;
        vc_buf[15] = 0;
        if (vc_prop_call() != 0) return -1;
        for (int i = 0; i < 8; i++) w[i] = vc_buf[7 + i];
    }
    for (int i = 0; i < 8; i++) for (int b = 0; b < 4; b++) out[4 * i + b] = (unsigned char)(w[i] >> (8 * b));
    return 0;
}

/* PERMANENT on real hardware. in: 32 bytes. Caller must have read back
 * all-zero rows first and must re-read afterwards to verify. */
long long devkey_otp_write(const unsigned char *in) {
    unsigned int w[8];
    for (int i = 0; i < 8; i++) w[i] = (unsigned int)in[4*i] | ((unsigned int)in[4*i+1] << 8) | ((unsigned int)in[4*i+2] << 16) | ((unsigned int)in[4*i+3] << 24);
    if (hardware_is_real_hw_get() != 1) { for (int i = 0; i < 8; i++) devkey_fake_otp[i] = w[i]; return 0; }
    vc_buf[0] = 64;   /* 16 words: hdr(2) tag(3) start,count(2) values(8) end(1) */ vc_buf[1] = 0; vc_buf[2] = 0x00038021u; vc_buf[3] = 8 + 4 * 8; vc_buf[4] = 0;
    vc_buf[5] = 0; vc_buf[6] = 8;
    for (int i = 0; i < 8; i++) vc_buf[7 + i] = w[i];
    vc_buf[15] = 0;
    return vc_prop_call();
}

/* Derived keys live here (never on the card). */
static unsigned char devkey_cc_key_v[32], devkey_media_key_v[32];
static volatile unsigned int devkey_ready_v = 0;   /* 0 = not derived, 1 = derived, 2 = OTP blank */
void *devkey_cc_key_ptr(void) { return devkey_cc_key_v; }
void *devkey_media_key_ptr(void) { return devkey_media_key_v; }
long devkey_ready_get(void) { return (long)devkey_ready_v; }
long devkey_ready_set(long v) { devkey_ready_v = (unsigned int)v; return 0; }

/* OTP-secret transport (devkey provision ... begin / peer / burn): the
 * secret crosses the UART only as X25519+ChaCha20-Poly1305 ciphertext. */
static unsigned char devkey_eph_sk_v[32], devkey_eph_pk_v[32], devkey_peer_pk_v[32];
static volatile unsigned int devkey_xfer_state_v = 0;   /* 0 idle, 1 begun, 2 peer set */
void *devkey_eph_sk_ptr(void) { return devkey_eph_sk_v; }
void *devkey_eph_pk_ptr(void) { return devkey_eph_pk_v; }
void *devkey_peer_pk_ptr(void) { return devkey_peer_pk_v; }
long devkey_xfer_state_get(void) { return (long)devkey_xfer_state_v; }
long devkey_xfer_state_set(long v) { devkey_xfer_state_v = (unsigned int)v; return 0; }

/* 2026-11-28: media encryption has been used on this card (persisted in
 * critconfig "media_crypto"); reads must then consult per-block metadata. */
static volatile unsigned int media_crypto_ever_v = 0;
long media_crypto_ever_get(void) { return (long)media_crypto_ever_v; }
long media_crypto_ever_set(long v) { media_crypto_ever_v = (unsigned int)v; return 0; }

static volatile long long media_meta_cached_sector_v = -1;
long long media_meta_cached_get(void) { return media_meta_cached_sector_v; }
long media_meta_cached_set(long long s) { media_meta_cached_sector_v = s; return 0; }

/* 2026-11-29: per-connection TCP receive policy (opt-in; default = the
 * old behaviour: constant window, ACK every segment). */
static volatile unsigned int tcp_rcvwin_v[8], tcp_rcvwin_set_v[8], tcp_delack_v[8], tcp_ackpend_v[8], tcp_lastwin_v[8];
long tcp_rcvwin_override_get(long c) { return (c >= 0 && c < 8 && tcp_rcvwin_set_v[c]) ? (long)tcp_rcvwin_v[c] : -1; }
long tcp_rcvwin_override_set(long c, long w) { if (c >= 0 && c < 8) { tcp_rcvwin_v[c] = (unsigned int)w; tcp_rcvwin_set_v[c] = 1; } return 0; }
long tcp_rcvwin_override_clear(long c) { if (c >= 0 && c < 8) tcp_rcvwin_set_v[c] = 0; return 0; }
long tcp_delack_get(long c) { return (c >= 0 && c < 8) ? (long)tcp_delack_v[c] : 0; }
long tcp_delack_set(long c, long v) { if (c >= 0 && c < 8) tcp_delack_v[c] = (unsigned int)v; return 0; }
long tcp_ackpend_get(long c) { return (c >= 0 && c < 8) ? (long)tcp_ackpend_v[c] : 0; }
long tcp_ackpend_set(long c, long v) { if (c >= 0 && c < 8) tcp_ackpend_v[c] = (unsigned int)v; return 0; }
long tcp_lastwin_get(long c) { return (c >= 0 && c < 8) ? (long)tcp_lastwin_v[c] : 0; }
long tcp_lastwin_set(long c, long v) { if (c >= 0 && c < 8) tcp_lastwin_v[c] = (unsigned int)v; return 0; }

/* 2026-11-29: WiFi data-queue TX rate (RTL8192C DESC rate code; 0 = 1M). */
/* Data-frame TX rate code (0-3 CCK 1/2/5.5/11M, 4-11 OFDM 6..54M).
 * 2026-11-29: default 8 = 24 Mbps OFDM. Real HW, alternating 4 MB uploads
 * with TX CCMP offloaded: 1 Mbps 40.6 / 46.2 s, 24 Mbps 35.2 / 34.5 s
 * (less ACK airtime, fewer losses). Management frames stay at 1 Mbps;
 * `wifi txrate <code>` overrides at runtime. */
static volatile unsigned int wifi_tx_data_rate_v = 8;
long wifi_tx_data_rate_get(void) { return (long)wifi_tx_data_rate_v; }
long wifi_tx_data_rate_set(long v) { wifi_tx_data_rate_v = (unsigned int)(v & 0x1F); return 0; }
static volatile unsigned int wifi_tx_is_data_v = 0;
long wifi_tx_is_data_get(void) { return (long)wifi_tx_is_data_v; }
long wifi_tx_is_data_set(long v) { wifi_tx_is_data_v = (unsigned int)v; return 0; }

/* 2026-11-29: TCP out-of-order reassembly (opt-in per connection; tlsd).
 * The TCP layer reports a segment that arrived AHEAD of rcv_nxt (within
 * the window) instead of dropping it; tlsd keeps up to 8 of them and
 * drains them once the hole is filled, then ACKs cumulatively. */
static volatile unsigned int tcp_ooo_en_v[8];
static volatile unsigned int tcp_ooo_seq_v = 0, tcp_ooo_len_v = 0;
long tcp_ooo_en_get(long c) { return (c >= 0 && c < 8) ? (long)tcp_ooo_en_v[c] : 0; }
long tcp_ooo_en_set(long c, long v) { if (c >= 0 && c < 8) tcp_ooo_en_v[c] = (unsigned int)v; return 0; }
long tcp_ooo_seq_get(void) { return (long)tcp_ooo_seq_v; }
long tcp_ooo_len_get(void) { return (long)tcp_ooo_len_v; }
long tcp_ooo_note(long seq, long len) { tcp_ooo_seq_v = (unsigned int)seq; tcp_ooo_len_v = (unsigned int)len; return 0; }
static unsigned char tlsd_ooo_buf_v[8][1472];
static volatile unsigned int tlsd_ooo_seq_v[8], tlsd_ooo_len_v[8], tlsd_ooo_valid_v[8];
void *tlsd_ooo_buf_ptr(long i) { return tlsd_ooo_buf_v[(i < 0 || i > 7) ? 0 : i]; }
long tlsd_ooo_seq_get(long i) { return (i >= 0 && i < 8) ? (long)tlsd_ooo_seq_v[i] : 0; }
long tlsd_ooo_len_get(long i) { return (i >= 0 && i < 8) ? (long)tlsd_ooo_len_v[i] : 0; }
long tlsd_ooo_valid_get(long i) { return (i >= 0 && i < 8) ? (long)tlsd_ooo_valid_v[i] : 0; }
long tlsd_ooo_store(long i, long seq, long len) { if (i >= 0 && i < 8) { tlsd_ooo_seq_v[i] = (unsigned int)seq; tlsd_ooo_len_v[i] = (unsigned int)len; tlsd_ooo_valid_v[i] = 1; } return 0; }
long tlsd_ooo_drop(long i) { if (i >= 0 && i < 8) tlsd_ooo_valid_v[i] = 0; return 0; }
long tlsd_ooo_reset(void) { for (int i = 0; i < 8; i++) tlsd_ooo_valid_v[i] = 0; return 0; }

/* test-only: drop every Nth frame received on the tlsd connection (0 = off) */
/* 2026-11-29: runtime switch for tlsd's receive-side TCP tuning (delayed
 * ACK / free-space window / out-of-order reassembly), and the time the
 * pending delayed ACK was deferred (it is flushed after 5 ms at most). */
/* 2026-11-30: rxtune default ON. With the RX drain fixed (no frames lost on
 * the receive side) it wins every A/B pair on real HW: 14.3-14.4 s vs
 * 15.4-15.6 s per 4 MB, 0 out-of-order segments, ~1620 vs 2810 TX frames. */
static volatile unsigned int tlsd_rxtune_v = 1, tcp_ackpend_t_v = 0;
/* 2026-11-29: keep receiving while a WiFi kernel upload processes a record */
static volatile unsigned int kunet_pump_v = 0;
/* 2026-11-30: WiFi RX queue -- a PERMANENTLY pending bulk-IN transfer on
 * DWC2 host channel 1, as Linux keeps RX URBs queued. Measured on real HW:
 * with bulk-IN armed only during short polls, an idle board received 28-43
 * of 100 unicast packets (all of them while armed continuously) -- frames
 * arriving with no transfer pending are mostly lost, which broke every
 * hourly WPA2 group rekey. usb_rxq_service() moves a completed transfer
 * into a ring and re-arms at once; it is written to be called from the
 * USB interrupt (event-driven) as well as from task context. Channel 0
 * stays the control / bulk-OUT channel. DMA buffers are in non-cacheable
 * memory (MMU maps all non-stack data non-cacheable), bus alias 0x4xxxxxxx. */
#define RXQ_DWC2   0x20980000u
#define RXQ_REG(o) (*(volatile unsigned int *)(RXQ_DWC2 + (o)))
#define RXQ_CH     1u
#define RXQ_HC(o)  RXQ_REG(0x500u + RXQ_CH * 0x20u + (o))
#define RXQ_SLOTS  64u   /* 2026-11-30: 32 dropped ~1% of frames under full upload load; heap-allocated (static would cross the bss guard page) */
#define RXQ_MAX    2048u
#define RXQ_TIMER  (*(volatile unsigned int *)0x20003004u)
static unsigned char rxq_dma[RXQ_MAX] __attribute__((aligned(32)));
static unsigned char (*rxq_slot)[RXQ_MAX];               /* RXQ_SLOTS x RXQ_MAX, allocated once (never freed) */
static unsigned short rxq_len[RXQ_SLOTS];
static volatile unsigned int rxq_head, rxq_tail;          /* producer / consumer counters */
static volatile unsigned int rxq_on, rxq_dev, rxq_ep, rxq_mps, rxq_pid;
static volatile unsigned int rxq_want = 1;                 /* default ON (verified on real HW 2026-11-30) */
static volatile unsigned int rxq_wake_task = 0xFFu;       /* task_wrx's id, woken by the IRQ */
static volatile unsigned int rxq_fg_task = 0xFFu;         /* a foreground network waiter (e.g. tlsd accept) */
extern volatile unsigned int tick_count;
extern long long sleep_until_table_set_at(unsigned long index, unsigned long v);
extern long sleep_until_table_get_at(unsigned long index);
/* 2026-11-30: event-driven wake, callable from IRQ or task context. Wakes
 * task `id` out of a TIMED sleep only: sleep_until 0x7FFFFFFF parks a task
 * on a mutex / blocking wait and is never touched. Any IRQ taken while a
 * user-mode task runs reschedules on exit (scheduler_switch_from_irq), so
 * the woken task runs right after the IRQ, not at the next 500 ms tick. */
long long dhruva_wake_task(long id)
{
    if (id < 0 || id >= 16) return 0;
    int su = (int)sleep_until_table_get_at((unsigned long)id);
    if (su != 0x7FFFFFFF && su > (int)tick_count) {
        (void)sleep_until_table_set_at((unsigned long)id, tick_count);
        return 1;
    }
    return 0;
}
static volatile unsigned int sched_last_tick_clo_v = 0, sched_slow_last_clo_v = 0;
long sched_last_tick_clo_get(void) { return (long)sched_last_tick_clo_v; }
long long sched_last_tick_clo_set(long v) { sched_last_tick_clo_v = (unsigned int)v; return 0; }
long sched_slow_last_clo_get(void) { return (long)sched_slow_last_clo_v; }
long long sched_slow_last_clo_set(long v) { sched_slow_last_clo_v = (unsigned int)v; return 0; }
/* ---- Clock readback (2026-11-30). The firmware owns every clock; the
 * kernel only reads them back. ids: 1 EMMC, 2 UART, 3 ARM, 4 CORE, 8 SDRAM.
 * Slot index i -> id clk_ids[i]. All mailbox use after boot happens under
 * the DharaFS mutex (task_e / shell), so calls never interleave. */
long long mbox_property_call(long long buf_addr);
static volatile unsigned int clk_mbox[8] __attribute__((aligned(16)));
static const unsigned int clk_ids[5] = { 3u, 4u, 8u, 2u, 1u };
static unsigned int clk_tab[5][3];          /* [slot][0 cur,1 min,2 max] Hz */
static unsigned int clk_arm_meas_x10 = 0;   /* measured ARM MHz x10, 0 = not measured */
static unsigned int clk_sd_parent_hz = 0, clk_sd_div = 0, clk_sd_target_hz = 0;
long clk_query(long tag, long id) {
    clk_mbox[0] = 32u; clk_mbox[1] = 0u; clk_mbox[2] = (unsigned int)tag;
    clk_mbox[3] = 8u; clk_mbox[4] = 0u; clk_mbox[5] = (unsigned int)id;
    clk_mbox[6] = 0u; clk_mbox[7] = 0u;
    if (mbox_property_call((long long)(unsigned int)clk_mbox) != 0) return 0;
    if ((clk_mbox[4] & 0x80000000u) == 0u || clk_mbox[5] != (unsigned int)id) return 0;
    return (long)clk_mbox[6];
}
long clk_live_hz(long id) { return clk_query(0x00030002, id); }
/* ARM1176 cycle counter (PMNC/CCNT, cp15 c15 c12) against the 1 MHz system
 * timer: an independent check that the firmware's reported ARM rate is
 * real. Real hardware only (QEMU does not model the ARM1176 PMU). */
static unsigned int clk_measure_arm_x10(void) {
    volatile unsigned int *clo = (volatile unsigned int *)0x20003004u;
    unsigned int pmnc = (1u << 0) | (1u << 2);   /* enable, reset CCNT, no /64 divider */
    unsigned int t0, t1, c0, c1;
    __asm__ volatile("mcr p15, 0, %0, c15, c12, 0" :: "r"(pmnc));
    t0 = *clo; while (*clo == t0) { } t0 = *clo;
    __asm__ volatile("mrc p15, 0, %0, c15, c12, 1" : "=r"(c0));
    do { t1 = *clo; } while ((t1 - t0) < 2000u);
    __asm__ volatile("mrc p15, 0, %0, c15, c12, 1" : "=r"(c1));
    if (t1 == t0) return 0u;
    /* cycles over a ~2 ms window (actual elapsed used, so a preempting IRQ
     * cannot skew it): MHz x10 = cycles*10/us; cycles < 4e8/s fits 32 bits */
    return ((c1 - c0) / (t1 - t0)) * 10u + (((c1 - c0) % (t1 - t0)) * 10u) / (t1 - t0);
}
long long clk_boot_readback(long real_hw) {
    unsigned int i;
    for (i = 0; i < 5u; i++) {
        clk_tab[i][0] = (unsigned int)clk_query(0x00030002, (long)clk_ids[i]);
        clk_tab[i][1] = (unsigned int)clk_query(0x00030007, (long)clk_ids[i]);
        clk_tab[i][2] = (unsigned int)clk_query(0x00030004, (long)clk_ids[i]);
    }
    if (real_hw == 1) clk_arm_meas_x10 = clk_measure_arm_x10();
    return 0;
}
long clk_tab_get(long slot, long kind) {
    if (slot < 0 || slot >= 5 || kind < 0 || kind >= 3) return 0;
    return (long)clk_tab[slot][kind];
}
long clk_id_at(long slot) { return (slot >= 0 && slot < 5) ? (long)clk_ids[slot] : 0; }
long clk_arm_meas_x10_get(void) { return (long)clk_arm_meas_x10; }
long long clk_sd_rec_set(long parent_hz, long div, long target_hz) {
    clk_sd_parent_hz = (unsigned int)parent_hz; clk_sd_div = (unsigned int)div;
    clk_sd_target_hz = (unsigned int)target_hz; return 0;
}
long clk_sd_parent_get(void) { return (long)clk_sd_parent_hz; }
long clk_sd_div_get(void) { return (long)clk_sd_div; }
long clk_sd_target_get(void) { return (long)clk_sd_target_hz; }
/* ---- BLACKBOX (2026-11-30): see BB_RECORD in boot/fiq_entry.S. The ring
 * at 0x009F0000 survives a watchdog reset; bb_boot_snapshot() copies the
 * previous boot's ring before interrupts are enabled, then re-arms it. */
#define BB_ADDR  0x009F0000u
#define BB_MAGIC 0xB1ACB0C5u
static unsigned int bb_prev[64][4];
static unsigned int bb_prev_idx = 0, bb_prev_valid = 0, bb_prev_gen = 0;
long long bb_boot_snapshot(void) {
    volatile unsigned int *b = (volatile unsigned int *)BB_ADDR;
    unsigned int i, j, gen = 1;
    if (b[0] == BB_MAGIC) {
        for (i = 0; i < 64u; i++) for (j = 0; j < 4u; j++) bb_prev[i][j] = b[16u + i * 4u + j];
        bb_prev_idx = b[1] & 63u; bb_prev_gen = b[2]; bb_prev_valid = 1;
        gen = b[2] + 1u;
    }
    for (i = 0; i < 256u; i++) b[16u + i] = 0u;
    b[1] = 0u; b[2] = gen; b[0] = BB_MAGIC;
    return 0;
}
long bb_prev_valid_get(void) { return (long)bb_prev_valid; }
long bb_prev_gen_get(void) { return (long)bb_prev_gen; }
/* k = 0 is the NEWEST entry, k = 63 the oldest. field 0 clo, 1 task|kind<<8, 2 pc, 3 cpsr */
long bb_prev_get(long k, long field) {
    if (k < 0 || k > 63 || field < 0 || field > 3) return 0;
    return (long)bb_prev[(bb_prev_idx + 63u - (unsigned int)k) & 63u][field];
}
/* live ring (this boot), same indexing */
long bb_live_get(long k, long field) {
    volatile unsigned int *b = (volatile unsigned int *)BB_ADDR;
    if (k < 0 || k > 63 || field < 0 || field > 3) return 0;
    return (long)b[16u + (((b[1] & 63u) + 63u - (unsigned int)k) & 63u) * 4u + (unsigned int)field];
}
static volatile long dhruva_shell_task_id = -1;
/* per-task "holds the DharaFS/SD mutex" flags (fs_lock / fs_unlock) */
static volatile unsigned char fs_held_v[16];
long fs_held_get(long t) { return (t >= 0 && t < 16) ? (long)fs_held_v[t] : 0; }
long long fs_held_set(long t, long v) { if (t >= 0 && t < 16) fs_held_v[t] = (unsigned char)v; return 0; }
long long shell_task_id_set(long id) { dhruva_shell_task_id = id; return 0; }
long long shell_task_wake(void) { return dhruva_wake_task(dhruva_shell_task_id); }
static volatile unsigned int rxq_stat[8];                 /* 0 frames 1 ring-full drops 2 errors 3 arms 4 irqs 5 empty-halts */
static inline void rxq_dmb(void) { __asm__ volatile("mcr p15, 0, %0, c7, c10, 5" :: "r"(0) : "memory"); }
static void rxq_arm(void)
{
    unsigned int pk = RXQ_MAX / (rxq_mps ? rxq_mps : 512u);
    RXQ_HC(0x08) = 0xFFFFFFFFu;                            /* clear HCINT */
    RXQ_HC(0x04) = 0;                                      /* HCSPLT: no split */
    RXQ_HC(0x10) = (rxq_pid << 29) | (pk << 19) | RXQ_MAX; /* HCTSIZ */
    RXQ_HC(0x14) = (unsigned int)(unsigned long)rxq_dma | 0x40000000u;
    rxq_dmb();
    RXQ_HC(0x00) = (1u << 31) | (rxq_dev << 22) | (1u << 20) | (2u << 18) | (1u << 15) | (rxq_ep << 11) | rxq_mps;
    rxq_stat[3]++;
}
/* Completed transfer -> ring, re-arm. Returns 1 if something completed. */
long long usb_rxq_service(void)
{
    if (!rxq_on) return 0;
    unsigned int hi = RXQ_HC(0x08);
    if (!(hi & 0x2u)) return 0;                            /* not halted: still pending */
    unsigned int tsz = RXQ_HC(0x10);
    if (hi & 0x1u) {                                       /* XFERCOMPL */
        unsigned int got = RXQ_MAX - (tsz & 0x7FFFFu);
        unsigned int npid = (tsz >> 29) & 3u;
        if (npid == 0u || npid == 2u) rxq_pid = npid;      /* hardware's next DATA0/DATA1 */
        if (got > 0 && got <= RXQ_MAX) {
            if (rxq_head - rxq_tail < RXQ_SLOTS) {
                unsigned int h = rxq_head % RXQ_SLOTS;
                const unsigned int *sw = (const unsigned int *)rxq_dma;
                unsigned int *dw = (unsigned int *)rxq_slot[h];
                for (unsigned int i = 0; i < (got + 3u) / 4u; i++) dw[i] = sw[i];   /* both 4-aligned */
                rxq_len[h] = (unsigned short)got;
                rxq_dmb();
                rxq_head++;
                rxq_stat[0]++;
                /* Event-driven consumer: wake task_wrx now -- but only out
                 * of a timed sleep. 0x7FFFFFFF parks a task on a mutex /
                 * blocking wait; waking that would break its semantics. */
                (void)dhruva_wake_task((long)rxq_wake_task);
                (void)dhruva_wake_task((long)rxq_fg_task);
            } else {
                rxq_stat[1]++;
            }
        }
    } else if (hi & 0x7BCu) {                              /* AHB/STALL/XACT/BBL/FRMOVR/DATATGL error */
        rxq_stat[2]++;
        if (hi & 0x400u) rxq_pid = (rxq_pid == 0u) ? 2u : 0u;
    } else {
        rxq_stat[5]++;                                     /* halted for no reason (e.g. CHDIS) */
    }
    if (rxq_on) rxq_arm();
    return 1;
}
long long usb_rxq_start(long dev, long ep, long mps, long toggle)
{
    if (!rxq_slot) {
        rxq_slot = dhruva_alloc_bytes((long)(RXQ_SLOTS * RXQ_MAX));   /* 4-aligned, persistent */
        if (!rxq_slot) return -1;
    }
    rxq_dev = (unsigned int)dev; rxq_ep = (unsigned int)ep & 0xFu;
    rxq_mps = (unsigned int)mps; rxq_pid = toggle ? 2u : 0u;
    rxq_head = rxq_tail = 0;
    rxq_on = 1;
    /* Event-driven completion: ONLY channel 1's halt reaches the USB IRQ
     * line (GINTMSK = HCINT only, HAINTMSK = channel 1 only), so no other
     * DWC2 source can storm it; channel 0 stays polled via raw status. */
    RXQ_HC(0x0C) = 0x2u;                                   /* HCINTMSK1: CHHLTD */
    {   /* HAINTMSK read-modify-write with IRQ+FIQ masked: the FIQ tick sets
         * the HID poller's bit 2 (kernel/usb_hidq.vani hq_start) */
        unsigned long hm = dhruva_crit_enter();
        RXQ_REG(0x418) |= 1u << RXQ_CH;
        dhruva_crit_exit(hm);
    }
    RXQ_REG(0x018) = 1u << 25;                             /* GINTMSK: HCINT */
    RXQ_REG(0x008) |= 1u;                                  /* GAHBCFG: GLBL_INTR_EN */
    *(volatile unsigned int *)0x2000B210u = 1u << 9;       /* IC_ENABLE1: USB (IRQ 9) */
    rxq_arm();
    return 0;
}
extern long long usb_hq_service(void);
/* USB IRQ (irq_dispatch, IRQ mode): channel-1 completion -> ring, re-arm;
 * channel 2 -> HID poller state machine. */
long long usb_rxq_irq(void)
{
    rxq_stat[4]++;
    unsigned int haint = RXQ_REG(0x414);
    if (haint & (1u << RXQ_CH)) (void)usb_rxq_service();   /* HAINT */
    if (haint & (1u << 2)) (void)usb_hq_service();         /* HID interrupt-IN poller (kernel/usb_hidq.vani) */
    if (!rxq_on) RXQ_HC(0x08) = 0xFFFFFFFFu;               /* never leave the line asserted */
    return 0;
}
/* Halt the channel; returns the data toggle to resume with (0/1). */
long long usb_rxq_stop(void)
{
    if (!rxq_on) return (long long)(rxq_pid == 2u);
    unsigned long crit = dhruva_crit_enter();
    RXQ_REG(0x418) &= ~(1u << RXQ_CH);                     /* mask channel 1 first */
    rxq_on = 0;
    dhruva_crit_exit(crit);
    unsigned int c = RXQ_HC(0x00);
    if (c & (1u << 31)) {
        RXQ_HC(0x00) = c | (1u << 31) | (1u << 30);       /* CHENA|CHDIS */
        unsigned int t0 = RXQ_TIMER;
        while (!(RXQ_HC(0x08) & 0x2u) && (RXQ_TIMER - t0) < 250000u) { }
    }
    unsigned int hi = RXQ_HC(0x08), tsz = RXQ_HC(0x10);
    if (hi & 0x1u) { unsigned int npid = (tsz >> 29) & 3u; if (npid == 0u || npid == 2u) rxq_pid = npid; }
    RXQ_HC(0x08) = 0xFFFFFFFFu;
    rxq_head = rxq_tail = 0;
    return (long long)(rxq_pid == 2u);
}
/* Next received USB transfer into dst; waits up to wait_us for one. */
long long usb_rxq_recv(void *dst, long max, long wait_us)
{
    unsigned int t0 = RXQ_TIMER, last_svc = t0 - 1000u;
    for (;;) {
        /* The IRQ normally services the channel; this fallback (e.g. if the
         * interrupt enable was lost) runs at most every 200 us, masked so it
         * cannot interleave with the IRQ's own service. */
        if (rxq_tail == rxq_head && (RXQ_TIMER - last_svc) >= 200u) {
            unsigned long crit = dhruva_crit_enter();
            (void)usb_rxq_service();
            dhruva_crit_exit(crit);
            last_svc = RXQ_TIMER;
        }
        if (rxq_tail != rxq_head) {
            unsigned int t = rxq_tail % RXQ_SLOTS, n = rxq_len[t];
            if ((long)n > max) n = (unsigned int)max;
            unsigned char *d = dst;
            if (((unsigned long)d & 3u) == 0u) {
                unsigned int *dw = (unsigned int *)d;
                const unsigned int *sw = (const unsigned int *)rxq_slot[t];
                for (unsigned int i = 0; i < n / 4u; i++) dw[i] = sw[i];
                for (unsigned int i = n & ~3u; i < n; i++) d[i] = rxq_slot[t][i];
            } else {
                for (unsigned int i = 0; i < n; i++) d[i] = rxq_slot[t][i];
            }
            rxq_dmb();
            rxq_tail++;
            return (long long)n;
        }
        if ((RXQ_TIMER - t0) >= (unsigned int)wait_us) return -1;
    }
}
long usb_rxq_on_get(void) { return (long)rxq_on; }
long usb_rxq_want_get(void) { return (long)rxq_want; }
long long usb_rxq_wake_task_set(long id) { rxq_wake_task = (unsigned int)id; return 0; }
long long usb_rxq_fg_task_set(long id) { rxq_fg_task = (unsigned int)id; return 0; }
long usb_rxq_pending(void) { return (long)(rxq_head - rxq_tail); }
long long usb_rxq_want_set(long v) { rxq_want = (unsigned int)v; return 0; }
long usb_rxq_stat_get(long i) { return (i >= 0 && i < 8) ? (long)rxq_stat[i] : 0; }

/* bulk-IN poll-cap override (0 = default WIFI_BULK_IN_POLL_CAP) */
static volatile unsigned int wifi_bulkin_cap_v = 0;
/* 2026-11-29: WiFi keepalive -- link TX count and time last seen moving */
static volatile unsigned int wifi_ka_c_v = 0, wifi_ka_t_v = 0, wifi_ka_sent_v = 0;
/* 2026-11-29: automatic re-join after the link drops (want = a join
 * succeeded once; next = TIMER_CLO of the next attempt, 0 = none yet) */
static volatile unsigned int wifi_aj_want_v = 0, wifi_aj_next_v = 0, wifi_aj_backoff_v = 5000000, wifi_aj_count_v = 0;
long wifi_aj_want_get(void) { return (long)wifi_aj_want_v; }
long long wifi_aj_want_set(long v) { wifi_aj_want_v = (unsigned int)v; return 0; }
long wifi_aj_next_get(void) { return (long)wifi_aj_next_v; }
long long wifi_aj_next_set(long v) { wifi_aj_next_v = (unsigned int)v; return 0; }
long wifi_aj_backoff_get(void) { return (long)wifi_aj_backoff_v; }
long long wifi_aj_backoff_set(long v) { wifi_aj_backoff_v = (unsigned int)v; return 0; }
long wifi_aj_count_get(void) { return (long)wifi_aj_count_v; }
long long wifi_aj_count_bump(void) { wifi_aj_count_v++; return 0; }
static volatile unsigned int wifi_aj_due_v = 0;
long wifi_aj_due_get(void) { return (long)wifi_aj_due_v; }
long long wifi_aj_due_set(long v) { wifi_aj_due_v = (unsigned int)v; return 0; }
long wifi_ka_c_get(void) { return (long)wifi_ka_c_v; }
long wifi_ka_t_get(void) { return (long)wifi_ka_t_v; }
long wifi_ka_sent_get(void) { return (long)wifi_ka_sent_v; }
long long wifi_ka_mark(long c, long t) { wifi_ka_c_v = (unsigned int)c; wifi_ka_t_v = (unsigned int)t; return 0; }
long long wifi_ka_sent_bump(void) { wifi_ka_sent_v++; return 0; }
long wifi_bulkin_cap_get(void) { return (long)wifi_bulkin_cap_v; }
long long wifi_bulkin_cap_set(long v) { wifi_bulkin_cap_v = (unsigned int)v; return 0; }
long kunet_pump_get(void) { return (long)kunet_pump_v; }
long long kunet_pump_set(long v) { kunet_pump_v = (unsigned int)v; return 0; }
long tlsd_rxtune_get(void) { return (long)tlsd_rxtune_v; }
long long tlsd_rxtune_set(long v) { tlsd_rxtune_v = (unsigned int)v; return 0; }
long tcp_ackpend_t_get(void) { return (long)tcp_ackpend_t_v; }
long long tcp_ackpend_t_set(long v) { tcp_ackpend_t_v = (unsigned int)v; return 0; }
static volatile unsigned int tlsd_rxdrop_n_v = 0, tlsd_rxdrop_ctr_v = 0;
long tlsd_rxdrop_n_get(void) { return (long)tlsd_rxdrop_n_v; }
long tlsd_rxdrop_n_set(long v) { tlsd_rxdrop_n_v = (unsigned int)v; tlsd_rxdrop_ctr_v = 0; return 0; }
long tlsd_rxdrop_tick(void) { if (tlsd_rxdrop_n_v == 0) return 0; tlsd_rxdrop_ctr_v++; return (tlsd_rxdrop_ctr_v % tlsd_rxdrop_n_v) == 0 ? 1 : 0; }
