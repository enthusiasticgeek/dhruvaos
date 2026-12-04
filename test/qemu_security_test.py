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
        check("kernel memory protection: 12 pages" in boot, "memory protection applied at boot (12 pages)")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and "caps=0x0000003F" in out, "console: root with all capabilities")
        out = cmd("fw status", b"allowed by state", 20)
        check("default DENY" in out, "firewall: default deny (stateful)")
        out = cmd("kernelslot version", b"board minimum", 20)
        check("running security version" in out, "anti-rollback: version reported")
        out = cmd("critconfig set sec_probe x --encrypted", b"\n", 20) + cmd("", b"zz", 2)
        check("refusing to store a secret" in out, "legacy key refused for new secrets")
        out = cmd("crypto on", b"crypto", 20) + cmd("", b"zz", 2)
        check("refusing" in out, "media encryption refuses the legacy key")
        out = cmd("memprot", b"usage: memprot", 20)
        check("ON, 12 pages" in out, "memprot status ON")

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
        out = cmd("su 0 0 guess12345", b"\n", 120) + cmd("", b"zz", 2)
        check("no password" in out and "only root" in out, "uid 1000: root has no password -> cannot su to it")
        out = cmd("su 1000 1000 wrongpass9", b"\n", 120) + cmd("", b"zz", 2)
        check("authentication failed" in out, "wrong password rejected")
        out = cmd("su 1000 0 Secretpw1x", b"returns)", 120)
        check("gid set to the uid" in out, "non-root su cannot pick a group")
        out = cmd("exit", b"ok, uid", 20) + cmd("", b"zz", 3)
        check("ok, uid" in out and "not in an su session" not in out, "exit returns to the previous user")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and "caps=0x0000003F" in out, "back to root with all capabilities")
        out = cmd("seclog", b"lost to ring overflow", 20) + cmd("", b"zz", 3)
        check("CAP_DENIED" in out and "AUTH_FAIL" in out and "CRED_CHANGE" in out and "PASSWD_CHANGE" in out,
              "audit log has the denials, failures, credential and password changes")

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
