#!/usr/bin/env python3
"""QEMU test: MQTT QoS 0/1/2 accounting against a SCRIPTED broker (2026-12-22).

A real broker (qemu_mqtt_test, Mosquitto) never misbehaves, so the cases
that make QoS 1/2 hard never happen there. Here a broker written in this
file plays exact scripts and checks, packet by packet, what the board sends
back:

  sub q2   PUBLISH id 7, the same again with DUP, PUBLISH id 8, PUBREL 7,
           PUBREL 7 again, PUBREL 8, then PUBLISH id 7 again (a NEW message:
           the id was released) and its PUBREL.
           Board: PUBREC 7, PUBREC 7, PUBREC 8, PUBCOMP 7, PUBCOMP 7,
           PUBCOMP 8, PUBREC 7, PUBCOMP 7; "a", "b", "c" each printed once;
           "duplicates suppressed 1", nothing awaiting PUBREL.
  sub q1   a QoS 1 PUBLISH with the DUP flag: delivered and PUBACKed (at least
           once is allowed to repeat), counted as DUP.
  pub q2   broker answers PUBREC twice, then PUBCOMP: board sends PUBREL for
           each PUBREC and reports delivered exactly once.
  pub q1   PUBACK for a different id first, then the right one: confirmed
           only by the right id.
  pub q1   no PUBACK at all: "UNCONFIRMED", counted, never "acknowledged".
  pub q2   PUBREC but no PUBCOMP: "UNCONFIRMED".
  pub q0   sent, "no acknowledgement exists by design".
  bad      PUBREL with flags 0000 (must be 0010), a QoS 1 PUBLISH with packet
           id 0, 33 QoS 2 messages never released (window 32): each closes the
           connection as malformed (MQTT 4.8).

Finally `mqtt stats` must match what the scripts did, the console must still
answer and the guest log must hold no fault.

Usage: python3 test/qemu_mqtt_qos_test.py build/dhruva.elf
"""
import os
import queue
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
from qemu_netfuzz_test import FAULTS  # noqa: E402

PORT = 11894


def remlen(n):
    out = bytearray()
    while True:
        d, n = n % 128, n // 128
        out.append(d | (0x80 if n else 0))
        if not n:
            return bytes(out)


def pkt(t, flags, body):
    return bytes([(t << 4) | flags]) + remlen(len(body)) + body


def publish(qos, pid, topic, payload, dup=False):
    body = struct.pack(">H", len(topic)) + topic.encode() + (struct.pack(">H", pid) if qos else b"") + payload.encode()
    return pkt(3, (8 if dup else 0) | (qos << 1), body)


def ack(t, pid, flags=0):
    return pkt(t, flags, struct.pack(">H", pid))


CONNACK = pkt(2, 0, b"\x00\x00")
NAMES = {1: "CONNECT", 3: "PUBLISH", 4: "PUBACK", 5: "PUBREC", 6: "PUBREL", 7: "PUBCOMP", 8: "SUBSCRIBE", 12: "PINGREQ", 14: "DISCONNECT"}


class Conn:
    """one board connection: read whole packets, send raw bytes"""
    def __init__(self, s):
        self.s = s
        self.buf = b""
        s.settimeout(15)

    def read(self, timeout=15):
        self.s.settimeout(timeout)
        while True:
            if len(self.buf) >= 2:
                n, mul, p = 0, 1, 1
                while p < len(self.buf) and p < 5:
                    b = self.buf[p]
                    n += (b & 127) * mul
                    mul *= 128
                    p += 1
                    if not b & 128:
                        break
                if p + n <= len(self.buf) and not (self.buf[p - 1] & 128):
                    raw = self.buf[:p + n]
                    self.buf = self.buf[p + n:]
                    return raw[0] >> 4, raw[0] & 15, raw[p:]
            try:
                c = self.s.recv(4096)
            except OSError:
                return None
            if not c:
                return None
            self.buf += c

    def read_type(self, want, timeout=15):
        """the next packet that is not a PINGREQ"""
        while True:
            r = self.read(timeout)
            if r is None or r[0] != 12:
                return r

    def send(self, b):
        self.s.sendall(b)


