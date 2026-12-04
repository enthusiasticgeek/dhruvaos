#!/usr/bin/env python3
"""QEMU test: console login (CONFIG_CONSOLE_LOGIN=y build).

  first boot, no root password: the console is open as root (warned)
  passwd 0 <pw>: from then on the console needs a login
  logout -> nobody: privileged and ordinary commands refused, `id` allowed
  wrong password refused; right password -> root again; audit events

Usage: python3 test/qemu_console_login_test.py <elf built with CONFIG_CONSOLE_LOGIN=y>
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="logintest_"), "sd.img")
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
        out = cmd("id", b"task=", 20) + cmd("", b"zz", 2)
        check("uid=0" in out and "no root password set" in st["buf"].decode(errors="replace"), "first boot: open as root, with a warning")
        out = cmd("passwd 0 Rootpass1x", b"ok", 120)
        check("ok" in out, "root password set")
        out = cmd("logout", b"logged out", 20)
        check("logged out" in out, "logout")
        out = cmd("id", b"task=", 20)
        check("uid=65534" in out and "caps=0x00000000" in out, "after logout: nobody, no capabilities")
        out = cmd("fw status", b"login", 20) + cmd("", b"zz", 2)
        check("login required" in out, "commands need a login")
        out = cmd("ls", b"login", 20) + cmd("", b"zz", 2)
        check("login required" in out, "even unprivileged ones")
        out = cmd("login root wrongpass9", b"\n", 120) + cmd("", b"zz", 3)
        check("login incorrect" in out, "wrong password refused")
        out = cmd("login root Rootpass1x", b"login ok", 120)
        check("login ok" in out, "right password accepted")
        log = st["buf"].decode(errors="replace")
        check("Rootpass1x" not in log and "wrongpass9" not in log, "typed passwords never echoed (login, passwd)")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and "caps=0x0000003F" in out, "root again, all capabilities")
        out = cmd("seclog", b"lost to ring overflow", 20) + cmd("", b"zz", 3)
        check("AUTH_OK" in out and "AUTH_FAIL" in out and "LOGOUT" in out, "audit: login, failure, logout")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
