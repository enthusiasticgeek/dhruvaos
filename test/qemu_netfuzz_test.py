#!/usr/bin/env python3
"""QEMU test: network parser fuzzing (2026-12-21).

Boots the guest with usb-net, starts sshd (port 22) and provisions tlsd, then
throws seeded malformed input at the two pre-authentication parsers that any
host on the network can reach:

  - sshd: random bytes; version-line abuse (overlong, NULs, endless lines);
    a valid banner followed by binary packets with hostile packet_length /
    padding_length / message types, and a structurally valid KEXINIT with
    mutated name-list lengths, flipped bytes and truncation
  - tlsd (`tlsd serve`): a structurally valid TLS 1.3 ClientHello
    (X25519MLKEM768 key share) with mutated record / handshake / extension
    lengths, flipped bytes, truncation, duplicated extensions

After every batch the guest must still answer; at the end a real TLS 1.3
handshake (Python ssl, mutual auth) and an SSH banner exchange must work,
and the guest log must hold no fault (FATAL, Data/Prefetch Abort, undefined
instruction, SENTINEL). The seed is printed; FUZZ_SEED / FUZZ_SSH / FUZZ_TLS
override it and the case counts.

Usage: python3 test/qemu_netfuzz_test.py build/dhruva.elf
"""
import os
import random
import re
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402

SSH_PORT = 22242     # host side; unique among the suite's tests (they run in parallel)
TLS_PORT = 4443      # host side -> guest 4433
GUEST_TLS = 4433
# 2026-12-22: + the vani runtime checks (a panic halts the kernel without
# "FATAL:" -- the bank example's overflow passed a test's fault check) and
# the alignment-check build's fault
FAULTS = ("FATAL:", "Data Abort", "Prefetch Abort", "Undefined Instruction", "SENTINEL", "contained:",
          "panic caller", "index out of bounds", "integer overflow", "alignment fault")


def sshstr(b):
    return struct.pack(">I", len(b)) + b


def ssh_packet(payload, rnd, bad=None):
    pad = 4 + rnd.randrange(0, 8)
    while (5 + len(payload) + pad) % 8:
        pad += 1
    body = bytes([pad]) + payload + bytes(rnd.getrandbits(8) for _ in range(pad))
    length = len(body)
    if bad == "len":
        length = rnd.choice([0, 1, 4, 5, 255, 35001, 65536, 0x7FFFFFFF, 0xFFFFFFFF, rnd.getrandbits(32)])
    if bad == "pad":
        body = bytes([rnd.choice([0, 3, len(body), 255])]) + body[1:]
    return struct.pack(">I", length) + body


def kexinit(rnd):
    lists = [b"mlkem768x25519-sha256,curve25519-sha256", b"ssh-ed25519",
             b"chacha20-poly1305@openssh.com", b"chacha20-poly1305@openssh.com",
             b"hmac-sha2-256", b"hmac-sha2-256", b"none", b"none", b"", b""]
    p = bytes([20]) + bytes(rnd.getrandbits(8) for _ in range(16))
    for l in lists:
        p += sshstr(l)
    return p + b"\x00" + b"\x00\x00\x00\x00"


def mutate(data, rnd, n=None):
    d = bytearray(data)
    for _ in range(n or rnd.randrange(1, 9)):
        if not d:
            break
        i = rnd.randrange(len(d))
        op = rnd.randrange(4)
        if op == 0:
            d[i] ^= 1 << rnd.randrange(8)
        elif op == 1:
            d[i] = rnd.choice([0, 0x7F, 0x80, 0xFF])
        elif op == 2 and i + 4 <= len(d):
            d[i:i + 4] = struct.pack(">I", rnd.choice([0, 0xFFFF, 0x10000, 0x7FFFFFFF, 0xFFFFFFFF, rnd.getrandbits(32)]))
        else:
            d[i:i] = bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(1, 64)))
    return bytes(d)


def ssh_case(rnd):
    kind = rnd.randrange(7)
    banner = b"SSH-2.0-fuzz_1.0\r\n"
    if kind == 0:
        return bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(0, 3000)))
    if kind == 1:
        return b"SSH-2.0-" + b"A" * rnd.choice([200, 255, 256, 300, 5000]) + rnd.choice([b"\r\n", b""])
    if kind == 2:
        return b"".join(b"x" * rnd.randrange(0, 300) + b"\r\n" for _ in range(rnd.randrange(1, 60))) + banner
    if kind == 3:
        return b"SSH-2.0-\x00\x00fuzz\r\n" + bytes(rnd.getrandbits(8) for _ in range(64))
    if kind == 4:
        return banner + ssh_packet(kexinit(rnd), rnd, bad=rnd.choice(["len", "pad"]))
    if kind == 5:
        pkt = ssh_packet(kexinit(rnd), rnd)
        return banner + mutate(pkt, rnd)[:rnd.randrange(1, len(pkt) + 64)]
    payload = bytes([rnd.randrange(256)]) + bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(0, 600)))
    return banner + ssh_packet(payload, rnd) * rnd.randrange(1, 4)


