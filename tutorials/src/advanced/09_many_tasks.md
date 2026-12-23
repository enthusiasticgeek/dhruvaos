# Many tasks: 32, 48 and more, while keeping deadlines

The [tasks chapter](07_tasks.md) starts two or three tasks. This one asks:
how many can the Pi 1B run, and how do you keep real-time behaviour -- every
deadline met, no task starved -- when there are dozens? It builds a program
that fills **every free task slot (48 tasks)** and measures the result.

Read [what makes it a real-time OS](../beginner/07_rtos_basics.md) first if
priorities, preemption and the tick are new.

## How many tasks, and why

DhruvaOS has **64 task slots** (`CONFIG_MAX_TASKS=64` in
`config/rpi1.conf`). Slots 0-15 are the system's own; **16-63 -- 48 tasks --
are yours.**

Older notes say "16 tasks"; that was the limit of ARM *domains*, the
mechanism the first version used to keep tasks out of each other's memory
(the ARM1176 has 16). Since December 2026 every slot has its own 1 MB
region and its own page table, tagged with an address-space ID (ASID): the
context switch loads the next task's table, and the hardware stops any task
from touching another's stack. Slot 63 is isolated exactly like slot 16.

What a task costs:

| Resource | Per task | 48 tasks |
|---|---|---|
| Memory | its two stacks (you choose: 2 KB + 2 KB here); the 16 KB page table of every slot is set up at boot whether used or not | ~200 KB of stacks |
| Scheduler time | nothing per task: picking the next task is O(1) -- a bitmap per priority level, not a scan | same as 3 tasks |
| Precise wake-up | one of 16 hardware-timer slots *while it sleeps* (see below) | 16 at a time |

So the task count is not the problem. **CPU time and priorities are.**

## The rules that keep deadlines at scale

### 1. Utilisation: the CPU must have room

Each periodic task needs `C` microseconds of work every `T` microseconds;
its utilisation is `C / T`. Add them up. Past about 70 % (the Liu-Layland
bound for many tasks under rate-monotonic priorities) deadlines are no
longer guaranteed *by arithmetic* -- and the system's own tasks (network,
shell, file system) need some of the CPU too.

The example below: 12 x (50 us / 5 ms) + 12 x (200 us / 20 ms) + 24 x
(500 us / 100 ms) = 12 % + 12 % + 12 % = **36 %**. Comfortable.

### 2. Priorities follow periods (rate-monotonic)

Shorter period -> higher priority. A task that must react every 5 ms gets
priority 1; every 20 ms, 2; every 100 ms, 3. This assignment is provably the
best fixed-priority order for periodic tasks.

### 3. Know who shares your level

Applications get **three** levels (1, 2, 3), so with 48 tasks many share
one. Tasks of equal priority take turns: a task that wakes while another of
the same priority runs waits until that one sleeps or uses up its 10 ms
quantum. Two consequences:

- Keep each job **short** (well under the quantum) and **sleep** after it.
  Then a same-level task waits at most for the jobs ahead of it, not 10 ms.
- **Priority 3 is shared with the system services** (network, shell, WiFi,
  SSH, Bluetooth), which do long jobs at times. Put anything with a tight
  deadline at 1 or 2. On the board, level 1 is used by the system only for
  audio streaming while it plays (under a CPU budget) and by the
  lock-protocol demo when `demo on` -- check with `tasks`.

### 4. Worst case: everything released at once

If all tasks are released at the same instant, the last one of a band waits
for every job of its own band and every higher band. Response-time analysis
adds them up -- for the slowest band-1 task: 12 jobs x 50 us = 0.6 ms (plus
a tick if it fell back to tick resolution, plus interrupts) -- well under
5 ms. For band 3: its 24 jobs x 500 us = 12 ms, plus band 2's 2.4 ms and
band 1's jobs during that time, plus system work at level 3: tens of ms,
inside a 100 ms period. Staggering start times (a phase offset per task)
lowers these worst cases; the example deliberately does **not**, to test
the worst case.

### 5. Precise wake-ups are a shared resource

`task_sleep_until_us` uses one of **16** hardware-timer slots while the task
sleeps; that keeps the timer interrupt's work bounded no matter how many
tasks exist. With 48 sleepers, most sleeps find all 16 taken and wake on the
1 ms tick instead -- never early, up to about a tick late. `app` counts both
kinds, so you know which you got. For a task that needs microsecond release
accuracy, make sure no more than 16 tasks are asleep in `task_sleep_until_us`
at once -- or accept tick resolution and budget 1-2 ms for it.

### 6. Contain the runaway

One task stuck in a loop at priority 1 would starve everything below it.
Give tasks a **CPU budget**: `budget 17 2 10` lets task 17 use at most 2 ms
in every 10 ms; beyond that it drops to the idle band until the period ends.
A crash stops only the faulting task (its memory is private), and `incident`
reports it.

## The program: `app start swarm 48`

One function, started 48 times. Each copy finds its own index from its task
slot and keeps all its state in arrays indexed by that number -- so the
tasks share nothing and need no locks. Every copy sleeps to an **absolute**
release time, does its job (a busy-wait standing in for real work), and
records how late it woke, its response time (release to finished), and a
deadline miss if it finished after its next release.

