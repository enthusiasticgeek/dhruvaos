/* boot/ui_state.S (2026-11-30) -- the one primitive vani cannot express
 * for the display/input subsystem (kernel/ui/ui.vani): an atomic slot
 * reservation for the lock-free HDMI console mirror ring, which is fed
 * from any context (task, IRQ, FIQ) by con_putc.
 *
 * u32 ui_atomic_reserve(u32 head_addr, u32 tail_addr, u32 cap)
 *   LDREX/STREX loop on *head_addr: if (*head - *tail) < cap, increments
 *   *head and returns the OLD value (the reserved index); otherwise
 *   returns 0xFFFFFFFF and reserves nothing. AAPCS: r4 saved (4 bytes). */
.text
.global ui_atomic_reserve
ui_atomic_reserve:
    push {r4}
1:  ldrex r3, [r0]
    ldr   r12, [r1]
    sub   r12, r3, r12
    cmp   r12, r2
    bhs   2f
    add   r12, r3, #1
    strex r4, r12, [r0]
    cmp   r4, #0
    bne   1b
    mov   r0, r3
    pop   {r4}
    bx    lr
2:  clrex
    mvn   r0, #0
    pop   {r4}
    bx    lr
