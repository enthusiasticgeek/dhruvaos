#!/usr/bin/env python3
"""QEMU test for the display + input UI (2026-11-30).

Topology: a usb-hub on the DWC2 root port with a usb-kbd and a usb-mouse
behind it (QEMU's hub is full speed and its DWC2 ignores split
transactions, so this exercises the channel-2 HID poller in DIRECT mode;
split transactions themselves are real-hardware-only). Checks:

  1. both HID interfaces are registered and armed at boot
  2. `ui hid on` + `ui display desktop` bring up a framebuffer
  3. keys sent through QMP reach the shell: typing `uptime<ret>` on the
     USB keyboard runs the command
  4. the poller counts reports for the keyboard; mouse movement is
     reported
  5. a screendump shows the desktop (orange accent line under the top
     bar, a non-trivial number of colours)
  6. `ui display off` + `ui hid off` release everything (status says off,
     the poller stops counting)
  7. the setting persists: after `ui display console`, a reboot of the
     same SD image comes back in console mode

Usage: python3 test/qemu_ui_hid_test.py build/dhruva.elf
"""
import json
import os
import re
import select
import socket
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402


class Qmp:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(100):
            try:
                self.s.connect(path)
                break
            except OSError:
                time.sleep(0.1)
        self.f = self.s.makefile("rwb")
        self.f.readline()
        self.cmd("qmp_capabilities")

    def cmd(self, name, **args):
        self.f.write((json.dumps({"execute": name, "arguments": args}) + "\n").encode())
        self.f.flush()
        while True:
            r = json.loads(self.f.readline())
            if "return" in r or "error" in r:
                return r


def boot(elf, sd, qmp_path):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-hub,id=hub0,port=1",
                          "-device", "usb-kbd,port=1.1",
                          "-device", "usb-mouse,port=1.2",
                          "-qmp", f"unix:{qmp_path},server=on,wait=off"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    return q, buf


