# Communication between tasks (IPC)

*2026-12-22. Question asked: is something like ZeroMQ or D-Bus available, or
even advisable, on DhruvaOS -- while keeping the RTOS bar (bounded time, no
deadlock, no unbounded contention)?*

## Short answer

Not ZeroMQ or D-Bus. Both are built on things an RTOS avoids:

| | ZeroMQ / D-Bus | What an RTOS needs |
|---|---|---|
| memory | allocated per message, queues grow | fixed at start-up, never grows |
| buffering | unbounded (or a high-water mark that blocks or drops silently) | a fixed depth; a full queue is an error the sender sees |
| routing | strings, topics, a broker daemon (D-Bus) | a small integer id resolved once |
| blocking | anywhere, possibly forever | only where asked, always with a timeout |
| cost | parsing, marshalling, context switches through a daemon | a bounded copy (<= 64 bytes) under a short critical section |

What fits instead -- and what every mainstream RTOS provides (FreeRTOS,
Zephyr, ThreadX, VxWorks) -- is two primitives, now in DhruvaOS as
`kernel/core/msgq.vani`:

* **message queues**: fixed message size, fixed depth, many senders, one
  receiver; and
* **event flags**: 32 bits per group; tasks wait for any or all of a mask.

Between boards (or to a PC), use **MQTT** (`mqtt`, net/mqttc.vani) -- that
is the publish/subscribe-with-topics model ZeroMQ users usually want, and it
belongs on the network, not between tasks of one hard-real-time kernel.

## The rules that make them safe

1. **Static.** Queues and groups are created at start-up (`msgq_create`,
   `evt_create`) from a fixed pool (8 queues x 16 messages x 64 bytes,
   8 groups). Nothing is allocated afterwards; creation after start-up fails
   loudly when the pool is used up.
2. **Send never blocks.** A full queue returns `MSGQ_FULL` immediately and is
   counted (`ipc` shows `full`). The sender decides: drop, retry later,
   or count it as a missed deadline. A blocking sender is how priority
   inversion and deadlock enter message passing; there is none here.
3. **Receive always has a timeout** (0 = poll). A task can never wait
   forever on a queue that nobody feeds any more.
4. **No lock is held while waiting.** Waiting is a timed sleep; the sender
   wakes the receiver early. The critical sections are a bounded copy with
   interrupts masked (<= 64 bytes, a few microseconds), so there is no lock
   ordering and nothing to deadlock on. Do not call `msgq_recv` while
   holding a mutex (the same rule as for any sleep; the kernel counts a
   sleep with the USB host mutex held).
5. **No lost wake-up.** If a sender wakes a receiver that has decided to
   wait but not yet gone to sleep, the wake is kept as a token and the sleep
   returns at once (`dhruva_ipc_wake`, consumed in `sched_sleep_prepare`).
   So a message is seen within one scheduler pass, not after the timeout.
6. **One receiver per queue.** The first task that receives owns the queue;
   another task receiving from it gets `MSGQ_NOT_OWNER`. One reader keeps
   order and wake-up deterministic (no thundering herd, no
   "which waiter wins"). For fan-out, give each reader its own queue, or use
   event flags (every waiter of a group is woken; each re-checks its mask).
7. **Bounded work.** Every operation is O(message size) or O(task slots)
   (waking event-flag waiters), with no loops that depend on other tasks.

## The old mailbox

`kernel/drivers/videocore/mbox.vani` had an 8-slot mailbox of single u32
values (2026-09-18). It had no users, a race (two senders could take the
same slot: the free-slot search and the claim were not atomic on a
preemptive kernel) and no blocking receive. It is superseded by message
queues and kept only for its boot self-test.

## When to use what

| Need | Use |
|---|---|
| hand work items / samples from one task to another | a message queue |
| "something happened" (a button, data ready, stop) to one or more tasks | event flags |
| shared data that several tasks read and update | a critical section: `cs_enter(highest sharer's priority)` ... `cs_exit()` (priority ceiling, core/msgq.vani) -- no wait inside (enforced: refused and counted), keep it short; worked example `app start bank`, tutorial advanced/10_shared_data.md |
| a large buffer (audio, a file) | a queue of small descriptors (offset, length) pointing into a static buffer; never copy kilobytes through a queue |
| another board, a PC, a phone | MQTT, or the custom-protocol template (`protodemo`) |
