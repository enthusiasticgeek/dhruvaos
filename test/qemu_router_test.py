#!/usr/bin/env python3
"""QEMU test: internet through the board -- IPv4 forwarding + NAT
(2026-12-22, kernel/net/router.vani; tutorial "Internet for your access
point's stations").

QEMU has no WiFi radio, so the inside is the router's simulated station
(192.168.4.10) and the outside is QEMU's usb-net. Real traffic crosses the
translation path to echo servers on the PC (10.0.2.2 in the guest is the
PC's 127.0.0.1):
  - UDP datagram out and its echo back: addresses, port and checksums
    translated (both checksums verified by the station)
  - TCP: SYN -> SYN-ACK, data -> echoed data, then RST
  - nothing unsolicited gets in
  - not forwarded (counted): TTL 1, IP fragments, mid-stream TCP, GRE
  - an ICMP port-unreachable about the station's flow is translated back
    to the station, the quoted header included
  - the same again with the router's own DHCP client on the uplink (the
    path the access point uses, where the board itself is not on the uplink)
  - `router` status and on/off

Usage: python3 test/qemu_router_test.py build/dhruva.elf
"""
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (cmd helper)


def udp_echo(sock, seen):
    while True:
        try:
            data, addr = sock.recvfrom(2048)
        except OSError:
            return
        seen.append((data, addr))
        sock.sendto(data, addr)


