#!/usr/bin/env python3
"""QEMU test: the BLE host stack end to end over the virtual controller.

`ble loop` (kernel/bt/host/bth_loop.vani) makes the kernel central and
peripheral at once over a software controller below HCI, then checks GAP
(advertising, scan, connect, disconnect), L2CAP fragmentation, ATT/GATT
client and server (MTU, discovery incl. 128-bit UUIDs, reads, writes,
errors, notifications, indications), the Nordic UART Service echo, and SMP
legacy pairing (Just Works, Passkey with MITM, wrong passkey, bonding and
re-encryption). Every check prints PASS/FAIL; all must pass. The second
run (`ble loop small`) makes the controller report 27-byte ACL buffers and
2 credits, like the real BT 4.0 dongle, so every PDU above 23 bytes is
fragmented and reassembled and sends wait for controller credits.

Usage: python3 test/qemu_ble_loop_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)

MIN_CHECKS = 46


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="bleloop_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    ok = True
    try:
        for run, line in ((1, "ble loop"), (2, "ble loop small")):
            out = cmd(line, b" failed)", 300)
            lines = [l.strip() for l in out.splitlines() if l.strip().startswith("ble loop:")]
            checks = [l for l in lines if l.endswith(": PASS") or l.endswith(": FAIL")]
            fails = [l for l in checks if l.endswith(": FAIL")]
            res = [l for l in lines if "RESULT" in l]
            print(f"run {run}: {len(checks)} checks, {len(fails)} failed; {res[-1] if res else 'no RESULT line'}")
            for l in fails:
                print("   ", l)
            if (not res) or ("RESULT PASS" not in res[-1]) or fails or len(checks) < MIN_CHECKS:
                ok = False
                if not res:
                    print(out[-3000:])
        host = cmd("ble host", b"acl_tx=", 20) + cmd("", b"\x00never", 2)
        m = re.search(r"bad=(\d+) acl_rx_drop=(\d+)", host)
        print("host:", " ".join(l.strip() for l in host.splitlines() if l.startswith("bth:"))[:300])
        if not m or m.group(1) != "0" or m.group(2) != "0":
            ok = False
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
