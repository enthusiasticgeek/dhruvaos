/* boot/uart_txq.S (2026-12-01) -- interrupt-driven UART TX queue.
 *
 * Replaces the old print path, where uart_puts held dhruva_prio_lock(0)
 * -- the highest ceiling -- while bytes went out at 115200 baud
 * (~87 us each, by PIO or DMA): a 100-character line blocked EVERY task,
 * hard-RT ones included, for ~9 ms, and a print behind a long DMA
 * transfer could wait up to 200 ms at that ceiling.
 *
 * Now every producer copies bytes into one 16 KB ring inside a short
 * IRQ+FIQ-masked section (a few microseconds per string) and returns;
 * the PL011 TX interrupt (TXIM, FIFO at/below its trigger level) moves
 * bytes from the ring to the 16-byte hardware FIFO. No priority ceiling,
 * no waiting on the wire. Ordering across all producers is preserved
 * (one ring). LF -> CRLF ("onlcr") is done here.
 *
 *   uart_txq_push(c)            one byte (any mode). 0 = queued, 1 = full
 *   uart_txq_puts_from(s, off)  NUL-terminated string from byte `off`
 *                               (any mode, <= 256 bytes per call): returns
 *                               the new offset (== strlen when done)
 *   uart_txq_isr()              PL011 TX interrupt (irq_dispatch)
 *   uart_txq_tick()             1 kHz tick safety net (FIQ): re-kicks a
 *                               queue whose TX interrupt got masked/lost
 *   uart_txq_flush_sync()       polled drain, interrupts masked, bounded
 *                               (fatal paths, boot)
 *   uart_txq_init() / uart_txq_set_ready(1)
 *
 * Until uart_txq_set_ready(1) (UART IRQ enabled, uart_rx_irq_init) every
 * push drains synchronously by polling, so early-boot output behaves as
 * before. From user mode, push/puts trap through SWI #7 / #12
 * (swi_entry.S) because cpsid is privileged.
 *
 * State at fixed addresses (docs/RAM_MAP.md): head/tail are masked
 * indices into the ring; one slot stays empty (full = next(head) == tail).
 */
.equ TXQ_HEAD,   0x006E1F00
.equ TXQ_TAIL,   0x006E1F04
.equ TXQ_READY,  0x006E1F08
.equ TXQ_DROPS,  0x006E1F0C
.equ TXQ_HIGH,   0x006E1F10      /* high-water mark (bytes queued) */
.equ TXQ_KICKS,  0x006E1F14      /* tick safety-net re-kicks */
.equ TXQ_BUF,    0x006E2000
.equ TXQ_MASK,   0x3FFF          /* 16 KB */
.equ UART_DR,    0x20201000
.equ UART_FR,    0x20201018
.equ UART_IMSC,  0x20201038
.equ UART_MIS,   0x20201040
.equ UART_ICR,   0x20201044
.equ SYS_CLO,    0x20003004
.equ TXIM,       0x20

.text

/* ---- internal helpers: caller has IRQ+FIQ masked ---- */

/* r0 = byte. Returns r0 = 0 queued / 1 full. Clobbers r1-r3, r12. */
txq_put1:
    ldr r1, =TXQ_HEAD
    ldr r2, [r1]
    ldr r3, =TXQ_TAIL
    ldr r3, [r3]
    add r12, r2, #1
    bic r12, r12, #0xC000          /* & 0x3FFF */
    cmp r12, r3
    moveq r0, #1
    bxeq lr
    ldr r3, =TXQ_BUF
    strb r0, [r3, r2]
    str r12, [r1]
    /* high-water: (head - tail) & mask */
    ldr r3, =TXQ_TAIL
    ldr r3, [r3]
    sub r2, r12, r3
    lsl r2, r2, #18
    lsr r2, r2, #18
    ldr r3, =TXQ_HIGH
    ldr r1, [r3]
    cmp r2, r1
    strhi r2, [r3]
    mov r0, #0
    bx lr

/* Free slots -> r0. Clobbers r1, r2. */
txq_space:
    ldr r1, =TXQ_HEAD
    ldr r1, [r1]
    ldr r2, =TXQ_TAIL
    ldr r2, [r2]
    sub r0, r2, r1
    sub r0, r0, #1
    lsl r0, r0, #18
    lsr r0, r0, #18
    bx lr

