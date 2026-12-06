"""QEMU helper: burn a throwaway secret into QEMU's stand-in OTP.

Since 2026-12-04 the kernel refuses to store any secret (critconfig
--encrypted, `tlsd keygen`, ...) without a provisioned device key -- the
legacy key is a public constant. Tests that store secrets call
provision_stub(cmd) once after boot; cmd(line, until_bytes, sec) is the
usual test helper that returns the text received after sending `line`.

Pass more(sec) -> text received in the next `sec` seconds, without sending
anything. Without it the helper falls back to pressing Enter to poll, and
the console's echo of that Enter can land in the middle of a reply line
(it split the ephemeral pubkey hex once, 2026-12-06).
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import devkey_provision as dp  # noqa: E402


def provision_stub(cmd, secret=None, more=None):
    if secret is None:
        secret = dp.save_secret(tempfile.mkdtemp(prefix="qdk_"), False)

    def qsend(c, pattern, timeout):
        o = cmd(c, b"\x00never", 1)
        t_end = time.time() + timeout
        while not re.search(pattern, o) and time.time() < t_end:
            o += more(1) if more else cmd("", b"\x00never", 1)
        return o

    rc = dp.provision(qsend, secret)
    if rc != 0:
        raise RuntimeError("QEMU stand-in device key provisioning failed")
    return secret
