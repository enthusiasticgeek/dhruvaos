#!/usr/bin/env python3
"""A minimal WireGuard peer (responder) for testing DhruvaOS's WireGuard client
in QEMU, written from the WireGuard paper / protocol description
(https://www.wireguard.com/protocol/), independent of the board's code.

Noise_IKpsk2_25519_ChaChaPoly_BLAKE2s: it answers handshake initiations,
derives the transport keys, decrypts data packets (replay-checked) and
answers ICMP echo requests and UDP datagrams to port 7 (echo) inside the
tunnel. Keepalives are counted.

Used as a library by test/qemu_wg_test.py, and to print known-answer vectors
for the board's `wg selftest`:

    python3 test/wg_peer.py --vectors
"""
import hashlib
import hmac
import socket
import os
import struct
import threading
import time

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives import serialization

CONSTRUCTION = b"Noise_IKpsk2_25519_ChaChaPoly_BLAKE2s"
IDENTIFIER = b"WireGuard v1 zx2c4 Jason@zx2c4.com"
LABEL_MAC1 = b"mac1----"


def HASH(x):
    return hashlib.blake2s(x, digest_size=32).digest()


def MAC(key, x):
    return hashlib.blake2s(x, digest_size=16, key=key).digest()


def HMAC(key, x):
    return hmac.new(key, x, lambda d=b"": hashlib.blake2s(d, digest_size=32)).digest()


def KDF(n, key, x):
    t0 = HMAC(key, x)
    out, prev = [], b""
    for i in range(1, n + 1):
        prev = HMAC(t0, prev + bytes([i]))
        out.append(prev)
    return out


def pub(priv):
    return X25519PrivateKey.from_private_bytes(priv).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def DH(priv, pubkey):
    return X25519PrivateKey.from_private_bytes(priv).exchange(X25519PublicKey.from_public_bytes(pubkey))


def AEAD(key, counter, plain, ad):
    return ChaCha20Poly1305(key).encrypt(b"\0\0\0\0" + struct.pack("<Q", counter), plain, ad)


def AEAD_DEC(key, counter, ct, ad):
    return ChaCha20Poly1305(key).decrypt(b"\0\0\0\0" + struct.pack("<Q", counter), ct, ad)


LABEL_COOKIE = b"cookie--"


def _rotl(v, c):
    return ((v << c) & 0xFFFFFFFF) | (v >> (32 - c))


def hchacha20(key, nonce16):
    """HChaCha20 (draft-irtf-cfrg-xchacha-03 2.2), written from the draft."""
    st = [0x61707865, 0x3320646e, 0x79622d32, 0x6b206574] + list(struct.unpack("<8I", key)) + list(struct.unpack("<4I", nonce16))
    def qr(a, b, c, d):
        st[a] = (st[a] + st[b]) & 0xFFFFFFFF; st[d] = _rotl(st[d] ^ st[a], 16)
        st[c] = (st[c] + st[d]) & 0xFFFFFFFF; st[b] = _rotl(st[b] ^ st[c], 12)
        st[a] = (st[a] + st[b]) & 0xFFFFFFFF; st[d] = _rotl(st[d] ^ st[a], 8)
        st[c] = (st[c] + st[d]) & 0xFFFFFFFF; st[b] = _rotl(st[b] ^ st[c], 7)
    for _ in range(10):
        qr(0, 4, 8, 12); qr(1, 5, 9, 13); qr(2, 6, 10, 14); qr(3, 7, 11, 15)
        qr(0, 5, 10, 15); qr(1, 6, 11, 12); qr(2, 7, 8, 13); qr(3, 4, 9, 14)
    return struct.pack("<8I", *(st[0:4] + st[12:16]))


# the draft's HChaCha20 test vector (2.2.1), checked at import
assert hchacha20(bytes(range(32)), bytes.fromhex("000000090000004a0000000031415927")) == bytes.fromhex(
    "82413b4227b27bfed30e42508a877d73a0f9e4d58a74a853c12ec41326d3ecdc"), "hchacha20"


def XAEAD(key, nonce24, plain, ad):
    return ChaCha20Poly1305(hchacha20(key, nonce24[:16])).encrypt(b"\0\0\0\0" + nonce24[16:], plain, ad)


def XAEAD_DEC(key, nonce24, ct, ad):
    return ChaCha20Poly1305(hchacha20(key, nonce24[:16])).decrypt(b"\0\0\0\0" + nonce24[16:], ct, ad)


def tai64n(sec, nsec):
    return struct.pack(">QI", 0x400000000000000A + sec, nsec)


