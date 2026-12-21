# Testing: QEMU suite, soak, real-hardware gate

## The QEMU regression suite

```sh
pc$ python3 test/run_qemu_suite.py --quick     # smoke tier, ~5 min
pc$ python3 test/run_qemu_suite.py -j 3        # everything, ~20 min
```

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