/* Move ring -> FIFO while the FIFO has room. Returns r0 = 1 if bytes
 * remain in the ring. Clobbers r1-r3, r12. */
txq_fill:
    ldr r1, =TXQ_HEAD
    ldr r2, [r1]
    ldr r1, =TXQ_TAIL
    ldr r3, [r1]
    ldr r12, =UART_FR
txq_fill_loop:
    cmp r2, r3
    beq txq_fill_done
    ldr r0, [r12]
    tst r0, #0x20                  /* TXFF */
    bne txq_fill_done
    ldr r0, =TXQ_BUF
    ldrb r0, [r0, r3]
    ldr r1, =UART_DR
    str r0, [r1]
    add r3, r3, #1
    bic r3, r3, #0xC000
    b txq_fill_loop
txq_fill_done:
    ldr r1, =TXQ_TAIL
    str r3, [r1]
    cmp r2, r3
    movne r0, #1
    moveq r0, #0
    bx lr

/* Spin (bounded, 50 ms) until the FIFO has room. Clobbers r0-r3. */
txq_wait_room:
    ldr r1, =SYS_CLO
    ldr r2, [r1]
    ldr r3, =UART_FR
txq_wait_room_loop:
    ldr r0, [r3]
    tst r0, #0x20
    bxeq lr
    ldr r0, [r1]
    sub r0, r0, r2
    ldr r12, =50000
    cmp r0, r12
    blo txq_wait_room_loop
    bx lr

/* Push the ring toward the wire. Not ready yet: drain everything by
 * polling (boot). Ready: fill the FIFO and arm TXIM if bytes remain. */
txq_kick:
    push {r4, lr}
    ldr r0, =TXQ_READY
    ldr r0, [r0]
    cmp r0, #0
    bne txq_kick_irq
    mov r4, #0
txq_kick_poll:
    bl txq_fill
    cmp r0, #0
    beq txq_kick_out
    bl txq_wait_room
    add r4, r4, #1
    ldr r0, =100000                /* bound: 100000 FIFO waits */
    cmp r4, r0
    blo txq_kick_poll
    b txq_kick_out
txq_kick_irq:
    bl txq_fill
    cmp r0, #0
    beq txq_kick_out
    ldr r1, =UART_IMSC
    ldr r2, [r1]
    orr r2, r2, #TXIM
    str r2, [r1]
txq_kick_out:
    pop {r4, lr}
    bx lr

/* ---- privileged implementations (also the SWI #7 / #12 targets) ---- */

.global uart_txq_push_impl
uart_txq_push_impl:
    push {r4, r5, r6, lr}
    mrs r6, cpsr
    cpsid if
    mov r4, r0
    bl txq_space
    cmp r4, #10
    moveq r1, #2
    movne r1, #1
    cmp r0, r1
    movlo r5, #1                   /* no room: report full */
    blo uart_txq_push_impl_kick
    cmp r4, #10
    bne uart_txq_push_impl_one
    mov r0, #13
    bl txq_put1
uart_txq_push_impl_one:
    mov r0, r4
    bl txq_put1
    mov r5, r0
uart_txq_push_impl_kick:
    bl txq_kick
    msr cpsr_c, r6
    mov r0, r5
    mov r1, #0
    pop {r4, r5, r6, lr}
    bx lr

/* r0 = NUL-terminated string, r1 = start offset. Returns new offset. */
.global uart_txq_puts_impl
uart_txq_puts_impl:
    push {r4, r5, r6, r7, r8, lr}
    mrs r8, cpsr
    cpsid if
    add r4, r0, r1                 /* r4 = cursor */
    mov r5, r1                     /* r5 = offset */
    mov r7, #256                   /* masked-section bound */
uart_txq_puts_loop:
    ldrb r6, [r4]
    cmp r6, #0
    beq uart_txq_puts_done
    cmp r7, #0
    beq uart_txq_puts_done
    bl txq_space
    cmp r6, #10
    moveq r1, #2
    movne r1, #1
    cmp r0, r1
    blo uart_txq_puts_done         /* ring full: caller waits, resumes at r5 */
    cmp r6, #10
    bne uart_txq_puts_one
    mov r0, #13
    bl txq_put1