```vani
// ---- swarm: many periodic tasks, rate-monotonic ---------------------------------
// `app start swarm N` (N 3..48): N tasks of ONE function, in three bands
// chosen rate-monotonically (the shorter the period, the higher the priority):
//   band 1: priority 1, every   5 ms, 50 us of work   (N/4 tasks)
//   band 2: priority 2, every  20 ms, 200 us of work  (N/4 tasks)
//   band 3: priority 3, every 100 ms, 500 us of work  (the rest)
// All start at the same instant (the worst case: every release lines up).
// Each task sleeps to an ABSOLUTE release time (task_sleep_until_us), does
// its work, and records: how late it woke, its response time (release to
// finished) and a deadline miss when it finishes after its next release.
// Per-task state lives in arrays indexed by the task's own number, so the
// tasks share nothing and need no critical section.
const SW_MAX: i64 = 48;
static SW: [u8; 32];             // +0 started, +4 tasks, +8 go (1 = all spawned), +12 start time (us), +16 spawned
static SW_SLOT: [u8; 256];       // per index: task slot
static SW_REL: [u8; 256];        // per index: releases done
static SW_MISS: [u8; 256];       // per index: deadline misses
static SW_LATE: [u8; 256];       // per index: worst wake-up lateness (us)
static SW_RESP: [u8; 256];       // per index: worst response time (us)
fn sw_get(o: i64) -> u32 { return mmio_read_u32(SW + o); }
fn sw_set(o: i64, v: u32) -> i64 { return mmio_write_u32(SW + o, v); }
fn sw_at(t: i64, i: i64) -> u32 { return mmio_read_u32(t + i * 4); }
fn sw_put(t: i64, i: i64, v: u32) -> i64 { return mmio_write_u32(t + i * 4, v); }
fn sw_band(i: i64, n: i64) -> i64 { if i < n / 4 { return 1; } if i < n / 2 { return 2; } return 3; }
fn sw_period_us(band: i64) -> u32 { return if band == 1 { 5000 as u32 } else { if band == 2 { 20000 as u32 } else { 100000 as u32 } }; }
fn sw_work_us(band: i64) -> u32 { return if band == 1 { 50 as u32 } else { if band == 2 { 200 as u32 } else { 500 as u32 } }; }

fn ex_swarm_task() -> i64 {
  // wait until every task exists (a band-1 task preempts the spawner the
  // moment it is created), then find our own index by our slot
  while sw_get(8) == (0 as u32) { let _ = task_sleep_ms(5); }
  let me: u32 = current_task_get();
  let n: i64 = sw_get(4) as i64;
  let idx: i64 = 0 - 1;
  let k: i64 = 0;
  while k < n { if sw_at(SW_SLOT, k) == me { idx = k; } k = k + 1; }
  if idx < 0 { while true { let _ = task_sleep_ms(1000); } }
  let band: i64 = sw_band(idx, n);
  let period: u32 = sw_period_us(band);
  let work: u32 = sw_work_us(band);
  let release: u32 = sw_get(12);                 // the common start: all bands line up
  while true {
    let _ = task_sleep_until_us(release);
    let woke: u32 = timer_now_us();
    let late: u32 = wrapping_sub(woke, release);
    if late < (0x80000000 as u32) && late > sw_at(SW_LATE, idx) { let _ = sw_put(SW_LATE, idx, late); }
    let _ = exb_spin_us(work);                   // the job
    let resp: u32 = wrapping_sub(timer_now_us(), release);
    if resp > sw_at(SW_RESP, idx) { let _ = sw_put(SW_RESP, idx, resp); }
    if resp > period { let _ = sw_put(SW_MISS, idx, wrapping_add(sw_at(SW_MISS, idx), 1 as u32)); }
    let _ = sw_put(SW_REL, idx, wrapping_add(sw_at(SW_REL, idx), 1 as u32));
    release = wrapping_add(release, period);
    // fell more than a period behind (a long stall): skip the missed
    // releases instead of running them back to back
    if wrapping_sub(timer_now_us(), release) < (0x80000000 as u32) {
      let behind: u32 = wrapping_sub(timer_now_us(), release) / period + (1 as u32);
      let _ = sw_put(SW_MISS, idx, wrapping_add(sw_at(SW_MISS, idx), behind));
      release = wrapping_add(release, wrapping_mul(behind, period));
    }
  }
  return 0;
}

fn ex_swarm_start(n: i64) -> i64 {
  if sw_get(0) == (1 as u32) { return uart_puts("app: swarm is already running (one per boot)\n"); }
  if (n < 3) || (n > SW_MAX) { return uart_puts("app: swarm 3..48 tasks\n"); }
  let _ = sw_set(0, 1 as u32);
  let _ = sw_set(4, n as u32);
  let _ = sw_set(8, 0 as u32);
  let made: i64 = 0;
  let i: i64 = 0;
  while i < n {
    let t: u32 = task_spawn_usr(ex_swarm_task, 2048 as u32, 2048 as u32, sw_band(i, n) as u32);
    if t >= TASK_SLOTS_U { i = n; } else { let _ = sw_put(SW_SLOT, i, t); made = made + 1; i = i + 1; }
  }
  let _ = sw_set(4, made as u32);              // the ones that exist
  let _ = sw_set(16, made as u32);
  let _ = sw_set(12, wrapping_add(timer_now_us(), 50000 as u32));   // first release in 50 ms
  let _ = sw_set(8, 1 as u32);
  let _ = uart_puts("app: swarm started -- ");
  let _ = uart_put_i64(made);
  let _ = uart_puts(" of ");
  let _ = uart_put_i64(n);
  let _ = uart_puts(" tasks (slots ");
  let _ = uart_put_i64(sw_at(SW_SLOT, 0) as i64);
  let _ = uart_puts("..");
  let _ = uart_put_i64(if made > 0 { sw_at(SW_SLOT, made - 1) as i64 } else { 0 });
  let _ = uart_puts(")");
  if made < n { let _ = uart_puts(" -- no free task slot for the rest"); }
  return uart_puts("\n");
}
```

