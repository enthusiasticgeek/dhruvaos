# Real-time: priorities, budgets, latency

DhruvaOS aims at the guarantees a real-time OS gives: the highest-priority
ready task runs, and how long it waits is bounded and measured.

## Priorities

Four levels, 0 the highest (4 is the idle task's band). Applications use
1, 2 and 3; 0 is the kernel's own (`task_spawn_usr` refuses it). The
scheduler picks the highest-priority ready task in constant time (O(1)),
whatever the number of tasks -- up to 64; equal priorities share the CPU
round-robin with a 10 ms quantum. New to these ideas? Start with
[what makes it a real-time OS](../beginner/07_rtos_basics.md).

```text
$ tasks
$ prio 13 2          # move task 13 to priority 2
```

Locks use **priority ceilings** and **priority inheritance**, so a
low-priority task holding a lock cannot block a high-priority one for
longer than its critical section (no unbounded priority inversion).
`tasks` counts lock misuse per task.

## CPU budgets

A budget caps a task's CPU use: at most `budget_ms` in every `period_ms`.
A task that overruns is held until the next period, so one runaway task
cannot starve the others.

```text
$ budget 13 5 100     # task 13: 5 ms per 100 ms
$ budget              # show all
$ budget 13 off
```

Audio streaming, for example, runs at priority 1 under a budget.

## Measuring latency

```text
$ latency start 10
$ latency show
latency probe: running, period 10 ms, samples ...
  hrtimer: irqs ... armed-late 0
  IRQ handler worst us: prelude 8 usb-rxq 19 hrtimer 1 uart 20 tx-kick 5 whole 28
  masked worst us: crit section 10 (task 4) uart puts 24 (67 bytes)
  FIQ tick gaps >= 2 ticks: 0, worst 0 us
   <20us ...
```

It wakes a task every 10 ms on a high-resolution timer and records how late
each wake-up was, the worst interrupt handler times, and the longest time
interrupts were masked (and by whom). `latency nohz on|off` switches
tickless idle.

## Static guarantees

Some bounds are checked at build time, not measured: the timer-tick handler
carries a `#[wcet(cycles = ...)]` bound and stack bounds
(`#[bounded_stack(bytes = ...)]`); the build fails if new code breaks them.
Work that does not fit goes into a task.

The bound covers everything the handler can reach, assembly included. The
compiler costs vani code, and `tools/asm_wcet.py` costs each assembly
primitive from its instructions (the longest path to its return) and
writes the result next to its declaration:

```text
// asm_wcet: 13 cycles, longest path of the assembly (tools/asm_wcet.py)
#[wcet(cycles=13)]
extern "C" fn cpu_mask_if() -> u32;
```

The build re-checks every such line; an assembly primitive without a cost
makes any bound that calls it fail as UNBOUNDED, naming the primitive.

### Reporting from an interrupt handler

An interrupt handler must not format text: printing "stack canary
breached, mask 00000020 at tick 6591" byte by byte costs far more than the
check that found it. Handlers post a **note** instead -- a code and three
numbers, a handful of stores (`kernel/core/irqnote.vani`). Posting wakes
the maintenance task, which formats the note, prints it and, for a
canary breach, keeps it in the kernel log.

`fault canary` shows the whole path: it clears the shell task's own canary
word for 100 ms, the timer tick notices on its next check, and the note
comes out of the maintenance task:

```text
dhruva> fault canary
CANARY 00000020 00006591
fault canary: noted by the tick, restored -- OK
dhruva> cat /logs/kernlog-0001.log
...
PT27.914709S [CRITICAL] stack canary breached, task mask=0x00000020
```

(`00000020` is the mask of breached tasks -- bit 5, the shell -- and
`00006591` the tick.) A canary stays breached until reboot, so the tick
notes it once per new set of breached tasks, not 1000 times a second.

## A regression gate on the board

QEMU is not cycle-accurate, so latency limits are checked on the real board:

```sh
pc$ python3 test/realhw_rt_gate.py 30 --record > test/rt_thresholds.json   # once, on a known-good build
pc$ python3 test/realhw_rt_gate.py 30                                       # every build after
```

It measures idle and under console load, and fails if a worst case grows
past its recorded limit.

Next: [the security model](03_security.md).
