# Message queues and event flags: tasks working together

The previous chapter started single tasks. Real applications are several
tasks that hand work to each other: one samples, one filters, one stores; a
server answers requests from several clients; a supervisor reacts to alarms.
This chapter shows the patterns with code that runs on the board
(`kernel/app/examples.vani`), and the rules that keep them real-time.

## The two primitives

**Message queue** -- a fixed number of fixed-size slots between tasks.

| Call | What it does |
|---|---|
| `msgq_create(depth, size)` | a queue of `depth` (1-16) messages of up to `size` (1-64) bytes; returns its id (0-7). Create queues before the tasks that use them. |
| `msgq_send(q, buf, n)` | copies `n` bytes in. **Never blocks**: returns `MSGQ_OK`, or `MSGQ_FULL` at once if there is no room. |
| `msgq_recv(q, buf, timeout_ms)` | copies the oldest message out and returns its length; waits at most `timeout_ms` (0 = just look) and returns -1 if nothing came. |
| `msgq_count(q)` | how many messages are waiting |

**Event flags** -- 32 bits per group that tasks set and wait on.

| Call | What it does |
|---|---|
| `evt_create()` | a group of 32 flags; returns its id (0-7) |
| `evt_set(g, bits)` / `evt_clear(g, bits)` | raise / lower flags; every task waiting on the group is woken |
| `evt_wait(g, mask, all, clear, timeout_ms)` | wait until any (or, with `all`, every) flag in `mask` is up; with `clear`, take them down again; returns the flags that matched, or -1 after the timeout |

The rules behind them (and why there is no ZeroMQ or D-Bus here):
[docs/IPC.md](https://github.com/enthusiasticgeek/dhruvaos/blob/master/docs/IPC.md).
In short: everything is allocated at start-up, a sender never waits, a
receiver always has a timeout, no lock is held while waiting -- so these
calls cannot deadlock, and every one takes a bounded time.

**One receiver per queue.** The first task that calls `msgq_recv` on a queue
owns it; another task trying gets -4. Start the receiving task *before* the
tasks that send to it.

## Pattern 1 -- producer and consumer

Covered in [Your own tasks](07_tasks.md): `app start templog`. The sampler
(task S) must stay on schedule; the logger (task L) does the slow work
(writing the SD card). The queue between them absorbs the difference.

```text
  task S (prio 2) --[queue: 8 x 12 B]--> task L (prio 3) --> /logs/templog-*.log
```

## Pattern 2 -- a pipeline: sensor -> filter -> reporter

`app start pipeline` runs three tasks and two queues:

```text
  task S  (prio 1)  50 samples/s
     |  queue A: 16 x 12 B
     v
  task F  (prio 2)  averages every 5 samples
     |  queue B: 8 x 12 B
     v
  task R  (prio 3)  checks order, measures latency
```

**The sensor never waits for the others.** It sends and moves on; when the
filter is behind and queue A is full, the sample is dropped *and counted*:

```vani
if msgq_send(q, b, 12) == MSGQ_OK { let _ = exp_inc(EXP_SENT); } else { let _ = exp_inc(EXP_FULL_A); }
```

For a sensor that is the right choice: an old sample is worth less than
staying on time, and the counter tells you the system is overloaded.

**The filter waits on its input with a timeout**, so it can never hang on a
sensor that stopped:

```vani
let r: i64 = msgq_recv(qa, inb, 1000);
if r == 12 {
  sum = sum + buf_read_u32_le(inb, 8);
  n = n + (1 as u32);
  if n == (5 as u32) {
    let _ = buf_write_u32_le(outb, 0, out_seq);
    let _ = buf_write_u32_le(outb, 8, sum / (5 as u32));
    if msgq_send(qb, outb, 12) == MSGQ_OK { ... } else { ... }   // counted, never waited on
  }
}
```

**The reporter checks what arrives**: every average carries a sequence number
(gaps would show lost data) and the time of its oldest sample:

```vani
let seq: u32 = buf_read_u32_le(b, 0);
if seq != expect { let _ = exp_inc(EXP_GAP); }
let lat: u32 = wrapping_sub(timer_now_us(), buf_read_u32_le(b, 4));
```

**Start order**: reporter, filter, sensor -- each receiver exists before
anything is sent to it:

```vani
let qa: i64 = msgq_create(16 as u32, 12 as u32);
let qb: i64 = msgq_create(8 as u32, 12 as u32);
let rt: u32 = task_spawn_usr(ex_pipe_reporter, 2048 as u32, 4096 as u32, 3 as u32);
let ft: u32 = task_spawn_usr(ex_pipe_filter, 2048 as u32, 4096 as u32, 2 as u32);
let st: u32 = task_spawn_usr(ex_pipe_sensor, 2048 as u32, 4096 as u32, 1 as u32);
```

```text
$ app start pipeline
app: pipeline started -- sensor task 16 -> queue 0 -> filter task 17 -> queue 1 -> reporter task 18
$ app
app pipeline: sensor sent 450 (dropped 0), filter passed 90 (dropped 0), reporter got 90 (gaps 0), latency avg 80133 us worst 82037 us, last average 47
```

The latency is about 80 ms by design: an average is only complete when its
fifth sample arrives, and its timestamp is the *first* one's (5 samples x
20 ms = 80 ms). The queues themselves add well under a millisecond; `ipc
selftest` measures a single hop (0.17 ms on average on the board).

