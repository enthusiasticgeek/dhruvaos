#!/usr/bin/env python3
"""QEMU end-to-end test: the board's MQTT client (`mqtt`, net/mqttc.vani)
against a real broker (Mosquitto) on this PC -- plain TCP, TLS 1.3 and mutual
TLS, key exchange X25519MLKEM768 (post-quantum hybrid; OpenSSL 3.5 on the
broker's side) (2026-12-22).

A throwaway CA (test/tls_pki.py) issues the broker's certificate and the
board's. Mosquitto runs as this user on 127.0.0.1 (QEMU's 10.0.2.2) with:
  11883 plain        18883 TLS (broker certificate)
  18884 mTLS (a client certificate from the CA is required)
  18885 TLS with a certificate from ANOTHER CA (the board must refuse it)
Checks: publish in each mode reaches a mosquitto_sub on the PC; the board
subscribes (plain and mTLS) and receives what mosquitto_pub sends; a broker
certificate from a foreign CA and an mTLS listener without a board
certificate are refused; nothing listening -> "refused".
Skipped (exit 0, "SKIP") when mosquitto is not installed.

Usage: python3 test/qemu_mqtt_test.py build/dhruva.elf
"""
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

MOSQ = "/usr/sbin/mosquitto"
PLAIN, TLS, MTLS, FOREIGN = 11883, 18883, 18884, 18885


