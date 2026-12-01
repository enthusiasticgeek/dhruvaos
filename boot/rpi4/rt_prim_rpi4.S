/* boot/rpi4/rt_prim_rpi4.S -- machine primitives for the vani Pi 4
 * runtime (kernel/rt/runtime_rpi4.vani). 2026-12-01: the C runtime
 * (boot/rpi4/runtime_stubs_rpi4.c) was ported to vani; what stays here is
 * logic-free: interrupt-mask save/restore and the byte accessors that
 * vendored packages (vendor/tls13) declare extern. */
.section ".text"

/* u64 cpu_irq_save(void): DAIF before, IRQ masked after */
.global cpu_irq_save
cpu_irq_save:
    mrs x0, daif
    msr daifset, #2
    ret

/* i64 cpu_irq_restore(u64 daif) */
.global cpu_irq_restore
cpu_irq_restore:
    msr daif, x0
    mov x0, #0
    ret

/* u32 buf_write_byte(buf, offset, value) / u32 buf_read_byte(buf, offset) */
.global buf_write_byte
buf_write_byte:
    strb w2, [x0, w1, uxtw]
    mov w0, #0
    ret

.global buf_read_byte
buf_read_byte:
    ldrb w0, [x0, w1, uxtw]
    ret
