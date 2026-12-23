#!/usr/bin/env python3
"""Clock, time zone, NTP and profiling (2026-12-05).

* calendar self-test at boot; `date` before any sync says "not set";
* time zones: `date utc <t>` against Python's zoneinfo (the IANA database)
  for DST transitions in America/New_York, Europe/London and
  Australia/Sydney (southern hemisphere), and fixed offsets
  (Asia/Kolkata +05:30, Asia/Kathmandu +05:45); a bad rule is refused;
* NTP against fake servers on the host (slirp 10.0.2.2:<port>): a good
  sync sets the clock to the host's time; a forged origin timestamp and a
  stratum-0 "kiss of death" are rejected; a 2-hour jump from one server is
  held until a second server agrees;
* profiling: `profile now` shows heap, network counters and stack
  high-water marks; the log line is persisted.

Usage: python3 test/qemu_time_test.py build/dhruva.elf
"""
import datetime
import os
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zoneinfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402

NTP_EPOCH = 2208988800


class FakeNtp(threading.Thread):
    """mode: good | forge | kod | ahead (+2 h)"""
    def __init__(self, port):
        super().__init__(daemon=True)
        self.port = port
        self.mode = "good"
        self.hits = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", port))
        self.sock.settimeout(0.2)
        self.run_flag = True

    def run(self):
        while self.run_flag:
            try:
                data, addr = self.sock.recvfrom(512)
            except socket.timeout:
                continue
            if len(data) < 48:
                continue
            self.hits += 1
            now = time.time() + (7200 if self.mode == "ahead" else 0)
            secs = int(now) + NTP_EPOCH
            frac = int((now % 1) * (1 << 32))
            origin = data[40:48] if self.mode != "forge" else b"\x11" * 8
            stratum = 0 if self.mode == "kod" else 2
            pkt = struct.pack("!BBbb", 0x24, stratum, 6, -20) + b"\0" * 8 + b"LOCL"
            ts = struct.pack("!II", secs, frac)
            pkt += ts + origin + ts + ts         # reference, origin, receive, transmit
            self.sock.sendto(pkt, addr)


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="timetest_")
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-8:]))
        ok &= bool(cond)

    srv1, srv2 = FakeNtp(12301), FakeNtp(12302)
    srv1.start()
    srv2.start()
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    state = {"buf": buf, "run": True}
    lock = threading.Lock()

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

    def cmd(line, until="\n", sec=30):
        with lock:
            mark = len(state["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = time.time() + sec
        while time.time() < end:
            with lock:
                if until.encode() in state["buf"][mark:]:
                    break
            time.sleep(0.1)
        time.sleep(0.5)
        with lock:
            return state["buf"][mark:].decode(errors="replace")

    def local_str(zone, t):
        d = datetime.datetime.fromtimestamp(t, zoneinfo.ZoneInfo(zone))
        off = d.utcoffset().total_seconds()
        sign = "-" if off < 0 else "+"
        a = abs(int(off))
        return d.strftime("%Y-%m-%d %H:%M:%S"), f"(UTC{sign}{a // 3600:02d}:{(a // 60) % 60:02d})"

    try:
        cmd("", "zz", 3)
        log = state["buf"].decode(errors="replace")
        check("CLOCK: calendar self-test: PASS" in log, "boot: calendar self-test")
        out = cmd("date", "uptime")
        # with internet on this PC the background sync (~20 s after boot,
        # through QEMU's NAT) may already have set the clock
        check(("clock not set" in out) or ("[NTP]" in out), "`date` at boot: not set yet, or already set by the background NTP sync", out)
        out = cmd("uptime", "up ")
        check(re.search(r"up \d\d:\d\d:\d\d\.\d{3}", out) is not None, "`uptime` with milliseconds", out)

        cases = {
            "America/New_York": [1772953199, 1772953200, 1793512799, 1793512800, 1785000000],
            "Europe/London": [1774746000 - 1, 1774746000, 1792890000 - 1, 1792890000],
            "Australia/Sydney": [1767225600, 1783000000, 1775318400 - 1, 1775318400, 1791043200 - 1, 1791043200],
            "Asia/Kolkata": [0, 1767225600],
            "Asia/Kathmandu": [1767225600],
        }
        for zone, ts in cases.items():
            out = cmd(f"timezone {zone}", "\n")
            good = "ok" in out
            for t in ts:
                o = cmd(f"date utc {t}", ")")
                want, off = local_str(zone, t)
                good &= (want in o) and (off in o)
                if not ((want in o) and (off in o)):
                    print(f"    {zone} {t}: want {want} {off}, got {o.strip()[-60:]}")
            check(good, f"time zone {zone}: local times and DST transitions match the IANA database")
        out = cmd("timezone EST5EDT,M3.2.0,M11.1.0", "\n")
        o = cmd("date utc 1772953200", ")")
        check("2026-03-08 03:00:00 EDT (UTC-04:00)" in o, "POSIX rule given directly", o)
        out = cmd("timezone Mars/Olympus", "\n")
        check("not understood" in out, "unknown zone refused", out)
        out = cmd("timezone", "\n")
        check("EST5EDT" in out, "refused change leaves the previous zone", out)

        # NTP
        cmd("ntp servers 10.0.2.2:12301 10.0.2.2:12302", "servers:")
        srv1.mode = "forge"
        srv2.mode = "kod"
        out = cmd("ntp sync", "ntp:", 30)
        check("rejected" in out and "clock set" not in out, "forged origin and kiss-of-death replies rejected", out)
        srv1.mode = srv2.mode = "good"
        out = cmd("ntp sync", "clock set", 30)
        check("clock set from 10.0.2.2" in out, "good server: clock set", out)
        cmd("timezone UTC", "\n")
        out = cmd("date", "uptime")
        m = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC", out)
        host = datetime.datetime.now(datetime.timezone.utc)
        diff = abs((datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc) - host).total_seconds()) if m else 999
        check(diff < 3 and "[NTP]" in out, f"`date` matches the host clock ({diff:.1f} s)", out)
        srv1.mode = "ahead"
        srv2.mode = "good"
        # only the "ahead" server: the round-robin index (moved by background
        # syncs) must not decide which server is asked first
        cmd("ntp servers 10.0.2.2:12301", "servers:")
        out = cmd("ntp sync", "\n", 30)
        out += cmd("", "zz", 3)
        check("waiting for a second server" in out, "a 2-hour jump from one server is held", out)
        out = cmd("date", "uptime")
        m = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC", out)
        diff = abs((datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc) - datetime.datetime.now(datetime.timezone.utc)).total_seconds()) if m else 999
        check(diff < 3, "  ... and the clock did not move", out)
        srv2.mode = "ahead"
        cmd("ntp servers 10.0.2.2:12302", "servers:")   # a different source agreeing
        out = cmd("ntp sync", "clock set", 30)
        check("clock set" in out, "a second server agreeing applies the step", out)
        out = cmd("date", "uptime")
        m = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC", out)
        diff = ((datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc) - datetime.datetime.now(datetime.timezone.utc)).total_seconds()) if m else 0
        check(7195 < diff < 7205, f"clock now 2 h ahead ({diff:.0f} s)", out)
        out = cmd("ntp", "servers:")
        m2 = re.search(r"syncs (\d+)", out)
        check(m2 is not None and int(m2.group(1)) >= 2, "`ntp` status counts syncs (a held round still syncs from the other, sane server)", out)
        out = cmd("seclog", "lost to ring overflow")
        check("CLOCK_SET" in out, "clock steps are audited", out)
        # 2026-12-05: background sync while sshd is an idle listener (it
        # holds the network; NTP used to defer forever)
        srv1.mode = srv2.mode = "good"
        cmd("sshd start", "sessions this boot", 20)
        time.sleep(3)
        before = srv1.hits + srv2.hits
        cmd("ntp kick", "due now", 10)
        end = time.time() + 30
        while time.time() < end and srv1.hits + srv2.hits == before:
            time.sleep(0.5)
        check(srv1.hits + srv2.hits > before, "background sync runs while sshd listens (idle listener hands the network over)")
        time.sleep(3)
        out = cmd("ntp", "servers:")
        m3 = re.search(r"syncs (\d+)", out)
        check(m3 is not None and int(m3.group(1)) >= 3, "  ... and it succeeded", out)

        # 2026-12-05: a server given by NAME (DNS through slirp's resolver)
        # -- the hostname buffer used to overlap our MAC address
        try:
            socket.gethostbyname("time.cloudflare.com")
            have_net = True
        except OSError:
            have_net = False
        if have_net:
            cmd("ntp servers time.cloudflare.com", "servers:")
            out = cmd("ntp sync", "ntp:", 40) + cmd("", "zz", 3)
            check("could not resolve" not in out and "clock set" in out, "server given by name: resolved and synced (via QEMU's DNS/NAT)", out)
            cmd("ntp servers 10.0.2.2:12301 10.0.2.2:12302", "servers:")
        else:
            print("[SKIP] no internet on this PC: NTP-by-name check skipped")

        # profiling
        out = cmd("ping 10.0.2.2", "\n", 20)
        out = cmd("profile now", "recent:", 60)
        m = re.search(r"\n  5  shell\s+(\d+) / (\d+)\s+(\d+) / (\d+)", out)
        check(m is not None and int(m.group(1)) > 0 and int(m.group(1)) < int(m.group(2)),
              f"shell task stack high-water mark measured ({m.group(1) + ' of ' + m.group(2) if m else '?'})", out)
        check(re.search(r"net: tx \d+ frames / \d+ B, rx \d+", out) is not None and "net: tx 0 " not in out, "network counters", out)
        check(re.search(r"time: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out) is not None, "profile stamped with wall time (UTC) once synced", out)
        # task_e persists the line on its next pass: up to 10 s apart while
        # WiFi is down (QEMU) -- poll, don't assume it already ran
        out = ""
        for _ in range(6):
            cmd("", "zz", 2)
            out = cmd("ls /logs", "\n", 20) + cmd("", "zz", 1)
            if "profile" in out:
                break
        check("profile" in out, "profile log persisted under /logs", out)
        # 2026-12-05: settings survive a reboot (read after DharaFS recovery)
        cmd("timezone Asia/Kolkata", "\n")
        cmd("sync", "\n", 20)
        time.sleep(3)
    finally:
        state["run"] = False
        srv1.run_flag = srv2.run_flag = False
        q.kill()
        q.wait()
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
        buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
        state = {"buf": buf, "run": True}
        threading.Thread(target=reader, daemon=True).start()
        # the loader's own line: a bare "config:" also matches the USB
        # driver's "USB: config bConfigurationValue=..." early in boot,
        # which made this check a race with USB enumeration (2026-12-23)
        out = cmd("", "config: /config/", 60)
        log = state["buf"].decode(errors="replace")
        check("time zone IST-5:30" in log, "after a reboot: /config/timezone loaded once storage is ready", log[-400:])
        out = cmd("date utc 0", ")")
        check("1970-01-01 05:30:00 IST (UTC+05:30)" in out, "  ... and in effect", out)
    finally:
        state["run"] = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
