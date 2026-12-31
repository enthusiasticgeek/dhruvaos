# Testing: QEMU suite, soak, real-hardware gate

## The QEMU regression suite

```sh
pc$ python3 test/run_qemu_suite.py --quick     # smoke tier, ~5 min
pc$ python3 test/run_qemu_suite.py --changed   # the tests that cover what you changed
pc$ python3 test/run_qemu_suite.py -j 3        # everything, ~45 min: before every push
```

### Only the tests that matter while you work

`--changed` looks at the files that differ from a git reference (default
`HEAD`, including uncommitted and new files) and runs the tests that cover
them, plus the smoke tier. `--list` shows the choice without running it:

```text
pc$ python3 test/run_qemu_suite.py --changed --list     # after editing kernel/core/console.vani
  kernel/core/console.vani: 6 tests
--changed HEAD: 1 file(s) -> 12 tests
    3.9 min  phase4_milestone
    2.4 min  qemu_flight_recorder_test
    1.4 min  qemu_console_login_test
    1.4 min  qemu_security_test
    1.3 min  qemu_tasks_test
    1.0 min  qemu_sched_test
    0.9 min  qemu_sshd_test
    0.8 min  qemu_boot_count_test
    0.8 min  qemu_shell_input_queue_test
    0.6 min  qemu_protect_test
    0.6 min  qemu_tcpsink_test
    0.5 min  qemu_console_line_test
12 tests, ~16 test-minutes, ~5 min at -j 3
```

(The 6 console tests, plus the smoke tier that any code change adds.)

The table that maps files to tests is `test/suite_select.py`. It never
trades coverage for speed silently:

- a file under `kernel/arch/`, `kernel/board/`, `kernel/hal/`, the boot
  sequence or the build tools selects the **whole** suite (everything runs
  on that code);
- a file no rule covers also selects the whole suite, and is named;
- a changed test script runs itself and every test that imports it;
- documentation alone runs nothing.

Example: a change that touches the SWI entry runs everything:

```text
pc$ python3 test/run_qemu_suite.py --changed --list
  docs/TODO.md: nothing
  kernel/app/shell.vani: 8 tests
  kernel/arch/armv6/kernel_asm.vani: whole-system code -> full suite
--changed HEAD: 25 file(s) -> the full suite
```

A rebuilt compiler (vanic) is invisible to git here: run the full suite
after one. And `--changed` is for the edit-build loop only -- the full
suite runs before every push.

### Longest first

Each run records how long every passing test took in
`test/qemu_suite_times.json`, and the next run starts the longest tests
first, so a 15-minute fuzz test never starts last and runs alone. The full
suite is about 130 test-minutes; at three at a time that is about 45
minutes, close to the best the PC can do.

Each test boots the kernel in QEMU with its own SD image and drives the
shell: filesystem crash consistency, the network stack, SSH, TLS kernel
uploads, Bluetooth against a virtual controller, the flight recorder, and
more. Logs go to the directory given with `--logs`.

A test is a Python script; most use the helpers in
`test/qemu_dharafs_index_eviction_test.py`:

```python
q, st = ev.boot(elf, sd)            # boot, wait for the ready line
cmd = ev.make_cmd(q, st)
out = cmd("write /t hello", b"ok", 20)
```

## Soaks

Rare races need many runs:

```sh
pc$ python3 test/qemu_boot_soak.py build/dhruva.elf 200 3   # 200 boots, 3 at a time
```

`test/power_yank.py` kills QEMU in the middle of filesystem writes, over and
over, and checks nothing is lost or half-written.

### Other timings: the -icount sweep

QEMU normally runs the guest as fast as the host allows, so a test meets
the same few interleavings every time. With instruction counting, guest
time advances 2^N ns per instruction, and timer interrupts land at other
points in the code for each N:

```sh
pc$ python3 test/qemu_icount_sweep.py build/dhruva.elf --shifts 3,5
```

