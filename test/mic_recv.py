#!/usr/bin/env python3
"""Receive the board's microphone stream (`audio stream`) and write a WAV file.

The board sends one UDP datagram per ~20 ms (services/audio.vani):
  0  b"DAU1"
  4  sequence number (u32 big-endian)
  8  index of the first frame (u32 BE), counting frames lost to an overrun
  12 rate (u16 BE)   14 flags (bit 0: frames were lost before this one;
                            bit 1: first datagram of an utterance; bit 2: last)
  15 format (1 = signed 16-bit little-endian mono)
  16 samples

Gaps (lost frames, lost datagrams) are filled with silence so the file
keeps real time; they are counted and reported.

With `audio stream <pc>:5005 vad` the board sends speech only; --utterances
DIR writes each utterance to DIR/utt-NNN.wav instead (the pauses between
them are not filled in).

Usage (on the PC; then `audio stream <pc-address>:5005 [vad]` on the board):
  python3 test/mic_recv.py --port 5005 --out mic.wav [--seconds 30] [--bind ::]
  python3 test/mic_recv.py --port 5005 --utterances DIR [--count N]
Stops after --seconds of audio (or N utterances), or Ctrl-C.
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
        write_wav(path, self.rate, self.pcm)


def write_wav(path, rate, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate or 16000)
        w.writeframes(bytes(pcm))


class Utterances:
    """Splits a speech-only (vad) stream into utterances by the flags.

    An utterance opens at a datagram with bit 1 and closes at one with bit 2;
    if the closing one is lost, the next opening one or `timeout` seconds
    without datagrams closes it. Inside an utterance, gaps are filled with
    silence like Stream does. on_utterance(rate, pcm, info) is called for
    each one."""

    def __init__(self, on_utterance, timeout=1.0):
        self.cb = on_utterance
        self.timeout = timeout
        self.cur = None
        self.last = 0.0
        self.count = 0
        self.bad = 0
        self.orphans = 0          # speech datagrams outside an utterance
        self.next_seq = None
        self.seq_gaps = 0

    def _close(self, how):
        if self.cur is None:
            return
        st, first = self.cur
        self.cur = None
        self.count += 1
        self.cb(st.rate, st.pcm, {"first_index": first, "frames": st.frames(), "end": how,
                                  "gap_frames": st.gap_frames, "datagrams": st.datagrams})

    def feed(self, d, now=None):
        now = time.time() if now is None else now
        if len(d) < 16 or d[:4] != MAGIC or d[15] != 1 or (len(d) - 16) % 2:
            self.bad += 1
            return
        seq, idx = struct.unpack(">II", d[4:12])
        if self.next_seq is not None and seq != self.next_seq and ((seq - self.next_seq) & 0xFFFFFFFF) < 0x7FFFFFFF:
            self.seq_gaps += (seq - self.next_seq) & 0xFFFFFFFF
        self.next_seq = (seq + 1) & 0xFFFFFFFF
        flags = d[14]
        if flags & 2:
            self._close("next utterance began")
            st = Stream()
            self.cur = (st, idx)
        if self.cur is None:
            self.orphans += 1
            return
        self.cur[0].feed(d)
        self.last = now
        if flags & 4:
            self._close("end flag")

    def tick(self, now=None):
        now = time.time() if now is None else now
        if self.cur is not None and now - self.last > self.timeout:
            self._close("timeout")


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
    ap.add_argument("--utterances", metavar="DIR", help="speech-only stream: one WAV per utterance in DIR")
    ap.add_argument("--count", type=int, default=0, help="with --utterances: stop after N utterances")
    a = ap.parse_args()
    if a.utterances:
        return main_utterances(a)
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


def main_utterances(a):
    import os
    os.makedirs(a.utterances, exist_ok=True)
    fam = socket.AF_INET6 if ":" in a.bind else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_DGRAM)
    s.bind((a.bind, a.port))
    s.settimeout(0.2)

    def saved(rate, pcm, info):
        path = os.path.join(a.utterances, "utt-%03d.wav" % u.count)
        write_wav(path, rate, pcm)
        print(f"utterance {u.count}: {info['frames'] / max(rate, 1):.2f} s -> {path} "
              f"(ended by {info['end']}, silence filled {info['gap_frames']} frames)", flush=True)

    u = Utterances(saved)
    print(f"listening on {a.bind} port {a.port}; on the board: audio stream <this PC>:{a.port} vad", flush=True)
    try:
        while not (a.count and u.count >= a.count):
            try:
                d, _ = s.recvfrom(4096)
                u.feed(d)
            except socket.timeout:
                pass
            u.tick()
    except KeyboardInterrupt:
        u._close("stopped")
    print(f"{u.count} utterance(s), {u.seq_gaps} datagrams missing, {u.bad} malformed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
