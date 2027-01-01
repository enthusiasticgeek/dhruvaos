#!/usr/bin/env python3
"""Post-quantum preshared keys for WireGuard: the PC side of DhruvaOS's
`wg pq` (kernel/net/wgpq.vani), 2027-01-01.

WireGuard's handshake is X25519, which a quantum computer could break. Its
optional preshared key (PSK) is mixed into every session key. This exchange
gives both peers a fresh 256-bit PSK every two minutes, agreed with
ML-KEM-768 (FIPS 203), so the tunnel stays secret even if X25519 falls
("hybrid": an attacker must break both). No PSK is ever typed, copied over a
serial console or stored: only the two static ML-KEM public keys are
exchanged once (over SSH, which DhruvaOS already runs with the
post-quantum mlkem768x25519-sha256 key exchange).

The design follows the structure Rosenpass uses (static-static plus
ephemeral KEMs, the responder confirming first), with ML-KEM-768 for all
three encapsulations and WireGuard's own primitives for the rest. It is
not the Rosenpass wire format and has not been formally verified.

  HASH  BLAKE2s-256              KDF   WireGuard's HKDF with HMAC-BLAKE2s
  MAC   keyed BLAKE2s-128        AEAD  ChaCha20-Poly1305 (empty plaintext
                                       = a tag), 96-bit nonce: 4 zero bytes
                                       + 64-bit little-endian counter
  KEM   ML-KEM-768: ek 1184, ct 1088, ss 32 (OpenSSL 3.5 here)

  spk_i, spk_r   the initiator's (board's) and responder's (PC's) static
                 encapsulation keys; each side knows both
  ck0 = HASH(LABEL)
  h0  = HASH(ck0 || HASH(spk_i) || HASH(spk_r))
  1 I->R  sid (4, LE), epk (ephemeral ek), ct1 = Encaps(spk_r) -> ss1
          mac = MAC(HASH("wgpq mac1" || spk_r), sid || epk || ct1)
          h1 = HASH(h0 || sid || epk || ct1), ck1 = KDF1(ck0, ss1)
  2 R->I  ct2 = Encaps(epk) -> ss2, ct3 = Encaps(spk_i) -> ss3
          h2 = HASH(h1 || ct2 || ct3)
          ck2 = KDF1(ck1, ss2), ck3 = KDF1(ck2, ss3)
          (k2, k3, psk) = KDF3(ck3, h2)
          tag2 = AEAD(k2, 0, "", h2)       (R could decapsulate ct1: it holds dk_r)
  3 I->R  tag3 = AEAD(k3, 0, "", h2)       (I could decapsulate ct3 and ct2)
  4 R->I  tag4 = AEAD(k3, 1, "", h2)       (R installed psk)
  Both install psk for their WireGuard peer; I then starts a handshake.

Every datagram: type (1..4), fragment index, fragment count, version 1,
sid (LE), then up to 1200 bytes of the message (1 and 2 are two fragments:
IP fragments are often dropped on home routers). The responder answers a
repeated message 1 or 3 with the same reply (kept per sid), so the
initiator can retry until it gets an answer.

  python3 test/wgpq_peer.py genkey DIR           # DIR/wgpq.seed (0600), DIR/wgpq.pub
  python3 test/wgpq_peer.py fingerprint FILE.pub
  sudo python3 test/wgpq_peer.py serve --seed DIR/wgpq.seed --peer board.pub \\
        --port 51821 --wg-if wg0 --wg-peer <the board's WireGuard public key>
  python3 test/wgpq_peer.py --vectors            # known answers for `wg pq selftest`
"""
import argparse
import ctypes
import ctypes.util
import hashlib
import hmac
import os
import socket
import struct
import subprocess
import sys
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

LABEL = b"DhruvaOS WGPQ v1: ML-KEM-768, BLAKE2s, ChaCha20-Poly1305"
EK, CT, SS = 1184, 1088, 32
FRAG = 1200
VERSION = 1


# ---- primitives -------------------------------------------------------------
def HASH(*parts):
    h = hashlib.blake2s(digest_size=32)
    for p in parts:
        h.update(p)
    return h.digest()


def MAC(key, x):
    return hashlib.blake2s(x, digest_size=16, key=key).digest()


def HMAC(key, x):
    return hmac.new(key, x, hashlib.blake2s).digest()