def main() -> int:
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="uihid_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    qmp_path = os.path.join(tmp, "qmp.sock")
    results = []
    q, buf = boot(elf, sd, qmp_path)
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

    try:
        pump(120, b"background device0 probe complete")
        pump(3)
        log = state["buf"].decode(errors="replace")
        results.append(("keyboard interface armed at boot", "USB: HID keyboard addr=" in log, log[-1500:]))
        results.append(("mouse interface armed at boot", "USB: HID mouse addr=" in log, log[-1500:]))

        st = cmd("ui hid on", b"split control:", 30)
        st = cmd("ui display desktop", b"split control:", 60)
        results.append(("desktop framebuffer up", "display desktop " in st and "x" in st.split("display desktop ")[-1][:12], st))

        qmp = Qmp(qmp_path)
        # 2026-12-04: with console login on, the keyboard is its own
        # terminal (tty1): own line, login state and identity; its output
        # goes to the HDMI console only. Checked through side effects
        # (files written from the keyboard) seen from the UART.
        QC = {" ": "spc", "/": "slash", "-": "minus", ".": "dot"}

        def kbd(text):
            for ch in text:
                k = QC.get(ch, ch.lower())
                keys = [{"type": "qcode", "data": k}]
                if ch.isupper():
                    keys = [{"type": "qcode", "data": "shift"}] + keys
                qmp.cmd("send-key", keys=keys)
                time.sleep(0.12)
            qmp.cmd("send-key", keys=[{"type": "qcode", "data": "ret"}])
            time.sleep(0.12)
            pump(4)

        # `cat` printed exactly this content as a line of its own (a bare
        # "c" in the output also matched background lines like "DharaFS
        # compact", ending the wait before the login had finished)
        def catline(out, content):
            return re.search(r"(^|\n)" + re.escape(content) + r"\r?\n", out) is not None

        def cmdw(line, sec=5):
            m = len(state["buf"])
            q.stdin.write((line + "\r").encode())
            q.stdin.flush()
            pump(sec)
            return state["buf"][m:].decode(errors="replace")

        mark = len(state["buf"])
        kbd("write /kbone a")
        out = cmdw("cat /kbone")
        results.append(("USB keyboard lines run on tty1 (file written from the keyboard)", catline(out, "a"), out))
        out = cmd("passwd root Rootpass1x", b"ok", 120)
        cmd("id", b"uid=", 20)
        kbd("write /kbtwo b")
        out = cmdw("cat /kbtwo")
        results.append(("tty1 logged out once a root password exists (set from tty0)", not catline(out, "b"), out))
        # typed straight after `login`, without waiting: a tty1 line runs
        # under the DharaFS lock and can wait behind a compaction pass, so
        # the write is typeahead (queued, 2026-12-06) -- poll for its file
        kbd("login root Rootpass1x")
        kbd("write /kbthree c")
        end = time.time() + 60
        while True:
            out = cmdw("cat /kbthree", 3)
            if catline(out, "c") or time.time() > end:
                break
        results.append(("tty1 login works, typeahead kept (file written after login)", catline(out, "c"), out))
        out = cmdw("who")
        results.append(("`who` lists tty0 and tty1 with their users", "tty0 (UART)     root" in out and "tty1 (keyboard) root" in out, out))
        kbd("logout")
        end = time.time() + 60
        while True:
            out = cmdw("who", 3)
            if "tty1 (keyboard) -- logged out" in out or time.time() > end:
                break
        results.append(("tty1 logout leaves tty0 logged in", "tty1 (keyboard) -- logged out" in out and "tty0 (UART)     root" in out, out))
        uart = state["buf"][mark:].decode(errors="replace")
        results.append(("nothing typed on the keyboard or shown on tty1 reaches the UART",
                        "Rootpass1x" not in uart and "login required" not in uart and "login ok" not in uart and "write /kb" not in uart, uart[-800:]))

        for _ in range(10):
            qmp.cmd("input-send-event", events=[{"type": "rel", "data": {"axis": "x", "value": 15}},
                                                {"type": "rel", "data": {"axis": "y", "value": 9}}])
            time.sleep(0.05)
        pump(1)
        st = cmd("ui status", b"split control:", 20)
        kb = [l for l in st.splitlines() if l.strip().startswith("keyboard")]
        ms = [l for l in st.splitlines() if l.strip().startswith("mouse")]
        def rep(l):
            try:
                return int(l.split("reports=")[1].split()[0])
            except Exception:
                return -1
        results.append(("poller counted keyboard reports", bool(kb) and rep(kb[0]) >= 10, st))
        results.append(("poller counted mouse reports", bool(ms) and rep(ms[0]) >= 3, st))

        shot = os.path.join(tmp, "shot.ppm")
        qmp.cmd("screendump", filename=shot)
        time.sleep(1)
        ok_shot, detail = False, "no screendump"
        if os.path.exists(shot):
            data = open(shot, "rb").read()
            parts = data.split(b"\n", 3)
            w, h = map(int, parts[1].split())
            px = parts[3]
            row = 22
            accent = sum(1 for x in range(0, w, 8) if px[(row * w + x) * 3] > 200 and 100 < px[(row * w + x) * 3 + 1] < 190)
            colours = len({px[i:i + 3] for i in range(0, min(len(px), w * h * 3), 3 * 97)})
            ok_shot = accent > (w // 8) * 0.8 and colours >= 6
            detail = f"{w}x{h} accent={accent}/{w // 8} colours={colours}"
        results.append(("screendump shows the desktop", ok_shot, detail))

        st = cmd("ui display off", b"split control:", 30)
        st = cmd("ui hid off", b"split control:", 30)
        results.append(("display + hid off", "display off" in st and "hid off" in st and "on=0" in st, st))
        before = st
        pump(2)
        st = cmd("ui status", b"split control:", 20)
        results.append(("poller idle when off (poll counts frozen)",
                        [l.split("polls=")[1].split()[0] for l in before.splitlines() if "polls=" in l] ==
                        [l.split("polls=")[1].split()[0] for l in st.splitlines() if "polls=" in l], st))
        cmd("ui display console", b"split control:", 60)
    finally:
        if os.environ.get("UI_GUESTLOG"):   # full guest console, for diagnosis
            open(os.environ["UI_GUESTLOG"], "wb").write(state["buf"])
        q.kill()
        q.wait()

    # persistence: reboot the same card
    q, buf = boot(elf, sd, qmp_path + "2")
    state = {"buf": buf}
    try:
        pump(120, b"ui: display console", 0)
        log = state["buf"].decode(errors="replace")
        results.append(("setting persisted across reboot (console)", "ui: display console" in log, log[-800:]))
    finally:
        q.kill()
        q.wait()

    for name, good, detail in results:
        print(("[PASS] " if good else "[FAIL] ") + name)
        if not good:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-12:]))
    ok = all(g for _, g, _ in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
