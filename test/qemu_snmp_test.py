#!/usr/bin/env python3
"""QEMU test: the SNMPv3 agent (net/snmp.vani), 2026-12-26.

IPv4 through a slirp UDP forward (127.0.0.1:16161 -> guest 161); IPv6 with
crafted frames on a raw segment (as test/qemu_coap_test.py), from a
link-local address. The manager is test/snmp_v3.py, written from the RFCs;
net-snmp's snmpget/snmpwalk (if installed) and pysnmp (if importable) are
independent implementations. Checks:
  - off by default, no answer while off; `snmp on`
  - with no user: discovery works, then usmStatsUnknownUserNames
  - `snmp user`: keys localized to the engine (80 00 7E D9 05 + serial)
  - discovery report (usmStatsUnknownEngineIDs) with engine ID, boots, time
  - authPriv Get of sysDescr/sysUpTime/sysName; the response is encrypted
    (no plaintext in it) and its digest verifies
  - GetNext walk of the whole view: in strictly increasing order, ends with
    endOfMibView; GetBulk (non-repeaters + repetitions)
  - noSuchInstance / noSuchObject; Set -> noAccess, counted
  - refusals: wrong digest, unknown user, authNoPriv (unsupported level),
    time outside the window (an authenticated report carrying the right
    time), wrong boots, v2c community message (no answer, counted)
  - net-snmp snmpget/snmpwalk over IPv4; pysnmp if importable
  - the same Get over IPv6
  - reboot: engineBoots + 1, the user kept, the old boots refused
  - `snmp off`: no answers

Usage: python3 test/qemu_snmp_test.py build/dhruva.elf
"""
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402
import qemu_mdns_test as mt  # noqa: E402  (raw-segment helpers: ip6, udp6)
import devkey_provision as dp  # noqa: E402
import snmp_v3 as sv  # noqa: E402

