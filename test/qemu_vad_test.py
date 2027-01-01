#!/usr/bin/env python3
"""QEMU test: voice activity detection on the microphone (2027-01-01).

The simulated microphone's test signal `bursts` repeats every 2 s:
1.2 s at -60 dBFS (the "room"), then 0.8 s of a 440 Hz tone at -40 dBFS
(the "speech"). With the default 24 dB gain that is -36 / -16 dBFS in the
16-bit samples, 20 dB apart. The detector (kosh package vad, vendor/vad)
runs on 20 ms blocks: onset 40 ms, hangover 600 ms.

  - `audio testsignal bursts` accepted (and refused words rejected)
  - `audio vad 7`: speech starts at 1.20, 3.20 and 5.20 s exactly (the
    first loud block), each ends 1400 ms later (800 ms of tone + 600 ms
    hangover), 3 utterances, the learned floor near -39 dBFS (the room's
    rms), no overruns
  - `audio stream <pc> vad` over IPv4 and IPv6: only speech is sent.
    test/mic_recv.py's Utterances splits it: one per burst (~10 s: 4..8),
    each opened by a datagram with the start flag and closed by one with
    the end flag (none by timeout), 1.52..1.62 s long (160 ms pre-roll +
    800 ms tone + 600 ms hangover), starts exactly 2 s (32000 frames) apart,
    no datagram missing, quiet pre-roll then the loud tone; `audio stream`
    shows the detector's state; the quiet part (22 of every 100 blocks of
    this signal, after pre-roll and hangover) is not sent
  - a usage error for an unknown extra word
  - `audio testsignal tone` restores the steady tone; `audio vad 2` on it
    finds no speech (a steady sound is learned as the room)
  - no panic, fault or watchdog verdict

Usage: python3 test/qemu_vad_test.py build/dhruva.elf
"""
import os
import re
import socket
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mic_recv  # noqa: E402
from qemu_mic_test import Rx, boot  # noqa: E402