def initiation(s_priv_i, s_pub_r, e_priv_i, sender, ts, psk=b"\0" * 32):
    """The initiator's message (what the board must produce), and its state."""
    C = HASH(CONSTRUCTION)
    H = HASH(C + IDENTIFIER)
    H = HASH(H + s_pub_r)
    e_pub = pub(e_priv_i)
    C = KDF(1, C, e_pub)[0]
    H = HASH(H + e_pub)
    C, k = KDF(2, C, DH(e_priv_i, s_pub_r))
    enc_static = AEAD(k, 0, pub(s_priv_i), H)
    H = HASH(H + enc_static)
    C, k = KDF(2, C, DH(s_priv_i, s_pub_r))
    enc_ts = AEAD(k, 0, ts, H)
    H = HASH(H + enc_ts)
    msg = struct.pack("<BxxxI", 1, sender) + e_pub + enc_static + enc_ts
    msg += MAC(HASH(LABEL_MAC1 + s_pub_r), msg) + b"\0" * 16
    return msg, C, H


class Peer:
    """The responder: a UDP socket on 127.0.0.1:port (QEMU slirp reaches it as 10.0.2.2)."""

    def __init__(self, port, s_priv, peer_pub, tunnel_ip, family=socket.AF_INET, host="127.0.0.1", psk=b"\0" * 32):
        self.s_priv, self.s_pub, self.peer_pub, self.psk = s_priv, pub(s_priv), peer_pub, psk
        self.tunnel_ip = socket.inet_aton(tunnel_ip)
        self.sock = socket.socket(family, socket.SOCK_DGRAM)
        self.sock.bind((host, port))
        self.sock.settimeout(0.5)
        self.run = True
        self.lock = threading.Lock()
        self.handshakes = 0
        self.keepalives = 0
        self.echo_icmp = 0
        self.echo_udp = 0
        self.bad = []
        self.replays = 0
        self.last_ts = b""
        self.session = None   # (my_index, peer_index, send_key, recv_key, endpoint)
        self.send_ctr = 0
        self.mtu = 1420          # the tunnel MTU (padding stops here)
        self.recv_max = -1
        self.seen = set()
        self.inner = []       # decrypted inner packets
        self.sent_data = []   # (message, address) of every data message sent, for replay tests
        self.init_state = None  # (index, C, H, e_priv) while our initiation is pending
        self.require_cookie = False   # as responder: answer only initiations with a valid mac2
        self.cookie_secret = os.urandom(32)
        self.cookies_sent = 0
        self.cookie = None            # as initiator: a cookie from the board, for mac2
        self.cookies_received = 0
        self.last_mac1 = None
        self.initiations = 0
        self.responses = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def close(self):
        self.run = False

    def move(self, port, host="127.0.0.1", family=socket.AF_INET):
        """Roaming (2026-12-25): continue from a new UDP port; the board must
        follow once an authenticated message arrives from it."""
        ns = socket.socket(family, socket.SOCK_DGRAM)
        ns.bind((host, port))
        ns.settimeout(0.5)
        old, self.sock = self.sock, ns
        old.close()

    def _loop(self):
        while self.run:
            sock = self.sock
            try:
                d, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:          # the socket was replaced (move)
                continue
            try:
                self._handle(d, addr)
            except Exception as e:   # a malformed message must not kill the peer
                with self.lock:
                    self.bad.append(repr(e))

    def _handle(self, d, addr):
        t = d[0]
        if t == 1 and len(d) == 148:
            self._initiation(d, addr)
        elif t == 2 and len(d) == 92:
            self._response(d, addr)
        elif t == 3 and len(d) == 64:
            self._cookie_reply(d, addr)
        elif t == 4 and len(d) >= 32:
            self._data(d, addr)
        else:
            with self.lock:
                self.bad.append(f"type {t} len {len(d)}")

    def _cookie_for(self, addr):
        ip = socket.inet_aton(addr[0]) if ":" not in addr[0] else socket.inet_pton(socket.AF_INET6, addr[0])
        return MAC(self.cookie_secret, ip + struct.pack("!H", addr[1]))

    def _initiation(self, d, addr):
        if MAC(HASH(LABEL_MAC1 + self.s_pub), d[:116]) != d[116:132]:
            raise ValueError("mac1")
        if self.require_cookie:
            ck = self._cookie_for(addr)
            if MAC(ck, d[:132]) != d[132:148]:
                nonce = os.urandom(24)
                enc = XAEAD(HASH(LABEL_COOKIE + self.s_pub), nonce, ck, d[116:132])
                with self.lock:
                    self.cookies_sent += 1
                self.sock.sendto(struct.pack("<BxxxI", 3, struct.unpack("<I", d[4:8])[0]) + nonce + enc, addr)
                return
        sender = struct.unpack("<I", d[4:8])[0]
        e_pub = d[8:40]
        C = HASH(CONSTRUCTION)
        H = HASH(C + IDENTIFIER)
        H = HASH(H + self.s_pub)
        C = KDF(1, C, e_pub)[0]
        H = HASH(H + e_pub)
        C, k = KDF(2, C, DH(self.s_priv, e_pub))
        s_pub_i = AEAD_DEC(k, 0, d[40:88], H)
        if s_pub_i != self.peer_pub:
            raise ValueError("unknown initiator static key")
        H = HASH(H + d[40:88])
        C, k = KDF(2, C, DH(self.s_priv, s_pub_i))
        ts = AEAD_DEC(k, 0, d[88:116], H)
        if ts <= self.last_ts:
            raise ValueError("timestamp not newer (replayed initiation)")
        self.last_ts = ts
        H = HASH(H + d[88:116])
        # response
        e_priv_r = X25519PrivateKey.generate().private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        e_pub_r = pub(e_priv_r)
        C = KDF(1, C, e_pub_r)[0]
        H = HASH(H + e_pub_r)
        C = KDF(1, C, DH(e_priv_r, e_pub))[0]
        C = KDF(1, C, DH(e_priv_r, s_pub_i))[0]
        C, tau, k = KDF(3, C, self.psk)
        H = HASH(H + tau)
        empty = AEAD(k, 0, b"", H)
        H = HASH(H + empty)
        my_index = 0x1000 + self.handshakes
        resp = struct.pack("<BxxxII", 2, my_index, sender) + e_pub_r + empty
        resp += MAC(HASH(LABEL_MAC1 + s_pub_i), resp) + b"\0" * 16
        recv_key, send_key = KDF(2, C, b"")   # the responder's are the initiator's swapped
        with self.lock:
            self.session = (my_index, sender, send_key, recv_key, addr)
            self.send_ctr = 0
            self.recv_max = -1
            self.seen = set()
            self.handshakes += 1
        self.sock.sendto(resp, addr)

    def _data(self, d, addr):
        with self.lock:
            sess = self.session
        if not sess or struct.unpack("<I", d[4:8])[0] != sess[0]:
            raise ValueError("data for an unknown index")
        ctr = struct.unpack("<Q", d[8:16])[0]
        plain = AEAD_DEC(sess[3], ctr, d[16:], b"")
        with self.lock:
            if ctr in self.seen or ctr + 2048 <= self.recv_max:
                self.replays += 1
                return
            self.seen.add(ctr)
            self.recv_max = max(self.recv_max, ctr)
            self.session = (sess[0], sess[1], sess[2], sess[3], addr)   # roaming: reply where it came from
        if not plain:
            with self.lock:
                self.keepalives += 1
            return
        with self.lock:
            self.inner.append(plain)
        self._inner(plain)

    # ---- initiator side (2026-12-25): the board as responder ----
    def initiate(self, addr, ts=None, e_priv=None, index=None):
        """Send a handshake initiation to the board at addr (its listen port);
        the response is consumed by the receive loop. Returns the message."""
        e_priv = e_priv or X25519PrivateKey.generate().private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        index = index if index is not None else 0x2000 + self.initiations
        if ts is None:
            t = time.time()
            ts = tai64n(int(t), int((t % 1) * 1e9))
        msg, C, H = initiation(self.s_priv, self.peer_pub, e_priv, index, ts, self.psk)
        if self.cookie is not None:
            msg = msg[:132] + MAC(self.cookie, msg[:132])
        self.last_mac1 = msg[116:132]
        with self.lock:
            self.init_state = (index, C, H, e_priv)
            self.initiations += 1
        self.sock.sendto(msg, addr)
        return msg

    def _cookie_reply(self, d, addr):
        receiver = struct.unpack("<I", d[4:8])[0]
        st = self.init_state
        if st is None or receiver != st[0] or self.last_mac1 is None:
            raise ValueError("cookie reply for no initiation of ours")
        ck = XAEAD_DEC(HASH(LABEL_COOKIE + self.peer_pub), d[8:32], d[32:64], self.last_mac1)
        with self.lock:
            self.cookie = ck
            self.cookies_received += 1

    def _response(self, d, addr):
        if MAC(HASH(LABEL_MAC1 + self.s_pub), d[:60]) != d[60:76]:
            raise ValueError("response mac1")
        sender_r, receiver = struct.unpack("<II", d[4:12])
        st = self.init_state
        if st is None or receiver != st[0]:
            raise ValueError("response for no initiation of ours")
        index, C, H, e_priv = st
        e_pub_r = d[12:44]
        C = KDF(1, C, e_pub_r)[0]
        H = HASH(H + e_pub_r)
        C = KDF(1, C, DH(e_priv, e_pub_r))[0]
        C = KDF(1, C, DH(self.s_priv, e_pub_r))[0]
        C, tau, k = KDF(3, C, self.psk)
        H = HASH(H + tau)
        AEAD_DEC(k, 0, d[44:60], H)            # the empty payload authenticates
        send_key, recv_key = KDF(2, C, b"")
        with self.lock:
            self.session = (index, sender_r, send_key, recv_key, addr)
            self.send_ctr = 0
            self.recv_max = -1
            self.seen = set()
            self.init_state = None
            self.responses += 1
        self.send_inner(b"")                    # the first data message confirms the session (a keepalive)

    def send_inner(self, pkt):
        with self.lock:
            sess = self.session
            ctr = self.send_ctr
            self.send_ctr += 1
        if not sess:
            return
        # pad to 16 but never past the MTU, as Linux/wireguard-go do
        # (whitepaper 5.4.6); a full-size packet then is NOT a multiple of 16
        pad = min((-len(pkt)) % 16, max(0, self.mtu - len(pkt)))
        msg = struct.pack("<BxxxIQ", 4, sess[1], ctr) + AEAD(sess[2], ctr, pkt + b"\0" * pad, b"")
        with self.lock:
            self.sent_data.append((msg, sess[4]))
        self.sock.sendto(msg, sess[4])

    def _inner(self, p):
        if len(p) < 20 or p[0] >> 4 != 4:
            return
        ihl = (p[0] & 15) * 4
        total = struct.unpack("!H", p[2:4])[0]
        p = p[:total]
        src, dst, proto = p[12:16], p[16:20], p[9]
        if dst != self.tunnel_ip:
            return
        body = p[ihl:]
        if proto == 1 and body[0] == 8:      # ICMP echo request -> reply
            rb = b"\0\0\0\0" + body[4:]                 # type 0 (reply), code 0, checksum 0, then id / seq / data
            rb = rb[:2] + struct.pack("!H", csum(rb)) + rb[4:]
            with self.lock:
                self.echo_icmp += 1
            self.send_inner(ip4(dst, src, 1, rb))
        elif proto == 17:
            sport, dport = struct.unpack("!HH", body[0:4])
            if dport == 7:
                data = body[8:struct.unpack("!H", body[4:6])[0]]
                with self.lock:
                    self.echo_udp += 1
                self.send_inner(ip4(dst, src, 17, udp(dst, src, 7, sport, data)))


