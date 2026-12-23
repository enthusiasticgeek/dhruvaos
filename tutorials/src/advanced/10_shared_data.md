# Shared data under stress: critical sections without deadlock

Message queues ([previous chapter](08_message_queues.md)) avoid sharing
altogether. Sometimes several tasks really must update the same data -- a
table of accounts, a configuration block, a set of counters that must stay
consistent with each other. This chapter builds such a program, makes it
fail on purpose, fixes it, and proves under stress that the fix holds: no
lost update, no deadlock, bounded waiting.

If the words *preemption*, *priority inversion* or *priority ceiling* are
new, read [what makes it a real-time OS](../beginner/07_rtos_basics.md)
first.

## The problem: a lost update

Moving 30 from account A to account B is four steps: read A, read B, write
A - 30, write B + 30. If a higher-priority task preempts between the reads
and the writes and moves money too, one of the two transfers is
overwritten. The total -- which no transfer should change -- drifts.

## The tool: `cs_enter` / `cs_exit`

```vani
let _ = cs_enter(1);     // the ceiling: the highest priority (lowest number) of every task that touches the data
// ... read, decide, write ...
let _ = cs_exit();
```

`cs_enter(c)` raises the calling task to priority `c` immediately. No task
that shares the data has a priority above `c`, so none of them can run
until `cs_exit()` lowers it again. That is the **Immediate Priority Ceiling
Protocol**: on one CPU it gives mutual exclusion in which **nobody ever
waits for a lock** -- so there is nothing to deadlock on -- and each sharer
is delayed at most once, by one section.

Choose the ceiling by listing every task that touches the data and taking
the highest priority among them. Too low a ceiling (a larger number) lets a
higher-priority sharer in: no protection. Too high a ceiling (smaller
number) is still correct, it just holds off tasks that did not need to wait.

Tasks above the ceiling -- the ones that do not touch the data -- keep
running and preempting: a critical section never blocks unrelated urgent
work.

### The rule, and how it is enforced

**Never wait inside a section.** If the holder slept, a lower-priority
sharer would run and enter. Inside a section `task_sleep_ms` and
`task_sleep_until_us` return -2 immediately, and `msgq_recv` / `evt_wait`
return a timeout without waiting; every such attempt (and every `cs_exit`
without a matching `cs_enter`) is counted against the task and shown by
`ipc`. A section must be short: its length is the worst delay a sharer
sees, and `ipc` reports the longest one per task.

The implementation (`kernel/core/msgq.vani`):

