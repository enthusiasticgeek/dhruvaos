#!/usr/bin/env python3
"""Decrypt a monitor-mode capture of the DhruvaOS board's WPA2 traffic.

Local only: the passphrase is read from a file and never printed. Reads a
pcap or pcapng with radiotap headers (tshark/tcpdump -y IEEE802_11_RADIO),
finds the board's latest 4-way handshake before each point in time,
derives PMK/PTK (verified against the handshake's own MIC), decrypts the
CCMP data frames between board and AP, and prints a timeline: EAPOL key
messages (pairwise and group, decrypted), deauth/disassoc, and whether
each board frame got an 802.11 ACK.

Usage: test/wifi_decrypt_pcap.py <capture> <passphrase-file> <ssid> [--nonces <uart-log>]
  --nonces: take ANonce/SNonce from the board's "wifi join DIAG: anonce=..
  snonce=.." UART line (the latest one in the given log) -- for captures
  that missed handshake messages 1/2. Nonces are public (sent in clear).
"""
import hashlib
import hmac
import struct
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

BOARD = "80:1f:02:aa:14:60"
AP = "c8:a7:0a:c6:dd:78"


def mac(b):
    return ":".join(f"{x:02x}" for x in b)


def read_packets(path):
    data = open(path, "rb").read()
    out = []
    magic = struct.unpack("<I", data[:4])[0]
    if magic in (0xA1B2C3D4, 0xA1B23C4D):                      # classic pcap
        nano = magic == 0xA1B23C4D
        off = 24
        while off + 16 <= len(data):
            ts, tsf, incl, _ = struct.unpack("<IIII", data[off:off + 16])
            out.append((ts + tsf / (1e9 if nano else 1e6), data[off + 16:off + 16 + incl]))
            off += 16 + incl
        return out
    off = 0                                                    # pcapng
    tsres = 1e-6
    while off + 8 <= len(data):
        btype, blen = struct.unpack("<II", data[off:off + 8])
        if blen < 12:
            break
        body = data[off + 8:off + blen - 4]
        if btype == 1 and len(body) > 8:                       # IDB: look for if_tsresol
            o = 8
            while o + 4 <= len(body):
                code, ln = struct.unpack("<HH", body[o:o + 4])
                if code == 0:
                    break
                if code == 9 and ln >= 1:
                    v = body[o + 4]
                    tsres = 10 ** -(v & 0x7F) if not v & 0x80 else 2 ** -(v & 0x7F)
                o += 4 + ((ln + 3) & ~3)
        elif btype == 6:                                       # EPB
            _, th, tl, cap, _ = struct.unpack("<IIIII", body[:20])
            out.append((((th << 32) | tl) * tsres, body[20:20 + cap]))
        off += blen
    return out


def strip_radiotap(pkt):
    rlen = struct.unpack("<H", pkt[2:4])[0]
    present = struct.unpack("<I", pkt[4:8])[0]
    fcs = False
    # flags field (bit 1) follows TSFT (bit 0, 8 bytes, 8-aligned)
    o = 8
    p = present
    while p & 0x80000000:                                      # extended present words
        p = struct.unpack("<I", pkt[o:o + 4])[0]
        o += 4
    if present & 0x1:
        o = (o + 7) & ~7
        o += 8
    if present & 0x2:
        fcs = bool(pkt[o] & 0x10)
    frame = pkt[rlen:]
    return frame[:-4] if fcs else frame


def prf(key, label, data, nbytes):
    out = b""
    i = 0
    while len(out) < nbytes:
        out += hmac.new(key, label + b"\x00" + data + bytes([i]), hashlib.sha1).digest()
        i += 1
    return out[:nbytes]


