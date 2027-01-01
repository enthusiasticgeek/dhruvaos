#!/usr/bin/env python3
"""Receive the board's microphone stream (`audio stream`) and write a WAV file.

The board sends one UDP datagram per ~20 ms (services/audio.vani):
  0  b"DAU1"
  4  sequence number (u32 big-endian)
  8  index of the first frame (u32 BE), counting frames lost to an overrun
  12 rate (u16 BE)   14 flags (bit 0: frames were lost before this one)
  15 format (1 = signed 16-bit little-endian mono)
  16 samples

Gaps (lost frames, lost datagrams) are filled with silence so the file
keeps real time; they are counted and reported.

Usage (on the PC; then `audio stream <pc-address>:5005` on the board):
  python3 test/mic_recv.py --port 5005 --out mic.wav [--seconds 30] [--bind ::]
Stops after --seconds of audio, or Ctrl-C.
"""
import argparse
import socket
import struct
import sys
import time
import wave

MAGIC = b"DAU1"


class Stream:
    """Reassembles datagrams into one sample buffer (bytes, s16le)."""

    def __init__(self):
        self.rate = 0
        self.pcm = bytearray()
        self.next_index = None
        self.next_seq = None
        self.datagrams = 0
        self.bad = 0
        self.seq_gaps = 0
        self.gap_frames = 0
        self.lost_flags = 0
        self.reordered = 0

    def feed(self, d):
        if len(d) < 16 or d[:4] != MAGIC or d[15] != 1 or (len(d) - 16) % 2:
            self.bad += 1
            return False
        seq, idx, rate = struct.unpack(">IIH", d[4:14])
        flags = d[14]
        if self.rate == 0:
            self.rate = rate
            self.next_index = idx
            self.next_seq = seq
        if rate != self.rate:
            self.bad += 1
            return False
        if seq != self.next_seq:
            if (seq - self.next_seq) & 0xFFFFFFFF > 0x7FFFFFFF:
                self.reordered += 1          # older than expected: drop it
                return False
            self.seq_gaps += (seq - self.next_seq) & 0xFFFFFFFF
        self.next_seq = (seq + 1) & 0xFFFFFFFF
        gap = (idx - self.next_index) & 0xFFFFFFFF
        if gap and gap < 0x7FFFFFFF:
            self.gap_frames += gap
            self.pcm += b"\x00\x00" * gap
        if flags & 1:
            self.lost_flags += 1
        samples = d[16:]
        self.pcm += samples
        self.next_index = (idx + len(samples) // 2) & 0xFFFFFFFF
        self.datagrams += 1
        return True

    def frames(self):
        return len(self.pcm) // 2

    def samples(self):
        return struct.unpack("<%dh" % self.frames(), bytes(self.pcm))

    def write_wav(self, path):
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate or 16000)
            w.writeframes(bytes(self.pcm))


def analyse(samples, rate):
    """(frequency by zero crossings, peak, rms) of a mostly periodic signal."""
    if len(samples) < 2 or rate == 0:
        return 0.0, 0, 0.0
    ups = sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b)
    freq = ups * rate / len(samples)
    peak = max(abs(s) for s in samples)
    rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
    return freq, peak, rms


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--bind", default="0.0.0.0", help="address to listen on (:: for IPv6)")
    ap.add_argument("--out", default="mic.wav")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this much audio (0 = until Ctrl-C)")
    a = ap.parse_args()
    fam = socket.AF_INET6 if ":" in a.bind else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_DGRAM)
    s.bind((a.bind, a.port))
    s.settimeout(1.0)
    st = Stream()
    print(f"listening on {a.bind} port {a.port}; on the board: audio stream <this PC>:{a.port}", flush=True)
    last = time.time()
    try:
        while True:
            try:
                d, src = s.recvfrom(4096)
            except socket.timeout:
                if st.datagrams and time.time() - last > 3:
                    print("no datagram for 3 s -- stream stopped?", flush=True)
                    last = time.time()
                continue
            st.feed(d)
            if time.time() - last >= 1:
                print(f"{st.frames() / max(st.rate, 1):7.1f} s  datagrams {st.datagrams}  missing {st.seq_gaps}  "
                      f"silence filled {st.gap_frames} frames  from {src[0]}", flush=True)
                last = time.time()
            if a.seconds and st.rate and st.frames() >= a.seconds * st.rate:
                break
    except KeyboardInterrupt:
        pass
    st.write_wav(a.out)
    print(f"wrote {a.out}: {st.frames()} frames at {st.rate} Hz, {st.datagrams} datagrams, "
          f"{st.seq_gaps} missing, {st.gap_frames} frames of silence filled, {st.bad} malformed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
