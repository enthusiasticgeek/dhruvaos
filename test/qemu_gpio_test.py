#!/usr/bin/env python3
"""GPIO access policy + bit-bang engine (services/gpio.vani), 2026-12-04.

Checks: board-reserved pins (UART 14/15, SD 48-53) refused to everyone;
user pins driven and read back; bit-bang programs (set/clr/sample/delay/
loop/wait) give the expected samples; the time caps and malformed programs
are refused before anything runs; a wait times out cleanly; programs kept
as DharaFS files run and honour file permissions; a user without CAP_GPIO
may read but not drive; claims keep other users off a pin; denials are
audited; the boot self-checks (pin map, wrap-safe scheduler) pass.

Usage: python3 test/qemu_gpio_test.py build/dhruva.elf
"""
import os
import re
import select
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="gpiotest_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(detail.strip().splitlines()[-8:]))
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)

    # wait for the text each check looks for, not just the echoed newline:
    # the suite runs 3 QEMUs at once and replies can take longer (2026-12-06)
    # until: bytes, or a tuple of alternatives (any one ends the wait)
    def c(line, until=b"\n", sec=30):
        keys = until if isinstance(until, tuple) else (until,)
        mark = len(st["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = time.time() + sec
        while time.time() < end and not any(k in st["buf"][mark:] for k in keys):
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                st["buf"] += q.stdout.read1(4096)
        # then a second more of output, WITHOUT typing anything: an empty
        # line's echo used to land inside a reply still being printed
        end = time.time() + 1
        while time.time() < end:
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                st["buf"] += q.stdout.read1(4096)
        return st["buf"][mark:].decode(errors="replace")

    try:
        cmd("", b"zz", 5)
        log = st["buf"].decode(errors="replace")
        check("GPIO: board pin map: PASS" in log, "boot: board pin map self-check (UART/SD reserved)")
        check("SCHED: wrap-safe sleep deadlines: PASS" in log, "boot: wrap-safe scheduler deadlines self-check")

        out = c("gpio", b"reserved:")
        check("\n17  " in out and "reserved: 14/15" in out and "\n14 " not in out, "`gpio` lists user pins only", out)
        for line in ("gpio 14 out", "gpio 15 in", "gpio 48 out", "gpio 53 write 1", "gpio 14 read"):
            out = c(line, b"not a user pin")
            check("not a user pin" in out, f"`{line}` refused (board-reserved)", out)

        c("gpio 17 out", b"ok")
        c("gpio 17 write 1", b"ok")
        out = c("gpio 17 read", b"gpio 17 = 1")   # the whole value: the next line's echo may land mid-output under load
        check("gpio 17 = 1" in out, "user pin 17 driven high reads back 1", out)
        c("gpio 17 write 0", b"ok")
        out = c("gpio 17 read", b"gpio 17 = 0")
        check("gpio 17 = 0" in out, "and low reads back 0", out)

        out = c("gpio bb set 17; sample 17; clr 17; sample 17", b"us\n")
        check("ok, 2 sample(s)" in out and "s0=0x00020000" in out and "s1=0x00000000" in out,
              "bit-bang: set/sample/clr/sample -> 0x00020000, 0", out)
        # 2026-12-24: 5 pulses, was 20. Under QEMU the 20-pulse program took
        # 349-457 us of the 500 us hard cap (emulation overhead, 40 us
        # nominal), and on a loaded PC it crossed the cap ("aborted at the
        # hard time cap" -- the cap working as designed) in two full runs.
        out = c("gpio bb loop 5; set 17; delay 1us; clr 17; delay 1us; end; sample 17", b"us\n")
        m = re.search(r"ok, 1 sample\(s\), (\d+) us", out)
        check(m is not None, f"bit-bang: loop of 5 pulses runs ({m.group(0) if m else out[-80:]})", out)
        out = c("gpio bb precise set 17; delay 2us; clr 17", b"us\n")
        check("ok, 0 sample(s)" in out, "precise mode (FIQ masked) runs a short program", out)

        out = c("gpio bb delay 600us", b"over the time cap")
        check("over the time cap" in out, "600 us program refused (500 us cap)", out)
        out = c("gpio bb precise delay 150us", b"over the time cap")
        check("over the time cap" in out, "150 us precise program refused (100 us cap)", out)
        out = c("gpio bb loop 1000; delay 1us; end", b"over the time cap")
        check("over the time cap" in out, "loop multiplies into the time bound", out)
        out = c("gpio bb set 14", b"may not drive")
        check("may not drive" in out, "program touching a reserved pin refused", out)
        out = c("gpio bb loop 2; set 17", b"malformed")
        check("malformed" in out, "unclosed loop refused", out)
        out = c("gpio bb set 17; frob 3", b"cannot parse statement 2")
        check("cannot parse statement 2" in out, "unknown statement reported by number", out)
        out = c("gpio bb loop 2; loop 2; end; end", b"malformed")
        check("malformed" in out, "nested loop refused", out)

        c("gpio 4 in", b"ok")
        c("gpio 4 pull down", b"ok")
        out = c("gpio bb wait 4 high 20us; sample 4", b"wait timed out", 30)
        check("wait timed out" in out, "wait for a level that never comes times out", out)
        c("gpio 17 write 1", b"ok")
        out = c("gpio bb wait 17 high 20us; sample 17", b"us\n")
        check("ok, 1 sample(s)" in out and "s0=0x00020000" in out, "wait for a level already present succeeds", out)

        c("write /blink.gb set 16;delay 5us;clr 16;sample 16", b"ok")
        out = c("gpio run /blink.gb", b"us\n")
        check("ok, 1 sample(s)" in out, "program kept as a DharaFS file runs (`gpio run`)", out)
        c("chmod /blink.gb 600", b"ok")

        out = c("gpio claim 18", b"ok")
        check("ok" in out, "root claims pin 18", out)
        out = c("gpio", b"reserved:")
        check(re.search(r"18\s+\w+\s+\d\s+root", out) is not None, "`gpio` shows the claim", out)

        c("useradd bob 1001", b"ok")
        c("su bob", b"ok (")
        out = c("id", b"task=")
        check("uid=1001" in out and "CAP_GPIO" not in out, "switched to bob (no CAP_GPIO)", out)
        out = c("gpio 17 read", b"gpio 17 = 1")
        check("gpio 17 = 1" in out, "bob may read a user pin", out)
        out = c("gpio 17 write 0", b"needs CAP_GPIO")
        check("needs CAP_GPIO" in out, "bob may not drive it", out)
        out = c("gpio bb set 17", b"may not drive")
        check("may not drive" in out, "nor bit-bang it", out)
        out = c("gpio release 18", (b"claimed by another", b"CAP_GPIO"))
        check("claimed by another" in out or "needs CAP_GPIO" in out, "bob cannot release root's claim", out)
        out = c("gpio run /blink.gb", b"permission denied")
        check("permission denied" in out, "bob cannot run root's 0600 program file", out)
        c("exit", b"\n")
        c("id", b"uid=0")   # back to root before the next check
        out = c("gpio release 18", b"ok")
        check("ok" in out, "root releases the claim", out)
        out = c("seclog", b"lost to ring overflow")
        check("CAP_DENIED" in out, "GPIO denials are in the security log", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