**Choosing priorities**: the source of data gets the highest priority (it has
the hardest deadline), the slow consumer the lowest. Reversed, a busy
reporter could delay the sensor.

**Sizing a queue**: depth >= (messages per second) x (longest time the
receiver can be busy), plus margin. Queue A takes 50 samples a second; at 16
slots the filter can be held up for 300 ms before anything is dropped. `ipc`
shows `most queued` -- the high-water mark -- so you can check the margin
under real load.

## Pattern 3 -- request and reply: one server, several clients

`app start workers`: two client tasks send requests to one server task;
the server computes an answer and sends it back.

```text
  client 0 (prio 3) --\                         /--> reply queue 0 --> client 0
                       >-- request queue --> server (prio 2)
  client 1 (prio 3) --/                         \--> reply queue 1 --> client 1
```

A queue has one receiver, so the replies cannot share one queue: **each
client has its own reply queue**. The request says who asked and carries an
id, so the client can check the answer belongs to its request:

```vani
// client: ask, then wait -- bounded -- for the answer
let _ = buf_write_u32_le(req, 0, me);      // who
let _ = buf_write_u32_le(req, 4, id);      // which request
let _ = buf_write_u32_le(req, 8, n);       // the work
if msgq_send(qreq, req, 12) != MSGQ_OK {
  let _ = exw_inc(EXW_BUSY);               // server swamped: back off and retry later
} else {
  let r: i64 = msgq_recv(qrep, rep, 500);  // never wait forever for a server
  if r != 12 { let _ = exw_inc(EXW_TMO); }
  else if buf_read_u32_le(rep, 0) == id { ... }
}
```

```vani
// server: one request at a time; the reply goes to whoever asked
let r: i64 = msgq_recv(qreq, inb, 5000);
if r == 12 {
  let client: u32 = buf_read_u32_le(inb, 0) & (1 as u32);
  let _ = buf_write_u32_le(outb, 0, buf_read_u32_le(inb, 4));        // the request id back
  let _ = buf_write_u32_le(outb, 4, exw_sumsq(buf_read_u32_le(inb, 8)));
  let _ = msgq_send(exw_get(EXW_QREP + (client as i64) * 4) as i64, outb, 12);
}
```

```text
$ app start workers
$ app
app workers: requests 1244 (client 0: 782, client 1: 462), served 1244, answers right 1244 wrong 0, timeouts 0, server busy 0, worst round trip ... us
```

**Why the server runs at a higher priority than its clients**: a request is
answered as soon as it arrives, so a client's wait is short and predictable.
A server below its clients can be starved by them -- the classic priority
inversion, here without any lock involved.

**Timeouts everywhere**: a client that waits forever on a server that
crashed (a fault stops only that task) would hang with it. 500 ms is far
above the measured round trip, and the timeout counter says when it ever
happens.

## Pattern 4 -- event flags: "something happened"

A queue carries data to one receiver. Event flags carry *a fact* to any
number of tasks. `app start jitter`: a 100 Hz task raises a flag when it was
late; a supervisor task waits on it:

```vani
// the 100 Hz task: tell, never wait
if lv > EX_JITTER_BUDGET_US {
  let _ = evt_set(g, 1 as u32);
}
```

```vani
// the supervisor: wait for the flag (and take it down)
let r: i64 = evt_wait(g, 1 as u32, false, true, 60000);
if r > 0 { /* log it, switch to a safe state, ... */ }
```

Use one bit per kind of event (bit 0 "late", bit 1 "sensor lost", bit 2
"stop"...); a task can wait for any of several (`all = false`) or for
several things to be true together (`all = true`, e.g. "network up AND
time set"). The self-test's producer signals "done" the same way.

## Watching it work

```text
$ ipc
queue 0: 0/16 x 12 B, receiver task 17 (waiting), sent 4520, received 4520, most queued 2, full 0, timeouts 0
queue 1: 0/8 x 12 B, receiver task 18 (waiting), sent 904, received 904, most queued 1, full 0, timeouts 0
event group 0: bits 0x00000000, waiters 0x0000000000080000
```

- `receiver task N (waiting)` -- the owner, and whether it is blocked on the
  queue right now;
- `most queued` -- the high-water mark: how close the queue came to full;
- `full` -- sends refused: the receiver fell behind (data dropped somewhere);
- `timeouts` -- receives that gave up: a sender stopped or is too slow.

`dhdl query ipc` (and `cat /dev/ipc`) show the same.

## Pitfalls

- **Start receivers first.** A queue's owner is the first task that
  receives; a sender that runs first only fills the queue.
- **One receiver per queue.** Fan-in (many senders, one receiver) is fine;
  fan-out needs one queue per receiver, or event flags.
- **A full queue is a decision, not an error to ignore.** Drop (samples),
  retry after a sleep (commands), or treat it as a fault -- but count it.
- **Never wait while holding a mutex.** The queue holds no lock while
  waiting; your own locks are your responsibility.
- **Keep messages small** (<= 64 bytes, copied twice). For large data send a
  descriptor (an index into a static buffer you own).
- **Queues and groups are permanent** (8 of each, created once): create them
  when the application starts, not per message or per request.
- **Measure under load.** The numbers above are from an idle board; run an
  upload or `fault spawn 10` and watch `most queued`, `full` and the
  latencies -- the worst case is the number that matters.

Next: [Real-time: priorities, budgets, latency](02_realtime.md).
