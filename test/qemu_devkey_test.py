#!/usr/bin/env python3
"""QEMU test: per-device key (customer-OTP root) provisioning and migration.

QEMU has no BCM2835 customer OTP, so the kernel uses a RAM stand-in there
(never real hardware). Checks:
  1. a value encrypted with the legacy key reads back;
  2. `devkey status` reports not provisioned + 1 legacy entry;
  3. `devkey provision` without the confirmation token refuses;
  4. with the token it provisions and derives keys;
  5. `devkey migrate` re-encrypts the entry under the device key, the
     value still reads back identically, status shows 1 device-key entry;
  6. a second provision refuses (OTP is write-once);
  7. a NEW encrypted write goes straight to the device key.

Usage: python3 test/qemu_devkey_test.py build/dhruva.elf
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="devkey_"), "sd.img")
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
        cmd("critconfig set dk_probe topsecret77 --encrypted --legacy", b"ok\r\n", 120)   # QEMU-only hook: a legacy entry as an old kernel left it
        cmd("critconfig set wifi_password plainpw123", b"ok\r\n", 120)   # stored PLAIN, as found on the real card
        out = cmd("critconfig get dk_probe", b"topsecret77", 60)
        check("topsecret77" in out, "legacy-encrypted value reads back")
        out = cmd("devkey status", b"legacy key\r\n", 60)
        check("NOT provisioned" in out and "0 under the device key, 1 under the legacy key" in out,
              "status: not provisioned, 1 legacy entry")
        out = cmd("devkey provision", b"devkey_provision.py", 30)
        check("PERMANENT" in out and "pubkey" not in out, "provision without token refuses")
        # tamper: a corrupted ciphertext must be rejected and nothing burned
        out = cmd("devkey provision BURN-OTP-PERMANENTLY begin", b"pubkey", 60) + cmd("", b"zz", 2)
        cmd("devkey peer " + "11" * 32, b"devkey peer:", 30)
        out = cmd("devkey burn " + "22" * 48, b"devkey burn:", 60) + cmd("", b"zz", 2)
        check("failed authentication" in out, "tampered ciphertext rejected")
        out = cmd("devkey status", b"legacy key\r\n", 60)
        check("NOT provisioned" in out, "nothing burned after the rejected ciphertext")
        # the real flow, via the PC tool (secret saved to a temp keydir first)
        import devkey_provision as dp
        keydir = tempfile.mkdtemp(prefix="devkeydir_")
        secret = dp.save_secret(keydir, False)
        check(oct(os.stat(os.path.join(keydir, "devkey_otp.hex")).st_mode & 0o777) == "0o600", "saved secret is mode 0600")
        def qsend(c, pattern, timeout):
            import re as _re
            o = cmd(c, b"\x00never", 1)
            t_end = __import__("time").time() + timeout
            while not _re.search(pattern, o) and __import__("time").time() < t_end:
                o += cmd("", b"\x00never", 1)
            return o
        rc = dp.provision(qsend, secret)
        check(rc == 0, "PC tool: provision + fingerprint match + migrate (0 legacy left)")
        log_text = st["buf"].decode(errors="replace")
        check(secret.hex() not in log_text.lower() and secret.hex().upper() not in log_text, "secret never appears on the console")
        out = cmd("critconfig get dk_probe", b"topsecret77", 60)
        check("topsecret77" in out, "value identical after migration")
        out = cmd("devkey status", b"legacy key\r\n", 60)
        check("provisioned, root fingerprint" in out and "2 under the device key, 0 under the legacy key" in out,
              "status: 2 device-key entries (incl. sealed wifi_password), 0 legacy")
        out = cmd("critconfig get wifi_password", b"plainpw123", 60)
        check("plainpw123" in out, "sealed wifi_password reads back identically")
        out = cmd("critconfig list", b"zzzz", 8)
        check("wifi_password (encrypted" in out, "wifi_password now listed as encrypted")
        out = cmd("devkey provision BURN-OTP-PERMANENTLY begin", b"devkey provision: ", 30)
        out += cmd("", b"zz", 2)
        check("already provisioned" in out, "second provision refuses")
        cmd("critconfig set dk_new freshvalue9 --encrypted", b"ok\r\n", 120)
        out = cmd("devkey status", b"legacy key\r\n", 60)
        check("3 under the device key, 0 under the legacy key" in out, "new encrypted write uses the device key")
        out = cmd("critconfig get dk_new", b"freshvalue9", 60)
        check("freshvalue9" in out, "new device-key value reads back")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
