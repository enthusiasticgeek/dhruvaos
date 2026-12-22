#!/usr/bin/env python3
"""Upload a signed kernel image to a DhruvaOS board over the network.

The board side is `kernelupload net [port]` (kernel/kernel_main.vani):
it accepts one TLS 1.3 connection on its tlsd server, which offers
X25519MLKEM768 key exchange only, CHACHA20_POLY1305 and mutual Ed25519
authentication against the pinned uploader key. It streams the image
into the INACTIVE A/B slot, requires a valid Ed25519 signature from the
provisioned kernelsig key, then re-reads the slot from SD and re-hashes
it before marking it ready.

Wire format (inside TLS):
    b"DKU1" | len u32 LE | flags u32 LE | sha256(image) | ed25519 sig (64)
    b"DKU2" | (the same fields) | slh-dsa-sha2-128s sig (7856)   [--pq, 2026-12-04]
    then the image bytes; the board replies with one "OK ..." / "FAIL ..." line.
    flags: bit 0 = activate after commit; bit 1 (2026-12-11) = resume-capable:
    the board answers "AT <offset>\n" after the header and the uploader sends
    the image from there. A connection that drops mid-stream (WiFi loss, a
    network path change) is resumed: the board keeps what it has and listens
    again, this script reconnects and sends only the rest (--retries).

Prerequisites (one-time, see test/tls_pki.py and test/kernel_sign.py):
    tls_pki.py init / board ...  -> ~/.config/dhruva/tls/{ca_cert,client_cert,client_key}.pem
    kernel_sign.py keygen        -> ~/.config/dhruva/kernel_signing_key.pem
    board: tlsd keygen + certbegin/certchunk/certend, tlsd client <hex>, kernelsig setkey <hex>

Usage:
    # on the board's UART shell (root):   kernelupload net
    python3 test/kernel_upload_net.py 192.168.1.239 build/dhruva_real_hw.img [--activate]
"""
import argparse
import hashlib
import os
import socket
import ssl
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kernel_sign  # noqa: E402  (same signing key + message format as the UART path)

DEFAULT_PKI = os.path.expanduser("~/.config/dhruva/tls")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("image")
    ap.add_argument("--port", type=int, default=4433)
    ap.add_argument("--pki", default=DEFAULT_PKI)
    ap.add_argument("--key", default=kernel_sign.DEFAULT_KEY, help="kernel signing key")
    ap.add_argument("--activate", action="store_true", help="activate the new slot after a verified commit")
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--pq", choices=["auto", "yes", "no"], default="auto", help="post-quantum SLH-DSA signature (DKU2)")
    ap.add_argument("--slh-key", default=kernel_sign.DEFAULT_SLH_KEY)
    ap.add_argument("--retries", type=int, default=5, help="reconnect and resume this many times after a dropped connection (0: never)")
    ap.add_argument("--record", type=int, default=2048, help="bytes per TLS record (2026-12-13: a board stalled on 8-16 KB records)")
    ap.add_argument("--stall", type=float, default=45.0, help="seconds without progress before a connection counts as dropped")
    ap.add_argument("--no-resume", action="store_true", help="old protocol: no AT reply, no resume (pre-2026-12-11 boards)")
    ap.add_argument("--drop-after", type=int, default=0, help=argparse.SUPPRESS)   # test aid: cut the first connection after N image bytes
    ap.add_argument("--rate", type=int, default=0, help=argparse.SUPPRESS)          # test aid: send at most N image bytes/s (a slow link)
    a = ap.parse_args()

    image = open(a.image, "rb").read()
    digest = hashlib.sha256(image).digest()
    sig = kernel_sign.load_key(a.key).sign(kernel_sign.signed_message(image))
    # 2026-12-04: DKU2 = DKU1 + an SLH-DSA-SHA2-128s (post-quantum) signature
    # over the same message. auto: when the key exists. A board with a
    # post-quantum key requires it; an older kernel only knows DKU1
    # (--pq no for an older fallback slot).
    pq = a.pq == "yes" or (a.pq == "auto" and os.path.exists(a.slh_key))
    flags = (1 if a.activate else 0) | (0 if a.no_resume else 2)
    header = (b"DKU2" if pq else b"DKU1") + struct.pack("<II", len(image), flags) + digest + sig
    assert len(header) == 108
    if pq:
        header += kernel_sign.slh_sign(kernel_sign.signed_message(image), a.slh_key)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False          # the board's identity is its CA-issued certificate
    ctx.load_verify_locations(os.path.join(a.pki, "ca_cert.pem"))
    ctx.load_cert_chain(os.path.join(a.pki, "client_cert.pem"), os.path.join(a.pki, "client_key.pem"))
    try:
        ctx.set_groups(["X25519MLKEM768"])  # Python >= 3.13 / OpenSSL >= 3.5
    except (AttributeError, ssl.SSLError):
        pass                                # the board refuses anything else anyway

    print(f"image {a.image}: {len(image)} bytes sha256={digest.hex()}")
    t1 = time.time()
    attempt = 0
    while True:
        try:
            return finish(a, ctx, header, image, t1)
        except (OSError, ssl.SSLError, ConnectionError) as e:
            if a.no_resume or attempt >= a.retries:
                print(f"\nconnection failed: {e!r}")
                return 1
            attempt += 1
            print(f"\nconnection lost ({e!r}) -- reconnecting to resume ({attempt}/{a.retries})", flush=True)
            time.sleep(min(2 * attempt, 10))


