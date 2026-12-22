# Your own tasks: from source to a running RTOS task

This chapter takes you from a blank file to your own tasks running on the
board, talking to each other, storing data in DharaFS and staying on time.
Everything here runs in QEMU too, so you can try it without a board.

## How DhruvaOS runs your code

There are no loadable programs. **Your code is compiled into the kernel
image**, together with the rest of DhruvaOS, and updated the same way as
the kernel (over WiFi, with A/B rollback). That is a deliberate choice for
an RTOS:

- the compiler sees every task, so it checks every stack's worst case and
  the timing budgets *before* the image exists;
- nothing is loaded or linked at run time, so nothing can fail there;
- one signed image is what runs -- no unsigned code ever executes.

The price: changing a task means building and deploying a kernel. With
`test/realhw_deploy_ssh.py` that is one command and a minute or two.

## The tasks that are already there

`tasks` lists every task with its priority, state, CPU use and stack
headroom. On a standard build:

| Slot | Name | Priority | What it does | Yours? |
|---|---|---|---|---|
| 0 | high (task A) | 0 | lock-protocol demo: takes the shared mutex | no -- demo, off on the board (`demo on`) |
| 1 | medium (task B) | 1 | lock-protocol demo: shows it is not starved | no -- demo |
| 2 | low (task C) | 2 | lock-protocol demo: holds the mutex (priority ceiling) | no -- demo |
| 3 | idle (task D) | lowest | runs when nothing else does; lowers the CPU clock | no |
| 4 | gc/net (task E) | 3 | housekeeping: USB hot-plug, DHCP, the network watch, DharaFS compaction, saving logs, boot confirmation | no |
| 5 | shell (task F) | 3 | the console: runs your commands, `/config/startup`, NTP | no |
| 6 | custom | 3 | a template for a task created at boot (does nothing) | **yes** -- replace it |
| 7, 8 | mutex-lo/hi | | priority-inheritance demo | no -- demo |
| 9 | fsqueue | 2 | queued DharaFS writes for other tasks | no |
| 10 | wifi-rx | 3 | WiFi receive, automatic join, access point | no |
| 11 | ui | 3 | the HDMI screen | no |
| 12 | latency | 0 | measures scheduling latency (`latency`) | no |
| 13 | sshd | 3 | the SSH server | no |
| 14 | ble | 3 | Bluetooth | no |
| 15 | watchdog | 0 | feeds the hardware watchdog only while no task is stuck | no |
| 16-63 | free | you choose | **your tasks** (`task_spawn_usr`) | **yes** |

Priorities run from 0 (most urgent) to 3. A ready task always runs before
any lower-priority one; equal priorities take turns every millisecond tick.

## The building blocks

| You want to | Call | Notes |
|---|---|---|
| start a task | `task_spawn_usr(entry_fn, kernel_stack, user_stack, priority)` | returns the slot (16-63), or >= 64 if none is free. User mode: its own stacks with guard pages; a crash stops only that task |
| wait | `task_sleep_ms(ms)` | gives the CPU away; never busy-wait |
| hand data to another task | `msgq_create`, `msgq_send`, `msgq_recv` | up to 64-byte messages, 16 deep; send never blocks |
| signal "something happened" | `evt_create`, `evt_set`, `evt_wait` | 32 flags; wait for any or all |
| share a variable safely | a mutex (`dhruva_mutex_lock` / `unlock`) | keep it short; never sleep holding it |
| store data | `dharafs_log_append_raw` (a rotating log), `dharafs_append_raw` (a file), `dharafs_read` | take `fs_lock()` / `fs_unlock()` around it |
| print | `uart_puts`, `uart_put_i64`, ... | goes to the console (and the SSH session that ran the command) |

