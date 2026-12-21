#!/usr/bin/env python3
"""QEMU test: the console flight recorder (2026-12-21).

The UART TX ring lives in the never-cached persistent section, so the last
16 KB of console output is still in RAM after a reset; uart_txq_init copies
it aside before the next boot reuses the ring.

  1. a fresh QEMU (RAM never written): `blackbox console` has no record
  2. a marker typed at the shell, then `reboot` (QEMU resets in place, RAM
     kept): after the second boot `blackbox console` shows the marker and the
     reboot line -- the previous boot's last output
  3. the current boot's own output is not what it shows (a second marker
     typed after the reboot is absent)

Usage: python3 test/qemu_flight_recorder_test.py build/dhruva.elf
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="flightrec_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 3)
        out = cmd("blackbox console", b"----\r\n\r\n----", 20) + cmd("", b"zz", 1)
        check("no record" in out, "fresh power-on: no previous console record", out)

        cmd("FRMARK_BEFORE_7731", b"unknown command", 10)
        # QEMU resets in place: wait for the second boot's boot-complete line
        # (with the same reader as cmd(): mixing readers loses buffered bytes)
        out = cmd("reboot", p4.BOOT_MARKER, p4.BOOT_READY_TIMEOUT_S)
        check(p4.BOOT_MARKER.decode() in out, "QEMU rebooted in place", out[-400:])
        cmd("", b"background recovery scan complete", 60)

        cmd("", b"zz", 3)
        cmd("FRMARK_AFTER_4419", b"unknown command", 10)
        out = cmd("blackbox console", b"----\r\n\r\n----", 30) + cmd("", b"zz", 1)
        tail = out.split("last console output", 1)[-1]
        check("FRMARK_BEFORE_7731" in tail, "the previous boot's marker is in the flight recorder", out)
        check("reboot" in tail, "the previous boot's last command (reboot) is in it", out)
        check("FRMARK_AFTER_4419" not in tail, "this boot's own output is not", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