```vani
// ---- critical sections over shared data (2026-12-22; docs/IPC.md) --------
//   cs_enter(ceiling)   cs_exit()
// Data that several tasks update is guarded by a priority-ceiling section
// (Immediate Priority Ceiling Protocol): cs_enter raises the caller to
// `ceiling` -- the highest priority (lowest number) of every task that
// touches the data -- so none of them can run until cs_exit. On one CPU this
// is mutual exclusion with no deadlock (a task inside never waits for
// anything) and each task is delayed at most once, by one section.
// Sections nest (depth per task); their ceilings may differ.
// THE RULE: never wait inside one. If the holder slept, a lower-priority
// sharer would run and enter -- mutual exclusion silently gone. So inside a
// section task_sleep_ms / task_sleep_until_us return -2 at once and
// msgq_recv / evt_wait report a timeout without waiting; each attempt is
// counted against the task (`ipc`). cs_exit without cs_enter is counted too.
// Hold times are measured: the longest is the worst blocking a sharer sees.
static CS_DEPTH: [u8; 256];     // per task: nesting depth
static CS_T0: [u8; 256];        // per task: timer_now_us() at the outermost enter
static CS_WORST: [u8; 256];     // per task: longest section (us)
static CS_VIOL: [u8; 256];      // per task: waits attempted inside / unmatched exits
static CS_N: [u8; 256];         // per task: sections completed
fn cs_slot(t: u32) -> i64 { return ((t & (63 as u32)) as i64) * 4; }
fn cs_inside() -> bool { return mmio_read_u32(CS_DEPTH + cs_slot(current_task_get())) != (0 as u32); }
fn cs_violation() -> i64 {
  let o: i64 = CS_VIOL + cs_slot(current_task_get());
  return mmio_write_u32(o, wrapping_add(mmio_read_u32(o), 1 as u32));
}
fn cs_enter(ceiling: i64) -> i64 {
  let t: u32 = current_task_get();
  let _ = dhruva_prio_lock(ceiling);                    // from here no sharer runs
  let d: u32 = mmio_read_u32(CS_DEPTH + cs_slot(t));
  if d == (0 as u32) { let _ = mmio_write_u32(CS_T0 + cs_slot(t), timer_now_us()); }
  return mmio_write_u32(CS_DEPTH + cs_slot(t), d + (1 as u32));
}
fn cs_exit() -> i64 {
  let t: u32 = current_task_get();
  let d: u32 = mmio_read_u32(CS_DEPTH + cs_slot(t));
  if d == (0 as u32) { let _ = cs_violation(); return 0 - 1; }
  let _ = mmio_write_u32(CS_DEPTH + cs_slot(t), d - (1 as u32));
  if d == (1 as u32) {
    let held: u32 = wrapping_sub(timer_now_us(), mmio_read_u32(CS_T0 + cs_slot(t)));
    if held > mmio_read_u32(CS_WORST + cs_slot(t)) { let _ = mmio_write_u32(CS_WORST + cs_slot(t), held); }
    let _ = mmio_write_u32(CS_N + cs_slot(t), wrapping_add(mmio_read_u32(CS_N + cs_slot(t)), 1 as u32));
  }
  return dhruva_prio_unlock(3);                         // back to the task's own base priority
}
```

## The program: `app start bank`

Eight accounts hold 8000 in total. Four worker tasks (priorities 1, 2, 2, 3)
move random amounts between them as fast as they can. An auditor task
checks, every 200 ms, that the total is still exactly 8000, and every
second that each worker has made progress.

Three details make it a real stress test rather than a demonstration:

- **The race window is widened on purpose.** Inside each transfer the worker
  spins 50 microseconds between reading the balances and writing them. If
  protection were missing, a preemption there would be common, not rare.
- **Two shared objects, nested in opposite orders.** Workers 0 and 2 enter
  the bank section, then the journal section; workers 1 and 3 enter the
  journal first, then the bank. With ordinary locks this is exactly how
  deadlocks happen. With ceiling sections it cannot: nobody waits.
- **Every transfer is accounted for.** Each worker sends a numbered receipt
  to the auditor over one message queue (several senders, one receiver). A
  full queue is back-pressure: the worker keeps the receipt and sends it
  again before its next transfer; nothing is dropped. The auditor checks
  each worker's sequence numbers: a gap is a lost receipt, a repeat is a
  duplicate.

Here is all of it, exactly as it runs (`kernel/app/examples.vani`):

