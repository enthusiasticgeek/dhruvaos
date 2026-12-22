#!/usr/bin/env python3
"""QEMU test: `protodemo` -- the custom-protocol template (2026-12-21,
kernel/app/protodemo.vani; tutorial "Your own commands and protocols").

The guest runs `protodemo 7000`; the test connects over usb-net and checks
every command of the line protocol: PING, UPTIME, ECHO, an unknown command,
lower case, a CRLF line, and QUIT closing the connection. Then the console
is back and reports the command count.

Usage: python3 test/qemu_protodemo_test.py build/dhruva.elf
"""
import os
import socket
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (cmd helper)

PORT = 22262     # host side, unique among the suite's tests -> guest 7000


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="protodemo_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label + (f"  ({extra})" if extra and not cond else ""), flush=True)
        ok &= bool(cond)

    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:7000"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
        buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
        st = {"buf": buf}
        cmd = ev.make_cmd(q, st)
        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", b"dhcp", 10):
            time.sleep(2)
        out = cmd("protodemo 7000", b"QUIT)", 20)
        check("listening on port 7000" in out, "protodemo listens", out[-200:])
        time.sleep(0.5)
        s = socket.create_connection(("127.0.0.1", PORT), timeout=30)
        f = s.makefile("rwb", buffering=0)

        def ask(line):
            f.write(line)
            return f.readline().decode(errors="replace").rstrip("\n")

        check(ask(b"PING\n") == "PONG", "PING -> PONG")
        r = ask(b"UPTIME\n")
        check(r.startswith("UPTIME ") and r.split()[1].isdigit(), "UPTIME -> seconds", r)
        check(ask(b"ECHO hello board\n") == "ECHO hello board", "ECHO <text> -> the text")
        check(ask(b"ping\r\n") == "PONG", "lower case and CRLF accepted")
        check(ask(b"FROB\n") == "ERR unknown command", "unknown command -> ERR")
        check(ask(b"QUIT\n") == "BYE", "QUIT -> BYE")
        s.settimeout(10)
        try:
            rest = s.recv(16)
        except OSError:
            rest = b"?"
        check(rest == b"", "the board closes the connection after QUIT", repr(rest))
        s.close()
        out = cmd("", b"command(s)", 20) + cmd("echo back", b"back", 10)
        check("client gone after 6 command(s)" in out, "console reports 6 commands", out[-200:])
        check("back" in out, "console usable again")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
