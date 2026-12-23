#!/usr/bin/env python3
"""QEMU test: the board as a CLIENT against hostile servers (2026-12-22).

qemu_netfuzz_test covers the servers anyone can reach (sshd, tlsd). This one
covers what the board parses when IT connects out: a fake MQTT broker and a
fake TLS server on the PC answer the board's `mqtt` command with seeded
malformed data --

  - MQTT (plain): CONNACK / SUBACK / PUBLISH with hostile remaining lengths
    (5-byte encodings, larger than sent), topic lengths past the packet end,
    QoS 3, wrong packet types, truncation, random bytes, a flood of PUBLISHes
  - TLS (`mqtt ... tls`): a ServerHello mutated in every length field, the
    HelloRetryRequest random, an unknown group / cipher, a key share of the
    wrong size, an alert, oversized records, then garbage "encrypted" records

After every batch the guest must still answer; at the end the guest log must
hold no fault (FATAL, Data/Prefetch Abort, undefined instruction, SENTINEL,
a contained task fault). FUZZ_SEED / FUZZ_MQTT / FUZZ_TLS override the seed
and the case counts. (DNS is not covered: QEMU's user network answers DNS
itself.)

Usage: python3 test/qemu_clientfuzz_test.py build/dhruva.elf
"""
import os
import random
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402
from qemu_netfuzz_test import mutate, FAULTS  # noqa: E402

MQTT_PORT, TLS_PORT = 11893, 18893


def remlen(n):
    out = bytearray()
    while True:
        d = n % 128
        n //= 128
        out.append(d | (0x80 if n else 0))
        if not n:
            return bytes(out)


def mqtt_reply(rnd):
    """What the hostile broker sends after the board's CONNECT."""
    kind = rnd.randrange(8)
    if kind == 0:
        return bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(1, 300)))
    if kind == 1:   # remaining length larger than what follows / 5-byte encoding
        return bytes([0x20]) + rnd.choice([b"\xff\xff\xff\xff\x7f", b"\x80\x80\x80\x80\x80", remlen(rnd.randrange(3, 100000))]) + b"\x00\x00"
    connack = b"\x20\x02\x00" + bytes([rnd.choice([0, 0, 0, 1, 5, 0xFF])])
    if kind == 2:
        return mutate(connack, rnd)
    suback = b"\x90\x03\x00\x01" + bytes([rnd.choice([0, 1, 0x80, 0x03, 0xFF])])
    pubs = b""
    for _ in range(rnd.randrange(1, 40)):
        topic = bytes(rnd.getrandbits(8) % 96 + 32 for _ in range(rnd.randrange(0, 200)))
        tl = rnd.choice([len(topic), len(topic) + 50, 0xFFFF, 0])
        qos = rnd.choice([0, 1, 2, 3])
        body = struct.pack(">H", tl) + topic + (struct.pack(">H", rnd.getrandbits(16)) if qos else b"") + bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(0, 600)))
        pkt = bytes([0x30 | (qos << 1)]) + remlen(len(body)) + body
        pubs += mutate(pkt, rnd) if rnd.random() < 0.5 else pkt
    if kind == 3:
        return connack + mutate(suback, rnd) + pubs
    if kind == 4:
        return connack + suback + pubs
    if kind == 5:   # wrong packet types, PINGRESP storms
        return connack + bytes(rnd.choice([0x00, 0xF0, 0xD0, 0x40]) for _ in range(rnd.randrange(1, 200)))
    if kind == 6:
        return connack[:rnd.randrange(1, 4)]
    return mutate(connack + suback + pubs, rnd, rnd.randrange(1, 20))


def server_hello(rnd, client_hello):
    """A TLS 1.3 ServerHello (+ junk records) to mutate."""
    sid = b""
    if len(client_hello) > 44 + 5:
        sl = client_hello[5 + 38]
        sid = client_hello[5 + 39:5 + 39 + sl]
    group = rnd.choice([0x001D, 0x001D, 0x11EC, 0x0017, 0x1234])
    share = bytes(rnd.getrandbits(8) for _ in range(rnd.choice([32, 32, 31, 0, 1120, 65])))
    ks = struct.pack(">HH", group, len(share)) + share
    exts = struct.pack(">HH", 43, 2) + b"\x03\x04" + struct.pack(">HH", 51, len(ks)) + ks
    rand = b"\xcf\x21\xad\x74\xe5\x9a\x61\x11\xbe\x1d\x8c\x02\x1e\x65\xb8\x91\xc2\xa2\x11\x16\x7a\xbb\x8c\x5e\x07\x9e\x09\xe2\xc8\xa8\x33\x9c" \
        if rnd.random() < 0.1 else bytes(rnd.getrandbits(8) for _ in range(32))
    body = b"\x03\x03" + rand + bytes([len(sid)]) + sid + struct.pack(">H", rnd.choice([0x1303, 0x1303, 0x1301])) + b"\x00" + struct.pack(">H", len(exts)) + exts
    hs = b"\x02" + struct.pack(">I", len(body))[1:] + body
    rec = b"\x16\x03\x03" + struct.pack(">H", len(hs)) + hs
    junk = b""
    for _ in range(rnd.randrange(0, 5)):
        n = rnd.choice([17, 100, 2000, 16640, 16641, 0])
        junk += b"\x17\x03\x03" + struct.pack(">H", n) + bytes(rnd.getrandbits(8) for _ in range(min(n, 3000)))
    k = rnd.randrange(6)
    if k == 0:
        return bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(1, 400)))
    if k == 1:
        return b"\x15\x03\x03\x00\x02\x02" + bytes([rnd.getrandbits(8)])   # alert
    if k == 2:
        return rec[:rnd.randrange(1, len(rec))]
    return mutate(rec + junk, rnd, rnd.randrange(1, 12))