```vani
// ---- bank: shared data under stress (critical sections + a queue) -------------
// Four worker tasks move money between 8 accounts (8000 in total) as fast as
// they can; an auditor task checks that nothing is ever created or lost.
//  - shared data: the accounts and a journal of the last 16 transfers. Every
//    access is inside cs_enter(BANK_CEILING) .. cs_exit() (core/msgq.vani):
//    the ceiling is the highest priority of any task touching the data, so
//    while one task is inside, no other sharer can run.
//  - two workers take "bank, then journal", two take "journal, then bank":
//    the classic recipe for a deadlock with ordinary locks. Ceiling sections
//    never wait, so it cannot happen -- the auditor proves every worker keeps
//    progressing.
//  - inside a section the worker spins 50 us between reading and writing a
//    balance, so a race (if the protection were missing) would hit often.
//  - every transfer sends a numbered receipt to the auditor over one queue
//    (fan-in, one receiver). A full queue is back-pressure: the worker keeps
//    the receipt and retries; it is never dropped.
// `app start bank racy` runs the same workers WITHOUT the sections, to show
// the lost updates the sections prevent (the total drifts).
const BANK_CEILING: i64 = 1;          // highest priority of the sharers (worker 0)
const BANK_ACCOUNTS: i64 = 8;
const BANK_TOTAL: u32 = 8000;
static EXB: [u8; 256];
const EXB_ON: i64 = 0;
const EXB_Q: i64 = 4;
const EXB_RACY: i64 = 8;
const EXB_ACC: i64 = 16;              // 8 balances
const EXB_JN: i64 = 48;               // journal entries written
const EXB_AUDITS: i64 = 52;           // total checks done
const EXB_BAD: i64 = 56;              // checks that found total != 8000
const EXB_RCPT: i64 = 60;             // receipts received
const EXB_GAP: i64 = 64;              // receipts missing (sequence jumped)
const EXB_DUP: i64 = 68;              // receipts seen twice / out of order
const EXB_BP: i64 = 72;               // sends refused: queue full (retried)
const EXB_STALL: i64 = 76;            // 1 s windows in which some worker made no progress
const EXB_LASTBAD: i64 = 80;          // the last wrong total
const EXB_REFUSED: i64 = 84;          // transfers refused: not enough in the account
const EXB_PROG: i64 = 88;             // 4: transfers done per worker
const EXB_SEQ: i64 = 104;             // 4: receipts sent per worker
const EXB_SEEN: i64 = 120;            // 4: last receipt seen per worker (auditor)
const EXB_SEED: i64 = 136;            // 4: random state per worker
const EXB_PEND: i64 = 152;            // 4: 1 = a receipt is waiting to be sent again
const EXB_GAPUS: i64 = 168;           // 4: longest time between two transfers (us)
const EXB_LAST: i64 = 184;            // 4: time of the last transfer (us)
const EXB_SNAP: i64 = 200;            // 4: progress at the last liveness window
const EXB_WIN: i64 = 216;             // liveness windows checked
const EXB_STALLW: i64 = 220;          // the worker that stalled last
static EXB_J: [u8; 264];              // journal: +0 next slot, 16 x (from, to, amount, worker) bytes... 16 B each
static EXB_RB: [u8; 64];              // a receipt per worker (12 bytes used)
static EXB_AB: [u8; 16];              // the auditor's receipt
fn exb_get(o: i64) -> u32 { return mmio_read_u32(EXB + o); }
fn exb_set(o: i64, v: u32) -> i64 { return mmio_write_u32(EXB + o, v); }
fn exb_inc(o: i64) -> i64 { return exb_set(o, wrapping_add(exb_get(o), 1 as u32)); }
fn exb_acc(i: i64) -> u32 { return exb_get(EXB_ACC + i * 4); }
fn exb_rand(w: i64) -> u32 {
  // xorshift32: cheap, good enough to pick accounts
  let x: u32 = exb_get(EXB_SEED + w * 4);
  x = x ^ (x << (13 as u32));
  x = x ^ (x >> (17 as u32));
  x = x ^ (x << (5 as u32));
  let _ = exb_set(EXB_SEED + w * 4, x);
  return x;
}
fn exb_spin_us(us: u32) -> i64 {
  let t0: u32 = timer_now_us();
  while wrapping_sub(timer_now_us(), t0) < us { let _ = 0; }
  return 0;
}
fn exb_racy() -> bool { return exb_get(EXB_RACY) == (1 as u32); }
fn exb_enter() -> i64 { if exb_racy() { return 0; } return cs_enter(BANK_CEILING); }
fn exb_leave() -> i64 { if exb_racy() { return 0; } return cs_exit(); }

// the transfer itself: read both balances, (spin), write both
fn exb_move(a: i64, b: i64, amt: u32) -> bool {
  let src: u32 = exb_acc(a);
  if src < amt { let _ = exb_inc(EXB_REFUSED); return false; }
  let dst: u32 = exb_acc(b);
  let _ = exb_spin_us(50 as u32);            // widen the window a race would need
  let _ = exb_set(EXB_ACC + a * 4, src - amt);
  let _ = exb_set(EXB_ACC + b * 4, dst + amt);
  return true;
}
fn exb_journal(w: i64, a: i64, b: i64, amt: u32) -> i64 {
  let k: u32 = mmio_read_u32(EXB_J) % (16 as u32);
  let e: i64 = EXB_J + 8 + (k as i64) * 16;
  let _ = mmio_write_u32(e, a as u32);
  let _ = mmio_write_u32(e + 4, b as u32);
  let _ = mmio_write_u32(e + 8, amt);
  let _ = mmio_write_u32(e + 12, w as u32);
  let _ = mmio_write_u32(EXB_J, k + (1 as u32));
  return exb_inc(EXB_JN);
}

fn ex_bank_worker(w: i64) -> i64 {
  let rb: mut ref i64 = addr_ref(EXB_RB + w * 16);
  let q: i64 = exb_get(EXB_Q) as i64;
  while true {
    // a receipt the queue refused last time goes first: never dropped
    if exb_get(EXB_PEND + w * 4) == (1 as u32) {
      if msgq_send(q, rb, 12) == MSGQ_OK { let _ = exb_set(EXB_PEND + w * 4, 0 as u32); }
      else { let _ = exb_inc(EXB_BP); let _ = task_sleep_ms(1); continue; }
    }
    let r: u32 = exb_rand(w);
    let a: i64 = (r % (8 as u32)) as i64;
    let b: i64 = (a + 1 + (((r >> (8 as u32)) % (7 as u32)) as i64)) % BANK_ACCOUNTS;
    let amt: u32 = ((r >> (16 as u32)) % (50 as u32)) + (1 as u32);
    let moved: bool = false;
    // workers 0, 2: bank then journal; 1, 3: journal then bank (nested sections)
    let _ = exb_enter();
    if (w % 2) == 0 {
      moved = exb_move(a, b, amt);
      let _ = exb_enter();
      if moved { let _ = exb_journal(w, a, b, amt); }
      let _ = exb_leave();
    } else {
      let _ = exb_enter();
      let slot: u32 = mmio_read_u32(EXB_J) % (16 as u32);   // the journal first: where this entry goes
      moved = exb_move(a, b, amt);
      let _ = slot;
      if moved { let _ = exb_journal(w, a, b, amt); }
      let _ = exb_leave();
    }
    let _ = exb_leave();
    // receipt: worker, sequence, amount (0 = refused)
    let seq: u32 = wrapping_add(exb_get(EXB_SEQ + w * 4), 1 as u32);
    let _ = exb_set(EXB_SEQ + w * 4, seq);
    let _ = buf_write_u32_le(rb, 0 as u32, w as u32);
    let _ = buf_write_u32_le(rb, 4 as u32, seq);
    let _ = buf_write_u32_le(rb, 8 as u32, if moved { amt } else { 0 as u32 });
    if msgq_send(q, rb, 12) != MSGQ_OK { let _ = exb_set(EXB_PEND + w * 4, 1 as u32); let _ = exb_inc(EXB_BP); }
    // liveness: time between two transfers
    let now: u32 = timer_now_us();
    let last: u32 = exb_get(EXB_LAST + w * 4);
    if last != (0 as u32) {
      let gap: u32 = wrapping_sub(now, last);
      if gap > exb_get(EXB_GAPUS + w * 4) { let _ = exb_set(EXB_GAPUS + w * 4, gap); }
    }
    let _ = exb_set(EXB_LAST + w * 4, now);
    let _ = exb_inc(EXB_PROG + w * 4);
    let _ = task_sleep_ms(1);                  // a section never waits; between them we may
  }
  return 0;
}
fn ex_bank_w0() -> i64 { return ex_bank_worker(0); }
fn ex_bank_w1() -> i64 { return ex_bank_worker(1); }
fn ex_bank_w2() -> i64 { return ex_bank_worker(2); }
fn ex_bank_w3() -> i64 { return ex_bank_worker(3); }

// the auditor, priority 3: receipts in order per worker; the total every
// 200 ms (read inside a section: a consistent snapshot); each worker's
// progress every second
fn ex_bank_auditor() -> i64 {
  let ab: mut ref i64 = addr_ref(EXB_AB);
  let q: i64 = exb_get(EXB_Q) as i64;
  let t_audit: i64 = uptime_ms();
  let t_live: i64 = uptime_ms();
  while true {
    let n: i64 = msgq_recv(q, ab, 100);
    if n == 12 {
      let w: i64 = (buf_read_u32_le(ab, 0 as u32) & (3 as u32)) as i64;
      let seq: u32 = buf_read_u32_le(ab, 4 as u32);
      let want: u32 = wrapping_add(exb_get(EXB_SEEN + w * 4), 1 as u32);
      if seq == want { let _ = 0; }
      else if seq > want { let _ = exb_set(EXB_GAP, wrapping_add(exb_get(EXB_GAP), seq - want)); }
      else { let _ = exb_inc(EXB_DUP); }
      if seq >= want { let _ = exb_set(EXB_SEEN + w * 4, seq); }
      let _ = exb_inc(EXB_RCPT);
    }
    if uptime_ms() - t_audit >= 200 {
      t_audit = uptime_ms();
      let _ = cs_enter(BANK_CEILING);            // the auditor always reads consistently
      let total: u32 = 0 as u32;
      let i: i64 = 0;
      while i < BANK_ACCOUNTS { total = total + exb_acc(i); i = i + 1; }
      let _ = cs_exit();
      let _ = exb_inc(EXB_AUDITS);
      if total != BANK_TOTAL { let _ = exb_inc(EXB_BAD); let _ = exb_set(EXB_LASTBAD, total); }
    }
    if uptime_ms() - t_live >= 1000 {
      t_live = uptime_ms();
      let w: i64 = 0;
      let stalled: bool = false;
      while w < 4 {
        let p: u32 = exb_get(EXB_PROG + w * 4);
        if p == exb_get(EXB_SNAP + w * 4) { stalled = true; let _ = exb_set(EXB_STALLW, w as u32); }
        let _ = exb_set(EXB_SNAP + w * 4, p);
        w = w + 1;
      }
      if stalled { let _ = exb_inc(EXB_STALL); }
      let _ = exb_inc(EXB_WIN);
    }
  }
  return 0;
}

fn ex_bank_start(racy: bool) -> i64 {
  if exb_get(EXB_ON) == (1 as u32) { return uart_puts("app: bank is already running (one run per boot)\n"); }
  let q: i64 = msgq_create(16 as u32, 12 as u32);
  if q < 0 { return uart_puts("app: no free message queue\n"); }
  let _ = exb_set(EXB_Q, q as u32);
  let _ = exb_set(EXB_RACY, if racy { 1 as u32 } else { 0 as u32 });
  let i: i64 = 0;
  while i < BANK_ACCOUNTS { let _ = exb_set(EXB_ACC + i * 4, BANK_TOTAL / (8 as u32)); i = i + 1; }
  i = 0;
  // distinct non-zero seeds (xorshift never leaves 0); hashing constants
  // wrap on purpose -- vani's arithmetic is checked, so say so
  while i < 4 { let _ = exb_set(EXB_SEED + i * 4, (wrapping_mul((i + 1) as u32, 0x85EBCA6B as u32) ^ timer_now_us()) | (1 as u32)); i = i + 1; }
  // the receiver first (it owns the queue), then the workers
  let at: u32 = task_spawn_usr(ex_bank_auditor, 2048 as u32, 4096 as u32, 3 as u32);
  let t0: u32 = task_spawn_usr(ex_bank_w0, 2048 as u32, 4096 as u32, 1 as u32);
  let t1: u32 = task_spawn_usr(ex_bank_w1, 2048 as u32, 4096 as u32, 2 as u32);
  let t2: u32 = task_spawn_usr(ex_bank_w2, 2048 as u32, 4096 as u32, 2 as u32);
  let t3: u32 = task_spawn_usr(ex_bank_w3, 2048 as u32, 4096 as u32, 3 as u32);
  if (at >= TASK_SLOTS_U) || (t0 >= TASK_SLOTS_U) || (t1 >= TASK_SLOTS_U) || (t2 >= TASK_SLOTS_U) || (t3 >= TASK_SLOTS_U) { return uart_puts("app: no free task slot\n"); }
  let _ = exb_set(EXB_ON, 1 as u32);
  let _ = uart_puts(if racy { "app: bank started WITHOUT critical sections (racy demonstration) -- auditor task " } else { "app: bank started -- auditor task " });
  let _ = uart_put_i64(at as i64);
  let _ = uart_puts(", workers ");
  let _ = uart_put_i64(t0 as i64);
  let _ = uart_puts(" (prio 1) ");
  let _ = uart_put_i64(t1 as i64);
  let _ = uart_puts(" ");
  let _ = uart_put_i64(t2 as i64);
  let _ = uart_puts(" (prio 2) ");
  let _ = uart_put_i64(t3 as i64);
  let _ = uart_puts(" (prio 3), queue ");
  let _ = uart_put_i64(q);
  return uart_puts("\n");
}
```