def main():
    if not (os.path.exists(MOSQ) and shutil.which("mosquitto_sub")):
        print("SKIP: mosquitto not installed")
        return 0
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="mqtt_")
    try:
        return run(tmp, elf)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(tmp, elf):
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    py = [sys.executable, "-I"]
    run_ = lambda *a: subprocess.run(list(a), check=True, capture_output=True, text=True).stdout
    pki, other = os.path.join(tmp, "pki"), os.path.join(tmp, "other")
    run_(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", pki)
    run_(*py, f"{REPO}/test/tls_pki.py", "server", "broker", "--dir", pki)
    run_(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", other)
    run_(*py, f"{REPO}/test/tls_pki.py", "server", "rogue", "--dir", other)
    ca_pub = run_(*py, f"{REPO}/test/tls_pki.py", "ca-pubkey", "--dir", pki).strip()
    j = lambda *a: os.path.join(*a)
    conf = j(tmp, "mosquitto.conf")
    with open(conf, "w") as f:
        f.write(f"""per_listener_settings true
log_dest stdout
log_type all
listener {PLAIN} 127.0.0.1
allow_anonymous true
listener {TLS} 127.0.0.1
allow_anonymous true
certfile {j(pki, 'server_broker_cert.pem')}
keyfile {j(pki, 'server_broker_key.pem')}
tls_version tlsv1.3
listener {MTLS} 127.0.0.1
allow_anonymous true
cafile {j(pki, 'ca_cert.pem')}
certfile {j(pki, 'server_broker_cert.pem')}
keyfile {j(pki, 'server_broker_key.pem')}
require_certificate true
tls_version tlsv1.3
listener {FOREIGN} 127.0.0.1
allow_anonymous true
certfile {j(other, 'server_rogue_cert.pem')}
keyfile {j(other, 'server_rogue_key.pem')}
tls_version tlsv1.3
# 2026-12-23: the same listeners over IPv6 (QEMU's fec0::2 reaches the host's ::1)
listener {PLAIN} ::1
allow_anonymous true
listener {TLS} ::1
allow_anonymous true
certfile {j(pki, 'server_broker_cert.pem')}
keyfile {j(pki, 'server_broker_key.pem')}
tls_version tlsv1.3
listener {MTLS} ::1
allow_anonymous true
cafile {j(pki, 'ca_cert.pem')}
certfile {j(pki, 'server_broker_cert.pem')}
keyfile {j(pki, 'server_broker_key.pem')}
require_certificate true
tls_version tlsv1.3
listener {FOREIGN} ::1
allow_anonymous true
certfile {j(other, 'server_rogue_cert.pem')}
keyfile {j(other, 'server_rogue_key.pem')}
tls_version tlsv1.3
""")
    mlog = open(j(tmp, "mosquitto.log"), "w")
    broker = subprocess.Popen([MOSQ, "-c", conf], stdout=mlog, stderr=subprocess.STDOUT)
    time.sleep(1)
    # PC-side clients: CA chain checked; --insecure only skips the host-name
    # match (the test broker's certificate is named "broker", reached as 127.0.0.1)
    tls_args = {PLAIN: [], TLS: ["--cafile", j(pki, "ca_cert.pem"), "--insecure"],
                MTLS: ["--cafile", j(pki, "ca_cert.pem"), "--insecure", "--cert", j(pki, "client_cert.pem"), "--key", j(pki, "client_key.pem")]}

    def pc_sub(port, topic, secs=40):
        return subprocess.Popen(["mosquitto_sub", "-h", "127.0.0.1", "-p", str(port), "-t", topic, "-C", "1", "-W", str(secs), *tls_args[port]],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def pc_pub(port, topic, msg):
        return subprocess.run(["mosquitto_pub", "-h", "127.0.0.1", "-p", str(port), "-t", topic, "-m", msg, "-q", "1", *tls_args[port]],
                              capture_output=True, text=True, timeout=30)

    sd = j(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0,ipv4=on,ipv6=on"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    state = {"buf": b""}
    lock = threading.Lock()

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
            time.sleep(0.2)
        return None

    def cmd(line, until, sec=30):
        m = mark()
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        wait_for(m, until, sec)
        time.sleep(0.3)
        return since(m)

    try:
        check(wait_for(0, "background device0 probe complete", 180) is not None, "guest up")
        # files can be written once DharaFS's boot recovery scan is done
        check(wait_for(0, "recovery scan complete", 180) is not None, "file system ready")
        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", "dhcp", 10):
            time.sleep(2)

        def more(sec):
            m = mark()
            time.sleep(sec)
            return since(m)
        import qemu_devkey_stub
        qemu_devkey_stub.provision_stub(cmd, more=more)
        cmd("tlsd keygen", "tlsd pubkey ", 60)
        time.sleep(2)
        board_pub = re.findall(r"tlsd pubkey ([0-9A-Fa-f]{64})", since(0))[-1].lower()
        prov = ""
        for line in run_(*py, f"{REPO}/test/tls_pki.py", "board", board_pub, "--dir", pki).splitlines():
            if line.startswith("tlsd "):
                prov += cmd(line, "ok, " if not line.endswith("certend") else "certificate", 30)
        check("certificate saved" in prov, "board certificate (from the test CA) saved", prov[-400:])
        out = cmd("wifi selftest", "round trip (", 180)
        check("ML-KEM-768 keygen/encaps/decaps round trip (PASS)" in out, "ML-KEM-768 key generation + decapsulation round trip", out[-400:])
        # 2026-12-24: WiFi CCMP data path, and group replay per key ID (the
        # real board went deaf after a group rekey: one shared counter)
        check("CCMP data path" in out and re.search(r"CCMP data path[^\n]*\(PASS\)", out) is not None, "wifi selftest: CCMP data path", out[-400:])
        check(re.search(r"group replay per key ID[^\n]*\(PASS\)", out) is not None, "wifi selftest: group replay state per key ID (rekey overlap)", out[-400:])
        # 2026-12-31: a Message 3/4 the AP resends in the clear (our 4/4 lost)
        # gets through the parser; other unprotected data does not
        check("unprotected EAPOL from our AP accepted, other unprotected data refused (PASS)" in out, "wifi selftest: unprotected EAPOL accepted (resent Message 3/4), other unprotected data refused", out[-400:])
        out = cmd(f"mqtt ca {ca_pub}", "mqtt ca:", 30)
        check("trusted CA key set" in out, "`mqtt ca` stores the CA key", out)

        # ---- publish, each mode -> a subscriber on the PC
        for port, mode in ((PLAIN, "plain"), (TLS, "tls"), (MTLS, "mtls")):
            s = pc_sub(port, f"dhruva/{mode}")
            time.sleep(1.0)
            out = cmd(f"mqtt pub 10.0.2.2:{port} {mode} dhruva/{mode} hello-{mode} from the board", "mqtt: ", 60)
            out += cmd("", "zz", 1)
            try:
                got, _ = s.communicate(timeout=45)
            except subprocess.TimeoutExpired:
                s.kill()
                got = ""
            check("acknowledged by the broker (QoS 1)" in out, f"[{mode}] board publish acknowledged", out[-800:])
            check(f"hello-{mode} from the board" in got, f"[{mode}] the PC subscriber got the message", got)
            if mode != "plain":
                check("TLS 1.3 up (X25519MLKEM768 post-quantum hybrid" in out, f"[{mode}] TLS 1.3 with the post-quantum hybrid X25519MLKEM768 (broker certificate checked)", out[-600:])

        # ---- subscribe on the board, publish from the PC (plain, mTLS)
        for port, mode in ((PLAIN, "plain"), (MTLS, "mtls")):
            m = mark()
            q.stdin.write(f"mqtt sub 10.0.2.2:{port} {mode} dhruva/in/{mode} 25\r".encode())
            q.stdin.flush()
            subd = wait_for(m, "subscribed (granted QoS 1), waiting", 40) is not None
            check(subd, f"[{mode}] board subscribed", since(m)[-600:])
            for k in range(3):
                pc_pub(port, f"dhruva/in/{mode}", f"msg-{k}-for-{mode}")
            got = wait_for(m, f"msg-2-for-{mode}", 30) is not None
            wait_for(m, "message(s)", 40)
            t = since(m)
            check(got and all(f"mqtt: dhruva/in/{mode} msg-{k}-for-{mode}" in t for k in range(3)), f"[{mode}] board received all 3 PC messages", t[-800:])
            check("3 message(s) received" in t, f"[{mode}] subscription ended cleanly with the count", t[-300:])

        # ---- QoS 0 / 1 / 2, every message accounted for (2026-12-22)
        # board -> PC: 20 numbered messages per QoS; the PC subscriber (QoS 2,
        # so the delivered QoS is the publisher's) must see each seq exactly once
        N = 20
        for qos, port, mode in ((0, PLAIN, "plain"), (1, PLAIN, "plain"), (2, PLAIN, "plain"), (2, MTLS, "mtls")):
            topic = f"dhruva/burst/q{qos}/{mode}"
            s = subprocess.Popen(["mosquitto_sub", "-h", "127.0.0.1", "-p", str(port), "-t", topic, "-q", "2", "-C", str(N), "-W", "90", *tls_args[port]],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(1.0)
            out = cmd(f"mqtt burst 10.0.2.2:{port} {mode} q{qos} {topic} {N}", "mqtt: burst", 120) + cmd("", "zz", 1)
            try:
                got, _ = s.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                s.kill()
                got, _ = s.communicate()
            seqs = re.findall(r"seq=(\d+)/%d" % N, got)
            want = "confirmed (QoS 0 has no acknowledgement)" if qos == 0 else ("%d confirmed (PUBACK)" % N if qos == 1 else "%d confirmed (PUBCOMP)" % N)
            check(f"{N} of {N} sent" in out and want in out and " 0 unconfirmed" in out,
                  f"[q{qos} {mode}] board: {N} sent, " + ("no acknowledgement by design" if qos == 0 else f"all {N} confirmed, 0 unconfirmed"), out[-500:])
            check(sorted(int(x) for x in seqs) == list(range(1, N + 1)),
                  f"[q{qos} {mode}] the PC got seq 1..{N} each exactly once ({len(seqs)} messages)", got[-400:])
        # PC -> board at QoS 2: delivered exactly once, nothing left awaiting PUBREL
        for subq, pubq, n in ((2, 2, 10), (0, 2, 5), (1, 0, 5)):
            m = mark()
            q.stdin.write(f"mqtt sub 10.0.2.2:{PLAIN} plain q{subq} dhruva/qin/{subq}{pubq} 20\r".encode())
            q.stdin.flush()
            subd = wait_for(m, f"subscribed (granted QoS {subq})", 40) is not None
            for k in range(n):
                subprocess.run(["mosquitto_pub", "-h", "127.0.0.1", "-p", str(PLAIN), "-t", f"dhruva/qin/{subq}{pubq}", "-m", f"m{k}", "-q", str(pubq)],
                               capture_output=True, timeout=20)
            # the summary line's END ("...awaiting PUBREL n)"), not its start:
            # reading at "message(s) received" raced the rest of the line
            wait_for(m, "awaiting PUBREL", 40)
            time.sleep(0.5)
            t = since(m)
            dq = min(subq, pubq)     # MQTT: delivered at the lower of the two
            exp = [0, 0, 0]
            exp[dq] = n
            line = f"{n} message(s) received (q0 {exp[0]}, q1 {exp[1]}, q2 {exp[2]}; duplicates suppressed 0; QoS 2 awaiting PUBREL 0)"
            check(subd and line in t and all(t.count(f"mqtt: dhruva/qin/{subq}{pubq} m{k}\r") + t.count(f"mqtt: dhruva/qin/{subq}{pubq} m{k}\n") == 1 for k in range(n)),
                  f"[sub q{subq}, PC pub q{pubq}] {n} delivered exactly once at QoS {dq}, nothing awaiting PUBREL", t[-700:])
        out = cmd("mqtt stats", "malformed", 10)
        mm = re.search(r"q0 (\d+) sent .*?\| q1 (\d+) sent, (\d+) PUBACK \| q2 (\d+) sent, (\d+) PUBREC, (\d+) PUBCOMP \| unconfirmed (\d+)", out.replace("\r", "").replace("\n", " "))
        check(mm is not None and mm.group(2) == mm.group(3) and mm.group(4) == mm.group(5) == mm.group(6),
              "`mqtt stats` adds up: every q1 PUBLISH has its PUBACK, every q2 its PUBREC and PUBCOMP", out[-600:])

        # ---- the same over IPv6 (2026-12-23): QEMU's fec0::2 is the host's ::1.
        # The board must have its SLAAC address first.
        v6ok = False
        for _ in range(20):
            o6 = cmd("ip6", "dropped:", 10)
            if "/64 preferred" in o6:
                v6ok = True
                break
            time.sleep(2)
        check(v6ok, "IPv6: the board has a SLAAC address (router advertisement from QEMU)", o6[-600:])
        for port, mode in ((PLAIN, "plain"), (TLS, "tls"), (MTLS, "mtls")):
            s6 = subprocess.Popen(["mosquitto_sub", "-h", "::1", "-p", str(port), "-t", f"dhruva/v6/{mode}", "-C", "1", "-W", "60", *tls_args[port]],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(1.0)
            out = cmd(f"mqtt pub [fec0::2]:{port} {mode} dhruva/v6/{mode} hello-v6-{mode}", "mqtt: published", 90) + cmd("", "zz", 2)
            try:
                got6, _ = s6.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                s6.kill()
                got6 = ""
            check("acknowledged by the broker (QoS 1)" in out, f"[IPv6 {mode}] board publish acknowledged over IPv6", out[-800:])
            check(f"hello-v6-{mode}" in got6, f"[IPv6 {mode}] the PC subscriber (on ::1) got it", got6)
            if mode != "plain":
                check("TLS 1.3 up (X25519MLKEM768 post-quantum hybrid" in out, f"[IPv6 {mode}] TLS 1.3 + X25519MLKEM768 over IPv6", out[-600:])
        N6 = 10
        s6 = subprocess.Popen(["mosquitto_sub", "-h", "::1", "-p", str(MTLS), "-t", "dhruva/v6/burst", "-q", "2", "-C", str(N6), "-W", "90", *tls_args[MTLS]],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(1.0)
        out = cmd(f"mqtt burst [fec0::2]:{MTLS} mtls q2 dhruva/v6/burst {N6}", "mqtt: burst", 120) + cmd("", "zz", 1)
        try:
            got6, _ = s6.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            s6.kill()
            got6, _ = s6.communicate()
        seqs6 = re.findall(r"seq=(\d+)/%d" % N6, got6)
        check(f"{N6} of {N6} sent, {N6} confirmed (PUBCOMP), 0 unconfirmed" in out and sorted(int(x) for x in seqs6) == list(range(1, N6 + 1)),
              f"[IPv6 mTLS] QoS 2 burst: {N6} confirmed, each seq exactly once at the PC", out[-500:])
        m = mark()
        q.stdin.write(f"mqtt sub [fec0::2]:{MTLS} mtls q2 dhruva/v6/in 20\r".encode())
        q.stdin.flush()
        subd = wait_for(m, "subscribed (granted QoS 2)", 60) is not None
        for k in range(3):
            subprocess.run(["mosquitto_pub", "-h", "::1", "-p", str(MTLS), "-t", "dhruva/v6/in", "-m", f"v6msg-{k}", "-q", "2", *tls_args[MTLS]], capture_output=True, timeout=20)
        wait_for(m, "awaiting PUBREL", 40)
        time.sleep(0.5)
        t = since(m)
        check(subd and "3 message(s) received (q0 0, q1 0, q2 3; duplicates suppressed 0; QoS 2 awaiting PUBREL 0)" in t,
              "[IPv6 mTLS] board subscribed at QoS 2 over IPv6, 3 messages exactly once", t[-700:])
        out = cmd("ip6", "dropped:", 10)
        mt = re.search(r"translated in (\d+) out (\d+)", out)
        check(mt is not None and int(mt.group(1)) > 0 and int(mt.group(2)) > 0, f"IPv6 traffic went through the translator (in {mt.group(1) if mt else '?'}, out {mt.group(2) if mt else '?'})", out[-500:])

        # ---- refusals
        out = cmd(f"mqtt pub 10.0.2.2:{FOREIGN} tls dhruva/x nope", "mqtt: ", 60) + cmd("", "zz", 1)
        check("NOT signed by the trusted CA" in out and "acknowledged" not in out, "a broker certificate from another CA is refused", out[-600:])
        out = cmd(f"mqtt pub 10.0.2.2:{MTLS} tls dhruva/x nope", "mqtt: ", 60) + cmd("", "zz", 2)
        check("acknowledged" not in out, "an mTLS broker without the board's certificate: no publish", out[-600:])
        out = cmd("mqtt pub 10.0.2.2:11999 plain dhruva/x nope", "refused", 30)
        check("refused" in out, "nothing listening: connection refused reported", out[-300:])
        out = cmd("echo alive", "alive", 10)
        check("alive" in out, "console usable afterwards")
    finally:
        q.kill()
        broker.terminate()
        try:
            broker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            broker.kill()
        mlog.close()
        if not ok:
            shutil.copy(j(tmp, "mosquitto.log"), os.path.join(REPO, "build", "mqtt_broker.log"))
            with open(os.path.join(REPO, "build", "mqtt_guest.log"), "wb") as f:
                f.write(state["buf"])
            print("logs: build/mqtt_broker.log, build/mqtt_guest.log")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
