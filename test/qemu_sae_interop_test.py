#!/usr/bin/env python3
"""QEMU test: the board's SAE (wifi/sae.vani) against an independent
implementation (test/sae_ref.py, written from IEEE 802.11-2020 12.4),
2026-12-26.

Found necessary on the real board: an S24 refused the board's WPA3 confirm
("incorrect password") while WPA2 with the same password worked. The board's
self-test checks the J.10 vectors, and its simulated station uses the same
vani code on both sides, so a bug that depends on the inputs (addresses,
password, secrets) or that both sides share stays invisible. Here Python is
the phone: for random MAC pairs (both address orders, high bits set and
not), passwords of every length class, and random secrets, it makes the
phone's commit, has the board answer with `wifi ap saevec`, and checks the
board's password element, commit scalar and element, KCK, PMK and confirm
against sae_ref -- and that the phone's own key derivation, from the board's
commit, gives the same KCK (what a real phone checks).

Not in the QEMU suite (each case is ~5 minutes of P-256 under QEMU): run it
after changing wifi/sae.vani, ap_sae.vani or vani-p256. SAE_CASES (default 4,
max 10) picks how many generated cases run; SAE_SEED changes them.

Usage: python3 test/qemu_sae_interop_test.py build/dhruva.elf [extra-case-file]
  extra-case-file: lines "own_mac peer_mac password" checked too (not committed:
  for real inputs such as a test network's password)
"""
import os
import random
import re
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402
import sae_ref as sr  # noqa: E402  (asserts the J.10 vectors at import)

N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


def h32(v):
    return v.to_bytes(32, "big").hex()


def main():
    elf = sys.argv[1]
    extra = []
    if len(sys.argv) > 2:
        for line in open(sys.argv[2]):
            f = line.split()
            if len(f) == 3:
                extra.append((bytes.fromhex(f[0].replace(":", "")), bytes.fromhex(f[1].replace(":", "")), f[2]))
    rnd = random.Random(int(os.environ.get("SAE_SEED", "20261226")))
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    cases = []
    for i in range(10):
        a = bytes(rnd.randrange(256) for _ in range(6))
        b = bytes(rnd.randrange(256) for _ in range(6))
        if i == 0:
            a, b = bytes.fromhex("821f02aa1460"), bytes.fromhex("b68f03b5de8b")      # the board's and the S24's form
        if i == 1:
            a, b = bytes.fromhex("021122334455"), bytes.fromhex("5e0102030405")      # the self-test's
        ln = [1, 8, 12, 13, 20, 32, 63, 64, 9, 31][i]
        pw = "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(ln))
        cases.append((a, b, pw))
    cases = cases[:max(1, min(10, int(os.environ.get("SAE_CASES", "4"))))] + extra

    tmp = tempfile.mkdtemp(prefix="saei_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for n, (own, peer, pw) in enumerate(cases):
            label = "real inputs" if n >= 10 else f"case {n}"
            pwe = sr.pwe_hnp(own, peer, pw.encode())
            rand, mask = rnd.randrange(2, N), rnd.randrange(2, N)
            prand, pmask = rnd.randrange(2, N), rnd.randrange(2, N)
            ps, pe = sr.commit(pwe, prand, pmask)                    # the phone's commit
            setl = [f"m {own.hex()} {peer.hex()}", f"p {pw}", f"r {h32(rand)}", f"k {h32(mask)}",
                    f"s {h32(ps)}", f"x {h32(pe[0])}", f"y {h32(pe[1])}"]
            bad_set = None
            for sl in setl:
                o1 = g.cmd("wifi ap saevec " + sl, "saevec: |usage:", 30)
                if "saevec: set" not in o1:
                    bad_set = o1
                    break
            if bad_set is not None:
                check(False, f"{label}: the board took the inputs", bad_set)
                continue
            out = g.cmd("wifi ap saevec go", "saevec confirm|saevec: [a-z]|usage:", 60)
            got = dict(re.findall(r"saevec (\w+) ([0-9A-Fa-f]{64})", out))
            if "confirm" not in got:
                check(False, f"{label}: the board answered", out)
                continue
            s, e = sr.commit(pwe, rand, mask)
            kck, pmk, _ = sr.derive(pwe, rand, s, ps, pe)
            cf = sr.confirm(kck, 1, s, e, ps, pe)
            pkck, _, _ = sr.derive(pwe, prand, ps, s, e)            # the phone, from the board's commit
            want = {"pwe_x": h32(pwe[0]), "pwe_y": h32(pwe[1]), "scalar": h32(s), "elem_x": h32(e[0]), "elem_y": h32(e[1]),
                    "kck": kck.hex(), "pmk": pmk.hex(), "confirm": cf.hex()}
            bad = [k for k in want if got.get(k, "").lower() != want[k]]
            check(not bad and pkck == kck,
                  f"{label}: own {own.hex(':')} peer {peer.hex(':')} password of {len(pw)}: PWE, commit, KCK, PMK, confirm "
                  f"{'match' if not bad else 'DIFFER: ' + ', '.join(bad)}", "\n".join(f"{k}: board {got.get(k)} ref {want[k]}" for k in bad))
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
