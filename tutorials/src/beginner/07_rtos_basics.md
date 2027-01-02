# What makes it a real-time OS: tasks, priorities, preemption, locks

A desktop OS tries to be fast *on average*. A real-time OS (RTOS) promises
something different: **the most important work runs first, and how long it
can be delayed has a known upper bound.** A motor controller that is usually
quick but sometimes 200 ms late is broken; one that is never more than 1 ms
late is correct, even if it is slower on average.

This chapter explains the ideas behind that promise, one at a time, and
shows each one happening on DhruvaOS with commands you can type. No code
yet -- the [tasks chapter](../advanced/07_tasks.md) and the
[many-tasks chapter](../advanced/09_many_tasks.md) build on this.

**An everyday picture.** Think of one cook in a restaurant kitchen (the
CPU) and a stack of order tickets (the tasks). A normal kitchen cooks
orders in whatever way keeps the most customers happy on average. A
real-time kitchen has rules: an ambulance crew's order is cooked *the
moment it arrives*, even if a pizza is half made -- and the kitchen can tell
you, in advance, the longest any order of each kind will ever wait. The rest
of this chapter is those rules.

## 1. Tasks

A **task** is a piece of code that runs as if it had the CPU to itself: its
own stack, its own place in its code, its own priority. The Pi 1B has one
CPU core, so only one task runs at any instant; the **scheduler** decides
which, many times a second.

```text
$ tasks
slot name      base eff  state                 run_ticks  uid
  0  high      0    0    sleep 896 ticks      8  0
  1  medium    1    1    sleep 208 ticks      5  0
  3  idle      4    4    ready                18239  0
  4  gc/net    3    3    sleep 7200 ticks      5169  0
  5  shell     3    3    running              9  0
  7  mutex-lo  2    0    sleep 207 ticks      0  0
  8  mutex-hi  0    0    BLOCKED (mutex/wait) 2  0
 ...
```

- **slot** -- the task's number. DhruvaOS has **64 slots**: 0-15 are the
  system's own tasks, **16-63 are free for yours** (48 tasks). Every slot,
  including 16-63, gets its own protected memory region and its own page
  table, so a bug in one task cannot overwrite another task's stack.
- **state** -- `running` (it has the CPU now), `ready` (it wants the CPU),
  `sleep` (waiting for time to pass), `BLOCKED` (waiting for a lock or a
  message).
- **run_ticks** -- how much CPU it has used.

The key habit of RTOS code: **a task that has nothing to do sleeps.** It
does not spin in a loop checking a flag -- that would burn the CPU every
other task needs. `idle` (slot 3) runs only when *nothing* else is ready.

## 2. Priorities

Every task has a priority. **0 is the highest**, then 1, 2, 3; 4 is the
idle task's band.

| Priority | Who uses it |
|---|---|
| 0 | the kernel's most urgent work: the watchdog feeder, the latency probe (your tasks cannot use 0) |
| 1 | your hardest deadlines (control loops, fast sensors) |
| 2 | file-system queue, firm deadlines |
| 3 | most system services (network, shell, WiFi, SSH, Bluetooth) and ordinary tasks |
| 4 | idle only |

The rule is simple and absolute: **the highest-priority ready task runs.**
Not "gets more time" -- *runs*, and everything below waits.

Your tasks get 1, 2 or 3 (`task_spawn_usr` refuses 0, 4 and anything
else). See or change a running task's priority:

```text
$ prio 17 1          # task 17 to priority 1
```

## 3. Preemption

**Preemptive** means a higher-priority task does not wait for the running
task to finish or to be polite: the moment it becomes ready -- its sleep
ends, a message arrives, a lock is released -- the scheduler stops the
lower-priority task in the middle of whatever it was doing and switches.

How fast that happens is measured, not assumed:

```text
$ latency start 10
$ latency show
latency probe: running, period 10 ms, samples ...
  IRQ handler worst us: ... whole 28
  masked worst us: crit section 10 (task 4) ...
   <20us ...
   <50us ...
```

The probe is a priority-0 task woken every 10 ms by a hardware timer; the
histogram shows how late it actually started. On the real board almost
every wake-up is within tens of microseconds.

Two things preemption does **not** cut short:

Here is preemption on a timeline. Time runs left to right; each row is a
task; `#` means "running", `.` means "ready but waiting", blank means
"asleep":

```text
time (ms)     0    1    2    3    4    5    6    7    8
              |    |    |    |    |    |    |    |    |
prio 1  A                    ####                         A wakes at 3 ms: runs AT ONCE
prio 3  B     ###############....##########               B is stopped mid-work, resumes after A
idle    I                                  ###########    nothing left to do
                             ^
                             A's sleep ends: the scheduler switches within microseconds
```