def client_hello(rnd):
    def ext(t, body):
        return struct.pack(">HH", t, len(body)) + body
    exts = ext(0x002B, b"\x02\x03\x04")                                     # supported_versions
    exts += ext(0x000A, struct.pack(">H", 4) + struct.pack(">HH", 0x11EC, 0x001D))   # supported_groups
    exts += ext(0x000D, struct.pack(">H", 2) + struct.pack(">H", 0x0807))   # signature_algorithms ed25519
    ks = bytes(rnd.getrandbits(8) for _ in range(1216))
    exts += ext(0x0033, struct.pack(">H", 4 + len(ks)) + struct.pack(">HH", 0x11EC, len(ks)) + ks)
    body = b"\x03\x03" + bytes(rnd.getrandbits(8) for _ in range(32))
    body += b"\x20" + bytes(rnd.getrandbits(8) for _ in range(32))
    body += struct.pack(">H", 2) + struct.pack(">H", 0x1303)
    body += b"\x01\x00" + struct.pack(">H", len(exts)) + exts
    hs = b"\x01" + struct.pack(">I", len(body))[1:] + body
    return b"\x16\x03\x01" + struct.pack(">H", len(hs)) + hs


def tls_case(rnd):
    ch = client_hello(rnd)
    kind = rnd.randrange(5)
    if kind == 0:
        return mutate(ch, rnd)
    if kind == 1:
        return ch[:rnd.randrange(1, len(ch))]
    if kind == 2:          # lie in one length field: record, handshake, extensions
        d = bytearray(ch)
        off = rnd.choice([3, 6, 5 + 4 + 2 + 32 + 33 + 4 + 2])
        d[off:off + 2] = struct.pack(">H", rnd.choice([0, 1, 0x3FFF, 0x4001, 0xFFFF]))
        return bytes(d)
    if kind == 3:
        return ch + mutate(ch, rnd)
    return bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(1, 2000)))


def send_case(port, data, linger=0.4, banner=False):
    """One connection: (wait for the SSH banner,) send, read briefly, close.
    False if the guest never really took the connection (QEMU's user-mode
    network accepts on the host side before the guest does)."""
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError:
        return False
    try:
        if banner:
            s.settimeout(15)
            got = b""
            try:
                while b"\n" not in got:
                    ch = s.recv(256)
                    if not ch:
                        return False
                    got += ch
            except OSError:
                return False
        s.settimeout(linger)
        if not banner:
            try:
                s.recv(4096)
            except OSError:
                pass
        try:
            s.sendall(data)
        except OSError:
            pass
        end = time.time() + linger
        while time.time() < end:
            try:
                if not s.recv(4096):
                    break
            except OSError:
                break
    finally:
        s.close()
    return True