def KDF(n, key, x):
    t0 = HMAC(key, x)
    out, prev = [], b""
    for i in range(1, n + 1):
        prev = HMAC(t0, prev + bytes([i]))
        out.append(prev)
    return out


def AEAD_TAG(key, ctr, ad):
    return ChaCha20Poly1305(key).encrypt(b"\0" * 4 + struct.pack("<Q", ctr), b"", ad)


def tag_ok(key, ctr, ad, tag):
    return hmac.compare_digest(AEAD_TAG(key, ctr, ad), tag)


def fingerprint(ek):
    h = HASH(ek)[:16].hex()
    return " ".join(h[i:i + 4] for i in range(0, 32, 4))


# ---- ML-KEM-768 through OpenSSL 3.5 (libcrypto, ctypes) -----------------------
_L = ctypes.CDLL(ctypes.util.find_library("crypto"))
_p, _sz = ctypes.c_void_p, ctypes.c_size_t
for _n, _r, _a in [
    ("EVP_PKEY_CTX_new_from_name", _p, [_p, ctypes.c_char_p, _p]),
    ("EVP_PKEY_CTX_new_from_pkey", _p, [_p, _p, _p]),
    ("EVP_PKEY_keygen_init", ctypes.c_int, [_p]),
    ("EVP_PKEY_generate", ctypes.c_int, [_p, ctypes.POINTER(_p)]),
    ("EVP_PKEY_CTX_free", None, [_p]),
    ("EVP_PKEY_free", None, [_p]),
    ("EVP_PKEY_CTX_set_params", ctypes.c_int, [_p, _p]),
    ("EVP_PKEY_get_octet_string_param", ctypes.c_int, [_p, ctypes.c_char_p, ctypes.c_char_p, _sz, ctypes.POINTER(_sz)]),
    ("EVP_PKEY_new_raw_public_key_ex", _p, [_p, ctypes.c_char_p, _p, ctypes.c_char_p, _sz]),
    ("EVP_PKEY_encapsulate_init", ctypes.c_int, [_p, _p]),
    ("EVP_PKEY_decapsulate_init", ctypes.c_int, [_p, _p]),
    ("EVP_PKEY_encapsulate", ctypes.c_int, [_p, ctypes.c_char_p, ctypes.POINTER(_sz), ctypes.c_char_p, ctypes.POINTER(_sz)]),
    ("EVP_PKEY_decapsulate", ctypes.c_int, [_p, ctypes.c_char_p, ctypes.POINTER(_sz), ctypes.c_char_p, _sz]),
]:
    getattr(_L, _n).restype = _r
    getattr(_L, _n).argtypes = _a


class _PARAM(ctypes.Structure):
    _fields_ = [("key", ctypes.c_char_p), ("data_type", ctypes.c_uint), ("data", _p),
                ("data_size", _sz), ("return_size", _sz)]


def _octet_params(name, value):
    arr = (_PARAM * 2)()
    buf = ctypes.create_string_buffer(value, len(value))
    arr[0] = _PARAM(name, 5, ctypes.cast(buf, _p), len(value), 0)   # OSSL_PARAM_OCTET_STRING
    return arr, buf


class KemKey:
    """An ML-KEM-768 key pair from a 64-byte seed d || z (FIPS 203 KeyGen)."""

    def __init__(self, seed):
        assert len(seed) == 64
        ctx = _L.EVP_PKEY_CTX_new_from_name(None, b"ML-KEM-768", None)
        if not ctx or _L.EVP_PKEY_keygen_init(ctx) != 1:
            raise RuntimeError("OpenSSL has no ML-KEM-768 (3.5 or later needed)")
        arr, keep = _octet_params(b"seed", seed)
        pk = _p()
        ok = _L.EVP_PKEY_CTX_set_params(ctx, ctypes.cast(arr, _p)) == 1 and _L.EVP_PKEY_generate(ctx, ctypes.byref(pk)) == 1
        _L.EVP_PKEY_CTX_free(ctx)
        ctypes.memset(keep, 0, len(seed))
        if not ok:
            raise RuntimeError("ML-KEM key generation failed")
        self._pk = pk
        buf, n = ctypes.create_string_buffer(EK), _sz()
        if _L.EVP_PKEY_get_octet_string_param(pk, b"pub", buf, EK, ctypes.byref(n)) != 1 or n.value != EK:
            raise RuntimeError("cannot read the ML-KEM public key")
        self.ek = buf.raw

    def decaps(self, ct):
        ctx = _L.EVP_PKEY_CTX_new_from_pkey(None, self._pk, None)
        ss, sl = ctypes.create_string_buffer(SS), _sz(SS)
        ok = _L.EVP_PKEY_decapsulate_init(ctx, None) == 1 and _L.EVP_PKEY_decapsulate(ctx, ss, ctypes.byref(sl), ct, len(ct)) == 1
        _L.EVP_PKEY_CTX_free(ctx)
        if not ok:
            raise ValueError("decapsulation failed")
        return ss.raw

    def __del__(self):
        if getattr(self, "_pk", None):
            _L.EVP_PKEY_free(self._pk)