class Broker(threading.Thread):
    """runs scripts[i](conn, log) for the i-th connection"""
    def __init__(self, scripts):
        super().__init__(daemon=True)
        self.scripts = scripts
        self.results = queue.Queue()
        self.ls = socket.socket()
        self.ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.ls.bind(("127.0.0.1", PORT))
        self.ls.listen(2)

    def run(self):
        for name, script in self.scripts:
            try:
                c, _ = self.ls.accept()
            except OSError:
                return
            conn = Conn(c)
            log = []
            try:
                r = conn.read()
                if r is None or r[0] != 1:
                    raise AssertionError("expected CONNECT, got %r" % (r,))
                conn.send(CONNACK)
                script(conn, log)
                ok = True
            except AssertionError as e:
                log.append("ASSERT: %s" % e)
                ok = False
            except Exception as e:  # noqa: BLE001
                log.append("ERROR: %r" % e)
                ok = False
            finally:
                time.sleep(0.5)
                c.close()
            self.results.put((name, ok, log))


def expect(conn, log, t, pid=None, flags=None):
    r = conn.read_type(t)
    if r is None:
        raise AssertionError(f"expected {NAMES[t]} {pid}, connection ended")
    rt, rf, body = r
    got_pid = struct.unpack(">H", body[:2])[0] if len(body) >= 2 else None
    log.append(f"board -> {NAMES.get(rt, rt)} {got_pid if rt in (4, 5, 6, 7) else ''} flags={rf}")
    if rt != t or (pid is not None and got_pid != pid) or (flags is not None and rf != flags):
        raise AssertionError(f"expected {NAMES[t]} {pid} flags={flags}, got {NAMES.get(rt, rt)} {got_pid} flags={rf}")
    return body


def expect_closed(conn, log, within=10):
    """the board must close (DISCONNECT then FIN, or FIN) without acking anything"""
    end = time.time() + within
    while time.time() < end:
        r = conn.read(max(0.5, end - time.time()))
        if r is None:
            return
        if r[0] in (4, 5, 7):
            raise AssertionError(f"board acknowledged ({NAMES[r[0]]}) instead of closing")
        if r[0] == 14:
            log.append("board -> DISCONNECT")
    raise AssertionError("board kept the connection open")


def sub_prologue(conn, log, granted):
    body = expect(conn, log, 8)
    pid = struct.unpack(">H", body[:2])[0]
    conn.send(pkt(9, 0, struct.pack(">HB", pid, granted)))


# ---- the scripts ----------------------------------------------------------

def s_sub_q2(conn, log):
    sub_prologue(conn, log, 2)
    conn.send(publish(2, 7, "t/q2", "a"))
    expect(conn, log, 5, 7)
    conn.send(publish(2, 7, "t/q2", "a", dup=True))     # retransmission: must NOT deliver again
    expect(conn, log, 5, 7)
    conn.send(publish(2, 8, "t/q2", "b"))
    expect(conn, log, 5, 8)
    conn.send(ack(6, 7, 2))
    expect(conn, log, 7, 7)
    conn.send(ack(6, 7, 2))                              # PUBREL retransmitted: PUBCOMP again
    expect(conn, log, 7, 7)
    conn.send(ack(6, 8, 2))
    expect(conn, log, 7, 8)
    conn.send(publish(2, 7, "t/q2", "c"))                # id 7 reused after release: a NEW message
    expect(conn, log, 5, 7)
    conn.send(ack(6, 7, 2))
    expect(conn, log, 7, 7)


def s_sub_q1_dup(conn, log):
    sub_prologue(conn, log, 1)
    conn.send(publish(1, 3, "t/q1", "d", dup=True))
    expect(conn, log, 4, 3)


def s_pub_q2_rec_twice(conn, log):
    body = expect(conn, log, 3)
    pid = struct.unpack(">H", body[2 + struct.unpack(">H", body[:2])[0]:][:2])[0]
    conn.send(ack(5, pid))
    expect(conn, log, 6, pid, flags=2)
    conn.send(ack(5, pid))                               # PUBREC repeated: PUBREL again
    expect(conn, log, 6, pid, flags=2)
    conn.send(ack(7, pid))


