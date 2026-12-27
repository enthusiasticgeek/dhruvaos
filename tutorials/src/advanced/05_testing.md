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