def encaps(ek, m=None):
    """(ss, ct); m = the 32-byte message (random unless given: test vectors)."""
    pk = _L.EVP_PKEY_new_raw_public_key_ex(None, b"ML-KEM-768", None, ek, len(ek))
    if not pk:
        raise ValueError("not an ML-KEM-768 public key")
    ctx = _L.EVP_PKEY_CTX_new_from_pkey(None, pk, None)
    keep = None
    if m is not None:
        arr, keep = _octet_params(b"ikme", m)
        ok = _L.EVP_PKEY_encapsulate_init(ctx, ctypes.cast(arr, _p)) == 1
    else:
        ok = _L.EVP_PKEY_encapsulate_init(ctx, None) == 1
    ct, cl, ss, sl = ctypes.create_string_buffer(CT), _sz(CT), ctypes.create_string_buffer(SS), _sz(SS)
    ok = ok and _L.EVP_PKEY_encapsulate(ctx, ct, ctypes.byref(cl), ss, ctypes.byref(sl)) == 1
    _L.EVP_PKEY_CTX_free(ctx)
    _L.EVP_PKEY_free(pk)
    if not ok:
        raise ValueError("encapsulation failed")
    return ss.raw, ct.raw


# ---- the protocol ---------------------------------------------------------------
def mac_key(spk_r):
    return HASH(b"wgpq mac1", spk_r)


def h0_of(spk_i, spk_r):
    return HASH(HASH(LABEL), HASH(spk_i), HASH(spk_r))


def initiator_msg1(spk_i, spk_r, sid, eseed, m1):
    """Returns (msg1 body incl. mac, state) -- also used for the test vectors."""
    e = KemKey(eseed)
    ss1, ct1 = encaps(spk_r, m1)
    sidb = struct.pack("<I", sid)
    body = e.ek + ct1
    mac = MAC(mac_key(spk_r), sidb + body)
    h1 = HASH(h0_of(spk_i, spk_r), sidb, e.ek, ct1)
    ck1 = KDF(1, HASH(LABEL), ss1)[0]
    return body + mac, {"e": e, "h1": h1, "ck1": ck1}


def responder_msg2(me, spk_i, sid, msg1, m2=None, m3=None):
    """Checks msg1 and answers it: (msg2, h2, k3, psk) or None."""
    if len(msg1) != EK + CT + 16:
        return None
    sidb = struct.pack("<I", sid)
    epk, ct1, mac = msg1[:EK], msg1[EK:EK + CT], msg1[EK + CT:]
    if not hmac.compare_digest(MAC(mac_key(me.ek), sidb + epk + ct1), mac):
        return None
    ss1 = me.decaps(ct1)
    h1 = HASH(h0_of(spk_i, me.ek), sidb, epk, ct1)
    ck1 = KDF(1, HASH(LABEL), ss1)[0]
    ss2, ct2 = encaps(epk, m2)
    ss3, ct3 = encaps(spk_i, m3)
    h2 = HASH(h1, ct2, ct3)
    ck3 = KDF(1, KDF(1, ck1, ss2)[0], ss3)[0]
    k2, k3, psk = KDF(3, ck3, h2)
    return ct2 + ct3 + AEAD_TAG(k2, 0, h2), h2, k3, psk