PORT4, PORT6 = 15542, 15543


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    rx4 = Rx(socket.AF_INET, "127.0.0.1", PORT4)
    rx6 = Rx(socket.AF_INET6, "::1", PORT6)
    tmp = tempfile.mkdtemp(prefix="vad_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = boot(elf, sd)
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        out = g.cmd("audio testsignal loud", "\n", 10) + g.cmd("", "zz", 1)
        check("usage: audio testsignal" in out, "`audio testsignal loud`: usage", out)
        out = g.cmd("audio testsignal bursts", "ok", 10)
        check("test signal: bursts" in out, "`audio testsignal bursts` accepted", out)

        out = g.cmd("audio vad 7", "\nok", 40)
        starts = re.findall(r"vad: speech START at (\d+\.\d\d) s", out)
        ends = [int(x) for x in re.findall(r"vad: speech END, (\d+) ms", out)]
        floors = [float(x) for x in re.findall(r"noise floor (-?[\d.]+) dBFS, quiet", out)]
        m = re.search(r"vad: (\d+) utterance\(s\) in (\d+) s, overruns (\d+)", out)
        check(starts == ["1.20", "3.20", "5.20"], f"`audio vad 7`: speech starts at 1.20, 3.20, 5.20 s ({starts})", out)
        check(ends == [1400, 1400, 1400], f"each utterance ends 1400 ms after it began: 800 ms tone + 600 ms hangover ({ends})", out)
        check(m is not None and m.group(1) == "3" and m.group(2) == "7" and m.group(3) == "0", "3 utterances in 7 s, no overruns", out)
        check(floors and all(-42.0 <= f <= -36.0 for f in floors), f"the learned noise floor sits at the room's level, ~-39 dBFS ({floors})", out)

        def stream(dest, rx, label):
            rx.take()
            out = g.cmd(f"audio stream {dest} vad", "\n", 20) + g.cmd("", "zz", 1)
            check("microphone ON -> " + dest in out and "speech only (vad)" in out and "ok" in out, f"`audio stream {dest} vad` started", out)
            time.sleep(4.5)
            st = g.cmd("audio stream", "\n", 10) + g.cmd("", "zz", 1)
            check(re.search(r"speech only \(vad\): (speaking|quiet), utterances \d+, level -?[\d.]+ dBFS, noise floor -?[\d.]+ dBFS", st) is not None,
                  f"{label}: `audio stream` shows the detector", st)
            time.sleep(4)
            out = g.cmd("audio stream stop", "ok", 20)
            time.sleep(1.5)
            utts = []
            u = mic_recv.Utterances(lambda rate, pcm, info: utts.append((rate, bytes(pcm), info)))
            ds = rx.take()
            for d in ds:
                u.feed(d, now=0.0)
            u.tick(now=10.0)
            lens = [round(i["frames"] / 16000, 3) for _, _, i in utts]
            firsts = [i["first_index"] for _, _, i in utts]
            hows = [i["end"] for _, _, i in utts]
            check(4 <= len(utts) <= 8 and u.bad == 0 and u.seq_gaps == 0 and u.orphans == 0,
                  f"{label}: {len(utts)} utterances from {len(ds)} datagrams, none missing, none outside an utterance", out)
            full = [x for x in lens[:-1]] if hows and hows[-1] != "end flag" else lens
            check(all(1.52 <= x <= 1.62 for x in full), f"{label}: each 1.52..1.62 s (160 ms pre-roll + 800 ms tone + 600 ms hangover): {lens}")
            check(all(h == "end flag" for h in hows[:len(full)]), f"{label}: each closed by the end flag ({hows})")
            gaps = [b - a for a, b in zip(firsts, firsts[1:])]
            check(gaps and all(x == 32000 for x in gaps), f"{label}: utterances start exactly 2 s apart in frames ({gaps})")
            # quiet pre-roll, then the tone (skip the filter's settling)
            rate, pcm, _ = utts[0]
            smp = mic_recv.Stream()
            smp.pcm = bytearray(pcm)
            sm = smp.samples()
            _, pk_pre, _ = mic_recv.analyse(sm[400:2400], 16000)
            freq, pk_tone, _ = mic_recv.analyse(sm[3200:14000], 16000)
            check(pk_pre < 900 and 4600 <= pk_tone <= 5800 and abs(freq - 440) <= 4,
                  f"{label}: pre-roll quiet (peak {pk_pre}), then the 440 Hz tone (peak {pk_tone}, {freq:.1f} Hz)")
            # real time covered: the last datagram's frame index (blocks of 320 frames from 0)
            span = max(int.from_bytes(d[8:12], "big") for d in ds) // 320 + 1
            check(len(ds) <= 0.82 * span, f"{label}: {len(ds)} datagrams for {span} blocks of real time "
                  f"(speech + pre-roll + hangover = 78 of every 100 blocks of this signal; the rest not sent)")
            check(re.search(r"failed 0,", out) is not None, f"{label}: no datagram failed to send", out)

        stream(f"10.0.2.2:{PORT4}", rx4, "IPv4")
        stream(f"[fec0::2]:{PORT6}", rx6, "IPv6")

        out = g.cmd(f"audio stream 10.0.2.2:{PORT4} vad x", "\n", 10) + g.cmd("", "zz", 1)
        check("usage: audio stream" in out and "[vad]" in out, "an unknown extra word: usage", out)

        out = g.cmd("audio testsignal tone", "ok", 10)
        check("steady 440 Hz" in out, "`audio testsignal tone` restores the tone", out)
        out = g.cmd("audio vad 2", "\nok", 30)
        check("vad: 0 utterance(s) in 2 s" in out, "a steady tone is learned as the room: no speech", out)
        full = g.since(0)
        bad = [x for x in ("panic", "FATAL", "WATCHDOG:", "Data Abort", "Prefetch Abort") if x in full]
        check(not bad, f"no panic, fault or watchdog verdict ({bad or 'none'})")
    finally:
        rx4.run = rx6.run = False
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "w") as lf:
                lf.write(g.since(0))
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