class FakeServer(threading.Thread):
    """Accepts connections; for each, reads the client's first bytes and
    answers with responder(rnd, first_bytes); then closes."""
    def __init__(self, port, responder, seed):
        super().__init__(daemon=True)
        self.s = socket.socket()
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.s.bind(("127.0.0.1", port))
        self.s.listen(4)
        self.responder = responder
        self.rnd = random.Random(seed)
        self.count = 0

    def run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            try:
                c.settimeout(5)
                first = b""
                try:
                    first = c.recv(4096)
                except OSError:
                    pass
                c.sendall(self.responder(self.rnd, first))
                time.sleep(0.3)
            except OSError:
                pass
            finally:
                self.count += 1
                try:
                    c.close()
                except OSError:
                    pass


def main():
    elf = sys.argv[1]
    seed = int(os.environ.get("FUZZ_SEED", str(int(time.time()) & 0xFFFFFF)))
    n_mqtt = int(os.environ.get("FUZZ_MQTT", "60"))
    n_tls = int(os.environ.get("FUZZ_TLS", "20"))   # ~30 s each (ML-KEM keygen + handshake timeout)
    print(f"seed {seed}: {n_mqtt} MQTT broker cases, {n_tls} TLS server cases", flush=True)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="cfuzz_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    mq = FakeServer(MQTT_PORT, lambda r, first: mqtt_reply(r), seed)
    tl = FakeServer(TLS_PORT, server_hello, seed + 1)
    mq.start()
    tl.start()
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    st = {"buf": b""}
    lock = threading.Lock()

    def reader():
        while True:
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    return
                with lock:
                    st["buf"] += ch
    threading.Thread(target=reader, daemon=True).start()

    def mark():
        with lock:
            return len(st["buf"])

    def since(m):
        with lock:
            return st["buf"][m:].decode(errors="replace")

    def wait(m, until, sec):
        end = time.time() + sec
        while time.time() < end:
            if until in since(m):
                return True
            time.sleep(0.2)
        return False

    def mqtt_case(line, sec=25):
        """run one `mqtt` command; done once it has printed an `mqtt:` line
        and then been quiet for 3 s (its last lines vary with the failure)"""
        m = mark()
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = time.time() + sec
        last_len, last_change = m, time.time()
        while time.time() < end:
            n = mark()
            if n != last_len:
                last_len, last_change = n, time.time()
            elif "mqtt:" in since(m) and time.time() - last_change > 3:
                break
            time.sleep(0.2)
        return since(m)

    def cmd(line, until, sec=30):
        m = mark()
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        wait(m, until, sec)
        time.sleep(0.2)
        return since(m)

    try:
        check(wait(0, "recovery scan complete", 180), "guest up, file system ready")
        for _ in range(30):
            if "BOUND" in cmd("ifconfig", "BOUND", 10):
                break
            time.sleep(2)
        # a CA key so the TLS client gets as far as it can (no broker will match it)
        cmd("mqtt ca " + "11" * 32, "mqtt ca:", 20)

        for i in range(n_mqtt):
            mqtt_case(f"mqtt sub 10.0.2.2:{MQTT_PORT} plain fuzz/t 2")
            if i % 10 == 9:
                out = cmd("echo alive", "alive", 15)
                check("alive" in out, f"MQTT: console answers after {i + 1} hostile broker replies")
        check(mq.count >= n_mqtt * 0.9, f"MQTT: the fake broker served {mq.count} connections")

        for i in range(n_tls):
            mqtt_case(f"mqtt pub 10.0.2.2:{TLS_PORT} tls fuzz/t x")
            if i % 10 == 9:
                out = cmd("echo alive", "alive", 15)
                check("alive" in out, f"TLS client: console answers after {i + 1} hostile handshakes")
        check(tl.count >= n_tls * 0.9, f"TLS: the fake server served {tl.count} connections")

        out = cmd("tasks", "mutex 3", 20)
        check("lock assert" not in out, "no SD transfer without the DharaFS mutex")
        f = [x for x in FAULTS if x in since(0)]
        check(not f, f"no fault in the guest log ({', '.join(f) if f else 'none'})", since(0)[-1500:] if f else "")
    finally:
        q.kill()
        q.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print("clientfuzz:", "PASS" if ok else "FAIL", f"(seed {seed})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
