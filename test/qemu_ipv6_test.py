#!/usr/bin/env python3
"""QEMU test: IPv6 (2026-12-23; net/ipv6.vani, docs/IPV6_PLAN.md).

QEMU's user network with both families (ipv4=on,ipv6=on: naming only one
turns the other OFF): router advertisements for fec0::/64 from fe80::2, the
host is fec0::2 (its ::1). Checks:

  1. addresses: link-local after DAD, a SLAAC address, the router
  2. ping6 the host's global address and the router's link-local address
  3. `ip6 selftest`: hostile frames (zero-length ND options, RA from off
     the link, extension-header abuse, fragments, bad checksums, cache
     exhaustion, echo flood) refused and counted, tables bounded
  4. the firewall over IPv6 (in the selftest: crafted SYNs through the real
     receive path): an unsolicited SYN to a closed port is translated and
     refused by the SAME stateful policy as IPv4; an `fw6` deny rule drops it
     before translation; an allow rule admits it. (Inbound connections
     cannot be forwarded: QEMU 10 rejects IPv6 host addresses in hostfwd --
     real inbound IPv6 is a board test.)
  5. outbound TCP over IPv6 through the translator (MQTT/TLS/PQC over IPv6:
     qemu_mqtt_test)
  6. no fault in the guest log

Usage: python3 test/qemu_ipv6_test.py build/dhruva.elf
"""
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
from qemu_netfuzz_test import FAULTS  # noqa: E402

def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="ip6_")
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
        out = ""
        for _ in range(20):
            out = g.cmd("ip6", "dropped:", 10)
            if "/64 preferred" in out:
                break
            time.sleep(2)
        m = re.search(r"ip6: address (fec0:[0-9a-f:]+)/64 preferred", out)
        board6 = m.group(1) if m else None
        check("ip6: link-local fe80::" in out, "link-local address formed (after duplicate address detection)", out)
        check(board6 is not None, f"SLAAC address from the router advertisement ({board6})", out)
        check("ip6: router fe80::2" in out, "default router learned (fe80::2)", out)

        out = g.cmd("ping6 fec0::2 3", "replies", 30)
        check("ping6: 3 of 3 replies" in out, "ping6 the host's global address fec0::2: 3/3", out)
        out = g.cmd("ping6 fe80::2 3", "replies", 30)
        check("ping6: 3 of 3 replies" in out, "ping6 the router's link-local address fe80::2: 3/3", out)
        out = g.cmd("ping6 fec0::dead:beef 1", "replies", 30)
        check("ping6: 0 of 1 replies" in out, "ping6 an address nobody has: no reply, no hang", out)

        out = g.cmd("ip6 selftest", "ip6 selftest: all passed", 30) + g.cmd("", "zz", 1)
        check("ip6 selftest: all passed" in out and "FAIL" not in out, "hostile IPv6 frames refused and counted, tables bounded; firewall decisions for IPv6", out[-1500:])

        # Inbound IPv6 connections cannot be tested here: QEMU 10's port
        # forwarding rejects IPv6 host addresses ("Bad host address"). The
        # firewall decisions an inbound frame meets are covered by
        # `ip6 selftest` above (crafted SYNs through the real receive path);
        # real inbound IPv6 (SSH, a closed port) is a board test.
        for name in ("unsolicited IPv6 SYN to a closed port", "fw6 deny rule", "fw6 allow rule"):
            check(name in out, f"firewall, IPv6: {name} (selftest)", out[-800:])
        out = g.cmd("mqtt pub [fec0::2]:9 plain t x", "mqtt:", 40)
        check("TCP connect to 0.255.0" in out or "refused" in out or "no answer" in out, "an outbound IPv6 TCP attempt goes through the translator", out[-300:])
        out = g.cmd("ip6", "dropped:", 10)
        mt = re.search(r"translated in (\d+) out (\d+)", out)
        check(mt is not None and int(mt.group(1)) > 0 and int(mt.group(2)) > 0, "TCP/UDP went through the translator both ways", out[-400:])
        f = [x for x in FAULTS if x in g.since(0)]
        check(not f, f"no fault in the guest log ({', '.join(f) if f else 'none'})", g.since(0)[-1500:] if f else "")
    finally:
        q.kill()
        q.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print("ipv6:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