def csum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def ip4(src, dst, proto, payload):
    h = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, proto, 0, src, dst)
    h = h[:10] + struct.pack("!H", csum(h)) + h[12:]
    return h + payload


def udp(src, dst, sport, dport, data):
    u = struct.pack("!HHHH", sport, dport, 8 + len(data), 0) + data
    c = csum(src + dst + struct.pack("!BBH", 0, 17, len(u)) + u) or 0xFFFF
    return u[:6] + struct.pack("!H", c) + u[8:]


if __name__ == "__main__":
    import sys
    if "--vectors" in sys.argv:
        # fixed inputs for `wg selftest`: private keys are 32 bytes 0x01.., 0x41.., 0x81..
        si = bytes(range(1, 33))
        sr = bytes(range(0x41, 0x61))
        ei = bytes(range(0x81, 0xA1))
        ts = tai64n(1766600000, 123456789)
        msg, C, H = initiation(si, pub(sr), ei, 0x11223344, ts)
        print("static_i_pub ", pub(si).hex())
        print("static_r_pub ", pub(sr).hex())
        print("ephemeral_pub", pub(ei).hex())
        print("timestamp    ", ts.hex())
        print("initiation   ", msg.hex())
        print("C after init ", C.hex())
        print("H after init ", H.hex())
        # transport keys for a fixed responder ephemeral, as the initiator derives them
        er = bytes(range(0xC1, 0xE1))
        C2 = KDF(1, C, pub(er))[0]
        H2 = HASH(H + pub(er))
        C2 = KDF(1, C2, DH(ei, pub(er)))[0]
        C2 = KDF(1, C2, DH(si, pub(er)))[0]
        C2, tau, k = KDF(3, C2, b"\0" * 32)
        H2 = HASH(H2 + tau)
        empty = AEAD(k, 0, b"", H2)
        resp = struct.pack("<BxxxII", 2, 0x55667788, 0x11223344) + pub(er) + empty
        resp += MAC(HASH(LABEL_MAC1 + pub(si)), resp) + b"\0" * 16
        send, recv = KDF(2, C2, b"")
        print("response     ", resp.hex())
        print("send_key     ", send.hex())
        print("recv_key     ", recv.hex())
        pkt = ip4(socket.inet_aton("10.66.0.2"), socket.inet_aton("10.66.0.1"), 17, udp(socket.inet_aton("10.66.0.2"), socket.inet_aton("10.66.0.1"), 5000, 7, b"hello wg"))
        pad = (-len(pkt)) % 16
        data = struct.pack("<BxxxIQ", 4, 0x55667788, 0) + AEAD(send, 0, pkt + b"\0" * pad, b"")
        print("data ctr 0   ", data.hex())