def tcp_echo(srv, seen):
    while True:
        try:
            c, addr = srv.accept()
        except OSError:
            return
        seen.append(addr)
        c.settimeout(10)
        try:
            while True:
                d = c.recv(2048)
                if not d:
                    break
                c.sendall(d)
        except OSError:
            pass
        c.close()


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="router_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, extra=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and extra:
            print("   ", extra.strip()[-900:].replace("\n", "\n    "), flush=True)
        ok &= bool(cond)

    us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    us.bind(("127.0.0.1", 0))
    ts = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ts.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ts.bind(("127.0.0.1", 0))
    ts.listen(4)
    useen, tseen = [], []
    threading.Thread(target=udp_echo, args=(us, useen), daemon=True).start()
    threading.Thread(target=tcp_echo, args=(ts, tseen), daemon=True).start()
    uport, tport = us.getsockname()[1], ts.getsockname()[1]

    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
        buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
        st = {"buf": buf}
        cmd = ev.make_cmd(q, st)
        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", b"dhcp", 10):
            time.sleep(2)

        out = cmd("router", b"router: uplink", 10) + cmd("", b"zz", 1)
        check("router: off (idle)" in out, "`router` status: off and idle by default", out)
        check("router: uplink USB network adapter (CDC-ECM) -- link up" in out, "`router` names the uplink and its link state", out)

        for label, extra in (("the board's lease", ""), ("DHCP on the uplink", " dhcp")):
            out = cmd(f"router test 10.0.2.2 {uport} {tport}{extra}", b"router: stopped", 90) + cmd("", b"zz", 2)
            check(f"({label})" in out, f"router up with the uplink address from {label}", out)
            check("router: up -- stations 192.168.4.0/24 -> uplink 10.0.2.15 via 10.0.2.2, DNS 10.0.2.3" in out,
                  f"[{label}] uplink 10.0.2.15, router 10.0.2.2, DNS 10.0.2.3", out)
            check("PASS UDP" in out, f"[{label}] UDP out and back through the NAT", out)
            check("PASS TCP: SYN out" in out, f"[{label}] TCP SYN / SYN-ACK through the NAT", out)
            check("PASS TCP: data" in out, f"[{label}] TCP data echoed through the NAT", out)
            check("PASS no connection entry" in out, f"[{label}] inbound denied without a connection", out)
            check("PASS TTL 1" in out, f"[{label}] TTL 1 not forwarded", out)
            check("PASS IP fragment" in out, f"[{label}] IP fragment dropped", out)
            check("PASS mid-stream TCP ACK" in out, f"[{label}] mid-stream TCP and GRE dropped", out)
            check("PASS ICMP port unreachable" in out, f"[{label}] ICMP error translated back, quoted header included", out)
            check("router test: all passed" in out and "FAIL" not in out, f"[{label}] whole test passed", out)

        # what the PC saw: the board's uplink address, never 192.168.4.10
        # (QEMU's NAT shows guest traffic as coming from 127.0.0.1)
        # 2026-12-23: sides swapped -- a (simulated) wired station behind the
        # board, out over the board's own link: DHCP, ARP, ping, NAT both ways
        out = cmd(f"router wired test 10.0.2.2 {uport} {tport}", b"router: stopped", 90) + cmd("", b"zz", 2)
        check("router: up (test) -- simulated wired station 192.168.5.10" in out and "NO gateway offered" in out, "wired mode: up, board's link outside, no gateway offered by default", out)
        check("PASS wired DHCP: DISCOVER -> OFFER 192.168.5.10" in out, "wired mode: DHCP OFFER/ACK 192.168.5.10 from 192.168.5.1", out)
        check("PASS wired DHCP: no default gateway" in out, "wired mode: no default gateway in the lease (a plugged-in PC keeps its own route)", out)
        check("PASS wired ARP" in out and "PASS wired ping" in out, "wired mode: the board answers ARP and ping on 192.168.5.1", out)
        check("PASS UDP: wired station" in out and "PASS TCP: SYN out" in out and "PASS TCP: data" in out, "wired mode: UDP and TCP through the NAT over the board's own link", out)
        check("PASS ICMP port unreachable" in out and "PASS no connection entry" in out, "wired mode: inbound denied, ICMP error translated back", out)
        # 2026-12-23: IPv6 on the wired-inside port (net/ipv6.vani ip6_inside_frame)
        check("PASS wired IPv6: router solicitation -> advertisement" in out, "wired mode, IPv6: RS -> RA of the board's ULA prefix, router lifetime 0", out)
        check("PASS wired IPv6: Neighbor Solicitation" in out, "wired mode, IPv6: NS for <ULA>::1 -> NA (R|S|O)", out)
        check("PASS wired IPv6: ping6 <ULA>::1" in out and "PASS wired IPv6: an echo to an address" in out, "wired mode, IPv6: ping6 the board; other addresses unanswered", out)
        check("router test: all passed" in out and "FAIL" not in out, "wired mode: whole test passed", out)
        out = cmd("router wired on", b"no way out", 20) + cmd("", b"zz", 1)
        check("not on WiFi" in out or "no wired port" in out, "`router wired on` refuses without a WiFi link to route out of (QEMU)", out)
        check(len(useen) >= 2 and all(d == b"dhruva-nat-udp" for d, _ in useen), f"PC got the station's datagrams ({len(useen)})")
        check(len(tseen) >= 2, f"PC accepted the station's TCP connections ({len(tseen)})")

        out = cmd("router on", b"router:", 10) + cmd("router", b"router:", 10) + cmd("", b"zz", 1)
        check("router: on (idle)" in out, "`router on` arms it for the access point", out)
        out = cmd("router off", b"router:", 10) + cmd("router", b"router:", 10) + cmd("", b"zz", 1)
        check("router: off (idle)" in out, "`router off`", out)
        # `net prefer` (net/uplink.vani): WiFi by default, stored setting,
        # status names where the traffic goes and the wired link
        out = cmd("net", b"net: WiFi", 10) + cmd("", b"zz", 1)
        check("net: dhruvaos, prefer wifi; traffic on the wired port (10.0.2.15)" in out, "`net`: default host name, WiFi preferred, traffic on the wired port", out)
        check("net: DNS 10.0.2.3 (from DHCP)" in out, "`net`: DNS server from DHCP", out)
        check("net: internet" in out or "net: local network only" in out, "`net`: says whether the internet answered", out)
        check("net: wired link up, 100 Mbit/s full duplex" in out, "`net`: the wired link was seen by the 2 s link watch", out)
        out = cmd("net prefer wired", b"net: WiFi", 15) + cmd("", b"zz", 1)
        check("net: dhruvaos, prefer wired; traffic on the wired port" in out, "`net prefer wired` stored and shown", out)
        out = cmd("net prefer wifi", b"net: WiFi", 15) + cmd("net", b"net: WiFi", 10) + cmd("", b"zz", 1)
        check(out.count("dhruvaos, prefer wifi") >= 2, "`net prefer wifi` back to the default", out)
        # `net dns` (stored), `hostname` (stored, DHCP option 12), `netlog`
        out = cmd("net dns 1.1.1.1 9.9.9.9", b"net: WiFi", 15) + cmd("", b"zz", 1)
        check("net: DNS 1.1.1.1, 9.9.9.9 (set with `net dns`)" in out, "`net dns <ip> <ip>` sets both servers", out)
        out = cmd("ifconfig", b"ntp=", 10)
        check("dns=1.1.1.1" in out, "ifconfig shows the chosen DNS server", out)
        out = cmd("net dns auto", b"net: WiFi", 15) + cmd("", b"zz", 1)
        check("net: DNS 10.0.2.3 (from DHCP)" in out, "`net dns auto` back to DHCP's server", out)
        out = cmd("hostname garden-pi1", b"netlog:", 15) + cmd("hostname", b"garden", 10) + cmd("", b"zz", 1)
        check("host name set to garden-pi1" in out and out.count("garden-pi1") >= 2, "`hostname garden-pi1` set and shown", out)
        out = cmd("hostname -bad-", b"not first or last", 10)
        check("letters, digits" in out, "`hostname` rejects an invalid name", out)
        out = cmd("netlog", b"rotating", 10)
        check("traffic now on the wired port" in out and "address 10.0.2.15" in out and "DNS servers set: 1.1.1.1" in out and "host name set to garden-pi1" in out,
              "`netlog`: traffic, address, DNS and host name changes recorded", out)
        out = cmd("kernelslot trialwindow 700", b"seconds", 10)
        check("100..600" in out, "`kernelslot trialwindow` refuses more than 10 min", out)
        out = cmd("net prefer cable", b"wifi|wired", 10)
        check("usage: net prefer wifi|wired" in out, "`net prefer` rejects an unknown network", out)
        out = cmd("echo alive", b"alive", 10)
        check("alive" in out, "console usable afterwards")
    finally:
        q.kill()
        q.wait()
        us.close()
        ts.close()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
