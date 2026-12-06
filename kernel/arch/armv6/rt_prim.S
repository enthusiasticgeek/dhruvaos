/* kernel/arch/armv6/rt_prim.S -- the machine-level primitives the vani kernel runtime
 * (kernel/rt/runtime.vani) cannot express itself. 2026-12-01: the C
 * runtime (boot/rpi1/runtime_stubs.c) was ported to vani; what remains
 * here is deliberately logic-free -- each routine is one or two
 * instructions, so every decision stays in vani. (2026-12-01: the
 * address <-> reference identity casts that used to live here are now
 * the vani builtins addr_ref / addr_bytes / addr_view / ref_addr / str_addr.)
 *
 *   CPSR access      read, mask I+F, restore I+F
 *   exit entry       hands the trapping call site (lr) to the vani panic handler
 *   cycle counter    ARM1176 PMU control write + CCNT read (cp15 c15)
 *   heap storage     the 768 KB bump-allocator arena (.bss, zeroed at boot)
 *
 * AAPCS: r0-r3 arguments/results, nothing callee-saved is touched. */

.section ".text"

/* void exit(int code): the compiler's trap paths end in exit(3), called
 * directly from the trapping function -- pass that call site (lr) on to
 * the vani panic handler, which never returns. */
.global exit
exit:
    mov r1, lr
    b rt_panic_exit

/* u32 cpu_cpsr_get(void) */
.global cpu_cpsr_get
cpu_cpsr_get:
    mrs r0, cpsr
    bx lr

/* u32 cpu_mask_if(void): mask IRQ+FIQ, return the previous I/F bits (0xC0 mask) */
.global cpu_mask_if
cpu_mask_if:
    mrs r0, cpsr
    cpsid if
    and r0, r0, #0xC0
    bx lr

/* u32 cpu_ctz32(u32 x): index of the lowest set bit, 32 if x == 0
 * (2026-12-06, the constant-time scheduler's bitmap search). ARMv5+ CLZ
 * on the isolated lowest bit: x & -x has one bit set; 31 - clz gives its
 * index. Scratch r0-r1 only. */
.global cpu_ctz32
cpu_ctz32:
    rsb r1, r0, #0
    and r0, r0, r1
    clz r0, r0
    rsb r0, r0, #31
    cmn r0, #1
    moveq r0, #32
    bx lr

/* i64 cpu_restore_if(u32 token): restore the I/F bits saved by cpu_mask_if */
.global cpu_restore_if
cpu_restore_if:
    mrs r1, cpsr
    bic r1, r1, #0xC0
    and r0, r0, #0xC0
    orr r1, r1, r0
    msr cpsr_c, r1
    mov r0, #0
    mov r1, #0
    bx lr

/* i64 pmu_ctrl_write(u32 value): ARM1176 PMU control register (cp15 c15,
 * c12, 0). The values (enable, resets, divider) are chosen in vani. */
.global pmu_ctrl_write
pmu_ctrl_write:
    mcr p15, 0, r0, c15, c12, 0
    mov r0, #0
    mov r1, #0
    bx lr

/* u32 pmu_ccnt_read(void) */
.global pmu_ccnt_read
pmu_ccnt_read:
    mrc p15, 0, r0, c15, c12, 1
    bx lr

/* 2026-12-05: the heap is no longer a .bss block here -- it lives at the
 * board's MEM_HEAP_BASE (CONFIG_HEAP_MB), mapped by cache_policy.vani;
 * rt_heap_base() is defined there. */
