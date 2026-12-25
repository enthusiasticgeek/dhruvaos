#!/usr/bin/env python3
"""QEMU test: a kernel update with no serial console (2026-12-22).

The board boots through stage0 from kernel slot A on a seeded card, with
usb-net (SSH on PORT, the upload on 4433). Everything the operator does goes
over the network:
  1. `ssh root@board kernelupload net` with a deliberately slow uploader and a
     tight `kernelupload netwindow`: the board stops the upload ("too slow"),
     the running kernel is unchanged, SSH answers again afterwards
  2. `ssh root@board kernelupload net reboot` + the signed real kernel image
     with --activate: OK, the board reboots by itself into slot B, which boots
     ON TRIAL, reaches the network (DHCP + router ARP) and confirms
  2b. (2026-12-25) `ssh root@board update pull https://.../kernel.suit reboot`:
     the board fetches a signed SUIT manifest and the same real kernel over
     HTTPS from this machine, installs it into slot A, reboots by itself;
     slot A boots on trial, reaches the network and confirms
  3. slot B activated again, then the board restarted WITHOUT a network
     device: the trial kernel never reaches the network, and after the trial
     window (`kernelslot trialwindow 100`) the board makes slot A active again
     and reboots into it by itself

Usage: python3 test/qemu_kernel_update_ssh_test.py build/stage0.elf build/dhruva_real_hw.img
"""
import base64
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402

PORT = 22232
UPORT = 14433
HPORT = 18453     # 2026-12-25: the HTTPS update server (step 2b)
PW = "Rootpw12345"