Why queues and event flags and nothing heavier (ZeroMQ, D-Bus): see
[docs/IPC.md](https://github.com/enthusiasticgeek/dhruvaos/blob/master/docs/IPC.md).

## Example 1: a temperature logger -- two tasks and a queue

`kernel/app/examples.vani` holds the three examples of this chapter. The
first one has two tasks:

- **task S (sampler)**, priority 2: every 10 seconds it reads the chip's
  temperature and puts `{sequence, time, temperature}` into a queue;
- **task L (logger)**, priority 3: it takes readings off the queue and
  appends a CSV line to a rotating log on the SD card.

Why two tasks? Writing to the card can take tens of milliseconds. If the
sampler wrote itself, a slow card would make it late. With a queue between
them the sampler stays on schedule; the logger catches up.

The sampler keeps an absolute schedule -- it sleeps *until the next
deadline*, not "10 s from now", so its period does not drift:

```vani
fn ex_templog_sampler() -> i64 {
  let q: i64 = ex_get(EX_T_Q) as i64;
  let period: i64 = ex_get(EX_T_PERIOD) as i64;
  let sb: mut ref i64 = addr_ref(EX_SB);
  let seq: u32 = 0 as u32;
  let next: i64 = uptime_ms();
  while true {
    let t: i64 = soc_temp_millic();                 // thousandths of a degree C
    let _ = buf_write_u32_le(sb, 0, seq);
    let _ = buf_write_u32_le(sb, 4, (uptime_ms() / 1000) as u32);
    let _ = buf_write_u32_le(sb, 8, t as u32);
    // never blocks: a full queue means the logger is behind -- count it
    if msgq_send(q, sb, 12) == MSGQ_OK { let _ = ex_inc(EX_T_SENT); } else { let _ = ex_inc(EX_T_DROP); }
    seq = seq + (1 as u32);
    next = next + period;
    let wait: i64 = next - uptime_ms();
    if wait > 0 { let _ = task_sleep_ms(wait); } else { next = uptime_ms(); }
  }
  return 0;
}
```

The logger waits at most two periods; a reading that does not come is a
missed deadline, and it is counted, not ignored:

```vani
    let n: i64 = msgq_recv(q, rb, period * 2 + 500);
    if n < 0 {
      let _ = ex_inc(EX_T_MISSED);
    } else {
      // ... format "seq,uptime_s,temp" into `line` ...
      let _ = fs_lock();                      // the card is shared: lock only for the append
      let r: i64 = dharafs_log_append_raw(nb, 7, line, len, 0 as u32, 0 as u32, dharafs_default_mode(), 4096, 3);
      let _ = fs_unlock();
    }
```

`dharafs_log_append_raw(..., 4096, 3)` starts a new file every 4 KB and
keeps three older ones: `/logs/templog-0001.log`, `-0002`, ... -- the log can
never fill the card.

Starting the two tasks: the logger first (the first task that receives from
a queue owns it), then the sampler:

```vani
  let q: i64 = msgq_create(8 as u32, 12 as u32);     // 8 messages of 12 bytes
  let lt: u32 = task_spawn_usr(ex_templog_logger, 2048 as u32, 8192 as u32, 3 as u32);
  let st: u32 = task_spawn_usr(ex_templog_sampler, 2048 as u32, 4096 as u32, 2 as u32);
```

Try it:

```text
$ app start templog 2
app: templog started -- sampler task 16, logger task 17, queue 0, every 2 s -> /logs/templog-*.log
$ app
app templog: sent 12, logged 12, dropped 0, missed 0, refused by the file system 0, last 48.6 C
$ cat /logs/templog-0001.log
0,41,48.660
1,43,48.660
...
$ ipc
queue 0: 0/8 x 12 B, receiver task 17 (waiting), sent 12, received 12, most queued 1, full 0, timeouts 0
$ tasks
```

## Example 2: a 100 Hz control loop that knows when it is late

Real-time means *on time*, and on time must be measured. The second example:

- **task J**, priority 1: wakes every 10 ms (a control loop would read a
  sensor and set an output here), measures how late it woke, and when it
  is over its 2 ms budget raises an event flag -- without waiting for
  anyone;
- **task V (supervisor)**, priority 3: waits on that flag and records each
  overrun (a real system would log it, or switch to a safe state).

```vani
    let late: u32 = wrapping_sub(timer_now_us(), next);
    if lv > EX_JITTER_BUDGET_US {
      let _ = ex_inc(EX_J_OVER);
      let _ = evt_set(g, 1 as u32);   // tell the supervisor; never wait here
      next = timer_now_us();          // re-anchor: do not try to catch up
    }
```

```text
$ app start jitter
$ app
app jitter: 3012 periods, late avg 412 us, worst 1180 us, over budget 0 (supervisor saw 0)
```

Load the board (an upload, `fault spawn 10`) and watch the worst case and
the overrun count. That is the number to put in your design, not the
average.

## Example 3: a value that survives reboots

```text
$ app bootcount
app: bootcount 7 (kept in /data/boots)
```

It reads `/data/boots`, adds one and writes it back (`dharafs_append_raw`
writes a new version of the file; DharaFS keeps the newest, and a power cut
during the write leaves the old one intact).

## Start your tasks at every boot

Put commands in `/config/startup` -- one per line, `#` for comments:

```text
$ write /config/startup app start templog 60
$ app bootcount
```

The shell runs the file once per boot, as root, after the file system is
ready. It must belong to root and must not be writable by other users, or it
is ignored.

## Writing your own

1. Copy `kernel/app/examples.vani` to `kernel/app/myapp.vani`, rename the
   functions, and add `use "app/myapp.vani";` to `kernel/kernel_main.vani`
   (next to the examples' line).
2. Give it a command (copy `app_cmd`, see
   [Adding a shell command](04_add_command.md)) that creates its queues and
   event groups and spawns its tasks.
3. Check, build, test in QEMU:

```sh
pc$ vanic check kernel/kernel_main.vani      # types, stacks, layers: seconds
pc$ ./build.sh                               # build/dhruva.elf
pc$ python3 test/qemu_run.py build/dhruva.elf
```

4. Deploy to the board over the network (no serial cable needed; the new
   kernel boots on trial and rolls back by itself if it cannot reach the
   network):

```sh
pc$ ./build_real_hw.sh
pc$ python3 test/realhw_deploy_ssh.py build/dhruva_real_hw.img
```

## Caveats and pitfalls

- **Tasks never end.** DhruvaOS has no task exit: a task runs for the rest
  of the boot, and its slot is not reused. Give a task a loop and a way to
  go idle (wait on an event flag) instead of returning. `app start` refuses
  to start an application twice for this reason.
- **Never busy-wait.** A loop that polls without `task_sleep_ms` takes the
  CPU from every lower-priority task (the shell, the network). At priority
  0 or 1 it can starve the system; the watchdog supervisor will notice a
  task that stops making progress.
- **Priority 0 is not "important", it is "urgent".** Use it only for short,
  periodic work with a measured worst case. Long work at high priority is
  the most common way to break an RTOS.
- **Never sleep or wait while holding a mutex**, and keep `fs_lock()`
  sections to one file operation. A queue or event wait while holding a lock
  is how deadlocks start; DhruvaOS's queues hold no lock while waiting, but
  your locks are yours.
- **A full queue is information.** `msgq_send` returns `MSGQ_FULL` instead
  of waiting. Decide per message: drop it (sensor samples: the next one is
  coming), retry after a sleep (commands), or treat it as a fault.
- **Messages are copies, at most 64 bytes.** For large data, send a small
  descriptor (an offset and a length into a static buffer you own).
- **No per-call heap allocation.** The kernel heap is never freed. Allocate
  buffers once (a `static` array) and reuse them.
- **Stacks are fixed.** `task_spawn_usr(fn, kernel_stack, user_stack, prio)`:
  the user stack must hold your deepest call chain (`vanic check` reports
  the worst case of each function), with headroom. `tasks` shows how much
  of each stack was ever used.
- **The file system is busy for a few seconds after boot** (its recovery
  scan). Writes then are refused, not lost: check the return value and try
  again later.
- **The network belongs to one user at a time.** A task cannot open its own
  TCP connection while the shell or SSH is using the network; use MQTT from
  the shell (`mqtt pub`), or the custom protocol template, which take the
  network for their run.
- **Times wrap.** `timer_now_us()` wraps every 71 minutes; compare with
  `wrapping_sub` (as the examples do), never with `<`.

Next: [Message queues and event flags](08_message_queues.md) -- pipelines,
request/reply and alarms between tasks; [Your own commands and
protocols](06_commands_protocols.md); and
[Real-time: priorities, budgets, latency](02_realtime.md) for measuring a
whole system.
