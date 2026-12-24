#!/usr/bin/env python3
"""Home Assistant MQTT discovery against a real broker (2026-12-24).

A mosquitto with a password file (127.0.0.1 and ::1; the board reaches them
as 10.0.2.2 and fec0::2) and a mosquitto_sub watching `homeassistant/#` and
`dhruvaos/#`. Checks: `mqtt ha <broker> <user> <password>` connects from the
background task (its own stream context) while sshd stays up; four
retained discovery configs, valid JSON with the fields Home Assistant needs;
availability "online"; state JSON every 30 s; a late subscriber still gets
the retained configs; a wrong password is refused and reported; the same
over an IPv6 broker; `mqtt ha off` publishes "offline".

Skipped (exit 0, "SKIP") when mosquitto is not installed.
Usage: python3 test/qemu_mqtt_ha_test.py build/dhruva.elf
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402

MOSQ = "/usr/sbin/mosquitto"
PORT = 11897   # its own port: qemu_clientfuzz_test uses 11893 and may run beside it
TLSP, MTLSP, ANON = 18897, 18898, 18899   # TLS + login, mutual TLS + login, TLS anonymous (for the console's `mqtt pub`)
USER, PW = "hauser", "Ha-pw-2026"


def main():
    if not (os.path.exists(MOSQ) and shutil.which("mosquitto_sub") and shutil.which("mosquitto_passwd")):
        print("SKIP: mosquitto not installed")
        return 0
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="mqttha_")
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    pwf = os.path.join(tmp, "passwd")
    subprocess.run(["mosquitto_passwd", "-c", "-b", pwf, USER, PW], check=True, capture_output=True)
    # a throwaway CA (test/tls_pki.py) for the broker's and the board's certificates
    py = [sys.executable, "-I"]
    run_ = lambda *a: subprocess.run(list(a), check=True, capture_output=True, text=True).stdout
    pki = os.path.join(tmp, "pki")
    run_(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", pki)
    run_(*py, f"{REPO}/test/tls_pki.py", "server", "broker", "--dir", pki)
    ca_pub = run_(*py, f"{REPO}/test/tls_pki.py", "ca-pubkey", "--dir", pki).strip()
    j = os.path.join
    cert = f"certfile {j(pki, 'server_broker_cert.pem')}\nkeyfile {j(pki, 'server_broker_key.pem')}\ntls_version tlsv1.3\n"
    login = f"allow_anonymous false\npassword_file {pwf}\n"
    conf = os.path.join(tmp, "mosquitto.conf")
    with open(conf, "w") as f:
        f.write("per_listener_settings true\nlog_dest stdout\nlog_type all\n")
        for host in ("127.0.0.1", "::1"):
            f.write(f"listener {PORT} {host}\n{login}")
            f.write(f"listener {TLSP} {host}\n{login}{cert}")
            f.write(f"listener {MTLSP} {host}\n{login}{cert}cafile {j(pki, 'ca_cert.pem')}\nrequire_certificate true\n")
            f.write(f"listener {ANON} {host}\nallow_anonymous true\n{cert}")
    mlog = open(os.path.join(tmp, "broker.log"), "w")
    broker = subprocess.Popen([MOSQ, "-c", conf], stdout=mlog, stderr=subprocess.STDOUT)
    time.sleep(1)
    msgs = []
    lock = threading.Lock()
    # The watcher is a child process: it is killed in `finally`, or it would
    # outlive the test (and hold the caller's stdout pipe open forever).
    sub = subprocess.Popen(["mosquitto_sub", "-h", "127.0.0.1", "-p", str(PORT), "-u", USER, "-P", PW, "-v",
                            "-t", "homeassistant/#", "-t", "dhruvaos/#"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)

    def watch():
        for line in sub.stdout:
            with lock:
                msgs.append((time.time(), line.rstrip("\n")))
    threading.Thread(target=watch, daemon=True).start()

    def since(t0):
        with lock:
            return [m for tt, m in msgs if tt >= t0]

    def wait_for(t0, pred, secs):
        end = time.time() + secs
        while time.time() < end:
            for m in since(t0):
                if pred(m):
                    return m
            time.sleep(0.3)
        return None

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0,ipv4=on,ipv6=on"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(20):
            if "BOUND" in g.cmd("ifconfig", "BOUND", 8):
                break
        out = g.cmd("sshd start", "sessions this boot", 20)
        check("running" in out, "sshd running (it must stay up beside the MQTT task)", out)

        t0 = time.time()
        out = g.cmd(f"mqtt ha 10.0.2.2:{PORT} {USER} {PW}", "mqtt ha:", 15)
        check("mqtt ha: on" in out, "mqtt ha <broker> <user> <password>: on", out)
        st = ""
        for _ in range(20):
            st = g.cmd("mqtt ha", "sessions", 8)
            if "connected, publishing" in st:
                break
            time.sleep(1)
        check("connected, publishing" in st, "the background task connects (with the login)", st)
        configs = {}
        end = time.time() + 20
        while time.time() < end and len(configs) < 4:
            for m in since(t0):
                topic, _, payload = m.partition(" ")
                if topic.startswith("homeassistant/sensor/dhruvaos/") and topic.endswith("/config"):
                    configs[topic] = payload
            time.sleep(0.3)
        check(len(configs) == 4, f"four discovery configs published: {sorted(configs)}", configs)
        good = 0
        for topic, payload in configs.items():
            try:
                c = json.loads(payload)
            except ValueError as e:
                check(False, f"{topic}: valid JSON", f"{e}: {payload[:200]}")
                continue
            need = ("name", "unique_id", "state_topic", "availability_topic", "value_template", "device")
            if all(k in c for k in need) and c["device"].get("identifiers") == ["dhruvaos_dhruvaos"] \
                    and c["state_topic"] == "dhruvaos/dhruvaos/state" and c["availability_topic"] == "dhruvaos/dhruvaos/availability":
                good += 1
        check(good == 4, "each config: valid JSON (Python) with name, unique_id, state/availability topics, template, device", configs)
        temp = configs.get("homeassistant/sensor/dhruvaos/temp/config", "{}")
        check('"unit_of_measurement":"°C"' in temp and '"device_class":"temperature"' in temp, "temperature: unit °C (UTF-8), device class", temp)
        av = wait_for(t0, lambda m: m == "dhruvaos/dhruvaos/availability online", 10)
        check(av is not None, "availability: online", since(t0)[-5:])
        state = wait_for(t0, lambda m: m.startswith("dhruvaos/dhruvaos/state "), 10)
        s = {}
        try:
            s = json.loads(state.partition(" ")[2]) if state else {}
        except ValueError:
            pass
        check(set(s) == {"uptime", "temp_mc", "cpu", "heap"} and s["uptime"] > 0 and s["heap"] > 0,
              f"state JSON: {s}", state)
        # retained: a subscriber that comes later still gets the configs
        r = subprocess.run(["mosquitto_sub", "-h", "127.0.0.1", "-p", str(PORT), "-u", USER, "-P", PW,
                            "-t", "homeassistant/sensor/dhruvaos/+/config", "-C", "4", "-W", "5"],
                           capture_output=True, text=True)
        check(r.stdout.count("unique_id") == 4, "a late subscriber gets the 4 configs (retained)", r.stdout[-300:])
        out = g.cmd("sshd", "sessions this boot", 10)
        check("running" in out, "sshd still running while the MQTT task is connected", out)
        out = g.cmd("ping 10.0.2.2", "replies", 20)
        check("reply from" in out or "replies" in out, "the console still uses the network meanwhile (ping)", out[-200:])

        # a second state message, 30 s later, from the same session
        t1 = time.time()
        st2 = wait_for(t1, lambda m: m.startswith("dhruvaos/dhruvaos/state "), 40)
        check(st2 is not None, "state again within 30 s (one session, keep-alive)", since(t1)[-3:])

        # a wrong password: refused, reported, retried with a backoff
        out = g.cmd(f"mqtt ha 10.0.2.2:{PORT} {USER} wrongpw", "mqtt ha:", 15)
        st = ""
        for _ in range(15):
            st = g.cmd("mqtt ha", "sessions", 8)
            if "refused or did not answer CONNECT" in st:
                break
            time.sleep(1)
        check("refused or did not answer CONNECT" in st and "not connected" in st, "wrong password: refused and reported", st)

        # IPv6 broker (fec0::2 = this PC's ::1)
        out = g.cmd(f"mqtt ha [fec0::2]:{PORT} {USER} {PW}", "mqtt ha:", 15)
        for _ in range(30):
            st = g.cmd("mqtt ha", "sessions", 8)
            if f"connected, publishing (to [fec0::2]:{PORT} plain)" in st:
                break
            time.sleep(1)
        check(f"connected, publishing (to [fec0::2]:{PORT} plain)" in st, "over IPv6: the session itself is to [fec0::2] (not the old IPv4 one)", st)
        t2 = time.time()   # from here on, only the IPv6 session publishes
        st6 = wait_for(t2, lambda m: m.startswith("dhruvaos/dhruvaos/state "), 40)
        check(st6 is not None, "state published over the IPv6 connection", since(t2)[-3:])

        # ---- TLS (2026-12-24): the board's CA key and its own certificate
        import qemu_devkey_stub

        def more(sec):   # what the guest printed in the next `sec` seconds
            m = g.mark()
            time.sleep(sec)
            return g.since(m)

        def scmd(c, until, t=30):   # the stub passes bytes markers; Guest takes str
            return g.cmd(c, until.decode(errors="replace") if isinstance(until, bytes) else until, t)
        qemu_devkey_stub.provision_stub(scmd, more=more)
        out = g.cmd("tlsd keygen", "tlsd pubkey ", 60)
        board_pub = re.findall(r"tlsd pubkey ([0-9A-Fa-f]{64})", g.since(0))[-1].lower()
        prov = ""
        for line in run_(*py, f"{REPO}/test/tls_pki.py", "board", board_pub, "--dir", pki).splitlines():
            if line.startswith("tlsd "):
                prov += g.cmd(line, "ok, " if not line.endswith("certend") else "certificate", 30)
        check("certificate saved" in prov, "board certificate (from the test CA) saved", prov[-300:])
        out = g.cmd(f"mqtt ca {ca_pub}", "mqtt ca:", 30)
        check("trusted CA key set" in out, "`mqtt ca` stores the CA key", out)
        # two tasks running ML-KEM round trips at once: they take turns on the
        # lock (it waited), and every shared secret matches (no mixed scratch)
        out = g.cmd("crypto mlkem 3", "crypto mlkem: round trips", 90)
        check("(PASS)" in out, "crypto mlkem: two tasks, round trips interleaved on the lock, every secret matched", out[-300:])
        out = g.cmd("diagnose", "ML-KEM lock waits", 30)
        m = re.search(r"ML-KEM lock waits (\d+)", out)
        check(m is not None and int(m.group(1)) > 0, f"diagnose: ML-KEM lock waits {m.group(1) if m else '?'}", out[-300:])

        def ha_until(want, secs):
            st = ""
            end = time.time() + secs
            while time.time() < end:
                st = g.cmd("mqtt ha", "sessions", 8)
                if want in st:
                    break
                time.sleep(1)
            return st

        # TLS from the background task, and at the SAME time a TLS handshake
        # from the console (`mqtt pub ... tls`): two ML-KEM key exchanges and
        # two TLS client states at once (the lock and the per-connection arena)
        t4 = time.time()
        g.cmd(f"mqtt ha 10.0.2.2:{TLSP} tls {USER} {PW}", "mqtt ha:", 15)
        out = g.cmd(f"mqtt pub 10.0.2.2:{ANON} tls q1 console/x hello-console", "mqtt:", 120)
        check("TLS 1.3 up" in out and "acknowledged" in out, "console `mqtt pub ... tls` during the background TLS handshake: delivered", out[-400:])
        st = ha_until(f"connected, publishing (to 10.0.2.2:{TLSP} tls)", 60)
        check(f"connected, publishing (to 10.0.2.2:{TLSP} tls)" in st, "mqtt ha over TLS 1.3 (broker certificate checked)", st)
        stt = wait_for(t4, lambda m: m.startswith("dhruvaos/dhruvaos/state "), 40)
        check(stt is not None, "state published over the TLS session", since(t4)[-3:])
        out = g.cmd("sshd", "sessions this boot", 10)
        check("running" in out, "sshd still running", out)

        # TLS to the mutual-TLS listener without presenting a certificate: refused, reported
        g.cmd(f"mqtt ha 10.0.2.2:{MTLSP} tls {USER} {PW}", "mqtt ha:", 15)
        st = ha_until("(last: TLS handshake", 60)
        if "(last: TLS handshake" not in st:
            st = ha_until("refused or did not answer CONNECT", 30)
        check("not connected" in st and ("TLS handshake" in st or "refused or did not answer CONNECT" in st),
              "TLS without a client certificate at an mTLS listener: refused and reported", st)

        # mutual TLS: the board's certificate
        t5 = time.time()
        g.cmd(f"mqtt ha 10.0.2.2:{MTLSP} mtls {USER} {PW}", "mqtt ha:", 15)
        st = ha_until(f"connected, publishing (to 10.0.2.2:{MTLSP} mtls)", 90)
        check(f"connected, publishing (to 10.0.2.2:{MTLSP} mtls)" in st, "mqtt ha over mutual TLS (the board's certificate)", st)
        stm = wait_for(t5, lambda m: m.startswith("dhruvaos/dhruvaos/state "), 40)
        check(stm is not None, "state published over the mutual-TLS session", since(t5)[-3:])

        # TLS over IPv6
        g.cmd(f"mqtt ha [fec0::2]:{TLSP} tls {USER} {PW}", "mqtt ha:", 15)
        st = ha_until(f"connected, publishing (to [fec0::2]:{TLSP} tls)", 90)
        check(f"connected, publishing (to [fec0::2]:{TLSP} tls)" in st, "mqtt ha over TLS to an IPv6 broker", st)

        # off: "offline"
        t3 = time.time()
        out = g.cmd("mqtt ha off", "mqtt ha:", 15)
        off = wait_for(t3, lambda m: m == "dhruvaos/dhruvaos/availability offline", 10)
        check(off is not None and "mqtt ha: off" in out, "mqtt ha off: availability offline", since(t3)[-3:])
    finally:
        q.kill()
        q.wait()
        # the whole guest console, kept for diagnosis (the suite's per-test TMPDIR is removed on a pass)
        with open(os.path.join(tempfile.gettempdir(), "mqttha_guest.log"), "wb") as f:
            f.write(g.buf)
        with open(os.path.join(tempfile.gettempdir(), "mqttha_msgs.log"), "w") as f:
            f.write("\n".join(m for _, m in msgs) + "\n")
        sub.kill()
        sub.wait()
        broker.kill()
        broker.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
