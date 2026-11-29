/* Dhruva Phase 4 -- interactive shell line buffer (ARM32).
 *
 * Same shape of problem every other .bss-plus-extern-accessor file in
 * this project solves: vani has no top-level global variables, but
 * irq_dispatch's UART-RX branch (running once per received byte, in
 * real IRQ context) needs somewhere persistent to build up a typed
 * line across many separate interrupts, and the shell's own command
 * loop (a normal vani task) needs to read it back out once a line is
 * complete.
 *
 * All logic here is intentionally tiny and branch-simple: this runs
 * inside irq_dispatch, a #[interrupt]-tagged function, so it has to
 * stay something a WCET/no-heap-checked ISR can actually call. */

.section ".bss"
.align 4
shell_line_buf:
    .space 128      /* raw bytes of the line currently being typed */
shell_line_len:
    .word 0
shell_line_ready:
    .word 0         /* 0 = still being typed; 1 = Enter was pressed,
                     * a complete line is waiting for the shell loop
                     * to consume it. (2026-11-29: input arriving while
                     * this is 1 is queued in shell_rx_pend, not dropped;
                     * shell_release_line replays it.) */
.align 2
shell_rx_pend_head: .word 0
shell_rx_pend_tail: .word 0
shell_rx_pend: .space 512
.align 2
shell_echo_state:
    .word 0         /* Round 72: input-echo state machine (see
                     * kernel_main.vani's shell_echo_advance) --
                     * tracks a partial match against "su " / "passwd "
                     * so their password argument can be typed without
                     * echoing it back. Reset to 0 at the start of
                     * every line. */

.section ".text"

/* u32 shell_rx_push_char(u32 c) -- called once per byte drained from
 * the UART RX FIFO. Handles CR/LF (marks the line ready), backspace/
 * DEL (shrinks the line), otherwise appends if there's room. */
.global shell_rx_push_char
shell_rx_push_char:
    ldr r1, =shell_line_ready
    ldr r2, [r1]
    cmp r2, #0
    bne shell_rx_enqueue        /* 2026-11-29: was `bne shell_rx_done` -- every
                                 * byte arriving while a line was pending or its
                                 * command still running was DISCARDED (scripts'
                                 * back-to-back commands lost whole lines) */

    cmp r0, #13                 /* CR */
    beq shell_rx_newline
    cmp r0, #10                 /* LF */
    beq shell_rx_newline
    cmp r0, #8                  /* backspace */
    beq shell_rx_backspace
    cmp r0, #127                /* DEL */
    beq shell_rx_backspace

    ldr r1, =shell_line_len
    ldr r2, [r1]
    cmp r2, #127                /* buffer is 128 bytes; leave the last
                                 * slot alone rather than exactly fill it */
    bge shell_rx_done
    ldr r3, =shell_line_buf
    strb r0, [r3, r2]
    add r2, r2, #1
    str r2, [r1]
    b shell_rx_done

shell_rx_backspace:
    ldr r1, =shell_line_len
    ldr r2, [r1]
    cmp r2, #0
    beq shell_rx_done
    sub r2, r2, #1
    str r2, [r1]
    b shell_rx_done

shell_rx_newline:
    ldr r1, =shell_line_ready
    mov r2, #1
    str r2, [r1]

shell_rx_done:
    mov r0, #0
    bx lr

/* Pending-input ring (512 bytes, single producer = this IRQ-side path,
 * single consumer = shell_rx_pend_pop from the shell task inside a
 * critical section). Full ring: the byte is dropped (rare). */
shell_rx_enqueue:
    ldr r1, =shell_rx_pend_head
    ldr r2, [r1]
    add r3, r2, #1
    cmp r3, #512
    moveq r3, #0
    ldr r12, =shell_rx_pend_tail
    ldr r12, [r12]
    cmp r3, r12
    beq shell_rx_done
    ldr r12, =shell_rx_pend
    strb r0, [r12, r2]
    str r3, [r1]
    b shell_rx_done

/* u32 shell_rx_pend_pop(): next queued byte, or 0xFFFFFFFF if empty. */
.global shell_rx_pend_pop
shell_rx_pend_pop:
    ldr r1, =shell_rx_pend_tail
    ldr r2, [r1]
    ldr r3, =shell_rx_pend_head
    ldr r3, [r3]
    cmp r2, r3
    mvneq r0, #0
    bxeq lr
    ldr r3, =shell_rx_pend
    ldrb r0, [r3, r2]
    add r2, r2, #1
    cmp r2, #512
    moveq r2, #0
    str r2, [r1]
    bx lr

/* u32 shell_line_ready_get() */
.global shell_line_ready_get
shell_line_ready_get:
    ldr r0, =shell_line_ready
    ldr r0, [r0]
    bx lr

.global shell_get_line_len
shell_get_line_len:
    ldr r0, =shell_line_len
    ldr r0, [r0]
    bx lr

.global shell_get_line_ready
shell_get_line_ready:
    ldr r0, =shell_line_ready
    ldr r0, [r0]
    bx lr

/* u32 shell_get_line_byte(u32 offset) */
.global shell_get_line_byte
shell_get_line_byte:
    ldr r1, =shell_line_buf
    ldrb r0, [r1, r0]
    bx lr

.global shell_get_echo_state
shell_get_echo_state:
    ldr r0, =shell_echo_state
    ldr r0, [r0]
    bx lr

.global shell_set_echo_state
shell_set_echo_state:
    ldr r1, =shell_echo_state
    str r0, [r1]
    mov r0, #0
    bx lr

/* u32 shell_clear_line() -- call once the shell loop has finished
 * reading a completed line, to accept new input again. */
.global shell_clear_line
shell_clear_line:
    ldr r1, =shell_line_len
    mov r2, #0
    str r2, [r1]
    ldr r1, =shell_line_ready
    str r2, [r1]
    mov r0, #0
    bx lr