def s_pub_q1_wrong_then_right(conn, log):
    body = expect(conn, log, 3)
    pid = struct.unpack(">H", body[2 + struct.unpack(">H", body[:2])[0]:][:2])[0]
    conn.send(ack(4, (pid + 1) & 0xFFFF or 1))
    time.sleep(0.5)
    conn.send(ack(4, pid))


def s_pub_q1_silent(conn, log):
    expect(conn, log, 3)
    time.sleep(12)                                      # board gives up after 10 s


def s_pub_q2_no_comp(conn, log):
    body = expect(conn, log, 3)
    pid = struct.unpack(">H", body[2 + struct.unpack(">H", body[:2])[0]:][:2])[0]
    conn.send(ack(5, pid))
    expect(conn, log, 6, pid, flags=2)
    time.sleep(12)


def s_pub_q0(conn, log):
    _, flags, _ = conn.read_type(3) or (None, None, None)
    if flags is None or (flags >> 1) & 3 != 0:
        raise AssertionError(f"expected a QoS 0 PUBLISH, flags={flags}")
    log.append("board -> PUBLISH q0")


def s_bad_pubrel_flags(conn, log):
    sub_prologue(conn, log, 2)
    conn.send(publish(2, 9, "t/bad", "x"))
    expect(conn, log, 5, 9)
    conn.send(ack(6, 9, 0))                              # flags 0000: malformed
    expect_closed(conn, log)


def s_bad_pid0(conn, log):
    sub_prologue(conn, log, 1)
    conn.send(publish(1, 0, "t/bad", "y"))               # QoS 1 with packet id 0: malformed
    expect_closed(conn, log)


def s_window_overflow(conn, log):
    sub_prologue(conn, log, 2)
    for k in range(1, 33):
        conn.send(publish(2, k, "t/win", f"w{k}"))
        expect(conn, log, 5, k)
    conn.send(publish(2, 33, "t/win", "w33"))            # 33rd unreleased: the board's window is 32
    expect_closed(conn, log)                             # no PUBREC: it would promise a delivery


