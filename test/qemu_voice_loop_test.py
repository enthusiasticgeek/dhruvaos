#!/usr/bin/env python3
"""QEMU test: the voice assistant loop end to end (2027-01-01).

  board microphone -> VAD -> `audio stream <pc> vad` -> test/voice_loop.py
  (answer = the utterance, --echo) -> `audio listen 5006` -> board output

The simulated microphone plays `audio testsignal bursts` (every 2 s: 1.2 s
quiet, 0.8 s tone). Each utterance is 1.56 s (160 ms pre-roll + 800 ms +
600 ms hangover); its echo takes 1.56 s to play, plus the 0.5 s half-duplex
tail, so the next utterance (beginning 0.6 s into the answer) is ignored
and the one after is answered:
  - >= 5 utterances in ~12 s, answered and ignored alternating, >= 2 each
  - every answer reaches the board and plays in full: frames played equal
    the frames the loop sent, no silence for gaps, nothing late, no
    underrun; the output is given back between answers (no restarts)
  - each answer is ready within 50 ms of the utterance's end flag
  - no panic, fault or watchdog verdict
(Stream and listen over IPv6 are covered by qemu_vad_test / qemu_listen_test;
this one checks the loop itself, over IPv4.)

Usage: python3 test/qemu_voice_loop_test.py build/dhruva.elf
"""
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402
from qemu_listen_test import STAT  # noqa: E402
import voice_loop  # noqa: E402

PORT_IN, PORT_FWD = 15544, 15545


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="voiceloop_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,ipv4=on,ipv6=on,hostfwd=udp:127.0.0.1:{PORT_FWD}-:5006"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()

    logs = []
    ready_ms = []

    def log(m):
        logs.append(m)
        print("    loop: " + m, flush=True)
        r = re.search(r"answer ready in (\d+) ms", m)
        if r:
            ready_ms.append(int(r.group(1)))

    lp = voice_loop.Loop(f"127.0.0.1:{PORT_FWD}", voice_loop.echo_answer, os.path.join(tmp, "utt"), True, 0.5, log)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", PORT_IN))
    s.settimeout(0.1)
    run = [True]

    def rx():
        while run[0]:
            try:
                d, _ = s.recvfrom(4096)
                lp.feed(d)
            except socket.timeout:
                pass
            lp.tick()
    threading.Thread(target=rx, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        g.cmd("audio testsignal bursts", "ok", 10)
        out = g.cmd("audio listen 5006", "\n", 10) + g.cmd("", "zz", 1)
        check("on UDP 5006" in out, "`audio listen 5006`", out)
        out0 = g.cmd("audio listen", "output busy", 10)
        st0 = [int(x) for x in STAT.search(out0).groups()]
        out = g.cmd(f"audio stream 10.0.2.2:{PORT_IN} vad", "\n", 20) + g.cmd("", "zz", 1)
        check("speech only (vad)" in out, "`audio stream 10.0.2.2:... vad`", out)
        time.sleep(12)
        out = g.cmd("audio stream stop", "ok", 20)
        m = re.search(r"failed (\d+), overruns (\d+)", out)
        check(m is not None and m.group(1) == "0" and m.group(2) == "0" and lp.u.seq_gaps == 0,
              f"the speech stream: no datagram failed or missing, no microphone overrun ({m.groups() if m else None}, missing {lp.u.seq_gaps})", out)
        time.sleep(4)                       # the last answer plays out
        run[0] = False
        out1 = g.cmd("audio listen", "output busy", 10)
        st1 = [int(x) for x in STAT.search(out1).groups()]
        d = [b - a for a, b in zip(st0, st1)]
        # every complete utterance (closed by its end flag) is the full 1.56 s; a
        # shorter one was seen once (1.28 s, 1.46 s; before the datagram counts
        # were logged) and not again in 4 runs -- this catches it with the detail
        lens = [float(x) for x in re.findall(r"utterance \d+: ([\d.]+) s", "\n".join(logs))]
        check(all(1.52 <= x <= 1.62 for x in lens[:-1]), f"every utterance but the last (cut by the stop) is 1.52..1.62 s ({lens})", "\n".join(logs))
        kinds = ["a" if "-> answer" in m else "i" if "ignored" in m else "?" for m in logs]
        alt = all(kinds[i] != kinds[i + 1] for i in range(len(kinds) - 1))
        check(lp.heard >= 5 and lp.answered >= 2 and lp.ignored >= 2 and alt and kinds[0] == "a",
              f"{lp.heard} utterances: answered and ignored alternate ({''.join(kinds)})", "\n".join(logs))
        check(d[1] == lp.answer_frames and d[2] == 0 and d[3] == 0 and d[5] == 0,
              f"every answer played in full: {d[1]} frames played of {lp.answer_frames} sent, "
              f"silence {d[2]}, late {d[3]}, underruns {d[5]}", out1)
        check(d[4] == 0 and ", waiting" in out1,
              f"each answer a stream of its own: the output given back between them, no mid-answer restart ({d[4]})", out1)
        check(ready_ms and max(ready_ms) <= 50, f"answers ready within 50 ms of the end flag ({ready_ms})")
        full = g.since(0)
        bad = [x for x in ("panic", "FATAL", "WATCHDOG:", "Data Abort", "Prefetch Abort") if x in full]
        check(not bad, f"no panic, fault or watchdog verdict ({bad or 'none'})")
    finally:
        run[0] = False
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "w") as lf:
                lf.write(g.since(0))
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
