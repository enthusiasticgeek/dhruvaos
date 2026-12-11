#!/usr/bin/env python3
"""Heap soak: repeated commands, logins and SSH sessions must not grow the
heap (2026-12-04, long-uptime audit).

DhruvaOS's heap is a never-freed bump allocator: every buffer is meant to be
allocated once (at boot or on first use). Any allocation that happens again
per command, per login or per connection is a leak that runs the board out
of memory after weeks or months. This test warms every exercised path up
once (one-time lazy allocations are allowed), records `heap`, repeats the
whole workload ROUNDS times and requires the allocation count and the bytes
used to be unchanged.

Usage: python3 test/qemu_heap_soak_test.py build/dhruva.elf
"""
import base64
import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402

PORT = 22223
ROUNDS = 3   # a per-round allocation shows up as a changed count after any number of rounds; each round is 2 SSH logins (slow under a parallel suite)
PW = "Soakpass123"


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="heapsoak_")
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    key = os.path.join(tmp, "root")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    pub_hex = base64.b64decode(open(key + ".pub").read().split()[1])[-32:].hex()
    askpass = os.path.join(tmp, "askpass.sh")
    with open(askpass, "w") as f:
        f.write("#!/bin/sh\necho '%s'\n" % PW)
    os.chmod(askpass, 0o700)

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:22"]
                         + (["-object", f"filter-dump,id=fd0,netdev=n0,file={os.environ['SOAK_PCAP']}"] if os.environ.get("SOAK_PCAP") else []),
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    state = {"buf": buf, "run": True}
    lock = threading.Lock()

    # SOAK_GUESTLOG: the guest console is streamed there as it arrives, so
    # a run killed by a timeout (a hang) still leaves it
    live = open(os.environ["SOAK_GUESTLOG"] + ".live", "wb") if os.environ.get("SOAK_GUESTLOG") else None

    def reader():
        while state["run"]:
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    return
                with lock:
                    state["buf"] += ch
                if live:
                    live.write(ch)
                    live.flush()
    threading.Thread(target=reader, daemon=True).start()

    def cmd(line, until, sec=30):
        with lock:
            mark = len(state["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = time.time() + sec
        while time.time() < end:
            with lock:
                if until.encode() in state["buf"][mark:]:
                    break
            time.sleep(0.1)
        time.sleep(0.3)
        with lock:
            return state["buf"][mark:].decode(errors="replace")

    def ssh(*args, stdin=None, extra=()):
        env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
        c = ["ssh", "-p", str(PORT), "-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "ConnectTimeout=120", "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1",
             *extra, "root@127.0.0.1", *args]
        r = subprocess.run(c, input=stdin, capture_output=True, text=True, timeout=300, env=env,
                           stdin=None if stdin is not None else subprocess.DEVNULL)
        return r.returncode, r.stdout + ("\n---stderr---\n" + r.stderr[-600:] if r.returncode != 0 else "")

    # 2026-12-07: per-subsystem arenas (core/arena.vani): name -> (used, budget, refused)
    def arenas():
        out = cmd("heap", "gets on an empty pool", 20)
        a = {m.group(1): (int(m.group(2)), int(m.group(3)), int(m.group(4)))
             for m in re.finditer(r"    (\w+): used (\d+) of (\d+) bytes, allocations \d+, refused \(budget spent\) (\d+)", out)}
        m = re.search(r"pool puts refused \(stray or double free\): (\d+)", out)
        return a, (int(m.group(1)) if m else None)

    def heap():
        out = cmd("heap", "allocations:", 20)
        m = re.search(r"used=(\d+).*?allocations: (\d+)", out, re.S)
        return (int(m.group(1)), int(m.group(2))) if m else (None, None)

    def workload():
        for line, until in [("id", "task="), ("who", "tty1"), ("users", "root=0"), ("fw status", "\n"),
                            ("seclog", "lost to ring overflow"), ("kernelslot status", "kernelslot"),
                            ("sshd status", "sessions this boot"), ("budget", "\n"), ("ls", "\n"),
                            ("write /soak.txt hello", "\n"), ("cat /soak.txt", "hello"), ("rm /soak.txt", "\n"),
                            ("logout", "logged out"), (f"login root {PW}", "login ok"),
                            ("login root wrongpass1", "incorrect"), (f"login root {PW}", "login ok"),
                            ("ping 10.0.2.2", "reply from")]:   # 2026-12-06: was "dhruva#", which the console never prints -- every round waited the full 60 s
            t0 = time.time()
            out = cmd(line, until, 60)
            if until not in out:
                print(f"    step `{line}` never printed {until!r} (waited {time.time() - t0:.0f} s)", flush=True)
        rc, so = ssh("id")
        rc2, so2 = ssh(stdin="who\nid\nlogout\n", extra=("-tt",))
        good = rc == 0 and "uid=0" in so and "uid=0" in so2
        if not good:
            print(f"    round failed: ssh id rc={rc} out={so.strip()[-500:]!r}; pty rc={rc2} out={so2.strip()[-120:]!r}")
            print("    tasks now:\n      " + "\n      ".join(cmd("tasks", "mutex 3", 20).splitlines()[-30:]))
            print("    netstat:\n      " + "\n      ".join(cmd("netstat", "TCP connections", 20).splitlines()[-12:]))
            print("    sched: " + cmd("sched", "timeout inserts", 20).strip().splitlines()[-1])
            if os.environ.get("SOAK_GUESTLOG"):
                with lock:
                    open(os.environ["SOAK_GUESTLOG"], "wb").write(state["buf"])
            with lock:
                tail = state["buf"][-2500:].decode(errors="replace")
            print("    guest log tail:\n      " + "\n      ".join(l for l in tail.splitlines()[-25:] if l.strip()))
        return good

    try:
        cmd("", "zz", 3)
        cmd(f"passwd root {PW}", "ok", 120)
        cmd(f"sshkey add 0 {pub_hex}", "ok", 30)
        cmd("sshd start", "sessions this boot", 20)
        # warm-up: first use of each path may allocate once
        check(workload() and workload(), "warm-up rounds ran (console + SSH key+password)")
        # task_e confirms the boot after 90 s of multitasking and writes the
        # slot-state record then (its SD buffers are allocated once: 2 x 512
        # + 92 bytes). Take the baseline after it -- with the old 60 s waits
        # per round it happened inside the warm-up by luck.
        end = time.time() + 180
        while time.time() < end:
            with lock:
                if b"boot confirmed good" in state["buf"]:
                    break
            time.sleep(1)
        time.sleep(3)
        u0, a0 = heap()
        check(u0 is not None, f"heap readable: used={u0} allocations={a0}")
        ar0, _ = arenas()
        good = True
        for i in range(ROUNDS):
            good &= workload()
        check(good, f"{ROUNDS} more rounds ran")
        # stall diagnosis (2026-12-06: a ~6.5 s stall around 2 min of uptime
        # delays a SYN on old and new kernels alike)
        print("    latency:\n      " + "\n      ".join(cmd("latency show", "<1ms", 20).splitlines()[1:8]))
        print("    mutexes:\n      " + "\n      ".join(l for l in cmd("tasks", "mutex 3", 20).splitlines() if l.startswith("mutex") or l.startswith("lock order") or l.startswith("long hold") or l.startswith("picker")))
        u1, a1 = heap()
        check(a1 == a0, f"no new allocations over {ROUNDS} rounds ({a0} -> {a1})")
        check(u1 == u0, f"heap bytes unchanged ({u0} -> {u1})")
        ar1, bad_puts = arenas()
        with lock:
            boot_ok = b"ARENA: budgets reserved, pool get/put, double and stray free refused, over-budget refused (PASS)" in state["buf"]
        check(boot_ok, "arena + pool boot self-test passed")
        check(set(ar1) == {"net", "usb", "ble", "fs", "app"} and all(b > 0 for _, b, _ in ar1.values()),
              f"five arenas with budgets: {ar1}")
        check(ar1.get("net", (0,))[0] > 0, f"network endpoint queues come from the net arena (used {ar1.get('net', (0,))[0]})")
        check(ar1 == ar0, f"arena use unchanged over {ROUNDS} rounds, nothing refused ({ar0} -> {ar1})")
        check(all(r == 0 for _, _, r in ar1.values()) and bad_puts == 0, f"no arena refusals, no refused pool puts ({bad_puts})")
    finally:
        state["run"] = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
