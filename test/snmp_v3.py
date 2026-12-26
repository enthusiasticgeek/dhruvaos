#!/usr/bin/env python3
"""A small SNMPv3 manager for testing the board's agent (net/snmp.vani),
written here from the RFCs, independent of the board's code:
  BER (X.690), SNMPv3 message (RFC 3412), USM (RFC 3414) with
  HMAC-SHA-256-192 (RFC 7860) and AES-128-CFB (RFC 3826), PDUs (RFC 3416).
It can also build deliberately wrong messages (bad digest, wrong time,
wrong level, v2c) for the agent's refusal paths.

The transport is a function bytes -> bytes | None, so the same client runs
over a UDP socket (IPv4) or crafted IPv6 frames.
"""
import hashlib
import hmac
import os
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# ---- BER ---------------------------------------------------------------------------


def tlv(tag, content):
    n = len(content)
    if n < 128:
        ln = bytes([n])
    else:
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        ln = bytes([0x80 | len(b)]) + b
    return bytes([tag]) + ln + content


def ber_int(v, tag=0x02):
    n = 1
    while True:
        try:
            return tlv(tag, v.to_bytes(n, "big", signed=True))
        except OverflowError:
            n += 1


def ber_oct(b):
    return tlv(0x04, b)


def ber_oid(s):
    arcs = [int(x) for x in s.strip(".").split(".")] if isinstance(s, str) else list(s)
    out = bytearray()
    for i, v in enumerate([arcs[0] * 40 + arcs[1]] + arcs[2:]):
        g = [v & 0x7F]
        v >>= 7
        while v:
            g.append(0x80 | (v & 0x7F))
            v >>= 7
        out += bytes(reversed(g))
    return tlv(0x06, bytes(out))


def seq(*items, tag=0x30):
    return tlv(tag, b"".join(items))


def parse(b, i=0):
    """one TLV at i -> (tag, content bytes, next index)"""
    tag = b[i]
    n = b[i + 1]
    j = i + 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(b[j:j + k], "big")
        j += k
    if j + n > len(b):
        raise ValueError("truncated")
    return tag, b[j:j + n], j + n


def items(b):
    out, i = [], 0
    while i < len(b):
        t, c, i = parse(b, i)
        out.append((t, c))
    return out


def dec_int(c):
    return int.from_bytes(c, "big", signed=True)


def dec_oid(c):
    arcs, v = [], 0
    for x in c:
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            arcs.append(v)
            v = 0
    first = arcs[0]
    a = 0 if first < 40 else (1 if first < 80 else 2)
    return ".".join(str(x) for x in [a, first - 40 * a] + arcs[1:])


# ---- USM keys (RFC 3414 A.2 with SHA-256, RFC 7860) ----------------------------------