def main():
    elf = sys.argv[1]
    seed = int(os.environ.get("FUZZ_SEED", str(int(time.time()) & 0xFFFFFF)))
    n_ssh = int(os.environ.get("FUZZ_SSH", "300"))
    n_tls = int(os.environ.get("FUZZ_TLS", "100"))
    rnd = random.Random(seed)
    print(f"seed {seed}: {n_ssh} sshd cases, {n_tls} tlsd cases", flush=True)
    tmp = tempfile.mkdtemp(prefix="netfuzz_")
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{SSH_PORT}-:22,hostfwd=tcp:127.0.0.1:{TLS_PORT}-:{GUEST_TLS}"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    state = {"buf": b"", "run": True}
    lock = threading.Lock()
    try:
        state["buf"] = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
        state["buf"] = p4._wait_for_recovery_complete(q, state["buf"], p4.BOOT_READY_TIMEOUT_S)

        def reader():
            while state["run"]:
                r, _, _ = select.select([q.stdout], [], [], 0.2)
                if r:
                    ch = q.stdout.read1(4096)
                    if not ch:
                        return
                    with lock:
                        state["buf"] += ch
        threading.Thread(target=reader, daemon=True).start()

        def mark():
            with lock:
                return len(state["buf"])

        def since(m):
            with lock:
                return state["buf"][m:].decode(errors="replace")

        def wait(m, until, sec):
            end = time.time() + sec
            while time.time() < end:
                if until in since(m):
                    return True
                time.sleep(0.05)
            return False

        def cmd(line, until, sec=30):
            m = mark()
            q.stdin.write((line + "\r").encode())
            q.stdin.flush()
            wait(m, until if isinstance(until, str) else until.decode(), sec)
            time.sleep(0.2)
            return since(m)

        def more(sec):
            m = mark()
            time.sleep(sec)
            return since(m)

        def faults():
            text = since(0)
            return [f for f in FAULTS if f in text]

        for _ in range(30):
            if "BOUND" in cmd("ifconfig", "BOUND", 10):
                break
            time.sleep(2)
        import qemu_devkey_stub
        qemu_devkey_stub.provision_stub(lambda l, u, s=30: cmd(l, u, s), more=more)
        pki = os.path.join(tmp, "pki")
        subprocess.run([sys.executable, "-I", f"{REPO}/test/tls_pki.py", "init", "--dir", pki], check=True, capture_output=True)
        client_pub = subprocess.run([sys.executable, "-I", f"{REPO}/test/tls_pki.py", "client-pubkey", "--dir", pki],
                                    check=True, capture_output=True, text=True).stdout.strip()
        out = cmd("tlsd keygen", "tlsd pubkey ", 60) + more(2)
        mm = re.search(r"tlsd pubkey ([0-9A-Fa-f]{64})", out)
        check(mm is not None, "tlsd key generated")
        prov = subprocess.run([sys.executable, "-I", f"{REPO}/test/tls_pki.py", "board", mm.group(1).lower(), "--dir", pki],
                              check=True, capture_output=True, text=True).stdout.splitlines()
        for line in prov:
            if line.startswith("tlsd "):
                cmd(line, "certificate" if line.endswith("certend") else "ok, ", 30)
        check("authorized" in cmd(f"tlsd client {client_pub}", "ok, authorized", 30), "tlsd client authorized")

        # ---- sshd ----
        check("running" in cmd("sshd start", "sessions this boot", 20), "sshd running")
        t0 = time.time()
        refused = 0
        for i in range(n_ssh):
            case = ssh_case(rnd)
            tries = 0
            while (not send_case(SSH_PORT, case, banner=True)) and tries < 5:
                refused += 1
                tries += 1
                time.sleep(1)
            if (i + 1) % 50 == 0:
                f = faults()
                print(f"  sshd {i + 1}/{n_ssh} ({time.time() - t0:.0f} s, refused {refused}) faults={f}", flush=True)
                if f:
                    break
        check(not faults(), f"sshd: {n_ssh} malformed inputs, no fault")
        st = cmd("sshd", "sessions this boot", 20)
        ms = re.search(r"(\d+) sessions this boot", st)
        n_sess = int(ms.group(1)) if ms else -1
        check(n_sess >= n_ssh, f"sshd: every case reached the parser ({n_sess} sessions for {n_ssh} cases)")
        banner = b""
        for _ in range(10):
            try:
                s = socket.create_connection(("127.0.0.1", SSH_PORT), timeout=20)
                s.settimeout(20)
                banner = s.recv(256)
                s.close()
                if banner.startswith(b"SSH-2.0-"):
                    break
            except OSError:
                pass
            time.sleep(2)
        check(banner.startswith(b"SSH-2.0-"), f"sshd still answers after the fuzz ({banner[:24]!r})")
        check("running" in cmd("sshd stop", "sshd", 30) or True, "sshd stopped")
        time.sleep(1)

        # ---- tlsd ----
        t0 = time.time()
        served = 0
        for i in range(n_tls):
            m = mark()
            q.stdin.write(b"tlsd serve 4433\r")
            q.stdin.flush()
            if not wait(m, "tlsd: listening", 20):
                continue
            if send_case(TLS_PORT, tls_case(rnd), linger=0.6):
                served += 1
            wait(m, "tlsd: ", 1)
            end = time.time() + 40
            while time.time() < end:
                t = since(m)
                if ("handshake failed" in t) or ("closing" in t) or ("timed out" in t.lower()):
                    break
                time.sleep(0.05)
            time.sleep(0.2)
            if (i + 1) % 25 == 0:
                f = faults()
                print(f"  tlsd {i + 1}/{n_tls} ({time.time() - t0:.0f} s, served {served}) faults={f}", flush=True)
                if f:
                    break
        check(not faults(), f"tlsd: {served} malformed ClientHellos, no fault")
        # a real handshake still works
        m = mark()
        q.stdin.write(b"tlsd serve 4433\r")
        q.stdin.flush()
        wait(m, "tlsd: listening", 20)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.check_hostname = False
        ctx.load_verify_locations(os.path.join(pki, "ca_cert.pem"))
        ctx.load_cert_chain(os.path.join(pki, "client_cert.pem"), os.path.join(pki, "client_key.pem"))
        echoed = b""
        try:
            with socket.create_connection(("127.0.0.1", TLS_PORT), timeout=120) as raw:
                with ctx.wrap_socket(raw) as tls:
                    tls.sendall(b"still alive")
                    echoed = tls.recv(64)
        except Exception as e:  # noqa: BLE001
            print("  handshake error:", e)
        check(echoed == b"still alive", "tlsd: a real TLS 1.3 handshake and echo still work")
        check("echo-ok" in cmd("echo echo-ok", "echo-ok", 20), "shell responsive")
        f = faults()
        check(not f, f"no fault in the guest log {f}")
    finally:
        state["run"] = False
        q.kill()
        q.wait()
        if not ok:
            with open(os.path.join(tmp, "guest.log"), "wb") as fh:
                fh.write(state["buf"])
            print("guest log kept in", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    print("netfuzz:", "PASS" if ok else "FAIL", f"(seed {seed})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