def initiator_msg3(me, st, msg2):
    """(msg3, k3, h2, psk) or None if msg2 is not the responder's."""
    if len(msg2) != CT + CT + 16:
        return None
    ct2, ct3, tag2 = msg2[:CT], msg2[CT:2 * CT], msg2[2 * CT:]
    ss2 = st["e"].decaps(ct2)
    ss3 = me.decaps(ct3)
    h2 = HASH(st["h1"], ct2, ct3)
    ck3 = KDF(1, KDF(1, st["ck1"], ss2)[0], ss3)[0]
    k2, k3, psk = KDF(3, ck3, h2)
    if not tag_ok(k2, 0, h2, tag2):
        return None
    return AEAD_TAG(k3, 0, h2), k3, h2, psk


def frames(typ, sid, msg):
    parts = [msg[i:i + FRAG] for i in range(0, len(msg), FRAG)] or [b""]
    return [bytes([typ, i, len(parts), VERSION]) + struct.pack("<I", sid) + p for i, p in enumerate(parts)]


class Responder:
    """Answers the board's exchanges on a UDP socket; calls on_psk(psk) after a
    confirmed message 3 (before acknowledging it)."""

    PENDING_MAX = 8
    PENDING_S = 20.0
    MSG1_PER_S = 10

    def __init__(self, seed, peer_ek, on_psk, port, bind="0.0.0.0", family=socket.AF_INET, log=print):
        self.me = KemKey(seed)
        self.peer = peer_ek
        self.on_psk = on_psk
        self.log = log
        self.sock = socket.socket(family, socket.SOCK_DGRAM)
        self.sock.bind((bind, port))
        self.sock.settimeout(0.2)
        self.pending = {}            # (addr, sid) -> dict
        self.reasm = {}              # (addr, typ, sid) -> {index: bytes}
        self.rate = [0.0, 0]
        self.stats = {"exchanges": 0, "bad": 0, "msg1": 0, "retries": 0}
        self.run = True
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def close(self):
        self.run = False
        self.t.join(2)
        self.sock.close()

    def _send(self, addr, typ, sid, msg):
        for f in frames(typ, sid, msg):
            self.sock.sendto(f, addr)

    def _loop(self):
        while self.run:
            try:
                d, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                self._handle(d, addr)
            except Exception as ex:          # a malformed message must not stop the service
                self.stats["bad"] += 1
                self.log(f"wgpq: dropped a message from {addr[0]}: {ex}")

    def _handle(self, d, addr):
        now = time.time()
        for k in [k for k, v in self.pending.items() if now - v["t"] > self.PENDING_S]:
            del self.pending[k]
        if len(d) < 8 or d[3] != VERSION or d[0] not in (1, 3) or d[2] < 1 or d[2] > 2 or d[1] >= d[2]:
            self.stats["bad"] += 1
            return
        typ, idx, cnt = d[0], d[1], d[2]
        sid = struct.unpack("<I", d[4:8])[0]
        key = (addr, typ, sid)
        parts = self.reasm.setdefault(key, {})
        parts[idx] = d[8:]
        if len(self.reasm) > 32:
            self.reasm.pop(next(iter(self.reasm)))
        if len(parts) < cnt:
            return
        msg = b"".join(parts[i] for i in range(cnt))
        del self.reasm[key]
        pk = (addr, sid)
        if typ == 1:
            p = self.pending.get(pk)
            if p is not None and p["msg1"] == msg:   # a retry: the same answer again
                self.stats["retries"] += 1
                self._send(addr, 2, sid, p["msg2"])
                return
            if now - self.rate[0] >= 1.0:
                self.rate = [now, 0]
            self.rate[1] += 1
            if self.rate[1] > self.MSG1_PER_S or len(self.pending) >= self.PENDING_MAX:
                self.stats["bad"] += 1
                return
            r = responder_msg2(self.me, self.peer, sid, msg)
            if r is None:
                self.stats["bad"] += 1
                return
            self.stats["msg1"] += 1
            msg2, h2, k3, psk = r
            self.pending[pk] = {"t": now, "msg1": msg, "msg2": msg2, "h2": h2, "k3": k3, "psk": psk, "done": False}
            self._send(addr, 2, sid, msg2)
            return
        # message 3
        p = self.pending.get(pk)
        if p is None or len(msg) != 16 or not tag_ok(p["k3"], 0, p["h2"], msg):
            self.stats["bad"] += 1
            return
        if not p["done"]:
            self.on_psk(p["psk"])
            p["done"] = True
            self.stats["exchanges"] += 1
            self.log(f"wgpq: new preshared key agreed with {addr[0]} (exchange {self.stats['exchanges']})")
        else:
            self.stats["retries"] += 1
        self._send(addr, 4, sid, AEAD_TAG(p["k3"], 1, p["h2"]))


