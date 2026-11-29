#!/usr/bin/env python3
"""Provision the board's per-device key root into BCM2835 customer OTP.

PERMANENT: the 8 customer-OTP fuse words can be written exactly once.

The 256-bit secret is generated HERE and saved first (owner-only) at
~/.config/dhruva/devkey_otp.hex, so the owner keeps a copy of exactly what
is fused. It never crosses the UART in the clear:

  board: devkey provision BURN-OTP-PERMANENTLY begin -> ephemeral X25519 pubkey
  PC:    ephemeral X25519 key, shared = X25519(pc_sk, board_pk)
         key = HKDF-SHA256(salt="dhruva devkey transport v1", ikm=shared, info="otp")
         ct  = ChaCha20-Poly1305(key, nonce=0, secret, aad=board_pk)   (48 bytes)
  board: devkey peer <pc_pk>;  devkey burn <ct>  -> decrypt, burn, read back

The UART log therefore only ever holds two public keys and a ciphertext.
Afterwards `devkey status` is checked (a lost UART reply can't hide whether
the burn happened) and the board's root fingerprint (first 8 bytes of
SHA-256 of the secret) must equal the saved copy's. Then `devkey migrate`
re-encrypts the existing critconfig secrets under the device key.

Usage (real board, root shell on the UART):
  python3 test/devkey_provision.py --yes-burn-otp-permanently
"""
import argparse
import hashlib
import os
import re
import secrets
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.expanduser("~/dhruva_uart.log")
KEYDIR = os.path.expanduser("~/.config/dhruva")


def fingerprint(secret: bytes) -> str:
    return hashlib.sha256(secret).digest()[:8].hex().upper()


def save_secret(keydir: str, resume: bool) -> bytes:
    os.makedirs(keydir, mode=0o700, exist_ok=True)
    path = os.path.join(keydir, "devkey_otp.hex")
    if os.path.exists(path):
        if not resume:
            raise SystemExit(f"{path} already exists -- refusing to overwrite a saved OTP secret.\n"
                             "If a previous run stopped before the burn, re-run with --resume to reuse it.")
        secret = bytes.fromhex(open(path).read().split()[0])
        print(f"reusing saved secret {path} (fingerprint {fingerprint(secret)})")
        return secret
    secret = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret.hex() + "\n")
        f.write(f"# DhruvaOS device-key root (BCM2835 customer OTP rows 0..7), fingerprint {fingerprint(secret)}\n")
        f.write(f"# saved {time.strftime('%Y-%m-%d %H:%M:%S %Z')} -- keep private; it decrypts this board's critconfig secrets\n")
    print(f"saved the OTP secret to {path} (mode 0600), fingerprint {fingerprint(secret)}")
    return secret


def provision(send_wait, secret: bytes) -> int:
    """send_wait(command, regex, timeout_s) -> text received after sending."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes, serialization

    out = send_wait("devkey status", r"devkey: (NOT provisioned|provisioned)", 30)
    if "devkey: provisioned" in out:
        m = re.search(r"root fingerprint ([0-9A-F]{16})", out)
        board_fp = m.group(1) if m else "?"
        print(f"board is ALREADY provisioned (fingerprint {board_fp}); saved copy is {fingerprint(secret)}"
              + (" -- they match" if board_fp == fingerprint(secret) else " -- they DIFFER"))
        return 0 if board_fp == fingerprint(secret) else 1
    out = send_wait("devkey provision BURN-OTP-PERMANENTLY begin", r"ephemeral pubkey ([0-9A-Fa-f]{64})|refusing", 60)
    m = re.search(r"ephemeral pubkey ([0-9A-Fa-f]{64})", out)
    if not m:
        print("board refused to begin provisioning:\n" + out.strip()[-300:])
        return 1
    board_pk = bytes.fromhex(m.group(1))
    pc_sk = X25519PrivateKey.generate()
    pc_pk = pc_sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    shared = pc_sk.exchange(X25519PublicKey.from_public_bytes(board_pk))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"dhruva devkey transport v1", info=b"otp").derive(shared)
    ct = ChaCha20Poly1305(key).encrypt(b"\0" * 12, secret, board_pk)
    assert len(ct) == 48
    out = send_wait(f"devkey peer {pc_pk.hex()}", r"devkey peer: (ok|no provisioning|expected)", 30)
    if "devkey peer: ok" not in out:
        print("peer step failed:\n" + out.strip()[-300:])
        return 1
    out = send_wait(f"devkey burn {ct.hex()}", r"devkey burn: [^\n]*\n", 120)
    print("board: " + (re.search(r"devkey burn: [^\n]*", out).group(0) if "devkey burn:" in out else "(reply not seen)"))
    out = send_wait("devkey status", r"legacy key", 60)
    m = re.search(r"root fingerprint ([0-9A-F]{16})", out)
    if not m:
        print("board does not report a provisioned OTP after the burn:\n" + out.strip()[-400:])
        return 1
    if m.group(1) != fingerprint(secret):
        print(f"FINGERPRINT MISMATCH: board {m.group(1)} vs saved {fingerprint(secret)} -- do NOT migrate")
        return 1
    print(f"board OTP fingerprint {m.group(1)} matches the saved secret")
    out = send_wait("devkey migrate", r"devkey migrate: [^\n]* failed", 300)
    m = re.search(r"devkey migrate: [^\n]*", out)
    print("board: " + (m.group(0) if m else "(migrate reply not seen)"))
    out = send_wait("devkey status", r"legacy key", 60)
    m = re.search(r"entries: (\d+) under the device key, (\d+) under the legacy key", out)
    if m:
        print(f"critconfig: {m.group(1)} entries under the device key, {m.group(2)} still legacy")
    return 0 if (m and m.group(2) == "0") else 1


def uart_send_wait(cmd: str, pattern: str, timeout: float) -> str:
    start = os.path.getsize(LOG)
    subprocess.run([sys.executable, "-I", os.path.join(HERE, "realhw_probe.py"), cmd, "0"],
                   check=True, capture_output=True)
    end = time.time() + timeout
    rx = re.compile(pattern)
    text = ""
    while time.time() < end:
        with open(LOG, "rb") as f:
            f.seek(start)
            text = f.read().replace(b"\x00", b"").decode(errors="replace")
        if rx.search(text):
            time.sleep(0.5)
            with open(LOG, "rb") as f:
                f.seek(start)
                return f.read().replace(b"\x00", b"").decode(errors="replace")
        time.sleep(0.3)
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-burn-otp-permanently", action="store_true",
                    help="required: the BCM2835 customer OTP can be written only once")
    ap.add_argument("--resume", action="store_true", help="reuse an already-saved secret (burn not done yet)")
    ap.add_argument("--keydir", default=KEYDIR)
    a = ap.parse_args()
    if not a.yes_burn_otp_permanently:
        print("This permanently fuses a secret into the board. Re-run with --yes-burn-otp-permanently.")
        return 2
    secret = save_secret(a.keydir, a.resume)
    return provision(uart_send_wait, secret)


if __name__ == "__main__":
    sys.exit(main())
