#!/usr/bin/env python3
"""The voice assistant loop on the PC side (2027-01-01).

The board sends speech only (`audio stream <pc>:5005 vad`, voice activity
detection on the board); this script cuts it into utterances
(mic_recv.Utterances), turns each one into an answer, and sends the answer
back to the board (`audio listen 5006` there), which plays it on its
output (`audio out`: the jack or a Bluetooth speaker).

  board mic -> VAD -> UDP -> [this script: utterance -> answer] -> UDP -> board speaker

The answer step:
  --echo (default)  the answer is the utterance itself: proves the whole
                    loop and its timing without any speech software
  --cmd "PROG {in} {out}"
                    runs PROG for each utterance: {in} is the utterance WAV
                    (16-bit mono), {out} the answer WAV it must write (8..48
                    kHz, 8/16-bit, any channels). Plug speech recognition, a
                    language model and text-to-speech in here. No answer
                    file (or an empty one): nothing is played.

Half duplex (default on): while an answer plays, and for --tail seconds
after, new utterances are ignored -- the microphone hears the speaker, and
without this the assistant would answer itself.

Usage (PC first, then on the board `audio listen 5006` and
`audio stream <pc>:5005 vad`):
  python3 test/voice_loop.py --board 192.168.1.239:5006 [--port 5005]
      [--echo | --cmd "..."] [--keep DIR] [--count N] [--full-duplex]
"""
import argparse
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import audio_send  # noqa: E402
import mic_recv  # noqa: E402


class Loop:
    """Utterance in, answer out. answer(rate, pcm, path) -> (rate, samples) or None."""

    def __init__(self, board, answer, keep=None, half_duplex=True, tail=0.5, log=print):
        self.board = board
        self.answer = answer
        self.keep = keep or tempfile.mkdtemp(prefix="voice_")
        os.makedirs(self.keep, exist_ok=True)
        self.half = half_duplex
        self.tail = tail
        self.log = log
        self.busy_until = 0.0
        self.heard = 0
        self.answered = 0
        self.ignored = 0
        self.answer_frames = 0
        self.lock = threading.Lock()
        self.u = mic_recv.Utterances(self._utterance)

    def feed(self, d, now=None):
        now = time.time() if now is None else now
        # an utterance that begins while we talk is ignored (half duplex)
        if len(d) >= 16 and (d[14] & 2) and self.half and now < self.busy_until:
            self._drop_next = True
        self.u.feed(d, now)

    def tick(self):
        self.u.tick()

    _drop_next = False

    def _utterance(self, rate, pcm, info):
        self.heard += 1
        n = self.heard
        if self._drop_next:
            self._drop_next = False
            self.ignored += 1
            self.log(f"utterance {n}: {info['frames'] / rate:.2f} s -- ignored (it began while the answer was playing; "
                     f"{info['datagrams']} datagrams, ended by {info['end']})")
            return
        path = os.path.join(self.keep, "utt-%03d.wav" % n)
        mic_recv.write_wav(path, rate, pcm)
        t0 = time.time()
        ans = self.answer(rate, bytes(pcm), path)
        if not ans:
            self.log(f"utterance {n}: {info['frames'] / rate:.2f} s -> no answer")
            return
        arate, samples = ans
        dur = len(samples) / arate
        self.busy_until = time.time() + dur + self.tail
        self.answered += 1
        self.answer_frames += len(samples)
        self.log(f"utterance {n}: {info['frames'] / rate:.2f} s ({info['datagrams']} datagrams) -> answer {dur:.2f} s at {arate} Hz "
                 f"(answer ready in {1000 * (time.time() - t0):.0f} ms)")
        # paced in real time; in its own thread so the next datagrams are read
        threading.Thread(target=audio_send.send, args=(self.board, samples, arate), daemon=True).start()


def echo_answer(rate, pcm, path):
    import struct
    return rate, list(struct.unpack("<%dh" % (len(pcm) // 2), pcm))


def cmd_answer(template):
    def run(rate, pcm, path):
        out = path[:-4] + "-answer.wav"
        args = [a.replace("{in}", path).replace("{out}", out) for a in shlex.split(template)]
        r = subprocess.run(args, timeout=120)
        if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) <= 44:
            return None
        return audio_send.load_wav(out)
    return run


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", required=True, help="the board's `audio listen` address, host:port ([v6]:port)")
    ap.add_argument("--port", type=int, default=5005, help="where the board's speech arrives")
    ap.add_argument("--bind", default="0.0.0.0", help=":: for IPv6")
    ap.add_argument("--echo", action="store_true", help="answer with the utterance itself (default)")
    ap.add_argument("--cmd", help='answer command, e.g. "./answer.sh {in} {out}"')
    ap.add_argument("--keep", help="directory for the utterance and answer WAVs")
    ap.add_argument("--count", type=int, default=0, help="stop after N utterances")
    ap.add_argument("--full-duplex", action="store_true", help="do not ignore speech during an answer")
    ap.add_argument("--tail", type=float, default=0.5, help="seconds after an answer that are still ignored")
    a = ap.parse_args()
    fam = socket.AF_INET6 if ":" in a.bind else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_DGRAM)
    s.bind((a.bind, a.port))
    s.settimeout(0.2)
    lp = Loop(a.board, cmd_answer(a.cmd) if a.cmd else echo_answer, a.keep, not a.full_duplex, a.tail,
              log=lambda m: print(m, flush=True))
    print(f"voice loop: speech in on port {a.port}, answers to {a.board} "
          f"({'command' if a.cmd else 'echo'}, {'full' if a.full_duplex else 'half'} duplex); files in {lp.keep}", flush=True)
    try:
        while not (a.count and lp.heard >= a.count):
            try:
                d, _ = s.recvfrom(4096)
                lp.feed(d)
            except socket.timeout:
                pass
            lp.tick()
    except KeyboardInterrupt:
        pass
    time.sleep(0.2)
    print(f"{lp.heard} utterance(s): {lp.answered} answered, {lp.ignored} ignored (half duplex)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