def password_to_key(pw, engine_id):
    pw = pw.encode() if isinstance(pw, str) else pw
    rep = (pw * (1048576 // len(pw) + 1))[:1048576]
    ku = hashlib.sha256(rep).digest()
    return hashlib.sha256(ku + engine_id + ku).digest()


def cfb(key16, iv, data, enc):
    c = Cipher(algorithms.AES(key16), modes.CFB(iv))
    x = c.encryptor() if enc else c.decryptor()
    return x.update(data) + x.finalize()


GET, GETNEXT, RESPONSE, SET, GETBULK, REPORT = 0xA0, 0xA1, 0xA2, 0xA3, 0xA5, 0xA8
USM_STATS = "1.3.6.1.6.3.15.1.1."
USM_NAMES = {"1": "unsupportedSecLevels", "2": "notInTimeWindows", "3": "unknownUserNames",
             "4": "unknownEngineIDs", "5": "wrongDigests", "6": "decryptionErrors"}


class Manager:
    def __init__(self, xfer, user, auth_pw, priv_pw):
        self.xfer, self.user = xfer, user.encode()
        self.auth_pw, self.priv_pw = auth_pw, priv_pw
        self.engine, self.boots, self.time, self.t_at = b"", 0, 0, 0.0
        self.msgid, self.reqid, self.salt = 1000, 5000, int.from_bytes(os.urandom(8), "big")
        self.akey = self.pkey = None
        self.last_raw = None

    # -- build ----
    def message(self, pdu_type, varbinds, flags=7, user=None, engine=None, boots=None, etime=None,
                nonrep=0, maxrep=0, bad_digest=False, version=3, akey=None, reqid=None):
        """varbinds: [(oid, value bytes)]; flags 7 = authPriv + reportable"""
        import time as _t
        self.msgid += 1
        self.reqid += 1
        rid = self.reqid if reqid is None else reqid
        e1, e2 = (nonrep, maxrep) if pdu_type == GETBULK else (0, 0)
        vbl = seq(*[seq(ber_oid(o), v) for o, v in varbinds])
        pdu = seq(ber_int(rid), ber_int(e1), ber_int(e2), vbl, tag=pdu_type)
        eng = self.engine if engine is None else engine
        scoped = seq(ber_oct(eng), ber_oct(b""), pdu)
        b = self.boots if boots is None else boots
        t = (self.time + int(_t.time() - self.t_at)) if etime is None else etime
        privp = b""
        if flags & 2:
            self.salt = (self.salt + 1) & (2 ** 64 - 1)
            privp = self.salt.to_bytes(8, "big")
            iv = struct.pack(">II", b, t) + privp
            data = ber_oct(cfb(self.pkey[:16], iv, scoped, True))
        else:
            data = scoped
        authp = b"\0" * 24 if flags & 1 else b""
        u = self.user if user is None else user
        usm = seq(ber_oct(eng), ber_int(b), ber_int(t), ber_oct(u), ber_oct(authp), ber_oct(privp))
        glob = seq(ber_int(self.msgid), ber_int(1400), ber_oct(bytes([flags])), ber_int(3))
        msg = seq(ber_int(version), glob, ber_oct(usm), data)
        if flags & 1:
            k = akey or self.akey
            d = hmac.new(k, msg, hashlib.sha256).digest()[:24]
            if bad_digest:
                d = bytes([d[0] ^ 1]) + d[1:]
            i = msg.index(b"\x04\x18" + b"\0" * 24) + 2
            msg = msg[:i] + d + msg[i + 24:]
        return msg

    # -- parse ----
    def decode(self, raw, verify=True):
        """-> dict(flags, engine, boots, time, user, auth_ok, pdu_type, reqid, err, eidx, varbinds, encrypted)"""
        top = items(parse(raw)[1])
        ver = dec_int(top[0][1])
        glob = items(top[1][1])
        flags = glob[2][1][0]
        usm = items(parse(top[2][1])[1])
        r = {"version": ver, "msgid": dec_int(glob[0][1]), "flags": flags, "engine": usm[0][1],
             "boots": dec_int(usm[1][1]), "time": dec_int(usm[2][1]), "user": usm[3][1], "auth_ok": None,
             "encrypted": bool(flags & 2)}
        if flags & 1 and verify and self.akey:
            authp = usm[4][1]
            z = raw.replace(authp, b"\0" * len(authp), 1)
            r["auth_ok"] = hmac.compare_digest(hmac.new(self.akey, z, hashlib.sha256).digest()[:24], authp)
        if top[3][0] == 0x04:
            iv = struct.pack(">II", r["boots"], r["time"]) + usm[5][1]
            scoped = cfb(self.pkey[:16], iv, top[3][1], False)
        else:
            scoped = tlv(top[3][0], top[3][1])
        sc = items(parse(scoped)[1])
        r["context_engine"] = sc[0][1]
        r["pdu_type"] = sc[2][0]
        pd = items(sc[2][1])
        r["reqid"], r["err"], r["eidx"] = dec_int(pd[0][1]), dec_int(pd[1][1]), dec_int(pd[2][1])
        vbs = []
        for _, vb in items(pd[3][1]):
            (ot, oc), (vt, vc) = items(vb)
            vbs.append((dec_oid(oc), vt, vc))
        r["varbinds"] = vbs
        return r

    def report_kind(self, r):
        if r and r["pdu_type"] == REPORT and r["varbinds"] and r["varbinds"][0][0].startswith(USM_STATS):
            return USM_NAMES.get(r["varbinds"][0][0][len(USM_STATS):].split(".")[0])
        if r and r["pdu_type"] == REPORT and r["varbinds"]:
            return r["varbinds"][0][0]
        return None

    # -- flows ----
    def discover(self):
        """engine-ID discovery (RFC 3414 4): a reportable noAuthNoPriv request
        with an empty engine ID and user -> Report usmStatsUnknownEngineIDs"""
        import time as _t
        raw = self.xfer(self.message(GET, [], flags=4, user=b"", engine=b"", boots=0, etime=0))
        if raw is None:
            return None
        r = self.decode(raw, verify=False)
        self.engine, self.boots, self.time, self.t_at = r["engine"], r["boots"], r["time"], _t.time()
        self.akey = password_to_key(self.auth_pw, self.engine)
        self.pkey = password_to_key(self.priv_pw, self.engine)
        return r

    def request(self, pdu_type, oids, **kw):
        raw = self.xfer(self.message(pdu_type, [(o, b"\x05\x00") for o in oids], **kw))
        self.last_raw = raw
        if raw is None:
            return None
        return self.decode(raw)

    def get(self, *oids, **kw):
        return self.request(GET, list(oids), **kw)

    def getnext(self, *oids, **kw):
        return self.request(GETNEXT, list(oids), **kw)

    def getbulk(self, nonrep, maxrep, *oids, **kw):
        return self.request(GETBULK, list(oids), nonrep=nonrep, maxrep=maxrep, **kw)

    def walk(self, start="1.3.6.1", limit=200):
        out, cur = [], start
        for _ in range(limit):
            r = self.getnext(cur)
            if r is None or r["pdu_type"] != RESPONSE:
                return out, r
            o, t, v = r["varbinds"][0]
            if t == 0x82:          # endOfMibView
                return out, r
            out.append((o, t, v))
            cur = o
        return out, None


def oid_key(o):
    return [int(x) for x in o.split(".")]