uart_txq_puts_one:
    mov r0, r6
    bl txq_put1
    add r4, r4, #1
    add r5, r5, #1
    sub r7, r7, #1
    b uart_txq_puts_loop
uart_txq_puts_done:
    bl txq_kick
    msr cpsr_c, r8
    mov r0, r5
    mov r1, #0
    pop {r4, r5, r6, r7, r8, lr}
    bx lr

/* ---- any-mode wrappers (USR traps via SWI; same shape as the old
 * uart_tx_ring_push_and_drain wrapper) ---- */

.global uart_txq_push
uart_txq_push:
    push {r4, lr}
    mrs r4, cpsr
    and r4, r4, #0x1F
    cmp r4, #0x10
    bne uart_txq_push_priv
    push {r5, r7}
    mov r5, lr
    mov r7, #7
    swi #0
    mov lr, r5
    pop {r5, r7}
    b uart_txq_push_ret
uart_txq_push_priv:
    bl uart_txq_push_impl
uart_txq_push_ret:
    mov r1, #0
    pop {r4, lr}
    bx lr

.global uart_txq_puts_from
uart_txq_puts_from:
    push {r4, lr}
    mrs r4, cpsr
    and r4, r4, #0x1F
    cmp r4, #0x10
    bne uart_txq_puts_priv
    push {r5, r7}
    mov r5, lr
    mov r7, #12
    swi #0
    mov lr, r5
    pop {r5, r7}
    b uart_txq_puts_ret
uart_txq_puts_priv:
    bl uart_txq_puts_impl
uart_txq_puts_ret:
    mov r1, #0
    pop {r4, lr}
    bx lr

/* ---- interrupt side ---- */

/* PL011 TX interrupt (irq_dispatch, IRQ mode, FIQ masked). */
.global uart_txq_isr
uart_txq_isr:
    push {r4, lr}
    ldr r1, =UART_MIS
    ldr r0, [r1]
    tst r0, #TXIM
    beq uart_txq_isr_out
    bl txq_fill
    cmp r0, #0
    bne uart_txq_isr_clear
    ldr r1, =UART_IMSC             /* ring empty: stop TX interrupts */
    ldr r2, [r1]
    bic r2, r2, #TXIM
    str r2, [r1]
uart_txq_isr_clear:
    ldr r1, =UART_ICR
    mov r2, #TXIM
    str r2, [r1]
uart_txq_isr_out:
    mov r0, #0
    mov r1, #0
    pop {r4, lr}
    bx lr

/* 1 kHz tick (FIQ mode): if bytes are queued but TXIM is off (an
 * absolute IMSC write, a lost edge), kick again. */
.global uart_txq_tick
uart_txq_tick:
    push {r4, lr}
    ldr r0, =TXQ_READY
    ldr r0, [r0]
    cmp r0, #0
    beq uart_txq_tick_out
    ldr r1, =TXQ_HEAD
    ldr r1, [r1]
    ldr r2, =TXQ_TAIL
    ldr r2, [r2]
    cmp r1, r2
    beq uart_txq_tick_out
    ldr r1, =UART_IMSC
    ldr r1, [r1]
    tst r1, #TXIM
    bne uart_txq_tick_out
    ldr r1, =TXQ_KICKS
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
    bl txq_kick
uart_txq_tick_out:
    mov r0, #0
    mov r1, #0
    pop {r4, lr}
    bx lr

/* Polled drain with interrupts masked (fatal paths / boot), bounded. */
.global uart_txq_flush_sync
uart_txq_flush_sync:
    push {r4, r5, r6, lr}
    mrs r6, cpsr
    and r0, r6, #0x1F
    cmp r0, #0x10
    beq uart_txq_flush_out         /* USR mode: cpsid not allowed; IRQ drains */
    cpsid if
    mov r4, #0
uart_txq_flush_loop:
    bl txq_fill
    cmp r0, #0
    beq uart_txq_flush_restore
    bl txq_wait_room
    add r4, r4, #1
    ldr r5, =100000
    cmp r4, r5
    blo uart_txq_flush_loop
