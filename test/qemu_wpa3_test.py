#!/usr/bin/env python3
"""QEMU test: WPA3 on the access point (wifi/sae.vani, ap_sae.vani), 2026-12-26.

QEMU has no WiFi radio, so the access point's code is driven by a whole
simulated station inside the kernel (kernel/wifi/ap_sae_test.vani,
`wifi ap selftest`), with real 802.11 frames in and the AP's answers
captured. Here:
  - test/sae_ref.py (Python, written from IEEE 802.11-2020 12.4) reproduces
    the standard's Annex J.10 vectors (the board's sae_self_test checks the
    same ones in vani)
  - `wifi ap selftest`: SAE vectors, then a station through SAE, a wrong
    password refused, association, the AKM-8 4-way handshake (GTK + IGTK),
    a forged deauthentication dropped, the SA Query, a protected
    deauthentication, no-PMF refused -> PASS
  - `wifi ap security`: wpa2 by default; transition / wpa3 kept across a
    reboot; a bad word refused
The over-the-air test (a phone joining) needs the real board.

Usage: python3 test/qemu_wpa3_test.py build/dhruva.elf
"""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402
import sae_ref  # noqa: E402,F401  (asserts the J.10 vectors at import)


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    return g


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    check(True, "sae_ref.py reproduces IEEE 802.11-2020 Annex J.10 (commit, KCK, PMK, PMKID)")
    tmp = tempfile.mkdtemp(prefix="wpa3_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = boot(elf, sd)
    consoles = []
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        t0 = time.time()
        out = g.cmd("wifi ap selftest", "ap_wpa3_self_test: ", 600)
        time.sleep(1)
        out += g.cmd("", "\x00never", 1)
        m = re.search(r"ap_wpa3_self_test: PASS.* in (\d+) ms", out)
        check(m is not None, f"`wifi ap selftest`: the WPA3 station passes every step ({time.time() - t0:.1f} s wall)", out)
        out = g.cmd("wifi ap security", "unanswered", 15)
        check("WPA2-PSK" in out and "SAE commits" in out, "`wifi ap security`: WPA2 by default", out)
        out = g.cmd("wifi ap security wpa4", "usage|wifi ap security:", 15)
        check("usage" in out, "a bad word is refused", out)
        out = g.cmd("wifi ap security transition", "unanswered", 15)
        check("transition (WPA2-PSK + WPA3-SAE, PMF capable)" in out, "`wifi ap security transition`", out)
        g.cmd("shutdown", "SAFE TO POWER OFF", 60)
        g.q.kill()
        g.q.wait()
        consoles.append(g.buf)
        g = boot(elf, sd)
        for _ in range(60):
            if "up " in g.cmd("uptime", "up ", 5):
                break
            time.sleep(2)
        out = g.cmd("wifi ap security", "unanswered", 15)
        check("transition" in out, "the setting is kept across a reboot", out)
        out = g.cmd("wifi ap security wpa3", "unanswered", 15)
        check("WPA3-SAE only (PMF required)" in out, "`wifi ap security wpa3`", out)
        g.cmd("wifi ap security wpa2", "unanswered", 15)
    finally:
        g.q.kill()
        g.q.wait()
        # the guest console, for post-mortems (run_qemu_suite.py sets GUESTLOG_LIVE;
        # 2026-12-26: one suite run took 600 s for the self-test with no log to read)
        consoles.append(g.buf)
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "wb") as lf:
                lf.write(b"\n==== reboot ====\n".join(consoles))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