Things to notice in the code:

- **Start-up race.** A priority-1 task created by the shell (priority 3)
  runs the instant it exists -- before the shell has written down which slot
  it got. So every task first waits for the `go` flag, set after all are
  created.
- **Never run late releases back to back.** If a task fell more than a
  period behind (a long stall), it counts the missed releases and skips
  ahead, instead of firing them in a burst that would make everything else
  late too.
- **The spawner checks every result.** `task_spawn_usr` returns >= 64 when no
  slot is free; the swarm reports how many it really started.

## Running it

```text
$ app start swarm 48
app: swarm started -- 48 of 48 tasks (slots 16..63)
$ app
app swarm: 48 tasks
  band 1 (priority 1, every 5 ms, 50 us work): 12 tasks, releases ..., deadline misses ..., worst wake-up late ... us, worst response ... us
  band 2 (priority 2, every 20 ms, 200 us work): 12 tasks, ...
  band 3 (priority 3, every 100 ms, 500 us work): 24 tasks, ...
  hrtimer: precise wake-ups ..., sleeps at tick resolution (all 16 slots busy) ...
$ app start bank
app: no free task slot        # all 64 slots in use: refused, nothing breaks
```

### Measured on the real Pi 1B (2026-12-23, 48 tasks, about 65 s)

```text
band 1 (priority 1, every 5 ms, 50 us work): 12 tasks, releases 157284 (fewest per task 13107),
       deadline misses 0, worst wake-up late 1966 us, worst response 2017 us
band 2 (priority 2, every 20 ms, 200 us work): 12 tasks, releases 39324 (fewest per task 3277),
       deadline misses 0, worst wake-up late 6257 us, worst response 6458 us
band 3 (priority 3, every 100 ms, 500 us work): 24 tasks, releases 15744 (fewest per task 656),
       deadline misses 0, worst wake-up late 33879 us, worst response 55909 us
hrtimer: precise wake-ups 164970, sleeps at tick resolution (all 16 slots busy) 47414
IRQ handler worst us: ... whole 24     masked worst us: crit section 10
```

How to read it against the rules above:

- **No deadline was missed in any band**, and every task ran its full share
  of releases (13,107 x 5 ms = 65 s): nothing starved, including the 24
  lowest-priority tasks.
- **Band 1's worst response, 2.0 ms, is well inside its 5 ms period.** Most of
  it is the tick fallback: 47,414 sleeps found all 16 precise slots taken
  and woke on the 1 ms tick (up to ~2 ms after the release); the rest is
  the 12 band-1 jobs of 50 us released at the same instant.
- **Band 3 is late by tens of milliseconds and still meets its 100 ms
  deadline**: it waits for all of band 1 and band 2, for its own 23 siblings
  (12 ms of work released together) and for the system services that share
  priority 3 -- exactly what the response-time reasoning predicts.
- **The kernel itself stays out of the way:** the longest interrupt handler
  took 24 us and interrupts were never masked for more than 10 us.

QEMU runs the same test (`test/qemu_many_tasks_test.py`) for the functional
checks -- 48 tasks created, none starved, the 49th refused, nothing faults --
but only reports its timing: under emulation one interrupt can take over a
millisecond of wall time. Deadlines are judged on the board.

## Pitfalls

- **Utilisation creep.** Adding "just one more" task at a high priority
  takes time from every task below it. Recompute the sum.
- **Busy-waiting** for anything longer than a few microseconds steals the
  CPU from every lower priority -- sleep instead.
- **One shared priority level for everything** turns an RTOS into a
  time-sharing system. Spread tasks over the levels by deadline.
- **Stack size.** 48 tasks x generous stacks adds up; the stack-depth gate
  (`test/task_stack_depth_check.py`) checks the real worst case at build
  time -- size stacks from it, not by guessing.
- **There is no task exit.** A task runs for the rest of the boot and its
  slot is not reused. Design long-lived tasks with a loop, and start
  fixed sets of them (from `/config/startup` at boot).
