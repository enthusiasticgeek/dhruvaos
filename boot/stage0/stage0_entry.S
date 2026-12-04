/* Stage-0 A/B kernel-slot loader -- entry point and exception vectors.
 * BCM2835 / Pi 1 Model B (ARM1176JZF-S, ARMv6). Linked at 0x8000 -- the
 * fixed physical address GPU firmware always loads the file named
 * `kernel.img` at (see link.ld). This file now permanently IS that
 * file; the real DhruvaOS kernel moved to 0x00200000 and is loaded by
 * this program, not by firmware directly.
 *
 * Deliberately a near-verbatim copy of boot/rpi1/boot.S's own two
 * hardest-won real-hardware lessons (safe_svcmode_maskall + copying the
 * vector table down to address 0, since ARMv6 has no VBAR) -- stage-0
 * is the one piece of this feature that, if subtly wrong, causes
 * exactly the kind of silent unrecoverable hang this whole feature
 * exists to let the user avoid without a physical card swap. Everything
 * else about boot.S (MMU page tables, per-mode stacks beyond SVC,
 * domain setup) is deliberately NOT replicated -- stage-0 never unmasks
 * IRQ/FIQ, so none of that machinery is needed, and every line not needed
 * is a line that can't have a bug. 2026-12-04: stage-0 does turn the MMU
 * on, with a flat 1:1 section map built in vani (s0_caches_on), purely so
 * the data cache works; stage0_jump_kernel turns it off again.
 */

