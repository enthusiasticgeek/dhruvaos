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
import sys
import tempfile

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

    def c(line, until=b"\n", sec=30):
        return cmd(line, until, sec) + cmd("", b"zz", 1)

    try:
        cmd("", b"zz", 5)
        log = st["buf"].decode(errors="replace")
        check("GPIO: board pin map: PASS" in log, "boot: board pin map self-check (UART/SD reserved)")
        check("SCHED: wrap-safe sleep deadlines: PASS" in log, "boot: wrap-safe scheduler deadlines self-check")

        out = c("gpio", b"reserved:")
        check("\n17  " in out and "reserved: 14/15" in out and "\n14 " not in out, "`gpio` lists user pins only", out)
        for line in ("gpio 14 out", "gpio 15 in", "gpio 48 out", "gpio 53 write 1", "gpio 14 read"):
            out = c(line, b"\n")
            check("not a user pin" in out, f"`{line}` refused (board-reserved)", out)

        c("gpio 17 out", b"ok")
        c("gpio 17 write 1", b"ok")
        out = c("gpio 17 read", b"= ")
        check("gpio 17 = 1" in out, "user pin 17 driven high reads back 1", out)
        c("gpio 17 write 0", b"ok")
        out = c("gpio 17 read", b"= ")
        check("gpio 17 = 0" in out, "and low reads back 0", out)

        out = c("gpio bb set 17; sample 17; clr 17; sample 17", b"us\n")
        check("ok, 2 sample(s)" in out and "s0=0x00020000" in out and "s1=0x00000000" in out,
              "bit-bang: set/sample/clr/sample -> 0x00020000, 0", out)
        out = c("gpio bb loop 20; set 17; delay 1us; clr 17; delay 1us; end; sample 17", b"us\n")
        m = re.search(r"ok, 1 sample\(s\), (\d+) us", out)
        check(m is not None, f"bit-bang: loop of 20 pulses runs ({m.group(0) if m else out[-80:]})", out)
        out = c("gpio bb precise set 17; delay 2us; clr 17", b"us\n")
        check("ok, 0 sample(s)" in out, "precise mode (FIQ masked) runs a short program", out)

        out = c("gpio bb delay 600us", b"\n")
        check("over the time cap" in out, "600 us program refused (500 us cap)", out)
        out = c("gpio bb precise delay 150us", b"\n")
        check("over the time cap" in out, "150 us precise program refused (100 us cap)", out)
        out = c("gpio bb loop 1000; delay 1us; end", b"\n")
        check("over the time cap" in out, "loop multiplies into the time bound", out)
        out = c("gpio bb set 14", b"\n")
        check("may not drive" in out, "program touching a reserved pin refused", out)
        out = c("gpio bb loop 2; set 17", b"\n")
        check("malformed" in out, "unclosed loop refused", out)
        out = c("gpio bb set 17; frob 3", b"\n")
        check("cannot parse statement 2" in out, "unknown statement reported by number", out)
        out = c("gpio bb loop 2; loop 2; end; end", b"\n")
        check("malformed" in out, "nested loop refused", out)

        c("gpio 4 in", b"ok")
        c("gpio 4 pull down", b"ok")
        out = c("gpio bb wait 4 high 20us; sample 4", b"\n", 30)
        check("wait timed out" in out, "wait for a level that never comes times out", out)
        c("gpio 17 write 1", b"ok")
        out = c("gpio bb wait 17 high 20us; sample 17", b"us\n")
        check("ok, 1 sample(s)" in out and "s0=0x00020000" in out, "wait for a level already present succeeds", out)

        c("write /blink.gb set 16;delay 5us;clr 16;sample 16", b"\n")
        out = c("gpio run /blink.gb", b"us\n")
        check("ok, 1 sample(s)" in out, "program kept as a DharaFS file runs (`gpio run`)", out)
        c("chmod /blink.gb 600", b"\n")

        out = c("gpio claim 18", b"\n")
        check("ok" in out, "root claims pin 18", out)
        out = c("gpio", b"reserved:")
        check(re.search(r"18\s+\w+\s+\d\s+root", out) is not None, "`gpio` shows the claim", out)

        c("useradd bob 1001", b"ok")
        c("su bob", b"\n")
        out = c("id", b"task=")
        check("uid=1001" in out and "CAP_GPIO" not in out, "switched to bob (no CAP_GPIO)", out)
        out = c("gpio 17 read", b"\n")
        check("gpio 17 = 1" in out, "bob may read a user pin", out)
        out = c("gpio 17 write 0", b"\n")
        check("needs CAP_GPIO" in out, "bob may not drive it", out)
        out = c("gpio bb set 17", b"\n")
        check("may not drive" in out, "nor bit-bang it", out)
        out = c("gpio release 18", b"\n")
        check("claimed by another" in out or "needs CAP_GPIO" in out, "bob cannot release root's claim", out)
        out = c("gpio run /blink.gb", b"\n")
        check("permission denied" in out, "bob cannot run root's 0600 program file", out)
        c("exit", b"\n")
        out = c("gpio release 18", b"\n")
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
