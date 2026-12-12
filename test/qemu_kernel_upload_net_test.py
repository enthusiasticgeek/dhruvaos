#!/usr/bin/env python3
"""QEMU end-to-end test for `kernelupload net` + test/kernel_upload_net.py.

Seeds an SD image, boots the guest with usb-net (hostfwd tcp 4433),
provisions throwaway TLS (tls_pki.py) and kernel-signing keys
(kernel_sign.py) in a temp dir, then:
  1. uploads a random image signed by the trusted key, with --activate
     -> board replies OK and `kernelslot status` shows the new slot ready
        and preferred
  2. uploads an image signed by a different key -> board replies FAIL
     (signature) and nothing new is committed
  3. sends a header whose length disagrees with the data -> refused

Usage: python3 test/qemu_kernel_upload_net_test.py build/dhruva.elf
"""
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import struct
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402

PORT = 4433


def main() -> int:
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="kunet_")
    pki = os.path.join(tmp, "tls")
    key = os.path.join(tmp, "ksig.pem")
    rogue = os.path.join(tmp, "rogue.pem")
    py = [sys.executable, "-I"]
    run = lambda *a: subprocess.run(list(a), check=True, capture_output=True, text=True).stdout
    run(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", pki)
    client_pub = run(*py, f"{REPO}/test/tls_pki.py", "client-pubkey", "--dir", pki).strip()
    ksig_pub = re.search(r"([0-9a-f]{64})", run(*py, f"{REPO}/test/kernel_sign.py", "keygen", "--key", key)).group(1)
    run(*py, f"{REPO}/test/kernel_sign.py", "keygen", "--key", rogue)

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    seed = os.path.join(tmp, "seed.img")
    open(seed, "wb").write(os.urandom(4096))
    run(*py, f"{REPO}/test/kernel_slot_layout.py", sd, "seed", seed, "--slot", "a")

    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:{PORT}"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    state = {"buf": buf}

    def pump(sec, until=None, since=0):
        end = time.time() + sec
        while time.time() < end:
            r, _, _ = select.select([q.stdout], [], [], 0.3)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    return False
                state["buf"] += ch
                if until and until in state["buf"][since:]:
                    return True
        return False

    def cmd(line, until, sec=30):
        mark = len(state["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        if not pump(sec, until, mark):
            print("TIMEOUT waiting for", until, "after", line)
        return state["buf"][mark:].decode(errors="replace")

    results = []
    try:
        pump(120, b"background device0 probe complete")
        for _ in range(10):
            if "BOUND" in cmd("ifconfig", b"BOUND", 15):
                break
        def more(sec):
            m0 = len(state["buf"]); pump(sec)
            return state["buf"][m0:].decode(errors="replace")
        import qemu_devkey_stub; qemu_devkey_stub.provision_stub(cmd, more=more)   # secrets need a device key (2026-12-04)
        out = cmd("tlsd keygen", b"tlsd pubkey ", 60)
        pump(3)
        board_pub = re.search(r"tlsd pubkey ([0-9A-Fa-f]{64})", state["buf"].decode(errors="replace")).group(1).lower()
        for line in run(*py, f"{REPO}/test/tls_pki.py", "board", board_pub, "--dir", pki).splitlines():
            if line.startswith("tlsd "):
                cmd(line, b"ok, " if not line.endswith("certend") else b"certificate", 30)
        cmd(f"tlsd client {client_pub}", b"ok, authorized", 30)
        out = cmd(f"kernelsig setkey {ksig_pub}", b"trusted kernel-signing key set", 30)

        def upload(image_path, signing_key, extra=()):
            mark = len(state["buf"])
            q.stdin.write(b"kernelupload net\r")
            q.stdin.flush()
            pump(10, b"waiting for the uploader", mark)
            r = subprocess.run([*py, f"{REPO}/test/kernel_upload_net.py", "127.0.0.1", image_path,
                                "--pki", pki, "--key", signing_key, *extra],
                               capture_output=True, text=True, timeout=600)
            pump(15, b"tlsd:", mark)
            pump(3)
            return r.returncode, r.stdout + r.stderr, state["buf"][mark:].decode(errors="replace")

        rxdrop = int(sys.argv[sys.argv.index("--rxdrop") + 1]) if "--rxdrop" in sys.argv else 0
        if rxdrop:
            # 2026-11-29: loss injection -- every Nth received tlsd frame is
            # dropped, so later segments arrive out of order and must be
            # reassembled (kernel: tlsd out-of-order slots).
            cmd(f"tlsd rxdrop {rxdrop}", b"tlsd rxdrop:", 20)
        if "--rxtune" in sys.argv or rxdrop:
            # receive-side TCP tuning (delayed ACK, window, reassembly);
            # runtime switch, off by default
            cmd("tlsd rxtune on", b"tlsd rxtune:", 20)
        if "--sdmb" in sys.argv:
            # 2026-11-29: multi-block (CMD25) SD writes for the upload; the
            # commit's full SD readback re-hash verifies what landed.
            cmd("sdmb on", b"fill_stalls=", 20)
        # 2026-12-04: test images carry the identity block (anti-rollback,
        # kernel/board/rpi1/vectors.S) at the current security version --
        # the board raises its minimum once its boot is confirmed (90 s)
        svn = int(open(os.path.join(REPO, "kernel", "SECURITY_VERSION")).read().strip())

        def with_ident(n):
            import struct as _st
            d = bytearray(os.urandom(n))
            d[0x40:0x50] = b"DHRVIDNT" + _st.pack("<II", 1, svn)
            return bytes(d)
        img = os.path.join(tmp, "new.img")
        open(img, "wb").write(with_ident(300 * 1024 + 123))   # not block-aligned on purpose
        rc, host, board = upload(img, key, ("--activate", "--pq", "no"))
        if rxdrop:
            import re as _re
            m = _re.search(r"ooo_kept=(\d+)", board)
            kept = int(m.group(1)) if m else -1
            print(f"  reassembly: ooo_kept={kept}")
            results.append((f"out-of-order segments reassembled under 1/{rxdrop} loss (ooo_kept>0)", kept > 0, board[-600:]))
            cmd("tlsd rxdrop 0", b"tlsd rxdrop:", 20)
        if "--sdmb" in sys.argv:
            out = cmd("sdmb status", b"fill_stalls=", 20)
            import re as _re2
            m = _re2.search(r"writes=(\d+) blocks=(\d+) failures=(\d+)", out)
            print(f"  sdmb: {m.groups() if m else out[-160:]!r}")
            results.append(("upload used multi-block writes, 0 failures",
                            bool(m) and int(m.group(1)) > 0 and int(m.group(3)) == 0, out))
        print(host.strip().splitlines()[-1] if host.strip() else "(no host output)")
        for l in board.splitlines():
            if l.startswith("kernelupload") or l.startswith("kernelsig") or "commit" in l:
                print("  board:", l[:200])
        st = cmd("kernelslot status", b"slot_b", 10)
        ok1 = rc == 0 and "OK slot=b activated" in host and "preferred_slot=B" in st
        results.append(("signed upload committed + activated", ok1, host + st))
        # 2026-12-11: resumable upload -- the connection is cut once after
        # 100 KB; the board keeps the partial upload and listens again, the
        # uploader reconnects and the board answers "AT <offset>": only the
        # rest is sent, and the commit (full SD readback + signed digest)
        # must still verify.
        rimg = os.path.join(tmp, "resume.img")
        open(rimg, "wb").write(with_ident(260 * 1024 + 77))
        rrc, rhost, rboard = upload(rimg, key, ("--pq", "no", "--drop-after", "100000"))
        m = re.search(r"resuming the interrupted upload at byte (\d+)", rboard)
        resumed_at = int(m.group(1)) if m else -1
        print(f"  resume: board resumed at {resumed_at}; host rc={rrc}")
        results.append(("dropped upload resumed where it stopped and committed",
                        rrc == 0 and "OK slot" in rhost and 0 < resumed_at <= 100000 and "board has" in rhost, rhost[-600:] + rboard[-900:]))

        img2 = os.path.join(tmp, "evil.img")
        open(img2, "wb").write(os.urandom(64 * 1024))
        rc, host, board = upload(img2, rogue, ("--pq", "no"))
        results.append(("image signed by an untrusted key refused", rc != 0 and "FAIL signature" in host, host + board))

        # header claims more bytes than are sent: the board must not commit
        # (connection ends inside the image)
        trunc = os.path.join(tmp, "trunc.img")
        data = os.urandom(32 * 1024)
        open(trunc, "wb").write(data)
        import hashlib, struct, socket, ssl
        sys.path.insert(0, os.path.join(REPO, "test"))
        import kernel_sign
        mark = len(state["buf"])
        q.stdin.write(b"kernelupload net\r")
        q.stdin.flush()
        pump(10, b"waiting for the uploader", mark)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.check_hostname = False
        ctx.load_verify_locations(os.path.join(pki, "ca_cert.pem"))
        ctx.load_cert_chain(os.path.join(pki, "client_cert.pem"), os.path.join(pki, "client_key.pem"))
        s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), timeout=120))
        sig = kernel_sign.load_key(key).sign(kernel_sign.signed_message(data + b"x" * 1000))
        s.sendall(b"DKU1" + struct.pack("<II", len(data) + 1000, 0) + hashlib.sha256(data + b"x" * 1000).digest() + sig)
        s.sendall(data)
        s.close()
        pump(45, b"connection ended after", mark)
        board = state["buf"][mark:].decode(errors="replace")
        results.append(("short stream (len mismatch) not committed", "connection ended after" in board and "OK slot" not in board, board))
        tm = re.search(r"target slot ([AB])\)", board)
        tslot = tm.group(1) if tm else "?"
        # 2026-11-30: the interrupted upload overwrote part of its target slot,
        # so that slot must no longer be marked ready (stage0 would otherwise
        # pick half-written data and fail its SHA-256 check).
        mark = len(state["buf"])
        cmd("kernelslot status", b"slot B:", 10)
        pump(2)
        st = state["buf"][mark:].decode(errors="replace")
        results.append(("interrupted upload leaves its target slot not-ready",
                        bool(re.search(r"slot %s: ready=0" % tslot, st)), st))

        # 2026-12-04: post-quantum hybrid (SLH-DSA-SHA2-128s alongside Ed25519)
        slh = os.path.join(tmp, "slh.pem")
        slh_rogue = os.path.join(tmp, "slh_rogue.pem")
        slh_pk = kernel_sign.slh_keygen(slh)
        kernel_sign.slh_keygen(slh_rogue)
        out = cmd(f"kernelsig setslh {slh_pk}", b"post-quantum key set", 30)
        pqimg = os.path.join(tmp, "pq.img")
        open(pqimg, "wb").write(with_ident(48 * 1024 + 7))
        rc, host, board = upload(pqimg, key, ("--pq", "no"))
        results.append(("PQ key provisioned: an Ed25519-only (DKU1) upload is refused", rc != 0 and "post-quantum" in host, host + board))
        rc, host, board = upload(pqimg, key, ("--pq", "yes", "--slh-key", slh_rogue))
        results.append(("SLH-DSA signature by another key refused", rc != 0 and "post-quantum" in host, host + board))
        rc, host, board = upload(pqimg, key, ("--pq", "yes", "--slh-key", slh))
        results.append(("hybrid Ed25519 + SLH-DSA (DKU2) upload committed", rc == 0 and "OK slot" in host and "SLH-DSA-SHA2-128s) valid" in board, host + board))
        cmd("kernelsig clearslh", b"post-quantum key removed", 120)   # an SD key-store rewrite: slow under a parallel suite
        rc, host, board = upload(pqimg, key, ("--pq", "no"))
        results.append(("after clearslh, Ed25519 alone is accepted again", rc == 0 and "OK slot" in host, host + board))
        # 2026-12-06: every SD transfer came from the task holding the
        # DharaFS mutex (sd_lock_assert), uploads included
        out = cmd("tasks", b"mutex 3", 20)
        results.append(("no SD transfer without the DharaFS mutex (lock assertion)", "lock assert" not in out, out[-400:]))
        # 2026-12-11: and no unlock by a task that did not own the mutex
        results.append(("no mutex unlocked by a non-owner", "lock misuse" not in out, out[-400:]))
    finally:
        q.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    for name, good, detail in results:
        print(("[PASS] " if good else "[FAIL] ") + name)
        if not good:
            print("   ", "\n    ".join(detail.strip().splitlines()[-12:]))
    ok = len(results) == 11 + ("--rxdrop" in sys.argv) + ("--sdmb" in sys.argv) and all(g for _, g, _ in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
