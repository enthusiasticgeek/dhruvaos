#!/usr/bin/env python3
"""QEMU test: shared data between tasks under stress (2026-12-22).

`app start bank` (kernel/app/examples.vani): four worker tasks (priorities
1, 2, 2, 3) move money between 8 shared accounts as fast as they can, each
transfer inside a priority-ceiling critical section, with nested sections
taken in OPPOSITE orders by different workers (the classic deadlock recipe
with ordinary locks). An auditor task receives a numbered receipt for every
transfer over one message queue and checks the total every 200 ms and every
worker's progress every second.

Boot 1 (protected), after STRESS_S seconds (default 40):
  - thousands of transfers, every worker progressing in every 1 s window
    (no deadlock, no starvation)
  - every audit finds the total 8000 (no lost update)
  - receipts: none missing, none duplicated; back-pressure retried, not lost
  - `ipc`: each worker's critical sections counted, the longest under 20 ms
    (bounded blocking), no wait attempted inside one
  - the console stays responsive throughout (latency of `echo`)
Boot 2: `app start bank racy` -- the same workers WITHOUT the sections; the
auditor must catch the total drifting (the lost updates the sections
prevent). This proves the test can see the bug it guards against.
Both boots: no fault in the guest log.

Usage: python3 test/qemu_shared_stress_test.py build/dhruva.elf
"""
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402
from qemu_netfuzz_test import FAULTS  # noqa: E402

STRESS_S = int(os.environ.get("STRESS_S", "40"))


class Guest:
    def __init__(self, elf, sd):
        self.q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                                   "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.buf = b""
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            r, _, _ = select.select([self.q.stdout], [], [], 0.2)
            if r:
                ch = self.q.stdout.read1(4096)
                if not ch:
                    return
                with self.lock:
                    self.buf += ch

    def mark(self):
        with self.lock:
            return len(self.buf)

    def since(self, m):
        with self.lock:
            return self.buf[m:].decode(errors="replace").replace("\r", "")

    def wait(self, m, until, sec):
        end = time.time() + sec
        while time.time() < end:
            if until in self.since(m):
                return True
            time.sleep(0.1)
        return False

    def cmd(self, line, until, sec=30):
        m = self.mark()
        self.q.stdin.write((line + "\r").encode())
        self.q.stdin.flush()
        self.wait(m, until, sec)
        time.sleep(0.3)
        return self.since(m)

    def stop(self):
        self.q.kill()
        self.q.wait()


STATUS = re.compile(r"app bank: (RACY \(no sections\); )?transfers (\d+)/(\d+)/(\d+)/(\d+) \(total (\d+), refused for funds (\d+)\), "
                    r"audits (\d+) wrong total (\d+)(?: \(last (\d+) of 8000\))?, receipts (\d+) missing (\d+) duplicate (\d+) "
                    r"back-pressure (\d+), liveness windows (\d+) stalled (\d+), longest gap between transfers (\d+) ms")


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="bank_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = Guest(elf, sd)
    try:
        check(g.wait(0, "recovery scan complete", 180), "boot 1: guest up")
        out = g.cmd("app start bank", "app: bank", 20)
        check("bank started -- auditor task" in out, "boot 1: auditor + 4 workers started", out)
        # the console must stay responsive during the stress
        worst_echo = 0.0
        t_end = time.time() + STRESS_S
        k = 0
        while time.time() < t_end:
            t0 = time.time()
            o = g.cmd(f"echo ping{k}", f"ping{k}\n", 10)
            worst_echo = max(worst_echo, time.time() - t0 - 0.3)
            k += 1
            time.sleep(2)
        check(worst_echo < 2.0, f"boot 1: the console answered throughout the stress (slowest echo {worst_echo:.2f} s)")
        out = g.cmd("app", "app bank:", 15)
        m = STATUS.search(out)
        check(m is not None, "boot 1: `app` reports the bank", out[-800:])
        if m:
            per = [int(m.group(i)) for i in range(2, 6)]
            total, refused, audits, bad = int(m.group(6)), int(m.group(7)), int(m.group(8)), int(m.group(9))
            rcpt, missing, dup, bp, wins, stalled, gap = (int(m.group(i)) for i in range(11, 18))
            print(f"    transfers per worker {per}, total {total}, audits {audits}, receipts {rcpt}, back-pressure {bp}, windows {wins}, longest gap {gap} ms")
            check(min(per) >= 200 and total >= 2000, f"boot 1: every worker made thousands of transfers ({per})")
            check(audits >= STRESS_S * 3 and bad == 0, f"boot 1: {audits} audits, the total was 8000 every time (no lost update)", out[-500:])
            check(missing == 0 and dup == 0 and rcpt >= total - 16 - 4, f"boot 1: {rcpt} receipts for {total} transfers, none missing or duplicated", out[-500:])
            check(wins >= STRESS_S - 5 and stalled == 0, f"boot 1: {wins} one-second windows, every worker progressed in each (no deadlock, no starvation)", out[-500:])
            check(gap < 1000, f"boot 1: no worker waited 1 s or more between transfers (longest {gap} ms)")
        out = g.cmd("ipc", "queue", 15) + g.cmd("", "zz", 1)
        sects = re.findall(r"task (\d+) critical sections: (\d+), longest (\d+) us, waits attempted inside / unmatched exits (\d+)", out)
        check(len(sects) >= 5 and all(int(n) > 0 for _, n, _, _ in sects), f"boot 1: `ipc` lists the critical sections of the 5 bank tasks ({len(sects)} tasks)", out[-900:])
        check(sects and all(v == "0" for _, _, _, v in sects), "boot 1: no task waited inside a critical section", out[-900:])
        # a section's hold time includes preemption by tasks ABOVE the ceiling
        # (correct under IPCP: they share nothing with the bank) and QEMU's own
        # timing noise -- 1.2..4.3 ms seen for a 50 us body; the bound is what
        # a sharer can be blocked, and it must stay bounded, not tiny
        check(sects and max(int(us) for _, _, us, _ in sects) < 20000, f"boot 1: longest critical section {max(int(us) for _, _, us, _ in sects) if sects else '?'} us (< 20 ms: bounded blocking)", out[-900:])
        f = [x for x in FAULTS if x in g.since(0)]
        check(not f, f"boot 1: no fault in the guest log ({', '.join(f) if f else 'none'})", g.since(0)[-1500:] if f else "")
    finally:
        g.stop()

    g = Guest(elf, sd)
    try:
        check(g.wait(0, "recovery scan complete", 180), "boot 2: guest up")
        out = g.cmd("app start bank racy", "app: bank", 20)
        check("WITHOUT critical sections" in out, "boot 2: the racy demonstration started", out)
        bad = 0
        out = ""
        for _ in range(12):
            time.sleep(5)
            out = g.cmd("app", "app bank:", 15)
            m = STATUS.search(out)
            if m and int(m.group(9)) > 0:
                bad = int(m.group(9))
                break
        check(bad > 0, f"boot 2: without the sections the auditor catches the total drifting ({bad} wrong audits)", out[-500:])
        f = [x for x in FAULTS if x in g.since(0)]
        check(not f, f"boot 2: no fault in the guest log ({', '.join(f) if f else 'none'})", g.since(0)[-1500:] if f else "")
    finally:
        g.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    print("shared stress:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
