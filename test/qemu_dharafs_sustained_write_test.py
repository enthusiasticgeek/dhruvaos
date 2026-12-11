#!/usr/bin/env python3
"""QEMU test: DharaFS keeps accepting writes under sustained load
(2026-12-07, docs/HARD_REALTIME_PLAN.md step 2).

Found on the board: under steady writes the log filled and every write
then failed until a reboot. A compaction pass only shrank the log if
nothing was appended while it ran, and still marked the log clean when
something was. Compaction now extends a pass over whatever was appended
during it and finalizes when it catches up.

This keeps the console writing (bursts of overwrites of a few files) until
far more blocks than the log holds have been written, then requires:
  - every write answered `ok`
  - the files read back their last value
  - the log is not at its maximum, and `diagnose` reports pass extensions

Usage: python3 test/qemu_dharafs_sustained_write_test.py build/dhruva.elf [writes]
"""
import os
import re
import select
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402

FILES = 6


# replies to a burst. `ok\r\n` is counted wherever it appears: the UART
# interrupt echoes the next command's bytes as they arrive, so a reply can
# follow them on the same line ("writeok\r\n" -- seen under parallel load,
# where requiring a line start missed one reply and waited 300 s)
def answers(seg):
    return seg.count(b"ok\r\n") + len(re.findall(rb"(?<=\n)error", seg))
BURST = 8          # the console input queue takes a burst of this size reliably (qemu_shell_input_queue_test)


def main():
    elf = sys.argv[1]
    total = int(sys.argv[2]) if len(sys.argv) > 2 else 9000   # the log holds 7599 blocks
    sd = os.path.join(tempfile.mkdtemp(prefix="sustain_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-6:]))
        ok &= bool(cond)

    try:
        cmd("", b"zz", 3)
        last = {}
        written = 0
        oks = 0
        errors = 0
        t0 = time.time()
        while written < total and time.time() - t0 < 2400:
            mark = len(st["buf"])
            lines = []
            for _ in range(BURST):
                i = written % FILES
                v = f"w{written}"
                lines.append(f"write /s{i} {v}")
                last[i] = v
                written += 1
            q.stdin.write(("\r".join(lines) + "\r").encode())
            q.stdin.flush()
            # wait until every write of the burst answered
            end = time.time() + 300
            while time.time() < end:
                r, _, _ = select.select([q.stdout], [], [], 0.5)   # read only: typing would interleave
                if r:
                    ch = q.stdout.read1(65536)
                    st["buf"] += ch
                    ev._live_write(st, ch)   # GUESTLOG_LIVE: keep the console for post-mortems
                seg = st["buf"][mark:]
                if answers(seg) >= BURST:
                    break
            seg = st["buf"][mark:]
            if answers(seg) < BURST:
                print(f"  burst at {written} answered {answers(seg)} of {BURST}; console since it:\n    "
                      + "\n    ".join(seg.decode(errors="replace").splitlines()[-30:]), flush=True)
            oks += seg.count(b"ok\r\n")
            errors += len(re.findall(rb"(?<=\n)error", seg))
            if errors:
                break
            if written % (BURST * 50) == 0:
                d = cmd("diagnose", b"; bursts", 30)
                m = re.search(r"DharaFS: log (\w+)\.\.(\w+) of (\w+)", d)
                print(f"  {written} writes, {round(time.time() - t0)} s, log {m.group(2) if m else '?'} of {m.group(3) if m else '?'}", flush=True)
        check(errors == 0 and oks >= written, f"every write answered ok ({oks} ok, {errors} errors, {written} sent)",
              st["buf"][-600:].decode(errors="replace"))
        bad = 0
        for i, v in last.items():
            if v not in cmd(f"cat /s{i}", v.encode(), 30):
                bad += 1
        check(bad == 0, f"files read back their last value ({len(last) - bad}/{len(last)})")
        d = cmd("diagnose", b"; bursts", 30)
        m = re.search(r"DharaFS: log (\w+)\.\.(\w+) of (\w+)", d)
        ext = re.search(r"pass extensions (\d+)", d)
        check(m is not None and int(m.group(2), 16) < int(m.group(3), 16),
              f"log not at its maximum ({m.group(2) if m else '?'} of {m.group(3) if m else '?'})", d)
        check(ext is not None and int(ext.group(1)) > 0, f"compaction extended passes while writes continued ({ext.group(1) if ext else '?'})", d)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