uart_txq_flush_restore:
    msr cpsr_c, r6
uart_txq_flush_out:
    mov r0, #0
    mov r1, #0
    pop {r4, r5, r6, lr}
    bx lr

.global uart_txq_init
uart_txq_init:
    mov r0, #0
    ldr r1, =TXQ_HEAD
    str r0, [r1]
    ldr r1, =TXQ_TAIL
    str r0, [r1]
    ldr r1, =TXQ_READY
    str r0, [r1]
    ldr r1, =TXQ_DROPS
    str r0, [r1]
    ldr r1, =TXQ_HIGH
    str r0, [r1]
    ldr r1, =TXQ_KICKS
    str r0, [r1]
    mov r1, #0
    bx lr

/* r0 = 1 once the UART IRQ line is enabled (TX interrupts can arrive). */
.global uart_txq_set_ready
uart_txq_set_ready:
    push {r4, r6, lr}
    mrs r6, cpsr
    and r1, r6, #0x1F
    cmp r1, #0x10
    beq uart_txq_set_ready_out     /* privileged callers only (boot) */
    cpsid if
    ldr r1, =TXQ_READY
    str r0, [r1]
    bl txq_kick
    msr cpsr_c, r6
uart_txq_set_ready_out:
    mov r0, #0
    mov r1, #0
    pop {r4, r6, lr}
    bx lr

.global uart_txq_drop_count_bump
uart_txq_drop_count_bump:
    ldr r1, =TXQ_DROPS
    ldr r0, [r1]
    add r0, r0, #1
    str r0, [r1]
    mov r0, #0
    mov r1, #0
    bx lr

/* stat: 0 queued bytes, 1 drops, 2 high-water, 3 tick re-kicks, 4 ready */
.global uart_txq_stat
uart_txq_stat:
    cmp r0, #0
    bne 1f
    ldr r1, =TXQ_HEAD
    ldr r1, [r1]
    ldr r2, =TXQ_TAIL
    ldr r2, [r2]
    sub r0, r1, r2
    lsl r0, r0, #18
    lsr r0, r0, #18
    bx lr
1:  cmp r0, #1
    ldreq r0, =TXQ_DROPS
    beq 2f
    cmp r0, #2
    ldreq r0, =TXQ_HIGH
    beq 2f
    cmp r0, #3
    ldreq r0, =TXQ_KICKS
    beq 2f
    cmp r0, #4
    ldreq r0, =TXQ_READY
    beq 2f
    mov r0, #0
    bx lr
2:  ldr r0, [r0]
    bx lr

/* Compatibility for boot-time helpers written against the old 64-byte
 * ring (dma_uart_init_diag_drain_wait): drain step + emptiness. */
.global uart_tx_ring_drain_only
uart_tx_ring_drain_only:
    push {r4, r6, lr}
    mrs r6, cpsr
    and r0, r6, #0x1F
    cmp r0, #0x10
    beq 1f
    cpsid if
    bl txq_fill
    msr cpsr_c, r6
1:  mov r0, #0
    mov r1, #0
    pop {r4, r6, lr}
    bx lr

.global uart_tx_ring_is_empty
uart_tx_ring_is_empty:
    ldr r1, =TXQ_HEAD
    ldr r1, [r1]
    ldr r2, =TXQ_TAIL
    ldr r2, [r2]
    cmp r1, r2
    moveq r0, #1
    movne r0, #0
    bx lr

/* 1 if the CPU is in USR mode (a task), else 0. */
.global uart_cpu_is_usr
uart_cpu_is_usr:
    mrs r0, cpsr
    and r0, r0, #0x1F
    cmp r0, #0x10
    moveq r0, #1
    movne r0, #0
    bx lr

/* Nonblocking push: like uart_txq_push, but a full queue just counts a
 * drop. Always returns 0 (one call per byte for WCET-gated callers). */
.global uart_txq_push_nb
uart_txq_push_nb:
    push {r4, lr}
    bl uart_txq_push
    cmp r0, #0
    beq 1f
    ldr r1, =TXQ_DROPS
    ldr r2, [r1]
    add r2, r2, #1
    str r2, [r1]
1:  mov r0, #0
    mov r1, #0
    pop {r4, lr}
    bx lr
