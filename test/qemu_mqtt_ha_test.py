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
    conf = os.path.join(tmp, "mosquitto.conf")
    with open(conf, "w") as f:
        f.write(f"per_listener_settings false\nlog_dest stdout\nlog_type all\nallow_anonymous false\npassword_file {pwf}\n"
                f"listener {PORT} 127.0.0.1\nlistener {PORT} ::1\n")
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
            if "connected, publishing (to [fec0::2])" in st:
                break
            time.sleep(1)
        check("connected, publishing (to [fec0::2])" in st, "over IPv6: the session itself is to [fec0::2] (not the old IPv4 one)", st)
        t2 = time.time()   # from here on, only the IPv6 session publishes
        st6 = wait_for(t2, lambda m: m.startswith("dhruvaos/dhruvaos/state "), 40)
        check(st6 is not None, "state published over the IPv6 connection", since(t2)[-3:])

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
