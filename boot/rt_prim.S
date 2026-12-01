/* boot/rt_prim.S -- the machine-level primitives the vani kernel runtime
 * (kernel/rt/runtime.vani) cannot express itself. 2026-12-01: the C
 * runtime (boot/rpi1/runtime_stubs.c) was ported to vani; what remains
 * here is deliberately logic-free -- each routine is one or two
 * instructions, so every decision stays in vani.
 *
 *   identity casts   address <-> reference views (vani keeps references
 *                    and integers apart; at the machine level both are a
 *                    register holding an address)
 *   CPSR access      read, mask I+F, restore I+F
 *   exit entry       hands the trapping call site (lr) to the vani panic handler
 *   cycle counter    ARM1176 PMU (cp15 c15), clock self-check
 *   heap storage     the 768 KB bump-allocator arena (.bss, zeroed at boot)
 *
 * AAPCS: r0-r3 arguments/results, nothing callee-saved is touched. */

.section ".text"

/* mut ref i64 / ref [u8; N] / mut ref [u8; N]  <-  u32 address, and back */
.global u32_to_ptr
.global u32_to_marr256
.global arr64_to_u32
.global str_to_u32
u32_to_ptr:
u32_to_marr256:
arr64_to_u32:
str_to_u32:
    bx lr

/* ref [u8; N] view at base + off (a reference derived from a reference) */
.global ptr_view64
.global ptr_view256
ptr_view64:
ptr_view256:
    add r0, r0, r1
    bx lr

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

/* i64 pmu_ccnt_start(void): enable the PMU, reset CCNT, no /64 divider */
.global pmu_ccnt_start
pmu_ccnt_start:
    mov r0, #5
    mcr p15, 0, r0, c15, c12, 0
    mov r0, #0
    mov r1, #0
    bx lr

/* u32 pmu_ccnt_read(void) */
.global pmu_ccnt_read
pmu_ccnt_read:
    mrc p15, 0, r0, c15, c12, 1
    bx lr

/* u32 rt_heap_base(void): address of the bump-allocator arena */
.global rt_heap_base
rt_heap_base:
    ldr r0, =rt_heap
    bx lr
.ltorg

.section ".bss"
.balign 8
rt_heap:
    .space 786432
