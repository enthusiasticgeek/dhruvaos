#!/usr/bin/env python3
"""QEMU test: tasks talking to each other (core/msgq.vani), the tutorial's
example applications (app/examples.vani) and /config/startup (2026-12-22).

  1. `ipc selftest` twice: a producer task -> the shell over a message queue
     (200 messages in order, latency), the "done" event flag, a queue that
     another task may not receive from, full / oversize refusals, a timeout
     that ends on time
  2. `app start templog 1`: sampler + logger tasks; after a few seconds the
     log /logs/templog-0001.log has numbered CSV lines; `app` shows nothing
     dropped or missed; starting it twice is refused
  3. `app start jitter`: a 100 Hz task; its worst lateness is reported
  4. `app bootcount` counts 1, 2 ...; /config/startup runs `app bootcount`
     at the next boot (same card): 3; a start-up file others can write is
     ignored
Usage: python3 test/qemu_tasks_test.py build/dhruva.elf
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


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="tasks_")
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    st = {"q": None, "buf": b""}
    lock = threading.Lock()

    def boot():
        q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                              "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        with lock:
            st["q"], st["buf"] = q, b""

        def reader():
            while True:
                r, _, _ = select.select([q.stdout], [], [], 0.2)
                if r:
                    ch = q.stdout.read1(4096)
                    if not ch:
                        return
                    with lock:
                        st["buf"] += ch
        threading.Thread(target=reader, daemon=True).start()

    def since(m):
        with lock:
            return st["buf"][m:].decode(errors="replace")

    def mark():
        with lock:
            return len(st["buf"])

    def wait_for(m, needle, sec):
        end = time.time() + sec
        while time.time() < end:
            if needle in since(m):
                return True
            time.sleep(0.2)
        return False

    def cmd(line, until, sec=30):
        m = mark()
        st["q"].stdin.write((line + "\r").encode())
        st["q"].stdin.flush()
        wait_for(m, until, sec)
        time.sleep(0.3)
        return since(m)

    def stop():
        if st["q"]:
            st["q"].kill()
            st["q"].wait()

    try:
        boot()
        check(wait_for(0, "recovery scan complete", 180), "guest up, file system ready")
        for k in (1, 2):
            out = cmd("ipc selftest", "ipc selftest: all passed", 60) + cmd("", "zz", 1)
            check("ipc selftest: all passed" in out and "FAIL" not in out, f"ipc selftest run {k}: queue order, event flag, owner, full, timeout", out)
            m = re.search(r"latency avg (\d+) us, worst (\d+) us", out)
            if m:
                print(f"  queue latency: avg {m.group(1)} us, worst {m.group(2)} us")
        out = cmd("ipc", "queue", 10)
        check("queue 0: 0/8 x 8 B" in out and "event group 0" in out, "`ipc` lists the self-test's queue and event group", out)

        out = cmd("app start templog 1", "app:", 15)
        check("templog started" in out, "templog: sampler + logger tasks started", out)
        out = cmd("app start templog 1", "app:", 15)
        check("already running" in out, "templog: a second start is refused", out)
        time.sleep(6)
        out = cmd("app", "app jitter", 10)
        m = re.search(r"sent (\d+), logged (\d+), dropped (\d+), missed (\d+)", out)
        check(bool(m) and int(m.group(2)) >= 4 and m.group(3) == "0" and m.group(4) == "0", f"templog: readings logged, none dropped or missed ({m.groups() if m else out})", out)
        out = cmd("cat /logs/templog-0001.log", "\n0,", 10) + cmd("", "zz", 1)
        lines = re.findall(r"^(\d+),(\d+),([0-9.?]+)", out, re.M)
        check(len(lines) >= 4 and [int(l[0]) for l in lines[:4]] == [0, 1, 2, 3], f"templog: /logs/templog-0001.log has numbered CSV lines ({len(lines)})", out)

        out = cmd("app start jitter", "app:", 15)
        check("jitter started" in out, "jitter: 100 Hz task + supervisor started", out)
        time.sleep(4)
        out = cmd("app", "app jitter", 10) + cmd("", "zz", 1)
        m = re.search(r"app jitter: (\d+) periods, late avg (\d+) us, worst (\d+) us", out)
        check(bool(m) and int(m.group(1)) >= 200, f"jitter: periods counted ({m.groups() if m else out})", out)
        if m:
            print(f"  100 Hz loop lateness under QEMU: avg {m.group(2)} us, worst {m.group(3)} us")

        # pipeline (3 tasks, 2 queues) and workers (2 clients, 1 server, reply queues)
        out = cmd("app start pipeline", "app:", 15)
        check("pipeline started" in out, "pipeline: sensor, filter, reporter started", out)
        out = cmd("app start workers", "app:", 15)
        check("workers started" in out, "workers: server + 2 clients started", out)
        time.sleep(8)
        out = cmd("app", "app workers", 10) + cmd("", "zz", 1)
        m = re.search(r"reporter got (\d+) \(gaps (\d+)\), latency avg (\d+) us worst (\d+) us", out)
        check(bool(m) and int(m.group(1)) >= 40 and m.group(2) == "0", f"pipeline: averages arrive in order, no gaps ({m.groups() if m else out})", out)
        if m:
            print(f"  pipeline latency (sensor -> reporter, through 2 queues): avg {m.group(3)} us, worst {m.group(4)} us")
        m = re.search(r"client 0: (\d+), client 1: (\d+)\), served (\d+), answers right (\d+) wrong (\d+), timeouts (\d+)", out)
        check(bool(m) and int(m.group(1)) > 20 and int(m.group(2)) > 20 and m.group(5) == "0" and m.group(6) == "0",
              f"workers: both clients served, every answer right, no timeouts ({m.groups() if m else out})", out)
        # DHDL: the new subsystems, live queries, settable policy values
        out = cmd("dhdl list", "update", 10) + cmd("", "zz", 1)
        check(all(n in out for n in ("net", "ipc", "audio", "power", "update")) and "net  (settable" in out and "audio  (settable" in out,
              "dhdl list: net/ipc/audio/power/update registered, settable ones marked", out)
        out = cmd("dhdl query net", "net:", 10) + cmd("", "zz", 1)
        check("prefer=wifi" in out and "traffic=" in out and "internet=" in out, "dhdl query net: live network state (no network device in this test)", out)
        out = cmd("dhdl query ipc", "queue", 10)
        check("queue 0:" in out, "dhdl query ipc: the queues", out)
        out = cmd("dhdl set audio 55", "\n", 10) + cmd("dhdl query audio", "volume=", 10) + cmd("", "zz", 1)
        check("volume=55" in out, "dhdl set audio 55 -> volume 55", out)
        out = cmd("dhdl set net 1", "preference", 15) + cmd("dhdl query net", "prefer=", 10) + cmd("", "zz", 1)
        check("prefer=wired" in out, "dhdl set net 1 -> wired preferred (stored)", out)
        out = cmd("dhdl set net 0", "preference", 15)
        out = cmd("dhdl set update 700", "\n", 10) + cmd("dhdl query update", "trial_window_s=", 10) + cmd("", "zz", 1)
        check("trial_window_s=600" in out or "trial_window_s=100" in out, "dhdl set update 700 refused (max 600)", out)
        out = cmd("dhdl query power", "soc_temp", 10)
        check("cpu_mhz=" in out and "soc_temp=" in out, "dhdl query power", out)
        out = cmd("app bootcount", "app:", 15)
        check("bootcount 1 " in out, "bootcount: 1", out)
        out = cmd("app bootcount", "app:", 15)
        check("bootcount 2 " in out, "bootcount: 2", out)
        out = cmd("write /config/startup app bootcount", "ok", 15)
        out = cmd("shutdown", "SAFE TO POWER OFF", 30)
        stop()

        boot()
        check(wait_for(0, "startup: app bootcount", 240), "next boot: /config/startup runs", since(0)[-800:])
        check(wait_for(0, "bootcount 3 ", 30), "the start-up command ran (bootcount 3)", since(0)[-600:])
        out = cmd("chmod /config/startup 438", "\n", 10)
        out = cmd("shutdown", "SAFE TO POWER OFF", 30)
        stop()
        boot()
        # after a clean shutdown the boot is Tier 1 (no recovery scan line)
        check(wait_for(0, "boot: kernel ready", 180), "third boot up")
        check(wait_for(0, "startup: /config/startup ignored", 30) and "bootcount 4" not in since(0),
              "a start-up file others can write is ignored", since(0)[-600:])
        out = cmd("tasks", "mutex 3", 20)
        check("lock assert" not in out, "no SD transfer without the DharaFS mutex", out[-300:])
    finally:
        stop()
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
