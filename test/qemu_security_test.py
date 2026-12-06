#!/usr/bin/env python3
"""QEMU test: credentials, capabilities, su/exit, audit log, firewall default,
anti-rollback version, legacy-key refusal and kernel memory protection
(2026-12-04 security hardening).

Last step is `fault kprot`: a store from the (user-mode) shell task into the
read-only credential page must take a permission Data Abort -- proof the
protection is enforced, not just configured.

Usage: python3 test/qemu_security_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="sectest_"), "sd.img")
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
        cmd("", b"zz", 5)
        boot = st["buf"].decode(errors="replace")
        # page count depends on where the protected sections fall in .bss
        # (12-16 for 3 windows); what matters is that it is applied
        mp = re.search(r"kernel memory protection: (\d+) pages", boot)
        check(mp is not None and 12 <= int(mp.group(1)) <= 32, f"memory protection applied at boot ({mp.group(1) if mp else '?'} pages)")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and "caps=0x0000007F" in out, "console: root with all capabilities")
        out = cmd("fw status", b"allowed by state", 20)
        check("default DENY" in out, "firewall: default deny (stateful)")
        out = cmd("kernelslot version", b"board minimum", 20)
        check("running security version" in out, "anti-rollback: version reported")
        out = cmd("critconfig set sec_probe x --encrypted", b"\n", 20) + cmd("", b"zz", 2)
        check("refusing to store a secret" in out, "legacy key refused for new secrets")
        out = cmd("crypto on", b"crypto", 20) + cmd("", b"zz", 2)
        check("refusing" in out, "media encryption refuses the legacy key")
        out = cmd("memprot", b"usage: memprot", 20)
        check(re.search(r"ON, (1[2-9]|2[0-9]|3[0-2]) pages", out) is not None, "memprot status ON")

        out = cmd("passwd 1000 Secretpw1x", b"ok", 120)
        check("ok" in out, "root sets a password for uid 1000")
        out = cmd("su 1000 1000", b"ok", 20)
        check("ok" in out, "root su to 1000 needs no password")
        out = cmd("id", b"task=", 20)
        check("uid=1000" in out and "caps=0x00000000" in out, "uid 1000 holds no capabilities")
        out = cmd("reboot", b"shows yours)", 20)
        check("CAP_SYS" in out, "uid 1000: reboot denied (CAP_SYS)")
        out = cmd("kernelupload net", b"shows yours)", 20)
        check("CAP_UPDATE" in out, "uid 1000: kernel upload denied (CAP_UPDATE)")
        out = cmd("su 0 0", b"\n", 20) + cmd("", b"zz", 2)
        check("password required" in out, "uid 1000: su to root needs a password")
        out = cmd("su 0 0 guess12345", b"only root", 120) + cmd("", b"zz", 2)
        check("no password" in out and "only root" in out, "uid 1000: root has no password -> cannot su to it")
        out = cmd("su 1000 1000 wrongpass9", b"authentication failed", 120) + cmd("", b"zz", 2)
        check("authentication failed" in out, "wrong password rejected")
        out = cmd("su 1000 0 Secretpw1x", b"returns)", 120)
        check("gid set to the uid" in out, "non-root su cannot pick a group")
        out = cmd("exit", b"ok, uid", 20) + cmd("", b"zz", 3)
        check("ok, uid" in out and "not in an su session" not in out, "exit returns to the previous user")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and "caps=0x0000007F" in out, "back to root with all capabilities")
        out = cmd("seclog", b"lost to ring overflow", 20) + cmd("", b"zz", 3)
        check("CAP_DENIED" in out and "AUTH_FAIL" in out and "CRED_CHANGE" in out and "PASSWD_CHANGE" in out,
              "audit log has the denials, failures, credential and password changes")

        # CPU budgets: a spinning task gets demoted, the console stays responsive
        out = cmd("budget 6 20 200", b"CPU budgets", 20) + cmd("", b"zz", 2)
        check("task 6: 20 of every 200 ticks" in out, "budget set for the demo task (20 ms / 200 ms)")
        cmd("fault stuck 3000", b"\n", 10)
        import time as _t
        t_end = _t.time() + 30
        while _t.time() < t_end and b"fault-injected stuck spin" not in st["buf"]:
            _t.sleep(0.5)
        _t.sleep(1)
        t0 = _t.time()
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and (_t.time() - t0) < 5, f"console answers while the demo task spins ({_t.time() - t0:.1f} s)")
        _t.sleep(2)
        out = cmd("budget", b"CPU budgets", 20) + cmd("", b"zz", 2)
        import re as _re
        m = _re.search(r"task 6: .*demoted (\d+) times", out)
        check(m is not None and int(m.group(1)) > 0, f"the spinning task was demoted ({m.group(1) if m else None} times)")
        out = cmd("budget 6 off", b"CPU budgets", 20)
        out = cmd("fault kprot", b"Abort", 20) + cmd("", b"zz", 3)
        check("write SUCCEEDED" not in out and "permission" in out.lower(),
              "task-mode write to the credential page takes a permission Data Abort")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
