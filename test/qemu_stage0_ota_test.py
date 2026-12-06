#!/usr/bin/env python3
"""QEMU end-to-end test for stage0 updates over the network (`stage0 net`).

Builds a card image like the real one (MBR + FAT32 boot partition at sector
36864 holding config.txt + kernel.img), prepares it with
test/stage0_ota_prep.py, boots the kernel with usb-net, provisions TLS and
the signing key, then:
  1. `stage0 status` reports STAGE0A.IMG
  2. a signed stage0 -> OK, installed as STAGE0B.IMG
  3. signed with the KERNEL tag -> refused (signature)
  4. signed by an untrusted key -> refused
  5. a signed non-stage0 blob -> refused (marker)
  6. a second signed stage0 -> OK, back to STAGE0A.IMG
and afterwards, on the image itself: config.txt boots STAGE0A.IMG, both
files hold exactly the uploaded images (zero-padded), and the FAT is clean.

Usage: python3 test/qemu_stage0_ota_test.py build/dhruva.elf build/stage0.img
"""
import os
import re
import select
import struct
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402

PORT = 4434
PART = 36864
IMG_MB = 128


def make_card(path, old_stage0):
    total = IMG_MB * 2048
    with open(path, "wb") as f:
        f.truncate(IMG_MB * 1024 * 1024)
        mbr = bytearray(512)
        mbr[446:462] = bytes([0, 0, 0, 0, 0x0C, 0, 0, 0]) + struct.pack("<II", PART, total - PART)
        mbr[510:512] = b"\x55\xaa"
        f.seek(0)
        f.write(mbr)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    spec = f"{path}@@{PART * 512}"
    subprocess.run(["mformat", "-i", spec, "-F", "-c", "1", "-T", str(total - PART), "::"], check=True, env=env,
                   capture_output=True)
    tmp = tempfile.mkdtemp(prefix="s0card_")
    cfg = os.path.join(tmp, "config.txt")
    open(cfg, "w").write("kernel=kernel.img\ninit_uart_clock=3000000\nenable_uart=1\ndisable_splash=1\n")
    subprocess.run(["mcopy", "-i", spec, cfg, "::/config.txt"], check=True, env=env)
    subprocess.run(["mcopy", "-i", spec, old_stage0, "::/kernel.img"], check=True, env=env)


def card_file(path, name):
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    return subprocess.run(["mtype", "-i", f"{path}@@{PART * 512}", "::/" + name],
                          check=True, env=env, capture_output=True).stdout


def main() -> int:
    elf, stage0 = sys.argv[1], sys.argv[2]
    tmp = tempfile.mkdtemp(prefix="s0ota_")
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
    make_card(sd, stage0)
    seed = os.path.join(tmp, "seed.img")
    open(seed, "wb").write(os.urandom(4096))
    run(*py, f"{REPO}/test/kernel_slot_layout.py", sd, "seed", seed, "--slot", "a")
    print(run(*py, f"{REPO}/test/stage0_ota_prep.py", sd, stage0).strip())

    base = open(stage0, "rb").read()
    new1 = os.path.join(tmp, "s0_new1.img")
    open(new1, "wb").write(base + b"\0" * 16 + os.urandom(200))   # distinct, still a stage0
    new2 = os.path.join(tmp, "s0_new2.img")
    open(new2, "wb").write(base + b"\0" * 16 + os.urandom(300))
    junk = os.path.join(tmp, "junk.img")
    open(junk, "wb").write(os.urandom(4096))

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
        pump(sec, until, mark)
        return state["buf"][mark:].decode(errors="replace")

    def upload(path, *extra, signing_key=key):
        mark = len(state["buf"])
        q.stdin.write(b"stage0 net\r")
        q.stdin.flush()
        pump(15, b"waiting for the uploader", mark)
        r = subprocess.run([*py, f"{REPO}/test/stage0_upload_net.py", "127.0.0.1", path, "--port", str(PORT),
                            "--pki", pki, "--key", signing_key, *extra], capture_output=True, text=True, timeout=300)
        pump(6)
        return r.returncode, r.stdout + r.stderr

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
        cmd("tlsd keygen", b"tlsd pubkey ", 60)
        pump(3)
        board_pub = re.search(r"tlsd pubkey ([0-9A-Fa-f]{64})", state["buf"].decode(errors="replace")).group(1).lower()
        for line in run(*py, f"{REPO}/test/tls_pki.py", "board", board_pub, "--dir", pki).splitlines():
            if line.startswith("tlsd "):
                cmd(line, b"ok, " if not line.endswith("certend") else b"certificate", 30)
        cmd(f"tlsd client {client_pub}", b"ok, authorized", 30)
        cmd(f"kernelsig setkey {ksig_pub}", b"trusted kernel-signing key set", 30)

        st = cmd("stage0 status", b"updates so far", 20)
        results.append(("status reports STAGE0A.IMG after prep", "boots STAGE0A.IMG" in st, st))

        rc, out = upload(new1)
        results.append(("signed stage0 installed as STAGE0B.IMG", rc == 0 and "OK stage0 installed as STAGE0B.IMG" in out, out))
        rc, out = upload(new2, "--kernel-tag")
        results.append(("kernel-tag signature refused", rc != 0 and "FAIL signature" in out, out))
        rc, out = upload(new2, signing_key=rogue)
        results.append(("untrusted key refused", rc != 0 and "FAIL signature" in out, out))
        rc, out = upload(junk, "--no-marker-check")
        results.append(("non-stage0 image refused (marker)", rc != 0 and "not a stage0 image" in out, out))
        st = cmd("stage0 status", b"updates so far", 20)
        results.append(("refusals changed nothing (still STAGE0B.IMG)", "boots STAGE0B.IMG" in st, st))
        rc, out = upload(new2)
        results.append(("second stage0 installed as STAGE0A.IMG", rc == 0 and "OK stage0 installed as STAGE0A.IMG" in out, out))
    finally:
        q.kill()
        q.wait()

    cfg = card_file(sd, "config.txt")
    results.append(("config.txt boots STAGE0A.IMG, still one sector", b"kernel=STAGE0A.IMG" in cfg and len(cfg) == 512, cfg[:80].decode(errors="replace")))
    a_img = card_file(sd, "STAGE0A.IMG")
    b_img = card_file(sd, "STAGE0B.IMG")
    n2, n1 = open(new2, "rb").read(), open(new1, "rb").read()
    results.append(("STAGE0A.IMG == second upload (zero-padded)", a_img == n2 + b"\0" * (65536 - len(n2)), f"len {len(a_img)}"))
    results.append(("STAGE0B.IMG == first upload (zero-padded)", b_img == n1 + b"\0" * (65536 - len(n1)), f"len {len(b_img)}"))
    fsck = subprocess.run(["mdir", "-i", f"{sd}@@{PART * 512}", "::/"], capture_output=True, text=True,
                          env=dict(os.environ, MTOOLS_SKIP_CHECK="1"))
    results.append(("FAT still readable, all files listed", fsck.returncode == 0 and "STAGE0A" in fsck.stdout and "KERNEL" in fsck.stdout.upper(), fsck.stdout[-300:]))

    for name, good, detail in results:
        print(("[PASS] " if good else "[FAIL] ") + name)
        if not good:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-10:]))
    ok = all(g for _, g, _ in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