def main():
    path, pwfile, ssid = sys.argv[1:4]
    board, ap = BOARD, AP
    log_nonces = None
    if "--nonces" in sys.argv:
        import re
        txt = open(sys.argv[sys.argv.index("--nonces") + 1], errors="replace").read()
        m = re.findall(r"anonce=([0-9A-Fa-f]{64}) snonce=([0-9A-Fa-f]{64})", txt)
        if m:
            log_nonces = (bytes.fromhex(m[-1][0]), bytes.fromhex(m[-1][1]))
    pw = open(pwfile).read().strip().encode()
    pmk = hashlib.pbkdf2_hmac("sha1", pw, ssid.encode(), 4096, 32)
    bb, ab = bytes.fromhex(board.replace(":", "")), bytes.fromhex(ap.replace(":", ""))

    if log_nonces:
        an, sn = log_nonces
        ptk = prf(pmk, b"Pairwise key expansion", min(ab, bb) + max(ab, bb) + min(an, sn) + max(an, sn), 48)
        kck, tk = ptk[:16], ptk[32:48]
        print("PTK derived from the board's logged nonces")
    else:
        kck = tk = None
    pkts = read_packets(path)
    t0 = pkts[0][0] if pkts else 0
    anonce = None
    events = []
    last_board_tx = None                                       # (time, desc) awaiting ACK
    for ts, raw in pkts:
        try:
            f = strip_radiotap(raw)
        except Exception:
            continue
        if len(f) < 10:
            continue
        fc0, fc1 = f[0], f[1]
        ftype, sub = (fc0 >> 2) & 3, (fc0 >> 4) & 0xF
        a1 = f[4:10]
        rel = ts - t0
        if ftype == 1 and sub == 0xD:                          # ACK
            # an ACK carries only RA: the AP acknowledging a board frame
            # is addressed TO the board
            if last_board_tx and a1 == bb and ts - last_board_tx[0] < 0.002:
                events.append((rel, f"    ACK from AP for: {last_board_tx[1]}"))
                last_board_tx = None
            continue
        if len(f) < 24:
            continue
        a2, a3 = f[10:16], f[16:22]
        if bb not in (a1, a2):
            continue
        frm = "BOARD->AP" if a2 == bb else "AP->BOARD"
        retry = " retry" if fc1 & 0x08 else ""
        if ftype == 0 and sub in (0xC, 0xA):                   # deauth / disassoc
            reason = struct.unpack("<H", f[24:26])[0]
            events.append((rel, f"{frm} {'DEAUTH' if sub == 0xC else 'DISASSOC'} reason={reason}{retry}"))
            continue
        if ftype == 0 and sub in (0x0, 0x1, 0xB):
            events.append((rel, f"{frm} mgmt subtype {sub} ({'auth' if sub == 0xB else 'assoc'}){retry}"))
            continue
        if ftype != 2:
            continue
        qos = bool(sub & 0x8)
        hdr = 24 + (2 if qos else 0)
        if (fc1 & 0x03) == 0x03:
            continue
        body = f[hdr:]
        protected = bool(fc1 & 0x40)
        desc = None
        plain = None
        if not protected:
            plain = body
        elif tk is not None and len(body) > 16:
            pn = bytes([body[7], body[6], body[5], body[4], body[1], body[0]])
            prio = (f[24] & 0x0F) if qos else 0
            nonce = bytes([prio]) + a2 + pn
            fcm = bytes([fc0 & 0x8F, fc1 & 0xC7])
            aad = fcm + f[4:22] + bytes([f[22] & 0x0F, 0])
            if qos:
                aad += bytes([f[24] & 0x0F, 0])
            try:
                plain = AESCCM(tk, tag_length=8).decrypt(nonce, body[8:], aad)
            except Exception:
                desc = f"{frm} encrypted data len={len(body)} -- DECRYPT FAILED (wrong key?) pn={pn.hex()}{retry}"
        else:
            desc = f"{frm} encrypted data len={len(body)} (no TK yet){retry}"
        if plain is not None:
            if plain[:8] == b"\xaa\xaa\x03\x00\x00\x00\x88\x8e":
                e = plain[8:]
                ki = struct.unpack(">H", e[5:7])[0]
                rc = e[9:17].hex()
                pairwise = bool(ki & 0x8)
                kind = "pairwise" if pairwise else "GROUP"
                desc = f"{frm} EAPOL-Key {kind} key_info=0x{ki:04x} replay={rc}{' (encrypted)' if protected else ''}{retry}"
                if pairwise and frm == "AP->BOARD" and not (ki & 0x100):
                    anonce = e[17:49]
                if pairwise and frm == "BOARD->AP" and (ki & 0x100) and anonce and e[17:49] != b"\x00" * 32:
                    snonce = e[17:49]
                    ptk = prf(pmk, b"Pairwise key expansion",
                              min(ab, bb) + max(ab, bb) + min(anonce, snonce) + max(anonce, snonce), 48)
                    kck, tk = ptk[:16], ptk[32:48]
                    mic = e[81:97]
                    z = bytearray(e)
                    z[81:97] = b"\x00" * 16
                    calc = hmac.new(kck, bytes(z[:4 + struct.unpack('>H', e[2:4])[0]]), hashlib.sha1).digest()[:16]
                    desc += f"  [PTK derived; msg2 MIC {'OK' if calc == mic else 'MISMATCH (wrong passphrase?)'}]"
                if kck is not None and (ki & 0x100) and frm == "BOARD->AP" and not pairwise:
                    z = bytearray(e)
                    mic = bytes(z[81:97])
                    z[81:97] = b"\x00" * 16
                    calc = hmac.new(kck, bytes(z[:4 + struct.unpack('>H', e[2:4])[0]]), hashlib.sha1).digest()[:16]
                    desc += f"  [2/2 MIC {'OK' if calc == mic else 'MISMATCH'}]"
            else:
                desc = f"{frm} data len={len(plain)}{' (decrypted)' if protected else ''}{retry}"
        if desc:
            events.append((rel, desc))
            if frm == "BOARD->AP":
                last_board_tx = (ts, desc)
    for rel, d in events:
        if any(k in d for k in ("EAPOL", "DEAUTH", "DISASSOC", "FAILED", "mgmt", "ACK from AP for: BOARD->AP EAPOL")):
            print(f"{rel:9.3f}  {d}")
    n_data = sum(1 for _, d in events if "data len" in d)
    n_fail = sum(1 for _, d in events if "FAILED" in d)
    n_ack = sum(1 for _, d in events if d.startswith("    ACK"))
    print(f"\nframes: {len(pkts)} captured; board<->AP data {n_data} (decrypt failures {n_fail}); AP ACKs to board frames {n_ack}")


if __name__ == "__main__":
    main()