Pick shifts the host can keep up with. Shift 0 means 1 ns per instruction,
a 1 GHz guest, which this PC cannot emulate: guest time falls behind the
wall clock and tests fail on their own timeouts, which says nothing about
the kernel. Shift 2 still misses sshd's slowest window. Shifts 3 and 5
keep up.

The sweep runs the suite once per shift (`DHRUVA_QEMU_BIN=test/qemu_icount.sh`,
`ICOUNT_SHIFT=N`), then reruns each failure without icount. A test that
fails in both runs is an ordinary failure. A test that fails only under one
shift needs its log read: either a race that only that timing reaches, or a
test window that the slower timing missed. It is not an exact replay: test
input still arrives at host times.

One test under one shift:

```sh
pc$ DHRUVA_QEMU_BIN=$PWD/test/qemu_icount.sh ICOUNT_SHIFT=0 \
      python3 test/qemu_console_line_test.py build/dhruva.elf
```

What the second sweep (2026-12-31) found, and how each failure was sorted:

```text
shift 3: 61/70 passed in 72.1 min: FAILED qemu_mqtt_test qemu_dstream_test qemu_sshd_test
  qemu_wg_multi_test qemu_console_login_test qemu_shared_stress_test qemu_many_tasks_test
  qemu_tcp_cc_test qemu_acd_test
  rerun without icount: 9/9 passed in 6.9 min; still failing: -
shift 5: 65/70 passed in 62.3 min: FAILED qemu_bulk_test qemu_audio_test qemu_wg_multi_test
  qemu_shared_stress_test qemu_console_login_test
  rerun without icount: 5/5 passed in 3.0 min; still failing: -
```

Passing the rerun does not settle it. Read the failing check:

- `qemu_wg_multi_test`, both shifts: the board's `wg` showed the peer that
  had just dialled in with `handshakes 2 (initiations 1, answered 1)`. The
  board had started a handshake of its own before the peer's first data
  message arrived. That is a real race: the grace that should have stopped
  it tested the wrong session slot.
- `qemu_console_login_test`, shift 3, every run: `locked for 7 s` where 10
  was expected. Also real: the lockout deadline was computed from a time
  read before the password hash, so each lockout was short by the hash
  time. At shift 5, the test itself was at fault: it waited for its own
  echoed line, not for the board's verdict.
- The rest were windows set in host seconds that a slower guest missed:
  an MQTT subscription of 25 guest seconds, ACD probes 2.14 s apart, an RTO
  still high after a 488 ms guest round trip, background cleanup still
  running, starvation counts on a 31-MIPS guest.

After the fixes, the WireGuard test passed 7/7 across plain, shift 3 and
shift 5, and the lockout read 10 s and 20 s at all three.

### Storming sshd with silent connections

sshd serves one session at a time. A client that connects and never sends
anything used to hold that slot for its 30 s pre-auth wait. Since the
firewall records the SYNs it turns away, sshd gives up a client that has
sent nothing as soon as another one knocks. `test/qemu_ssh_storm_test.py`
attacks that logic: rounds of three silent probes, each followed by a real
login, then a live session typing `uptime` while probes keep knocking:

```text
pc$ python3 test/qemu_ssh_storm_test.py build/dhruva.elf
[PASS] key added for uid 1000
[PASS] a plain login works (uid=1000 gid=1000 caps=0x00000000 task=13)
[PASS] 4 rounds of 3 silent probes + a login: all logged in, slowest 17.8 s (one probe used to cost 30 s)
[PASS] a live session answered 8 of 8 commands while 14 silent clients knocked (never dropped)
[PASS] no panic, fault or watchdog verdict (none)
PASS
```

Only a client that has sent nothing is given up. A session that has
started talking keeps the slot, however many clients knock.

### Typing during boot

Most tests wait for the DharaFS recovery scan before they type.
`test/qemu_boot_cmds_test.py` types from the shell's first answer, through
the busy first minutes:

```text
[PASS] the shell answers during boot (1.2 s after power-on)
    recovery scan already complete when typing started: False
[PASS] 3 rounds x 11 commands from the first prompt on all answered (slowest: `wifi ap selftest` 3.9 s)
[PASS] a write after the recovery scan succeeds and reads back
```

A write during the scan is refused (`error: recovery scan still in
progress, try again shortly`). That is the designed answer, not a failure.

## The overrun supervisor

The scheduler watches ten tasks (the shell's bound is 10 s of CPU without a
sleep). A task that runs past its bound is forced off the CPU for one bound,
then runs again. `test/qemu_overrun_test.py` checks it both ways:

```text
[PASS] an evicted task runs again after its cooldown: task_custom got 12.5 s of CPU after it (the old re-stamp: a few ticks)
[PASS] task_custom evicted exactly once for one 45 s spin (counters [0, 0, 0, 0, 0, 0, 1, 0, 0, 0]; the old code: 3)
[PASS] a 25 s shell sleep lasts its length (25276 ms; the old code woke it at ~20 s)
[PASS] the sleeping shell was not evicted (shell evictions 0 -> 0)
```

The spin comes from `fault stuck 45000`. The sleep comes from `fault nap`,
which sleeps once, holding no lock, and reports how long it really slept:

```text
dhruva> fault nap 25000
fault nap: asked 25000 ms, slept 25276 ms
```

Before 2026-12-27 the same run showed 0.0 s of CPU after the cooldown and
3 evictions: the forced sleep used up the task's next window. That is why
`wifi ap selftest` sometimes took 600 s in QEMU. A test that should catch
a bug is only proven when it fails on a build that has the bug. Run it
against the old ELF, or against a build with just that fix switched off.

## Event waits and the wake storm

An event source (a receive ring, a completed input line, a timer match)
wakes a task with `dhruva_wake_task`. That ends only an event wait
(`task_event_wait_ms`, `task_event_wait_ticks`). If the task is anywhere
else, the wake leaves a token, and the task's next event wait returns at
once. An ordinary `task_sleep_ms` always sleeps its full length. Before
2026-12-27 a wake ended *any* timed sleep. For example, typing a line cut
short a shell command's sleep.

`fault wakestorm 20` checks this under load:

```text
dhruva> fault wakestorm 20
fault wakestorm: 3 event waiters, 1 plain sleeper, 2 wakers for 20 s...
fault wakestorm: wakes sent 10043, waits ended by a wake 7380 (timeouts 3), worst wake-to-run 28748 us; plain sleeps 400, shortest 52577 us (asked 50000); health verdict 0
```

With the old semantics, the same storm's plain 50 ms sleeps came back
after as little as 29 us (2438 sleeps instead of 400). That is the failure
`test/qemu_wakestorm_test.py` is there to catch.

## Wrapping the tick counter

The scheduler's tick counter wraps after 2^32 ms (49.7 days), and signed
comparisons flip at 2^31 ms (24.8 days). `test/qemu_tick_wrap.py` builds
the kernel with `CONFIG_TICK_START` set just below each point and runs
the suite against it. Every deadline and stamp crosses the wrap in the
first 30 s. The builds go to a temporary directory, and `build/` is not
touched.

## Catching a stall in the act

When a QEMU run hangs only sometimes, boot it with a gdb stub
(`-gdb tcp::12345`). When it stalls, read the scheduler's tables:

```sh
pc$ gdb-multiarch -q -batch -ex "target remote :12345" \
      -ex "maint packet Qqemu.PhyMemMode:1" \
      -ex "x/16wx 0x<sleep_until_table>" -ex "x/32wx <a task's saved SP>" \
      build/dhruva.elf
```

Use `arm-none-eabi-nm build/dhruva.elf` for the addresses.
`PhyMemMode` reads physical memory: a task's stack is not mapped while
another task runs. The last word of a task's saved frame is its PC;
`arm-none-eabi-addr2line -f` names the function. The shell's `tasks`
command maps slot numbers to names.

## On the real board

