#!/usr/bin/env python3
"""QEMU test for the resumable serial upload (test/kernel_upload_resumable.py)
and its commit-after-a-refused-commit path (fixed 2026-12-11: `kernelupload
resumebegin` after a failed commit answered ALLDONE and the next commit said
"nothing to commit" -- the upload had to start over).

The guest console is a pty (-serial pty) so the real uploader script drives
it exactly as it drives /dev/ttyUSB0 on the board.

  1. boot, provision a throwaway trusted kernel-signing key
  2. upload a random 24 KB image in 4 chunks WITHOUT its signature
     -> every chunk verified, commit refused (board has a trusted key)
  3. run the uploader again WITH the signature
     -> resumebegin reports all chunks already done (no chunk resent),
        commit succeeds ("verified and marked ready")
  4. `kernelslot status` shows the target slot ready with the image length

Usage: python3 test/qemu_kernel_upload_resumable_test.py build/dhruva.elf
"""
import os
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402


class Console:
    """The guest's pty, opened only while the test itself talks to it (the
    uploader script needs it to itself)."""

    def __init__(self, path):
        self.path = path
        self.fd = None
        self.buf = b""

    def open(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        a = termios.tcgetattr(self.fd)
        a[0] = 0; a[1] = 0; a[3] = 0          # raw: no input/output/local processing
        a[2] |= termios.CS8 | termios.CREAD | termios.CLOCAL
        termios.tcsetattr(self.fd, termios.TCSANOW, a)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def pump(self, sec, until=None, since=0):
        end = time.time() + sec
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.3)
            if r:
                try:
                    ch = os.read(self.fd, 4096)
                except BlockingIOError:
                    continue
                self.buf += ch
                if until and until in self.buf[since:]:
                    return True
        return False

    def cmd(self, line, until, sec=30):
        mark = len(self.buf)
        os.write(self.fd, (line + "\r").encode())
        if not self.pump(sec, until, mark):
            print("TIMEOUT waiting for", until, "after", line)
        return self.buf[mark:].decode(errors="replace")

    def more(self, sec):
        m0 = len(self.buf)
        self.pump(sec)
        return self.buf[m0:].decode(errors="replace")


def main() -> int:
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="kures_")
    py = [sys.executable, "-I"]
    run = lambda *a: subprocess.run(list(a), check=True, capture_output=True, text=True).stdout
    key = os.path.join(tmp, "ksig.pem")
    ksig_pub = re.search(r"([0-9a-f]{64})", run(*py, f"{REPO}/test/kernel_sign.py", "keygen", "--key", key)).group(1)

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    seed = os.path.join(tmp, "seed.img")
    open(seed, "wb").write(os.urandom(4096))
    run(*py, f"{REPO}/test/kernel_slot_layout.py", sd, "seed", seed, "--slot", "a")
    img = os.path.join(tmp, "new.img")
    # identity block at 0x40 (kernel/board/rpi1/vectors.S) with the current
    # security version, or the commit is refused as a rollback
    svn = int(open(os.path.join(REPO, "kernel", "SECURITY_VERSION")).read().strip())
    d = bytearray(os.urandom(24 * 1024))
    d[0x40:0x50] = b"DHRVIDNT" + struct.pack("<II", 1, svn)
    open(img, "wb").write(bytes(d))
    run(*py, f"{REPO}/test/kernel_sign.py", "sign", "--key", key, img)
    sig = img + ".sig"
    nosig = os.path.join(tmp, "unsigned.img")       # same bytes, no .sig beside it
    open(nosig, "wb").write(open(img, "rb").read())

    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-display", "none", "-monitor", "none",
                          "-serial", "pty", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    results = []
    con = None
    try:
        pts = None
        t_end = time.time() + 20
        line_buf = b""
        while time.time() < t_end and pts is None:
            r, _, _ = select.select([q.stdout], [], [], 1)
            if r:
                line_buf += q.stdout.read1(4096)
                m = re.search(rb"(/dev/pts/\d+)", line_buf)
                if m:
                    pts = m.group(1).decode()
        if pts is None:
            print("[FAIL] QEMU did not report its pty:", line_buf[-300:])
            return 1
        con = Console(pts)
        con.open()
        con.pump(p4.BOOT_READY_TIMEOUT_S, b"background device0 probe complete")
        if b"recovery is running in the background" in con.buf and b"background recovery scan complete" not in con.buf:
            con.pump(p4.BOOT_READY_TIMEOUT_S, b"background recovery scan complete")
        import qemu_devkey_stub
        qemu_devkey_stub.provision_stub(con.cmd, more=con.more)
        out = con.cmd(f"kernelsig setkey {ksig_pub}", b"trusted kernel-signing key set", 30)
        results.append(("trusted key provisioned", "trusted kernel-signing key set" in out))
        con.more(2)
        con.close()

        up = [sys.executable, f"{REPO}/test/kernel_upload_resumable.py", pts]
        r1 = subprocess.run(up + [nosig, "--chunks", "4", "--log", os.path.join(tmp, "up1.log")],
                            capture_output=True, text=True, timeout=900)
        o1 = r1.stdout + r1.stderr
        results.append(("unsigned: all 4 chunks verified", o1.count("verified") >= 4 and "all chunks verified and stitched" in o1))
        results.append(("unsigned: commit refused", r1.returncode != 0 and "[FAIL] commit did not report success" in o1))

        r2 = subprocess.run(up + [img, "--chunks", "4", "--sig", sig, "--log", os.path.join(tmp, "up2.log")],
                            capture_output=True, text=True, timeout=900)
        o2 = r2.stdout + r2.stderr
        results.append(("signed rerun: resumes with every chunk already done",
                        "already confirmed by a prior run" in o2 and "resumechunk" not in open(os.path.join(tmp, "up2.log"), errors="replace").read()))
        results.append(("signed rerun: commit verified", r2.returncode == 0 and "[PASS]" in o2))

        con.open()
        st = con.cmd("kernelslot status", b"slot B", 30)
        con.more(2)
        st = con.buf.decode(errors="replace")[-2000:]
        results.append(("slot B ready with the new image's length", re.search(r"slot B: ready=1 len=%d\b" % (24 * 1024), st) is not None))
        if r1.returncode == 0 or r2.returncode != 0:
            print("---- run 1 ----\n" + o1[-1500:] + "\n---- run 2 ----\n" + o2[-1500:])
    finally:
        if con:
            con.close()
        q.kill()
        q.wait()

    ok = True
    for name, passed in results:
        print(("[PASS] " if passed else "[FAIL] ") + name)
        ok &= passed
    if len(results) != 6:
        print(f"[FAIL] expected 6 results, got {len(results)}")
        ok = False
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
