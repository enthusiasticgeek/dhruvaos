#!/usr/bin/env python3
"""Send a WAV file to the board's speaker (`audio listen` on the board).

The reverse of test/mic_recv.py: the same datagram format (DAU1, see there),
one datagram per ~20 ms, paced in real time. For a voice assistant: the
PC's speech synthesis writes answer.wav, this plays it on the board.

  board: audio listen 5006 [from <this PC>]
  PC:    python3 test/audio_send.py answer.wav 192.168.1.239:5006
         python3 test/audio_send.py answer.wav [fe80::...%wlan0]:5006

The WAV may be 8- or 16-bit, mono or stereo (mixed to mono), 8000 to
48000 Hz (sent at its own rate). --tone HZ --seconds S sends a test tone
instead of a file. Test options: --drop N (skip every Nth datagram),
--swap N (send datagrams N and N+1 in the wrong order once), --start I
(first sample index).
"""
import argparse
import math
import socket
import struct
import sys
import time
import wave

MAGIC = b"DAU1"


def load_wav(path):
    with wave.open(path, "rb") as w:
        ch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 1:
        vals = [(b - 128) << 8 for b in raw]
    elif sw == 2:
        vals = list(struct.unpack("<%dh" % (len(raw) // 2), raw))
    else:
        raise SystemExit(f"{path}: {sw * 8}-bit samples are not supported (8 or 16)")
    if ch > 1:
        vals = [sum(vals[i:i + ch]) // ch for i in range(0, len(vals) - ch + 1, ch)]
    if not 8000 <= rate <= 48000:
        raise SystemExit(f"{path}: {rate} Hz is outside 8000..48000")
    return rate, vals


def tone(hz, seconds, rate, amp=0.3):
    return [int(amp * 32767 * math.sin(2 * math.pi * hz * i / rate)) for i in range(int(seconds * rate))]


def datagrams(samples, rate, start=0):
    per = min(rate // 50, 640)
    seq = 0
    for off in range(0, len(samples), per):
        chunk = samples[off:off + per]
        hdr = MAGIC + struct.pack(">IIH", seq, (start + off) & 0xFFFFFFFF, rate) + bytes([0, 1])
        yield hdr + struct.pack("<%dh" % len(chunk), *chunk), len(chunk)
        seq += 1


def send(dest, samples, rate, drop=0, swap=-1, start=0):
    """Send paced in real time; returns datagrams sent."""
    host, port = dest.rsplit(":", 1)
    host = host.strip("[]")
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_DGRAM)
    addr = socket.getaddrinfo(host, int(port), fam, socket.SOCK_DGRAM)[0][4]
    t0 = time.monotonic()
    played = 0
    sent = 0
    held = None
    for i, (d, n) in enumerate(datagrams(samples, rate, start)):
        due = t0 + played / rate
        now = time.monotonic()
        if due > now:
            time.sleep(due - now)
        played += n
        if drop and i % drop == drop - 1:
            continue
        if i == swap:
            held = d
            continue
        s.sendto(d, addr)
        sent += 1
        if held is not None:
            s.sendto(held, addr)
            sent += 1
            held = None
    return sent


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wav", nargs="?", help="WAV file (omit with --tone)")
    ap.add_argument("dest", help="board address:port, e.g. 192.168.1.239:5006 or [fe80::1%%wlan0]:5006")
    ap.add_argument("--tone", type=float, default=0, help="send a sine of this frequency instead of a file")
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument("--rate", type=int, default=16000, help="rate for --tone")
    ap.add_argument("--drop", type=int, default=0)
    ap.add_argument("--swap", type=int, default=-1)
    ap.add_argument("--start", type=int, default=0)
    a = ap.parse_args()
    if a.tone:
        rate, samples = a.rate, tone(a.tone, a.seconds, a.rate)
    elif a.wav:
        rate, samples = load_wav(a.wav)
    else:
        ap.error("a WAV file or --tone")
    n = send(a.dest, samples, rate, a.drop, a.swap, a.start)
    print(f"sent {len(samples)} samples at {rate} Hz ({len(samples) / rate:.1f} s) in {n} datagrams to {a.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