SCRIPTS = [
    ("sub q2: retransmission suppressed, PUBREL repeat, id reuse", s_sub_q2),
    ("sub q1: DUP delivery acked", s_sub_q1_dup),
    ("pub q2: PUBREC repeated -> PUBREL each time, then PUBCOMP", s_pub_q2_rec_twice),
    ("pub q1: only the right PUBACK id confirms", s_pub_q1_wrong_then_right),
    ("pub q1: no PUBACK -> unconfirmed", s_pub_q1_silent),
    ("pub q2: no PUBCOMP -> unconfirmed", s_pub_q2_no_comp),
    ("pub q0: sent, no acknowledgement", s_pub_q0),
    ("bad: PUBREL flags 0000 -> close", s_bad_pubrel_flags),
    ("bad: QoS 1 packet id 0 -> close", s_bad_pid0),
    ("bad: 33 unreleased QoS 2 -> close", s_window_overflow),
]
B = f"10.0.2.2:{PORT} plain"
COMMANDS = [
    f"mqtt sub {B} q2 t/q2 6",
    f"mqtt sub {B} q1 t/q1 3",
    f"mqtt pub {B} q2 t/p2 two",
    f"mqtt pub {B} q1 t/p1 one",
    f"mqtt pub {B} q1 t/p1 silent",
    f"mqtt pub {B} q2 t/p2 nocomp",
    f"mqtt pub {B} q0 t/p0 zero",
    f"mqtt sub {B} q2 t/bad 6",
    f"mqtt sub {B} q1 t/bad 6",
    f"mqtt sub {B} q2 t/win 20",
]


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="mqos_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    broker = Broker(SCRIPTS)
    broker.start()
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
            return st["buf"][m:].decode(errors="replace").replace("\r", "")

    def wait(m, until, sec):
        end = time.time() + sec
        while time.time() < end:
            if until in since(m):
                return True
            time.sleep(0.2)
        return False

    def cmd(line, until, sec=30):
        m = mark()
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        wait(m, until, sec)
        time.sleep(0.5)
        return since(m)

    try:
        check(wait(0, "recovery scan complete", 180), "guest up, file system ready")
        for _ in range(30):
            if "BOUND" in cmd("ifconfig", "BOUND", 10):
                break
            time.sleep(2)
        outs = []
        for (name, _), line in zip(SCRIPTS, COMMANDS):
            ends = ("message(s)", "mqtt: published", "UNCONFIRMED", "malformed", "mqtt: the PUBLISH")
            m = mark()
            q.stdin.write((line + "\r").encode())
            q.stdin.flush()
            end = time.time() + 40
            while time.time() < end and not any(e in since(m) for e in ends):
                time.sleep(0.2)
            time.sleep(1.0)
            out = since(m)
            outs.append(out)
            try:
                rname, rok, log = broker.results.get(timeout=20)
            except queue.Empty:
                rname, rok, log = name, False, ["broker script did not finish"]
            check(rok, f"broker side: {rname}", "\n".join(log))

        o = outs
        check(o[0].count("mqtt: t/q2 a\n") == 1 and o[0].count("mqtt: t/q2 b\n") == 1 and o[0].count("mqtt: t/q2 c\n") == 1
              and "3 message(s) received (q0 0, q1 0, q2 3; duplicates suppressed 1; QoS 2 awaiting PUBREL 0)" in o[0],
              "sub q2: a, b, c delivered exactly once; the retransmission suppressed; nothing awaiting PUBREL", o[0])
        check("mqtt: t/q1 d\n" in o[1] and "1 message(s) received (q0 0, q1 1, q2 0" in o[1], "sub q1: the DUP message delivered (at least once)", o[1])
        check("delivered exactly once: PUBREC, PUBREL, PUBCOMP (QoS 2)" in o[2], "pub q2: confirmed after the repeated PUBREC", o[2])
        check("acknowledged by the broker (QoS 1)" in o[3], "pub q1: confirmed by the right PUBACK id", o[3])
        check("UNCONFIRMED (QoS 1)" in o[4] and "acknowledged" not in o[4], "pub q1 without PUBACK: reported UNCONFIRMED, never acknowledged", o[4])
        check("did not complete" in o[5] and "UNCONFIRMED" in o[5] and "exactly once" not in o[5], "pub q2 without PUBCOMP: reported UNCONFIRMED", o[5])
        check("QoS 0: sent; no acknowledgement exists by design" in o[6], "pub q0: sent, no acknowledgement claimed", o[6])
        for k, label in ((7, "PUBREL with flags 0000"), (8, "QoS 1 PUBLISH with packet id 0"), (9, "33 unreleased QoS 2 messages")):
            check("malformed packet from the broker -- connection closed" in o[k], f"{label}: connection closed as malformed", o[k])

        out = cmd("mqtt stats", "malformed ", 10).replace("\n", " ")
        mm = re.search(r"q0 (\d+) sent .*?\| q1 (\d+) sent, (\d+) PUBACK \| q2 (\d+) sent, (\d+) PUBREC, (\d+) PUBCOMP \| unconfirmed (\d+)"
                       r".*?q0 (\d+) \| q1 (\d+) \(DUP flag (\d+)\) \| q2 (\d+) \(duplicates suppressed (\d+), PUBREL answered (\d+)\) \| malformed (\d+)", out)
        # published: q0 1 | q1 2 sent ("one", "silent"), 1 PUBACK | q2 2 sent ("two", "nocomp"),
        #   2 PUBREC (a repeat counts once), 1 PUBCOMP | unconfirmed 2 ("silent", "nocomp")
        # received: q0 0 | q1 1 (DUP 1) | q2 3 + 1 ("x") + 32 (window) = 36, suppressed 1,
        #   PUBREL answered 4 (7, 7, 8, 7) | malformed 3
        exp = ("1", "2", "1", "2", "2", "1", "2", "0", "1", "1", "36", "1", "4", "3")
        check(mm is not None and mm.groups() == exp,
              "`mqtt stats` matches the scripts (sent/confirmed/unconfirmed/received/suppressed/malformed)",
              out + "\n  parsed: " + repr(mm.groups() if mm else None) + "\n  expected: " + repr(exp))
        out = cmd("echo alive", "alive", 10)
        check("alive" in out, "console answers")
        f = [x for x in FAULTS if x in since(0)]
        check(not f, f"no fault in the guest log ({', '.join(f) if f else 'none'})", since(0)[-1500:] if f else "")
    finally:
        q.kill()
        q.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print("mqtt qos:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