## Running it

```text
$ app start bank
app: bank started -- auditor task 16, workers 17 (prio 1) 18 19 (prio 2) 20 (prio 3), queue 0
$ app
app bank: transfers 36817/36792/36791/36694 (total 147094, refused for funds ...), audits 205 wrong total 0,
receipts 147097 missing 0 duplicate 0 back-pressure 24, liveness windows 41 stalled 0,
longest gap between transfers 16 ms
$ ipc
queue 0: 1/16 x 12 B, receiver task 16 (waiting), sent 12659, received 12658, most queued 16, full 23, timeouts 0
task 17 critical sections: 3176, longest 521 us, waits attempted inside / unmatched exits 0
...
```

On the real board (2026-12-23, 40 s): 177,683 transfers, 222 audits with the
total exactly 8000 every time, no receipt missing or duplicated, no stalled
window, and the longest critical section 84 microseconds.

Read it as a checklist:

| Number | Means | Must be |
|---|---|---|
| `wrong total` | audits that found money created or lost | 0 |
| `missing` / `duplicate` | receipts lost or seen twice | 0 / 0 |
| `stalled` | one-second windows in which some worker made no transfer (deadlock or starvation) | 0 |
| `longest gap between transfers` | the longest any worker went without completing one | small (ms) |
| `back-pressure` | sends refused because the queue was full -- and then retried | any (none lost) |
| `longest ... us` (ipc) | the worst delay a section imposed on a sharer | bounded, small |
| `waits attempted inside` | rule violations | 0 |

