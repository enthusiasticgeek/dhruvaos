#!/usr/bin/env python3
"""Upload a signed stage0 to the board over TLS (`stage0 net` on the board).

The board must be prepared once with test/stage0_ota_prep.py. It writes the
image into the stage0 file config.txt does NOT boot, verifies it, then flips
config.txt to it (effective on the next reboot). Signed with the kernel
signing key under the stage0 tag (kernel_sign.signed_message_stage0).

Header: b"DS01" | len u32 LE | flags u32 LE (0) | sha256 | ed25519 sig (64)
        b"DS02" | (the same) | slh-dsa-sha2-128s sig (7856)   [--pq, 2026-12-04]

Usage:
    (board shell) stage0 net
    python3 test/stage0_upload_net.py 192.168.1.239 build/stage0.img
"""
import argparse
import hashlib
import os
import socket
import ssl
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kernel_sign  # noqa: E402

DEFAULT_PKI = os.path.expanduser("~/.config/dhruva/tls")
MARKER = b"A/B kernel-slot loader"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("image")
    ap.add_argument("--port", type=int, default=4434)
    ap.add_argument("--pki", default=DEFAULT_PKI)
    ap.add_argument("--key", default=kernel_sign.DEFAULT_KEY)
    ap.add_argument("--kernel-tag", action="store_true", help="TEST ONLY: sign with the kernel tag (must be refused)")
    ap.add_argument("--no-marker-check", action="store_true", help="TEST ONLY: skip the local stage0 marker check")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--pq", choices=["auto", "yes", "no"], default="auto", help="post-quantum SLH-DSA signature (DS02)")
    ap.add_argument("--slh-key", default=kernel_sign.DEFAULT_SLH_KEY)
    a = ap.parse_args()

    image = open(a.image, "rb").read()
    if MARKER not in image and not a.no_marker_check:
        sys.exit(f"{a.image} does not look like a stage0 image (marker missing) -- refusing")
    digest = hashlib.sha256(image).digest()
    msg = kernel_sign.signed_message(image) if a.kernel_tag else kernel_sign.signed_message_stage0(image)
    sig = kernel_sign.load_key(a.key).sign(msg)
    pq = a.pq == "yes" or (a.pq == "auto" and os.path.exists(a.slh_key))
    header = (b"DS02" if pq else b"DS01") + struct.pack("<II", len(image), 0) + digest + sig
    assert len(header) == 108
    if pq:   # 2026-12-04: + SLH-DSA-SHA2-128s over the same message
        header += kernel_sign.slh_sign(msg, a.slh_key)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.load_verify_locations(os.path.join(a.pki, "ca_cert.pem"))
    ctx.load_cert_chain(os.path.join(a.pki, "client_cert.pem"), os.path.join(a.pki, "client_key.pem"))
    try:
        ctx.set_groups(["X25519MLKEM768"])
    except (AttributeError, ssl.SSLError):
        pass
    print(f"stage0 {a.image}: {len(image)} bytes sha256={digest.hex()}")
    s = ctx.wrap_socket(socket.create_connection((a.host, a.port), timeout=a.timeout))
    s.sendall(header + image)
    reply = b""
    try:
        while not reply.endswith(b"\n"):
            ch = s.recv(256)
            if not ch:
                break
            reply += ch
    except (socket.timeout, ssl.SSLError, OSError):
        pass
    s.close()
    text = reply.decode(errors="replace").strip()
    print("board:", text or "(no reply)")
    return 0 if text.startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())
