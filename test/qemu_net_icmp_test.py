#!/usr/bin/env python3
"""QEMU test (2026-12-18): ICMP destination unreachable, both directions.

  - a UDP datagram the firewall lets in (here an allow rule) to a guest port
    nobody has bound gets an ICMP port unreachable (counted in `netstat`),
    rate-limited to 10 a second
  - (the receive side -- an unreachable naming our DNS/NTP port ends that
    wait -- is the boot self-test icmp_unreach_self_test, run by
    qemu_bootdebug_test: slirp does not relay ICMP errors for UDP)
Usage: python3 test/qemu_net_icmp_test.py build/dhruva.elf
"""
import os, re, select, socket, subprocess, sys, time
SCR = os.environ.get("DHRUVA_TEST_TMP", "/tmp/dhruva_qemu_test"); os.makedirs(SCR, exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402

elf = sys.argv[1]
img = os.path.join(SCR, "qicmp.img")
with open(img, "wb") as f:
    f.truncate(64 * 1024 * 1024)
UPORT = 23456
q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                      "-drive", f"file={img},if=sd,format=raw,cache=writethrough",
                      "-device", "usb-net,netdev=n0",
                      "-netdev", f"user,id=n0,hostfwd=udp:127.0.0.1:{UPORT}-:{UPORT}"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
ok = True


def check(c, label):
    global ok
    print(("[PASS] " if c else "[FAIL] ") + label, flush=True)
    ok &= bool(c)


def pump(sec, until=None):
    global buf
    end = time.time() + sec
    while time.time() < end:
        r, _, _ = select.select([q.stdout], [], [], 0.3)
        if r:
            ch = q.stdout.read1(4096)
            if not ch:
                break
            buf += ch
            if until and until in buf:
                return True
    return until is None


def cmd(line, until, sec=30):
    mark = len(buf)
    q.stdin.write((line + "\r").encode()); q.stdin.flush()
    pump(sec, until.encode())
    return buf[mark:].decode(errors="replace")


pump(120, b"background device0 probe complete")
pump(5)
for _ in range(10):
    if "BOUND" in cmd("ifconfig", "BOUND", 15):
        break
check(b"BOUND" in buf, "guest has a DHCP lease")

# the default-deny firewall drops datagrams to closed ports silently (no
# unreachable: stealth by policy); one it lets through that no endpoint
# claims gets the port unreachable
out = cmd("fw add allow udp any %d" % UPORT, "fw", 10) + cmd("", "zzz", 1)
# 30 datagrams to an unbound port, then let the guest poll the network
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for i in range(30):
    s.sendto(b"hello %d" % i, ("127.0.0.1", UPORT))
s.close()
out = cmd("ping 10.0.2.2", "packets", 20)        # any network poll drains the datagrams
pump(2)
out = cmd("netstat", "TCP connections", 20)
m = re.search(r"ICMP port unreachable sent: (\d+) \(rate-limited away: (\d+)\)", out)
sent, supp = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
check(m is not None and sent >= 1, f"unbound UDP port answered with ICMP port unreachable (sent {sent})")
check(m is not None and sent <= 20 and supp >= 1, f"rate limit holds: 30 datagrams at once, at most 10 a second answered (sent {sent}, suppressed {supp})")

# the receive side (an unreachable ends a DNS/NTP wait) is a boot self-test:
# QEMU's slirp does not relay ICMP errors for UDP (its host sockets are
# unconnected), so it cannot be driven from here
q.kill()
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