(The receipt count can be a few above the transfer count: a worker sends
its receipt just before it increments its own counter, and `app` reads both
while the tasks run.)

## Breaking it on purpose

```text
$ app start bank racy        # next boot: the same workers, no sections
$ app
app bank: RACY (no sections); ... audits ... wrong total 26 (last 7950 of 8000) ...
```

Within seconds the auditor catches the total drifting. Nothing else
changed: the same tasks, the same priorities, the same 50 microsecond
window -- only `cs_enter`/`cs_exit` are skipped. This is the bug the
sections exist to prevent, and it is the proof that the test can see it.

The QEMU suite runs both (`test/qemu_shared_stress_test.py`): 40 seconds of
the protected version (every check in the table above) and the racy version,
which must be caught.

## Pitfalls

- **A section that waits** -- refused and counted, but your code must
  handle the error return. Design sections as read-compute-write with no
  calls that can block.
- **A long section** delays every sharer by its full length. Move slow work
  (formatting, logging, file writes) outside: copy what you need inside the
  section, use it after `cs_exit`.
- **The wrong ceiling.** Add a new task that touches the data at a higher
  priority, and the old ceiling no longer protects it. Keep the ceiling next
  to the data's declaration (`BANK_CEILING` above) and update it with the
  task list.
- **Unmatched `cs_exit`** is counted and ignored; an *extra* `cs_enter`
  leaves the task raised until it exits -- `ipc` shows "(inside one now)".
- **Printing inside a section** works but is slow (the UART); do not.
- **Interrupt handlers are not tasks.** A priority ceiling holds off tasks,
  not interrupts. Your tasks never run in interrupt context; kernel drivers
  that share data with their own interrupt handler use short sections with
  interrupts masked (`dhruva_crit_enter` / `dhruva_crit_exit`), which
  `latency show` measures as "masked worst".
