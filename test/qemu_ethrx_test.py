#!/usr/bin/env python3
"""QEMU test: the wired USB NIC's interrupt-driven receive queue, 2026-12-25.

The wired port (QEMU's usb-net, CDC-ECM) used to be read only by whoever
polled next -- sshd while running, otherwise task_e's pass (up to 10 s).
Now a bulk-IN transfer is always pending on DWC2 channel 4; the USB
interrupt moves each frame into a ring and wakes the network RX task.

With sshd OFF, ARP requests are injected on a raw segment (QEMU hub) and
the board's replies timed:
  - the queue runs (`ethrx`), replies in well under 100 ms, every time
  - still fast later; the counters move
  (`ethrx off` and `usbpowercycle` stop the ring with CHDIS, which QEMU
  10's DWC2 model does not honour for a NAK-retrying bulk IN -- checked on
  the board instead)
  - the counters move; no ring-full drops, no errors, no oversize drops

Usage: python3 test/qemu_ethrx_test.py build/dhruva.elf
"""
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402
import qemu_mdns_test as mt  # noqa: E402

GUEST_PORT, HOST_PORT = 21574, 21575
HM = bytes.fromhex("020000000099")
FAST_MS = 100


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-8:]))
        ok &= bool(cond)

    mt.GUEST_PORT, mt.HOST_PORT = GUEST_PORT, HOST_PORT
    seg = mt.Seg()
    tmp = tempfile.mkdtemp(prefix="ethrx_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0", "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", "user,id=u0", "-netdev", "hubport,id=b1,hubid=0,netdev=u0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}",
                          "-netdev", "hubport,id=b2,hubid=0,netdev=d0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()

    def arp_ms(board_ip, wait=12):
        req = (b"\xff" * 6 + HM + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1)
               + HM + socket.inet_aton("10.0.2.99") + b"\0" * 6 + socket.inet_aton(board_ip))
        mk = seg.mark()
        t0 = time.time()
        seg.send(req)
        while time.time() - t0 < wait:
            for f in seg.since(mk):
                if len(f) >= 42 and f[12:14] == b"\x08\x06" and f[20:22] == b"\x00\x02" and f[28:32] == socket.inet_aton(board_ip):
                    return (time.time() - t0) * 1000
            time.sleep(0.002)
        return None

    def ethrx(arg=""):
        return g.cmd(("ethrx " + arg).strip(), "ethrx:", 10)

    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        ip = None
        for _ in range(40):
            m = re.search(r"BOUND ip=(\d+\.\d+\.\d+\.\d+)", g.cmd("ifconfig", "ip=", 8))
            if m:
                ip = m.group(1)
                break
            time.sleep(1)
        check(ip is not None, f"DHCP over the wired port ({ip})")
        ip = ip or "10.0.2.15"
        out = g.cmd("sshd", "sshd", 10)
        check("running" not in out or "not running" in out, "sshd is not running (nothing else reads the wired port)", out)
        time.sleep(12)                                    # past task_e's boot-time passes
        out = ethrx()
        check("interrupt-driven receive queue running" in out, "`ethrx`: the queue runs", out)
        t = [arp_ms(ip) for _ in range(8)]
        check(all(x is not None and x < FAST_MS for x in t), f"ARP answered at once, sshd off ({['%.1f' % x if x else None for x in t]} ms)")

        # `ethrx off` / `usbpowercycle` stop the ring with CHDIS. QEMU 10's DWC2
        # model does not cancel a NAK-retrying bulk IN on CHDIS (it keeps
        # re-issuing it from a timer: the "stopped" channel goes on taking
        # frames, and a re-init that disables the port makes QEMU assert),
        # so those two are checked on the real board, not here.
        print("[INFO] ethrx off / usbpowercycle: board only (QEMU's DWC2 model ignores CHDIS on a NAKing bulk IN)")
        time.sleep(3)
        t3 = [arp_ms(ip) for _ in range(8)]
        check(all(x is not None and x < FAST_MS for x in t3), f"still fast a few seconds later ({['%.1f' % x if x else None for x in t3]} ms)")
        out = ethrx()
        m = re.search(r"transfers (\d+), ring-full drops (\d+), errors (\d+), oversize dropped (\d+)", out)
        check(m is not None and int(m.group(1)) >= 16 and m.group(2) == "0" and m.group(3) == "0" and m.group(4) == "0",
              "counters: transfers counted, no ring-full drops, errors or oversize drops", out)
    finally:
        seg.run = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