PORT4 = 16161
GUEST_PORT, HOST_PORT = 21554, 21555
HMAC_ = bytes.fromhex("020000000079")
HLL = bytes.fromhex("fe800000000000000000000000000079")
USER, AUTH, PRIV = "monitor", "auth-pass-1", "priv-pass-1"
ENGINE = bytes.fromhex("80007ed905") + bytes.fromhex("78563412f0debc9a")   # QEMU serial stand-in


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0",
                          "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", f"user,id=u0,ipv4=on,ipv6=on,hostfwd=udp:127.0.0.1:{PORT4}-:161",
                          "-netdev", "hubport,id=b1,hubid=0,netdev=u0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}",
                          "-netdev", "hubport,id=b2,hubid=0,netdev=d0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    return g


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    mt.GUEST_PORT, mt.HOST_PORT = GUEST_PORT, HOST_PORT
    seg = mt.Seg()
    tmp = tempfile.mkdtemp(prefix="snmp_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    secret = dp.save_secret(tmp, False)
    g = boot(elf, sd)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(5)

    def xfer4(m):
        sock.sendto(m, ("127.0.0.1", PORT4))
        try:
            d, _ = sock.recvfrom(4096)
            return d
        except socket.timeout:
            return None

    def qsend(c, pattern, timeout):
        o = g.cmd(c, "\x00never", 1)
        end = time.time() + timeout
        while not re.search(pattern, o) and time.time() < end:
            o += g.cmd("", "\x00never", 1)
        return o

    def status():
        out = g.cmd("snmp", "decryption", 10)
        return out

    def up(gg, first=True):
        if first:
            check(gg.wait(0, "recovery scan complete", 180), "guest up")
        else:                                              # a clean shutdown skips the recovery scan
            for _ in range(60):
                if "up " in gg.cmd("uptime", "up ", 5):
                    break
                time.sleep(2)
        for _ in range(30):
            if "BOUND" in gg.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        gg.cmd("sshd start", "sessions this boot", 20)       # the background reader of the wired NIC

    try:
        up(g)
        check(dp.provision(qsend, secret) == 0, "device key (QEMU stand-in)")
        out = g.cmd("snmp", "snmp:", 10)
        check("snmp: off" in out, "off by default", out)
        m = sv.Manager(xfer4, USER, AUTH, PRIV)
        check(m.discover() is None, "no answer while off")
        out = g.cmd("snmp on", "decryption", 15)
        check("agent on UDP 161" in out and "user none" in out, "`snmp on` (no user yet)", out)
        time.sleep(2)

        # no user: discovery still works, then unknownUserNames
        r = m.discover()
        check(r is not None and m.report_kind(r) == "unknownEngineIDs" and r["engine"] == ENGINE and r["boots"] >= 1,
              f"discovery: report usmStatsUnknownEngineIDs, engine ID {r['engine'].hex() if r else None}, boots {r['boots'] if r else None}")
        r = m.get("1.3.6.1.2.1.1.3.0", flags=4 | 3)
        check(r is not None and m.report_kind(r) == "unknownUserNames" and not r["flags"] & 1,
              "no user configured: report usmStatsUnknownUserNames (unauthenticated)")

        # the user
        out = g.cmd(f"snmp user {USER} {AUTH} {PRIV}", "user set|could not|must", 120)
        check("user set" in out, "`snmp user`: keys localized and stored", out)
        out = g.cmd("snmp user x short short2", "snmp:", 10)
        check("8 to 64" in out, "passwords shorter than 8 are refused", out)

        # authPriv Get
        r = m.discover()
        rr = m.get("1.3.6.1.2.1.1.1.0", "1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.1.5.0")
        ok_get = rr is not None and rr["pdu_type"] == sv.RESPONSE and rr["err"] == 0 and len(rr["varbinds"]) == 3
        check(ok_get, "authPriv Get of sysDescr, sysUpTime, sysName -> a Response", rr)
        if ok_get:
            d = dict((o, (t, v)) for o, t, v in rr["varbinds"])
            check(d["1.3.6.1.2.1.1.1.0"][1].startswith(b"DhruvaOS on "), f"sysDescr {d['1.3.6.1.2.1.1.1.0'][1]!r}")
            check(d["1.3.6.1.2.1.1.3.0"][0] == 0x43 and sv.dec_int(d["1.3.6.1.2.1.1.3.0"][1]) > 100, "sysUpTime is TimeTicks (centiseconds)")
            check(d["1.3.6.1.2.1.1.5.0"][1] == b"dhruvaos", f"sysName is the host name ({d['1.3.6.1.2.1.1.5.0'][1]!r})")
            check(rr["auth_ok"] is True and rr["flags"] & 3 == 3, "the response is authPriv and its digest verifies")
            check(b"DhruvaOS" not in m.last_raw and b"dhruvaos" not in m.last_raw, "the response is encrypted (no plaintext on the wire)")
            check(rr["context_engine"] == ENGINE, "contextEngineID is the board's engine ID")

        # walk
        got, end = m.walk("1.3.6.1")
        keys = [sv.oid_key(o) for o, _, _ in got]
        check(len(got) == 32 and keys == sorted(keys) and len(set(map(tuple, keys))) == 32 and end is not None and end["varbinds"][0][1] == 0x82,
              f"GetNext walk: {len(got)} objects in strictly increasing order, then endOfMibView", "\n".join(o for o, _, _ in got))
        names = [o for o, _, _ in got]
        check("1.3.6.1.2.1.2.2.1.6.1" in names and "1.3.6.1.6.3.10.2.1.1.0" in names and "1.3.6.1.6.3.15.1.1.4.0" in names,
              "the walk covers ifTable, snmpEngine and usmStats")
        ifd = dict((o, v) for o, _, v in got)
        check(ifd.get("1.3.6.1.2.1.2.2.1.2.1") == b"eth0" and len(ifd.get("1.3.6.1.2.1.2.2.1.6.1", b"")) == 6,
              f"ifDescr eth0, ifPhysAddress 6 bytes ({ifd.get('1.3.6.1.2.1.2.2.1.2.1')!r})")
        check(ifd.get("1.3.6.1.6.3.10.2.1.1.0") == ENGINE, "snmpEngineID in the MIB is the engine ID")
        rb = m.getbulk(1, 5, "1.3.6.1.2.1.1.4", "1.3.6.1.2.1.2.2.1.1")
        okb = rb is not None and rb["pdu_type"] == sv.RESPONSE and len(rb["varbinds"]) == 6
        check(okb and rb["varbinds"][0][0] == "1.3.6.1.2.1.1.4.0" and rb["varbinds"][1][0] == "1.3.6.1.2.1.2.2.1.1.1"
              and rb["varbinds"][2][0] == "1.3.6.1.2.1.2.2.1.2.1",
              "GetBulk: 1 non-repeater, 5 repetitions of the other", rb and [v[0] for v in rb["varbinds"]])

        # exceptions and Set
        r = m.get("1.3.6.1.2.1.1.1.5", "1.3.6.1.2.1.99.0")
        check(r is not None and r["varbinds"][0][1] == 0x81 and r["varbinds"][1][1] == 0x80,
              "Get: noSuchInstance for a known object, noSuchObject otherwise", r)
        r = m.request(sv.SET, ["1.3.6.1.2.1.1.5.0"])
        check(r is not None and r["err"] == 6 and r["eidx"] == 1, "Set -> noAccess (read-only agent)", r)

        # refusals
        r = m.get("1.3.6.1.2.1.1.3.0", bad_digest=True)
        check(r is not None and m.report_kind(r) == "wrongDigests" and not r["flags"] & 1, "a wrong digest -> report usmStatsWrongDigests, no data")
        r = m.get("1.3.6.1.2.1.1.3.0", user=b"intruder")
        check(r is not None and m.report_kind(r) == "unknownUserNames", "an unknown user -> report usmStatsUnknownUserNames")
        r = m.get("1.3.6.1.2.1.1.3.0", flags=5)
        check(r is not None and m.report_kind(r) == "unsupportedSecLevels", "authNoPriv -> report usmStatsUnsupportedSecLevels")
        r = m.get("1.3.6.1.2.1.1.3.0", etime=m.time + 1000)
        check(r is not None and m.report_kind(r) == "notInTimeWindows" and r["flags"] & 1 and r["auth_ok"] is True
              and abs(r["time"] - (m.time + int(time.time() - m.t_at))) <= 3,
              "a time outside the window -> an authenticated notInTimeWindows report with the board's time", r)
        r = m.get("1.3.6.1.2.1.1.3.0", boots=m.boots + 1)
        check(r is not None and m.report_kind(r) == "notInTimeWindows", "wrong engineBoots -> notInTimeWindows")
        v2c = sv.seq(sv.ber_int(1), sv.ber_oct(b"public"), sv.seq(sv.ber_int(1), sv.ber_int(0), sv.ber_int(0),
                     sv.seq(sv.seq(sv.ber_oid("1.3.6.1.2.1.1.5.0"), b"\x05\x00")), tag=0xA0))
        check(xfer4(v2c) is None, "an SNMPv2c community request gets no answer")
        st = status()
        check(re.search(r"v1/v2c [1-9]", st) and re.search(r"writes refused [1-9]", st) and re.search(r"wrong digest [1-9]", st),
              "`snmp` counts the refusals", st)

        # net-snmp (an independent implementation)
        if shutil.which("snmpget"):
            env = dict(os.environ, SNMP_PERSISTENT_DIR=tmp, SNMPCONFPATH=tmp, MIBS="", HOME=tmp)
            base = ["-v3", "-l", "authPriv", "-u", USER, "-a", "SHA-256", "-A", AUTH, "-x", "AES", "-X", PRIV,
                    "-r", "1", "-t", "4", "-On", "-Oq", f"udp:127.0.0.1:{PORT4}"]
            p = subprocess.run(["snmpget"] + base + ["1.3.6.1.2.1.1.5.0", "1.3.6.1.2.1.1.1.0"], capture_output=True, text=True, env=env, timeout=40)
            check(p.returncode == 0 and "dhruvaos" in p.stdout and "DhruvaOS on" in p.stdout, "net-snmp snmpget (SHA-256 + AES)", p.stdout + p.stderr)
            p = subprocess.run(["snmpwalk"] + base + ["1.3.6.1"], capture_output=True, text=True, env=env, timeout=90)
            lines = [x for x in p.stdout.splitlines() if x.startswith(".1.3.6.1") and "No more variables" not in x]
            check(p.returncode == 0 and len(lines) == 32, f"net-snmp snmpwalk: {len(lines)} objects", p.stdout[-800:] + p.stderr)
            p = subprocess.run(["snmpget"] + base[:5] + ["-a", "SHA-256", "-A", "wrong-password", "-x", "AES", "-X", PRIV]
                               + base[13:] + ["1.3.6.1.2.1.1.5.0"], capture_output=True, text=True, env=env, timeout=40)
            check(p.returncode != 0 and "dhruvaos" not in p.stdout, "net-snmp with a wrong password gets nothing", p.stdout + p.stderr)
        else:
            print("[INFO] net-snmp not installed: skipped")
        try:
            import asyncio
            from pysnmp.hlapi.v3arch.asyncio import (SnmpEngine, UsmUserData, UdpTransportTarget, ContextData,
                                                     ObjectType, ObjectIdentity, get_cmd, usmHMAC192SHA256AuthProtocol,
                                                     usmAesCfb128Protocol)

            async def pys():
                return await get_cmd(SnmpEngine(), UsmUserData(USER, AUTH, PRIV, authProtocol=usmHMAC192SHA256AuthProtocol,
                                                               privProtocol=usmAesCfb128Protocol),
                                     await UdpTransportTarget.create(("127.0.0.1", PORT4), timeout=4, retries=1), ContextData(),
                                     ObjectType(ObjectIdentity("1.3.6.1.2.1.1.5.0")))
            ei, es, _, vbs = asyncio.run(pys())
            check(ei is None and not es and b"dhruvaos" in bytes(vbs[0][1]), f"pysnmp get ({ei} {es})")
        except ImportError:
            print("[INFO] pysnmp not importable: skipped")

        # IPv6 over the raw segment
        out = g.cmd("ip6", "MTU", 10)
        mll = re.search(r"link-local (fe80:[0-9a-f:]+)", out)
        bmac = None
        if mll:
            bll = socket.inet_pton(socket.AF_INET6, mll.group(1))
            out2 = g.cmd("ifconfig", "ip=", 8)
            mm = re.search(r"([0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5})", out2)
            bmac = bytes.fromhex(mm.group(1).replace(":", "")) if mm else b"\xff" * 6

            def xfer6(msg):
                u = mt.udp6(HLL, bll, 40161, 161, msg)
                fr = bmac + HMAC_ + struct.pack("!H", 0x86DD) + mt.ip6(HLL, bll, 17, u, hl=64)
                mk = seg.mark()
                seg.send(fr)
                end = time.time() + 6
                while time.time() < end:
                    for f in seg.since(mk):
                        if len(f) > 62 and f[12:14] == b"\x86\xdd" and f[20] == 17 and f[38:54] == HLL and struct.unpack("!H", f[56:58])[0] == 40161:
                            return f[62:]
                    time.sleep(0.1)
                return None
            m6 = sv.Manager(xfer6, USER, AUTH, PRIV)
            r = m6.discover()
            r6 = m6.get("1.3.6.1.2.1.1.5.0") if r else None
            check(r6 is not None and r6["auth_ok"] and r6["varbinds"][0][2] == b"dhruvaos", "IPv6: discovery and an authPriv Get of sysName", r6)
        else:
            check(False, "IPv6: the board's link-local address", out)

        # reboot: boots + 1, user kept
        boots0 = m.boots
        g.cmd("shutdown", "SAFE TO POWER OFF", 60)
        g.q.kill()
        g.q.wait()
        g = boot(elf, sd)
        up(g, False)
        check(dp.provision(qsend, secret) == 0, "same device key after the reboot")
        st = ""
        end = time.time() + 60
        while time.time() < end and f"user {USER}" not in st:
            st = status()
            time.sleep(3)
        check(f"user {USER}" in st and "agent on UDP 161" in st, "after a reboot: on, the user kept", st)
        r = m.get("1.3.6.1.2.1.1.3.0")                    # still the old boots
        check(r is not None and m.report_kind(r) == "notInTimeWindows" and r["boots"] == boots0 + 1,
              f"after a reboot: engineBoots {boots0} -> {r['boots'] if r else None}; the old boots is refused")
        m.boots, m.time, m.t_at = r["boots"], r["time"], time.time()
        r = m.get("1.3.6.1.2.1.1.5.0")
        check(r is not None and r["pdu_type"] == sv.RESPONSE and r["varbinds"][0][2] == b"dhruvaos", "with the new boots: answered")

        out = g.cmd("snmp off", "snmp:", 10)
        time.sleep(1)
        check(m.discover() is None, "`snmp off`: no answers")
    finally:
        seg.run = False
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