.section ".vectors", "ax"
.global _start
_start:
    ldr pc, [pc, #24]   /* 0x00: reset */
    ldr pc, [pc, #24]   /* 0x04: undefined instruction */
    ldr pc, [pc, #24]   /* 0x08: software interrupt (SWI/SVC) */
    ldr pc, [pc, #24]   /* 0x0C: prefetch abort */
    ldr pc, [pc, #24]   /* 0x10: data abort */
    ldr pc, [pc, #24]   /* 0x14: reserved */
    ldr pc, [pc, #24]   /* 0x18: IRQ */
    ldr pc, [pc, #24]   /* 0x1C: FIQ */
.word boot_entry
.word stage0_fault   /* undef -- never legitimately reached */
.word stage0_fault   /* SWI -- stage-0 never issues one */
.word stage0_fault   /* prefetch abort */
.word stage0_fault   /* data abort */
.word stage0_fault   /* reserved */
.word stage0_fault   /* IRQ -- never unmasked, so never legitimate */
.word stage0_fault   /* FIQ -- same */

.section ".text.boot"
.global boot_entry
boot_entry:
    /* Force SVC mode, mask IRQ+FIQ -- firmware's handoff state is not
     * guaranteed (see boot.S's own identical fix, task #163). */
    mrs r0, cpsr
    bic r0, r0, #0x1F
    orr r0, r0, #0xD3
    msr cpsr_c, r0

    /* Copy the 16-word vector table down to address 0 -- ARMv6 has no
     * VBAR, hardware only ever reads exceptions from 0x0. */
    ldr r0, =_start
    mov r1, #0
    ldmia r0!, {r2, r3, r4, r5, r6, r7, r8, r9}
    stmia r1!, {r2, r3, r4, r5, r6, r7, r8, r9}
    ldmia r0!, {r2, r3, r4, r5, r6, r7, r8, r9}
    stmia r1!, {r2, r3, r4, r5, r6, r7, r8, r9}

    /* Defensive cache/MMU/TLB/branch-predictor invalidate -- same
     * reasoning as boot.S's own checkpoint 1: don't trust firmware left
     * this core in a clean state at an address range (0x8000 and now
     * also 0x00200000, where the real kernel will shortly be read into
     * RAM) this program is about to reuse. Stage-0 never turns the MMU
     * ON (flat physical addressing throughout -- there is no page
     * table here), this only clears whatever might already be stale. */
    mrc p15, 0, r0, c1, c0, 0
    ldr r1, =stage0_boot_sctlr      /* firmware's SCTLR, for the jump */
    str r0, [r1]
    bic r0, r0, #0x1000
    bic r0, r0, #0x7
    mcr p15, 0, r0, c1, c0, 0
    mov r0, #0
    mcr p15, 0, r0, c7, c7, 0
    mcr p15, 0, r0, c8, c7, 0
    mcr p15, 0, r0, c7, c5, 6
    mcr p15, 0, r0, c7, c10, 4
    mcr p15, 0, r0, c7, c5, 4

    /* 2026-12-04: instruction cache + branch prediction ON for stage0's own
     * run (SCTLR.I bit 12, SCTLR.Z bit 11; legal with the MMU off -- data
     * stays uncached). With I off every instruction was a DRAM fetch:
     * SHA-256 of a 2 MB kernel took 13.3 s. Both caches were just
     * invalidated above; stage0_jump_kernel turns I/Z back off and
     * invalidates again, so the kernel is entered exactly as before. */
    mrc p15, 0, r0, c1, c0, 0
    orr r0, r0, #0x1800
    mcr p15, 0, r0, c1, c0, 0
    mov r0, #0
    mcr p15, 0, r0, c7, c5, 4

    ldr sp, =_stage0_stack_top

    /* 2026-12-01: zero .bss -- the vani stage0 keeps its state in
     * zero-initialised `static` storage (the C version relied on RAM
     * happening to be zero for its own `static done = 0`). */
    ldr r0, =__bss_start
    ldr r1, =__bss_end
    mov r2, #0
stage0_bss_clear:
    cmp r0, r1
    strlo r2, [r0], #4
    blo stage0_bss_clear

    bl stage0_main

    /* stage0_main() never legitimately returns -- it either jumps into
     * the chosen kernel slot directly, or halts after reporting a fatal
     * error. Reaching here is itself a bug; fail loudly rather than
     * execute whatever instructions happen to follow in memory. */
    b stage0_fault_from_asm

.global stage0_fault_from_asm
stage0_fault_from_asm:
    mov r0, #0
    bl stage0_fault

/* ---- 2026-12-01: primitives for the vani stage0 (boot/stage0/stage0.vani) */

/* i64 stage0_dsb(void) / stage0_dmb(void): data synchronization / memory barrier */
.global stage0_dsb
stage0_dsb:
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 4
    mov r1, #0
    bx lr

.global stage0_dmb
stage0_dmb:
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 5
    mov r1, #0
    bx lr

/* i64 stage0_mmu_dcache_on(u32 ttb): MMU + data cache ON with the flat
 * section table at ttb (16 KiB-aligned, written while the data cache was
 * off, so already in RAM). TTBCR=0 (TTBR0 covers all 4 GiB), table walks
 * uncached, domain 0 = client (the descriptors' AP=11 grants access),
 * SCTLR.XP=1 (ARMv6 descriptor format: bit 4 is XN). VA == PA, so the
 * next instruction after the SCTLR write is the same physical address. */
.global stage0_mmu_dcache_on
stage0_mmu_dcache_on:
    mov r1, #0
    mcr p15, 0, r1, c7, c6, 0       /* invalidate D-cache (off: nothing dirty) */
    mcr p15, 0, r1, c8, c7, 0       /* invalidate TLBs */
    mcr p15, 0, r1, c2, c0, 2       /* TTBCR = 0 */
    mcr p15, 0, r0, c2, c0, 0       /* TTBR0 = table, non-cacheable walks */
    mov r1, #1
    mcr p15, 0, r1, c3, c0, 0       /* DACR: domain 0 client */
    mov r1, #0
    mcr p15, 0, r1, c7, c10, 4      /* DSB */
    mrc p15, 0, r1, c1, c0, 0
    orr r1, r1, #0x800000           /* XP */
    orr r1, r1, #0x5                /* M + C */
    mcr p15, 0, r1, c1, c0, 0
    mov r1, #0
    mcr p15, 0, r1, c7, c5, 4       /* prefetch flush */
    mov r0, #0
    bx lr

/* i64 stage0_dcache_clean_inval(void): write every dirty data-cache line
 * back to RAM and drop all lines, then DSB. For memory the GPU reads or
 * writes behind the CPU's back (the mailbox buffer). Harmless with the
 * data cache off. */
.global stage0_dcache_clean_inval
stage0_dcache_clean_inval:
    mov r0, #0
    mcr p15, 0, r0, c7, c14, 0
    mcr p15, 0, r0, c7, c10, 4
    mov r1, #0
    bx lr

/* stage0_jump_kernel(u32 arg): write the data cache back (the loaded
 * kernel is in it), turn MMU, D-cache, I-cache and branch prediction off
 * and put SCTLR.XP back to the firmware's value, then make the image
 * visible to instruction fetch (DSB, invalidate I+D caches, TLBs, branch
 * predictor, DSB, prefetch flush) and enter it at 0x00200000 with r0 = arg.
 * The kernel therefore starts in the same state as before stage-0 used
 * the MMU. Only registers between the clean and the SCTLR write: no
 * store can re-dirty the cache. */
.global stage0_jump_kernel
stage0_jump_kernel:
    mov r4, r0
    mov r0, #0
    mcr p15, 0, r0, c7, c14, 0      /* clean + invalidate D-cache */
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    ldr r1, =stage0_boot_sctlr
    ldr r1, [r1]
    and r1, r1, #0x800000           /* firmware's XP bit */
    mrc p15, 0, r0, c1, c0, 0
    bic r0, r0, #0x1800             /* I + Z off */
    bic r0, r0, #0x5                /* M + C off */
    bic r0, r0, #0x800000
    orr r0, r0, r1
    mcr p15, 0, r0, c1, c0, 0
    mov r0, #0
    mcr p15, 0, r0, c7, c5, 4       /* prefetch flush */
    mcr p15, 0, r0, c7, c10, 4
    mcr p15, 0, r0, c7, c7, 0
    mcr p15, 0, r0, c8, c7, 0
    mcr p15, 0, r0, c7, c5, 6
    mcr p15, 0, r0, c7, c10, 4
    mcr p15, 0, r0, c7, c5, 4
    mov r0, r4
    ldr r1, =0x00200000
    bx r1
.ltorg

.section ".data"
.align 2
.global stage0_boot_sctlr
stage0_boot_sctlr:
    .word 0

/* void exit(int code): the compiler's trap paths call exit(3) straight
 * from the trapping function -- pass that call site on to the vani panic
 * handler (never returns). */
.global exit
exit:
    mov r1, lr
    b stage0_panic_exit
