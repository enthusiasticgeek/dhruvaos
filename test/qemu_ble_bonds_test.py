#!/usr/bin/env python3
"""QEMU test: BLE bonds survive a reboot (kernel/bt/host/bth_bonds.vani).

1. without a device key, saving bonds is refused (secrets are never stored
   under the public legacy key)
2. with QEMU's stand-in device key: `ble bonds persist on`, `ble loop`
   (pairs many times; its last successful pairing leaves one bond) ->
   the bond is saved (deferred, by bth_pump), save status 0
3. reboot on the same card, same device key: `ble bonds load` restores it
4. our IRK (privacy: bonded peers resolve our private addresses with it)
   is restored with the bonds
5. `ble bonds forget` + `ble bonds save` clears the card: load finds none

Usage: python3 test/qemu_ble_bonds_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)
import devkey_provision as dp  # noqa: E402


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="blebond_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    secret = dp.save_secret(tempfile.mkdtemp(prefix="blebdk_"), False)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    def make_qsend(cmd):
        def qsend(c, pattern, timeout):
            o = cmd(c, b"\x00never", 1)
            t_end = time.time() + timeout
            while not re.search(pattern, o) and time.time() < t_end:
                o += cmd("", b"\x00never", 1)
            return o
        return qsend

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        # without a device key no secret may reach the card. Since 2026-12-14
        # empty bond slots are deleted rather than stored as 0-byte encrypted
        # entries, so saving an empty table succeeds and stores nothing.
        out = cmd("ble bonds save", b"ble bonds:", 60) + cmd("", b"\x00never", 3)
        lst = cmd("critconfig list", b"\x00never", 5)
        check("ble_" not in lst.replace("ble_persist", ""), "no bond secret stored without a device key")
        check(dp.provision(make_qsend(cmd), secret) == 0, "QEMU stand-in device key provisioned")
        cmd("ble bonds persist on", b"persist on", 20)
        out = cmd("ble loop", b" failed)", 300)
        check("RESULT PASS" in out, "ble loop passes with persistence on")
        out = cmd("ble bonds", b"last save status", 20) + cmd("", b"\x00never", 2)
        m = re.search(r"ble bonds: (\d+) peer key\(s\), persist on, saves (\d+), last save status (-?\d+)", out)
        check(m is not None and m.group(1) == "1" and int(m.group(2)) >= 1 and m.group(3) == "0",
              f"one bond, saved by the deferred save ({m.group(0) if m else out.strip()[-160:]})")
        # 2026-12-24 (real board): bond saves did critical-config SD I/O
        # without the DharaFS mutex (5064 transfers, 51 controller resets)
        out = cmd("tasks", b"storage:", 30)
        check("without the DharaFS mutex" not in out, "every SD transfer so far held the DharaFS mutex (tasks lock assert)")
        cmd("shutdown", b"SAFE TO POWER OFF", 60)
    finally:
        q.kill()
        q.wait()

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        check(dp.provision(make_qsend(cmd), secret) == 0, "same device key after reboot")
        out = cmd("ble bonds load", b"last save status", 60) + cmd("", b"\x00never", 2)
        check("ble bonds: loaded 1" in out, "the bond is back after a reboot")
        check("own IRK restored" in out, "our IRK (privacy) is back after a reboot")
        out = cmd("ble bonds forget", b"last save status", 20)
        out = cmd("ble bonds save", b"last save status", 60)
        out = cmd("ble bonds load", b"last save status", 60) + cmd("", b"\x00never", 2)
        check("ble bonds: loaded 0" in out, "forget + save clears the card")
        lst = cmd("critconfig list", b"\x00never", 5)
        check(not re.search(r"ble_(pk|ok|cc)\d", lst), "forget + save frees the bond slots (no empty entries left)")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