def main():
    stage0, kimg = sys.argv[1], sys.argv[2]
    tmp = tempfile.mkdtemp(prefix="kussh_")
    try:
        return run(tmp, stage0, kimg)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(tmp, stage0, kimg):
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    py = [sys.executable, "-I"]
    run_ = lambda *a: subprocess.run(list(a), check=True, capture_output=True, text=True).stdout
    pki = os.path.join(tmp, "tls")
    key = os.path.join(tmp, "ksig.pem")
    run_(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", pki)
    client_pub = run_(*py, f"{REPO}/test/tls_pki.py", "client-pubkey", "--dir", pki).strip()
    ksig_pub = re.search(r"([0-9a-f]{64})", run_(*py, f"{REPO}/test/kernel_sign.py", "keygen", "--key", key)).group(1)
    skey = os.path.join(tmp, "root")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", skey], check=True)
    spub = base64.b64decode(open(skey + ".pub").read().split()[1])[-32:].hex()
    # 2026-12-25 (step 2b): an HTTPS server with a certificate from the same CA,
    # serving a signed SUIT manifest and the real kernel in a DKU1 container
    import hashlib
    import http.server
    import ssl
    import struct
    import kernel_sign
    import suit_manifest as sm
    run_(*py, f"{REPO}/test/tls_pki.py", "server", "updates", "--dir", pki)
    ca_pub = run_(*py, f"{REPO}/test/tls_pki.py", "ca-pubkey", "--dir", pki).strip()
    kbytes = open(kimg, "rb").read()
    ksk = kernel_sign.load_key(key)
    served = {"/kernel.dku": b"DKU1" + struct.pack("<II", len(kbytes), 0) + hashlib.sha256(kbytes).digest()
              + ksk.sign(kernel_sign.signed_message(kbytes)) + kbytes}
    served["/kernel.suit"] = sm.envelope(ksk, 1, hashlib.sha256(kbytes).digest(), len(kbytes), f"https://10.0.2.2:{HPORT}/kernel.dku")

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self):
            body = served.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *a):
            pass
    hctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    hctx.minimum_version = ssl.TLSVersion.TLSv1_3
    hctx.load_cert_chain(os.path.join(pki, "server_updates_cert.pem"), os.path.join(pki, "server_updates_key.pem"))
    hsrv = http.server.ThreadingHTTPServer(("127.0.0.1", HPORT), H)
    hsrv.socket = hctx.wrap_socket(hsrv.socket, server_side=True)
    threading.Thread(target=hsrv.serve_forever, daemon=True).start()

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    run_(*py, f"{REPO}/test/kernel_slot_layout.py", sd, "seed", kimg, "--slot", "a")

    state = {"buf": b"", "q": None, "run": True}
    lock = threading.Lock()

    def start(net=True):
        args = [p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", stage0,
                "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"]
        if net:
            args += ["-device", "usb-net,netdev=n0",
                     "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:22,hostfwd=tcp:127.0.0.1:{UPORT}-:4433"]
        q = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        state["q"] = q

        def reader():
            while True:
                r, _, _ = select.select([q.stdout], [], [], 0.2)
                if r:
                    ch = q.stdout.read1(4096)
                    if not ch:
                        return
                    with lock:
                        state["buf"] += ch
        threading.Thread(target=reader, daemon=True).start()

    def stop():
        q = state["q"]
        if q:
            q.kill()
            q.wait()

    def mark():
        with lock:
            return len(state["buf"])

    def since(m):
        with lock:
            return state["buf"][m:].decode(errors="replace")

    def wait_for(m, needle, sec):
        end = time.time() + sec
        while time.time() < end:
            t = since(m)
            for n in (needle if isinstance(needle, (list, tuple)) else [needle]):
                if isinstance(n, bytes):
                    n = n.decode(errors="replace")
                if n in t:
                    return n
            time.sleep(0.3)
        return None

    def cmd(line, until, sec=30):
        m = mark()
        state["q"].stdin.write((line + "\r").encode())
        state["q"].stdin.flush()
        wait_for(m, until, sec)
        time.sleep(0.3)
        return since(m)

    askpass = os.path.join(tmp, "askpass.sh")
    with open(askpass, "w") as f:
        f.write("#!/bin/sh\necho '%s'\n" % PW)
    os.chmod(askpass, 0o700)

    def ssh(*args):
        env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
        c = ["ssh", "-p", str(PORT), "-i", skey, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "ConnectTimeout=120", "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1",
             "root@127.0.0.1", *args]
        r = subprocess.run(c, capture_output=True, text=True, timeout=300, env=env, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    def upload(*extra):
        r = subprocess.run([*py, f"{REPO}/test/kernel_upload_net.py", "127.0.0.1", kimg, "--port", str(UPORT),
                            "--pki", pki, "--key", key, "--pq", "no", *extra],
                           capture_output=True, text=True, timeout=900)
        return r.returncode, r.stdout + r.stderr

    try:
        start(net=True)
        m0 = 0
        check(wait_for(m0, "active_slot=A", 120) is not None, "stage0 boots slot A")
        check(wait_for(m0, "background device0 probe complete", 180) is not None, "kernel up")
        check(wait_for(m0, "recovery scan complete", 180) is not None, "file system ready (provisioning writes files)")
        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", "dhcp", 10):
            time.sleep(2)

        def more(sec):
            m = mark()
            time.sleep(sec)
            return since(m)
        import qemu_devkey_stub
        dk_secret = qemu_devkey_stub.provision_stub(cmd, more=more)
        cmd("tlsd keygen", "tlsd pubkey ", 60)
        time.sleep(2)
        board_pub = re.findall(r"tlsd pubkey ([0-9A-Fa-f]{64})", since(0))[-1].lower()
        prov = ""
        for line in run_(*py, f"{REPO}/test/tls_pki.py", "board", board_pub, "--dir", pki).splitlines():
            if line.startswith("tlsd "):
                prov += cmd(line, "ok, " if not line.endswith("certend") else "certificate", 30)
        check("certificate stored" in prov or "saved" in prov, "board certificate provisioned (tlsd certend)", prov[-600:])
        cmd(f"tlsd client {client_pub}", "ok, authorized", 30)
        out = cmd(f"kernelsig setkey {ksig_pub}", "trusted kernel-signing key set", 30)
        check("trusted kernel-signing key set" in out, "kernel-signing key provisioned")
        out = cmd(f"update ca {ca_pub}", "ca", 30)
        out = cmd(f"sshkey add 0 {spub}", "ok", 30)
        out = cmd(f"passwd root {PW}", "ok", 120)
        out = cmd("sshd start", "sessions this boot", 20)
        check("running" in out, "sshd running")
        out = cmd("kernelslot trialwindow 100", "to reach the network", 30)
        check("100 s after boot to reach the network" in out, "`kernelslot trialwindow 100` stored", out)

        # ---- 1. too slow: the window closes, nothing changes ----
        cmd("kernelupload netwindow 10 64", "netwindow:", 10)
        cmd("kernelupload netresume off", "netresume", 10)
        m = mark()
        rc, out = ssh("kernelupload net")
        check("this session ends now" in out, "`kernelupload net` over SSH: the session hands the network over", out)
        check(wait_for(m, "waiting for the uploader", 30) is not None, "the board waits for the uploader (sshd task)", since(m))
        urc, uout = upload("--rate", "40", "--record", "256", "--retries", "0")
        check(wait_for(m, "sshd: kernelupload net failed", 120) is not None and "too slow" in since(m),
              "a too-slow upload is stopped when its window closes", since(m)[-1500:] + uout[-500:])
        check(urc != 0, "the uploader reports the failure", uout)
        cmd("kernelupload netresume on", "netresume", 10)
        cmd("kernelupload netwindow 120 512", "netwindow:", 10)
        time.sleep(3)
        rc, out = ssh("kernelslot status")
        check(rc == 0 and "active_slot=A" in out, "SSH works again afterwards; slot A still active", out)

        # ---- 2. update + reboot over SSH: trial boot reaches the network ----
        m = mark()
        rc, out = ssh("kernelupload net reboot")
        check("reboots into the new kernel" in out, "`kernelupload net reboot` accepted", out)
        wait_for(m, "waiting for the uploader", 30)
        urc, uout = upload("--activate")
        check(urc == 0 and "OK slot=b activated" in uout, "signed upload committed + activated", uout[-800:])
        check(wait_for(m, "rebooting into it (trial boot)", 60) is not None, "the board reboots by itself", since(m)[-800:])
        check(wait_for(m, "active_slot=B", 120) is not None, "stage0 boots slot B", since(m)[-800:])
        check(wait_for(m, "trial boot of slot B", 180) is not None, "slot B boots on trial", since(m)[-1500:])
        check(wait_for(m, "trial kernel reached the network", 240) is not None, "the trial kernel reaches the network (DHCP + router)", since(m)[-1500:])
        check(wait_for(m, "trial boot confirmed good", 200) is not None, "the trial boot confirms", since(m)[-1500:])
        out = cmd("kernelslot status", "boot:", 20)
        check("active_slot=B" in out and "boot: confirmed" in out, "status: slot B active, boot confirmed", out)

        # ---- 2b. the board pulls the update itself: SSH `update pull ... reboot` ----
        # QEMU's stand-in OTP is RAM: the device key is gone after the reboot
        # (real fuses keep it), so the secrets stored with it are unreadable.
        # The same secret again gives the same device key; the SSH login and
        # the update keys are set again as an operator would on a fresh card.
        # the console logs out after inactivity (root has a password): log in
        out = cmd(f"login root {PW}", ["login ok", "incorrect", "not needed", "already"], 120)
        check("incorrect" not in out, "console login after the reboot", out)
        qemu_devkey_stub.provision_stub(cmd, secret=dk_secret, more=more)
        cmd(f"kernelsig setkey {ksig_pub}", "trusted kernel-signing key set", 30)
        cmd(f"update ca {ca_pub}", "ca", 30)
        cmd(f"sshkey add 0 {spub}", "ok", 30)
        cmd(f"passwd root {PW}", "ok", 120)
        # a password set on a console that was open locks it: log in again
        out = cmd(f"login root {PW}", ["login ok", "incorrect"], 120)
        check("login ok" in out, "console login with the password just set", out)
        out = cmd("sshd start", "sessions this boot", 20)     # sshd does not start by itself after the reboot
        check("running" in out, "sshd running again on the new kernel", out)
        time.sleep(3)
        m = mark()
        rc, out = ssh(f"update pull https://10.0.2.2:{HPORT}/kernel.suit reboot")
        check("this session ends now" in out, "`update pull ... reboot` over SSH: the session hands the network over", out)
        check(wait_for(m, "manifest OK -- signed by the trusted key, sequence 1", 120) is not None, "the board fetches and verifies the signed SUIT manifest", since(m)[-1500:])
        check(wait_for(m, "installed and activated (sequence 1)", 600) is not None, "the real kernel is pulled over HTTPS into slot A and activated", since(m)[-1500:])
        check(wait_for(m, "rebooting into the new kernel (trial boot)", 60) is not None, "the board reboots by itself", since(m)[-800:])
        check(wait_for(m, "active_slot=A", 120) is not None, "stage0 boots slot A", since(m)[-800:])
        check(wait_for(m, "trial boot of slot A", 180) is not None, "the pulled kernel boots on trial", since(m)[-1500:])
        check(wait_for(m, "trial boot confirmed good", 400) is not None, "the pulled kernel reaches the network and confirms", since(m)[-1500:])
        ms = mark()
        cmd("update status", "manifest sequence", 20)
        time.sleep(2)                                   # the number follows the words
        out = since(ms)
        check("installed manifest sequence 1" in out, "`update status`: sequence 1 remembered across the reboot", out)

        # ---- 3. a trial kernel with no network comes back by itself ----
        out = cmd("kernelslot activate b", "now active", 30)
        check("now active" in out, "slot B activated (now the one on trial)", out)
        stop()
        m = mark()
        start(net=False)
        check(wait_for(m, "active_slot=B", 120) is not None, "restarted without a network: stage0 boots slot B", since(m)[-800:])
        check(wait_for(m, "trial boot of slot B", 240) is not None, "slot B boots on trial", since(m)[-1500:])
        hit = wait_for(m, "did not reach the network in 100 s -- slot A is active again, rebooting", 300)
        check(hit is not None, "no network within the trial window: slot A made active again", since(m)[-1500:])
        with lock:   # from the revert line on (the reboot can be quicker than this check)
            m2 = state["buf"].find(b"slot A is active again, rebooting", m)
        check(wait_for(m2, "active_slot=A", 120) is not None, "the board reboots by itself into slot A", since(m2)[-800:])
        check(wait_for(m2, "boot confirmed good after 90 s", 240) is not None, "slot A: an ordinary boot, confirmed at 90 s", since(m2)[-1500:])
        full = since(0)
        check("lock assert" not in full, "no SD transfer without the DharaFS mutex")
    finally:
        stop()
        hsrv.shutdown()
        if not ok:   # the whole console, for diagnosis
            with open(os.path.join(REPO, "build", "kussh_guest.log"), "wb") as f:
                f.write(state["buf"])
            print("guest console saved to build/kussh_guest.log")

    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
