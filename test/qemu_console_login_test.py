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
        # 2026-12-31: wait for the verdict, not the echo -- at icount shift 5
        # the hash took longer than the old 3 s pause (sweep #2)
        out = cmd("login root wrongpass9", b"login incorrect", 120) + cmd("", b"zz", 3)
        check("login incorrect" in out, "wrong password refused")
        out = cmd("login root Rootpass1x", b"login ok", 120)
        check("login ok" in out, "right password accepted")
        log = st["buf"].decode(errors="replace")
        check("Rootpass1x" not in log and "wrongpass9" not in log, "typed passwords never echoed (login, passwd)")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out and "caps=0x0000007F" in out, "root again, all capabilities")
        out = cmd("seclog", b"lost to ring overflow", 20) + cmd("", b"zz", 3)
        check("AUTH_OK" in out and "AUTH_FAIL" in out and "LOGOUT" in out, "audit: login, failure, logout")
        # 2026-12-04: escalating lockout (10 s after the 3rd failure in a
        # row, doubling after each further one), per account, with the time
        # left reported for the host tools' backoff
        import re, time
        cmd("useradd bob 1001", b"ok", 30)
        cmd("passwd bob Bobpass123", b"ok", 120)

        import select

        def login(user, pw, locks=False):
            # wait for the verdict itself, not the echo: under load (the
            # suite runs 3 QEMUs at once) it can take longer than a fixed
            # pause. "login incorrect" may be followed by the lockout line.
            mark = len(st["buf"])
            q.stdin.write(f"login {user} {pw}\r".encode())
            q.stdin.flush()

            def wait_any(keys, sec):
                end = time.time() + sec
                while time.time() < end:
                    if any(k in st["buf"][mark:] for k in keys):
                        return True
                    r, _, _ = select.select([q.stdout], [], [], 0.2)
                    if r:
                        st["buf"] += q.stdout.read1(4096)
                return False
            wait_any([b"login ok\r\n", b" s\r\n", b"login incorrect\r\n"], 120)
            # a failure that locks prints "locked for N s" after the
            # lockout is saved: wait for it (a slow guest took > 3 s, and the
            # line then landed in the next attempt's output)
            if b"login incorrect" in st["buf"][mark:]:
                wait_any([b" s\r\n"], 60 if locks else 3)
            return st["buf"][mark:].decode(errors="replace")
        login("bob", "nope1111")
        login("bob", "nope2222")
        out = login("bob", "nope3333", True)
        m = re.search(r"locked for (\d+) s", out)
        check(m is not None and 8 <= int(m.group(1)) <= 10, f"3rd failure locks ~10 s ({m.group(0) if m else out[-120:]})")
        out = login("bob", "Bobpass123")
        check("try again in" in out and "login ok" not in out, "right password refused while locked, time left reported")
        out = login("root", "Rootpass1x")
        check("login ok" in out, "the lockout is per account (root unaffected)")
        time.sleep(12)                      # past the 10 s lockout
        out = login("bob", "nope4444", True)
        m = re.search(r"locked for (\d+) s", out)
        check(m is not None and 17 <= int(m.group(1)) <= 20, f"next failure doubles it to ~20 s ({m.group(0) if m else out[-120:]})")
        time.sleep(22)
        out = login("bob", "Bobpass123")
        check("login ok" in out, "lockout ends; right password accepted (resets the count)")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
