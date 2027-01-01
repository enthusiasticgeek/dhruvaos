#!/usr/bin/env python3
"""QEMU test: classic Bluetooth + A2DP end to end through the virtual
controller (2026-12-13). `bt loop` runs both sides on one host: inquiry with
EIR name, connect + Secure Simple Pairing + encryption, L2CAP refusal of an
unknown PSM, SDP (sink record only), AVDTP setup from our source to our sink
(agreed SBC configuration), 300 media packets (every frame decoded, none
lost, byte digest equal, 1000 Hz tone recovered), SUSPEND, CLOSE, disconnect.
`bt` (status) must answer afterwards, and the usage line for a bad word.

Usage: python3 test/qemu_bt_a2dp_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="bta2dp_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        out = cmd("bt loop", b" failed)", 900)   # console lines end in \r\n
        print(out.strip())
        m = re.search(r"bt loop: RESULT (PASS|FAIL) \((\d+) passed, (\d+) failed\)", out)
        check(m is not None and m.group(1) == "PASS" and int(m.group(2)) >= 16, "bt loop: RESULT PASS with every check (PCM input included)")
        check(out.count(": FAIL") == 0, "bt loop: no failed check")
        out = cmd("bt", b"last source stream", 60)
        print(out.strip())
        check("bt: classic" in out, "bt status answers")
        out = cmd("bt bogus", b"usage: bt", 60)
        check("usage: bt" in out, "bt usage for an unknown word")
        # 2026-12-24 (real board): `bt off` with the sink on did nothing --
        # the sink rule turned classic straight back on
        out = cmd("bt sink on", b"last source stream", 60)
        check("classic on" in out and "sink on" in out, "bt sink on turns classic on")
        out = cmd("bt off", b"last source stream", 60)
        check("classic off" in out and "sink off" in out, "bt off with the sink on: classic and sink both off")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