B did nothing wrong and is not asked; it is simply paused while the more
important task runs. That is the whole meaning of *preemptive*.


- **Interrupt handlers and short masked sections** -- measured above
  ("masked worst"); the kernel keeps them to microseconds.
- **A task of the same priority.** Equal priorities take turns
  (**round-robin**): a ready task waits until the running one sleeps or its
  10 ms turn (the *quantum*) ends. That is why a task with a tight deadline
  should not share its priority with a busy task (chapter
  [many tasks](../advanced/09_many_tasks.md)).

## 4. Time: the tick and precise wake-ups

The scheduler's clock is a 1 kHz **tick**: 1000 times a second it checks
whose sleep has ended. `task_sleep_ms(10)` wakes on a tick boundary, so up
to 1 ms late (never early).

For microsecond accuracy, `task_sleep_until_us(t)` uses a hardware timer
compare channel: the task is woken within microseconds of `t`. There are
**16** such precise wake-up slots, which keeps the timer interrupt's work
bounded however many tasks exist; a task that finds all 16 in use falls back
to the tick (still never early). `app` counts how often that happened.

A periodic task always sleeps to an **absolute** time:

```vani
let next: u32 = timer_now_us();
while true {
  next = wrapping_add(next, 10000);     // every 10 ms, measured from the start
  let _ = task_sleep_until_us(next);
  // ... the work ...
}
```

Sleeping a *relative* 10 ms after the work would drift: every period would
be 10 ms plus however long the work took.

## 5. Sharing data: why locks, and what goes wrong with them

Two tasks updating the same variable can corrupt it. Task A reads a balance
(100), is preempted; task B reads 100, adds 50, writes 150; A resumes, adds
20 to *its* 100 and writes 120. B's update is lost. This is a **race**, and
DhruvaOS shows one on demand:

```text
$ app start bank racy        # four tasks move money WITHOUT protection
$ app
app bank: RACY (no sections); ... audits 120 wrong total 26 (last 7950 of 8000) ...
```

(Your numbers will differ -- a race depends on timing -- but within seconds
the auditor finds a wrong total.)

Money appeared and vanished: the total should always be 8000. The fix is a
**critical section** -- a stretch of code only one sharer can be inside. Two
classic problems come with locks, and an RTOS must solve both.

### Priority inversion -- and priority inheritance