The board's UART is read by one logger process (`~/dhruva_uart.log`);
commands are sent with `test/realhw_probe.py "<command>" 0`. Never open a
second reader on the serial port.

- `test/realhw_rt_gate.py` — latency limits ([Real-time](02_realtime.md)).
- `test/realhw_deploy_net.py` — install a build over WiFi.

Run the full QEMU suite before committing a kernel change, and test on the
board anything QEMU cannot model: radios, timing, the SD card itself.

## Bugs QEMU normally hides: the alignment-check build

QEMU performs unaligned memory accesses correctly whatever the CPU's
settings say; the Pi 1B's ARM1176 did not until the kernel set SCTLR.U
(the 2026-12-22 DharaFS index bug). To find unaligned accesses in QEMU
anyway, build with the alignment check on -- every unaligned access then
faults, with the address in the abort report:

```sh
ALIGN_CHECK=1 BUILD_DIR=$PWD/build_align ./build.sh
python3 test/run_qemu_suite.py --elf build_align/dhruva.elf
```

The suite fails any test whose log shows a fault (`alignment fault`, `FATAL`,
`SENTINEL`, a vani panic...), even if the test's own checks passed.

## Hostile peers

- `qemu_netfuzz_test`: malformed SSH and TLS ClientHello input against the
  board's servers.
- `qemu_clientfuzz_test`: a hostile MQTT broker and TLS server against the
  board's `mqtt` client.
- `qemu_tlsc_deep_fuzz_test`: a real TLS 1.3 server whose certificate the
  board TRUSTS, corrupting CertificateVerify, Finished, the handshake
  framing and the application data after the signature check -- each case
  must be refused at its own stage, and a correct handshake must still work.
- `qemu_mqtt_qos_test`: a scripted broker for QoS 1/2 edge cases.
- `qemu_dhcpdns_fuzz_test`: a hostile DHCP and DNS server. The guest's
  network card is on a raw socket and nothing else, so the script is the
  only other host. It answers every DISCOVER with offers whose options are
  broken in seeded random ways, every REQUEST with broken ACKs, and every
  DNS question (over IPv4 and IPv6) with broken replies: compression
  loops, lengths past the end, reserved label lengths, absurd counts. Each
  case is built to get past the checksum and ID checks, and `netstat`
  counts what reached the parsers, so the test knows the parser saw it:

  ```text
  [PASS] 458 hostile OFFERs over 9 DISCOVERs: none taken
  [PASS] every one reached the option parser (parsed 458 of 458; 82 built not to: bad checksum, short, UDP length past the frame)
  [PASS] 12 REQUESTs answered with 10 rejects + 1 hostile ACK each (132 ACKs)
  [PASS] a last valid ACK: the guest is BOUND to the right address
  [PASS] queries arrived over IPv4 (39) and IPv6 (36); AAAA follow-ups 28
  [PASS] no invalid answer record was used (answers taken from in-bounds records only, by kind: {1: 1, 4: 7, 0: 1, 9: 4})
  [PASS] 233 hostile DNS replies, 239 reached a record parser
  [PASS] no fault, no abort
  ```

  Its first run found a real bug. After a DHCPNAK, or a lease that expired
  without an answer, nothing restarted the DHCP client, so one NAK (a
  router refusing a renewal after its own reboot, or any host on the
  network faking one) left the board without an address. It now starts
  over: after 10 s for a NAK (RFC 2131 asks for at least that) and after
  1 s for an expired lease. `FUZZ_SEED=<n>` runs another seed.
- `qemu_sae_interop_test` (by hand, ~5 min per case): the board's WPA3
  SAE against `test/sae_ref.py`, an independent Python implementation of
  IEEE 802.11-2020 12.4. Python plays the phone with random addresses,
  passwords and secrets; the board answers through `wifi ap saevec`, and
  every value (password element, commit, KCK, PMK, confirm) must match.
  A self-test whose two sides run the same code cannot catch a mistake
  both sides share; this one can. An optional file adds real inputs
  (kept out of the repository).