def wg_setter(iface, peer_pub):
    """on_psk for a Linux WireGuard interface: `wg set`, the key through a pipe
    (never on disk or in argv)."""
    import base64

    def set_psk(psk):
        subprocess.run(["wg", "set", iface, "peer", peer_pub, "preshared-key", "/dev/stdin"],
                       input=base64.b64encode(psk) + b"\n", check=True)
    return set_psk


# ---- known-answer vectors for the board's `wg pq selftest` ----------------------------
def vectors():
    seed_i = bytes(range(64))
    seed_r = bytes(range(64, 128))
    eseed = bytes(range(128, 192))
    m1, m2, m3 = bytes([1] * 32), bytes([2] * 32), bytes([3] * 32)
    sid = 0x11223344
    I, R = KemKey(seed_i), KemKey(seed_r)
    msg1, st = initiator_msg1(I.ek, R.ek, sid, eseed, m1)
    msg2, h2, k3, psk = responder_msg2(R, I.ek, sid, msg1, m2, m3)
    msg3, k3i, h2i, psk_i = initiator_msg3(I, st, msg2)
    assert psk == psk_i and k3 == k3i
    print("HASH(spk_i)   ", HASH(I.ek).hex())
    print("HASH(spk_r)   ", HASH(R.ek).hex())
    print("HASH(msg1)    ", HASH(msg1).hex())
    print("HASH(msg2)    ", HASH(msg2).hex())
    print("msg3          ", msg3.hex())
    print("msg4          ", AEAD_TAG(k3, 1, h2).hex())
    print("psk           ", psk.hex())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vectors", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("genkey")
    g.add_argument("dir")
    f = sub.add_parser("fingerprint")
    f.add_argument("pub")
    s = sub.add_parser("serve")
    s.add_argument("--seed", required=True)
    s.add_argument("--peer", required=True, help="the board's wgpq.pub (from `wg pq key`, fetched with scp)")
    s.add_argument("--port", type=int, default=51821)
    s.add_argument("--bind", default="0.0.0.0")
    s.add_argument("--wg-if", help="Linux WireGuard interface to set the PSK on")
    s.add_argument("--wg-peer", help="the board's WireGuard public key (base64), on --wg-if")
    a = ap.parse_args()
    if a.vectors:
        return vectors()
    if a.cmd == "genkey":
        os.makedirs(a.dir, exist_ok=True)
        seed = os.urandom(64)
        sp = os.path.join(a.dir, "wgpq.seed")
        fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(seed)
        ek = KemKey(seed).ek
        with open(os.path.join(a.dir, "wgpq.pub"), "wb") as fh:
            fh.write(ek)
        print(f"{sp} (secret, 0600) and {os.path.join(a.dir, 'wgpq.pub')}\nfingerprint {fingerprint(ek)}")
        return 0
    if a.cmd == "fingerprint":
        ek = open(a.pub, "rb").read()
        if len(ek) != EK:
            print(f"not a wgpq public key ({len(ek)} bytes, want {EK})")
            return 1
        print(fingerprint(ek))
        return 0
    if a.cmd == "serve":
        st = os.stat(a.seed)
        if st.st_mode & 0o077:
            print(f"{a.seed} is readable by others: chmod 600 it")
            return 1
        seed = open(a.seed, "rb").read()
        peer = open(a.peer, "rb").read()
        if len(seed) != 64 or len(peer) != EK:
            print("bad seed or peer key size")
            return 1
        if a.wg_if and a.wg_peer:
            on_psk = wg_setter(a.wg_if, a.wg_peer)
        else:
            def on_psk(psk):
                print("wgpq: (no --wg-if) agreed a key; not installed anywhere")
        r = Responder(seed, peer, on_psk, a.port, a.bind)
        print(f"wgpq: answering on UDP {a.bind}:{a.port}; this PC {fingerprint(r.me.ek)}, board {fingerprint(peer)}", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            r.close()
        return 0
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