A low-priority task L holds a lock. A high-priority task H needs it and
must wait -- fine, L will finish soon. But then a medium task M becomes ready.
M outranks L, so M runs, and L (still holding H's lock) cannot finish. H now
waits for M, a task it outranks, for as long as M likes. That is
**unbounded priority inversion** (it famously reset the Mars Pathfinder
lander).

```text
WITHOUT inheritance
prio 0  H          ......................####     H wants the lock at t1, must wait...
prio 1  M               #################         ...M (unrelated!) runs, because it outranks L
prio 2  L   ####L                         ###     L holds the lock but never gets the CPU
            ^lock  ^t1  ^M wakes          ^L finally releases -> H runs much too late

WITH inheritance
prio 0  H          ...####                        H waits only for L's short critical section
prio 1  M               .....############         M has to wait: L now runs at H's priority
prio 2  L   ####L  ###                            L inherits priority 0, finishes, releases
            ^lock  ^t1: L boosted to 0
```


**Priority inheritance:** while L holds a lock H is waiting for, L runs *at
H's priority*. M can no longer get in between. You can watch it in the
`tasks` listing above:

```text
  7  mutex-lo  2    0    sleep 207 ticks      0  0
  8  mutex-hi  0    0    BLOCKED (mutex/wait) 2  0
mutex 0: owner 7, waiters 8; ...
```

`mutex-lo` has base priority 2 but **effective** priority 0: it holds
mutex 0, which `mutex-hi` (priority 0) is blocked on. When it releases the
mutex it drops back to 2 and `mutex-hi` runs immediately. The kernel's own
mutexes (file system, USB) all work this way.

### Deadlock -- and priority ceilings

Task A locks X then wants Y; task B locks Y then wants X. Each waits for the
other forever: **deadlock**.

```text
   task A: holds X ----wants----> Y
              ^                   |
              |                 held by
            wants                 |
              |                   v
   task B: wants X <---holds----- Y      a circle of waiting: nobody can move
```


Your tasks share data with **priority-ceiling critical sections**:

```vani
let _ = cs_enter(1);   // 1 = the highest priority of ANY task that touches this data
// ... read and update the shared data ...
let _ = cs_exit();
```

`cs_enter(c)` raises the running task to priority `c` at once. Every task
that shares the data has priority `c` or lower, so none of them can run --
let alone enter -- until `cs_exit`.

```text
priority    0 |                                  (kernel: may still preempt -- it shares nothing)
            1 |   ceiling of the bank data ----> A runs HERE while inside cs_enter(1)..cs_exit()
            2 |   B (shares the bank)   ready, but below the ceiling: cannot start, cannot enter
            3 |   C (shares the bank)   same
              |
   A never waits for B or C, and B and C never get to run while A is inside:
   there is no moment where anyone holds something and waits for something else.
```
 On a single CPU that is mutual exclusion
**without anyone ever waiting for a lock**, and with no waiting there is no
deadlock, whatever order sections are nested in. A sharer is delayed at most
once, by one section: the delay is bounded by the longest section, which
`ipc` measures:

```text
$ app start bank
$ ipc
task 17 critical sections: 3176, longest 521 us, waits attempted inside / unmatched exits 0
```

**The one rule:** never wait inside a critical section -- no sleep, no
`msgq_recv`, no `evt_wait`. If the holder slept, a lower-priority sharer
would run and walk in. DhruvaOS enforces it: inside a section those calls
return at once with an error, and the attempt is counted against the task
(`waits attempted inside`).

The bank example runs four tasks with nested sections taken in *opposite*
orders -- the textbook deadlock recipe -- and an auditor proves that the
total stays 8000 and every task keeps moving
([shared data under stress](../advanced/10_shared_data.md)).

## 6. Messages instead of shared data

Often the simplest protection is to share nothing: one task owns the data
and others *send it messages*. DhruvaOS message queues copy each message
(up to 64 bytes), a send never blocks (a full queue says so and the sender
decides), and a receive waits with a timeout. No locks, so no inversion and
no deadlock. See [message queues](../advanced/08_message_queues.md).

## 7. When something goes wrong

An RTOS has to stay correct when a task misbehaves:

- **A task that never sleeps** cannot starve the system if it has a **CPU
  budget**: `budget 17 5 100` allows task 17 at most 5 ms in every 100 ms;
  past that it waits for the next period.
- **A task that crashes** (bad pointer, overflowed stack) is stopped alone;
  its guard page and private memory stop it from damaging others, and
  `incident` reports what happened.
- **A task that hangs** stops making progress, and the health check stops
  feeding the hardware watchdog, which then resets the board. Tested on the
  real board (`fault deadlock`): the deadlock was seen within a second, the
  board reset itself 17 s later, and the next boot said why --
  `watchdog: the previous boot was reset for DEADLOCK: task 16, waiting for
  task 16`.
- **A new task is not a hung task.** The health check remembers when each
  task last made progress. Until 2027-01-01 a slot that had never been used
  kept the time from boot, so a task started hours later in a fresh slot
  looked stuck since boot the first time the check saw it waiting for the
  CPU -- and the board reset. It happened on the real board: `wg pq on`,
  4.8 h after boot, started its exchange task in slot 17 and the board reset
  ~40 s later (`LOCKUP ... task 17, 17367001 ticks`, i.e. "no progress since
  boot"). Free slots now get a fresh time at every sweep. `fault busy <ms>`
  starts a task that computes without sleeping, to check it (QEMU, 156 s
  after boot):

  ```text
  dhruva> fault busy 3000
  fault busy: task 16 computing without sleeping...
  fault busy: done, 481210543 rounds
  dhruva> watchdog
  watchdog: healthy -- fed by the timer interrupt; 315 sweeps, last 278 ticks ago (deadlock cycle, runnable without progress 120 s, lock wait 10 min, supervisor 10 s)
  ```

  Before the fix, the same commands gave `watchdog: LOCKUP (runnable, no
  progress for 120 s)` (test/qemu_watchdog_health_test.py checks both).

## The checklist

1. Every task sleeps when it has nothing to do.
2. Priorities follow deadlines: shorter deadline, higher priority (1 for the
   hardest).
3. Periodic tasks sleep to absolute times.
4. Shared data: one owner plus messages, or `cs_enter(highest sharer's
   priority)` ... `cs_exit()`, with nothing inside that waits.
5. Measure: `latency`, `tasks`, `ipc`, `app` -- trust numbers, not hope.

Next: [your own tasks](../advanced/07_tasks.md) (code from start to
finish), [many tasks](../advanced/09_many_tasks.md) (32, 48 and more while
keeping deadlines).