def read_line(s) -> bytes:
    line = b""
    while not line.endswith(b"\n"):
        chunk = s.recv(256)
        if not chunk:
            raise ConnectionError("board closed the connection")
        line += chunk
    return line


def finish(a, ctx, header, image, t1) -> int:
    """One connection: header, then the image from wherever the board says."""
    t0 = time.time()
    raw = socket.create_connection((a.host, a.port), timeout=a.timeout)
    s = ctx.wrap_socket(raw)
    print(f"TLS up in {time.time() - t0:.1f}s: {s.version()} {s.cipher()[0]}")
    # 2026-12-13: the header (108 bytes + a 7856-byte SLH-DSA signature) in
    # 1 KB TLS records -- one ~8 KB record stalled a board's header read
    for i in range(0, len(header), 1024):
        s.sendall(header[i:i + 1024])
    off = 0
    if not a.no_resume:
        # a board from before the resume protocol never answers: send all
        s.settimeout(15.0)
        try:
            got = read_line(s).decode(errors="replace").strip()
        except socket.timeout:
            got = ""
        if got.startswith("FAIL"):
            print(f"board: {got}")
            s.close()
            return 1
        if got.startswith("AT "):
            off = int(got[3:])
            if off:
                print(f"  board has {off} bytes already -- resuming")
        elif got:
            print(f"  unexpected reply {got!r} -- sending everything")
    s.settimeout(a.stall)
    step = 64 * 1024
    while off < len(image):
        end = min(off - (off % step) + step, len(image))
        if a.drop_after and off < a.drop_after <= end:
            end = a.drop_after
            s.sendall(image[off:end])
            a.drop_after = 0
            print(f"\n  (test) dropping the connection after {end} bytes", flush=True)
            s.close()
            raise ConnectionResetError("test drop")
        for i in range(off, end, a.record):           # one TLS record per a.record bytes
            s.sendall(image[i:min(i + a.record, end)])
            if a.rate:
                time.sleep((min(i + a.record, end) - i) / a.rate)
        off = end
        el = time.time() - t1
        print(f"\r  sent {off}/{len(image)} bytes  {off / el / 1024 if el > 0 else 0:.1f} KiB/s", end="", flush=True)
    print()
    s.settimeout(a.timeout)       # the commit re-reads the slot from SD: slow
    try:
        reply = read_line(s)
    except (ConnectionError, OSError):   # never retry here: the upload may already be committed
        reply = b""
    el = time.time() - t1
    try:
        s.close()
    except OSError:
        pass
    line = reply.decode(errors="replace").strip()
    print(f"board: {line or '(no reply)'}  -- {len(image) / el / 1024:.1f} KiB/s end to end ({el:.1f}s)")
    return 0 if line.startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())
