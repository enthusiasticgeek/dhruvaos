#!/usr/bin/env python3
"""QEMU test: microphone input (hal/audio.vani audio_in_*), 2026-12-31.

QEMU models no PCM block, so the driver's QEMU path supplies a known
signal paced by the clock: a 440 Hz sine at -40 dBFS (24-bit). Everything
above the contract -- DC blocking, gain, 16-bit conversion, the level
meter, WAV recording, the UDP stream -- runs exactly as on the board.

  - `audio`: microphone off; `dhdl query dma` lists the claimed channels
  - `audio mic 3`: one line a second, peak -40.0 and rms -43.0 dBFS
  - `audio rec /micrec.wav 2`: 32000 frames written, played back as a WAV
    at 16000 Hz
  - `audio stream 10.0.2.2:P4` (IPv4) and `[fec0::2]:P6` (IPv6): datagrams
    in order, no gaps, frame indices continuous, 16000 Hz, 440 Hz tone at
    the gained level (-40 dBFS + 24 dB = -16 dBFS); `audio` shows the
    microphone ON while streaming
  - `audio gain 0`: the stream's level drops by 24 dB (peak / 15.85)
  - a user without CAP_MIC is refused (and the refusal logged); the
    security log records every microphone on/off (MIC)
  - no panic, fault or watchdog verdict

Usage: python3 test/qemu_mic_test.py build/dhruva.elf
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
import mic_recv  # noqa: E402

PORT4, PORT6 = 15540, 15541


class Rx:
    def __init__(self, fam, addr, port):
        self.s = socket.socket(fam, socket.SOCK_DGRAM)
        self.s.bind((addr, port))
        self.s.settimeout(0.3)
        self.lock = threading.Lock()
        self.dgrams = []
        self.run = True
        threading.Thread(target=self._rx, daemon=True).start()

    def _rx(self):
        while self.run:
            try:
                d, _ = self.s.recvfrom(4096)
            except socket.timeout:
                continue
            with self.lock:
                self.dgrams.append(d)

    def take(self):
        with self.lock:
            d, self.dgrams = self.dgrams, []
        return d


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", "user,id=n0,ipv4=on,ipv6=on"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    return g


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    rx4 = Rx(socket.AF_INET, "127.0.0.1", PORT4)
    rx6 = Rx(socket.AF_INET6, "::1", PORT6)
    tmp = tempfile.mkdtemp(prefix="mic_")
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
        out = g.cmd("audio", "usage:", 10)
        check("microphone off" in out and "capture gain 24 dB" in out, "`audio`: microphone off, capture gain 24 dB", out)

        out = g.cmd("audio mic 3", "microphone off", 30)
        lv = re.findall(r"mic: peak (-?[\d.]+) dBFS, rms (-?[\d.]+) dBFS, overruns (\d+)", out)
        good = [x for x in lv if abs(float(x[0]) + 40.0) <= 0.6 and abs(float(x[1]) + 43.0) <= 0.8 and x[2] == "0"]
        check(len(lv) == 3 and len(good) >= 2, f"`audio mic 3`: a line a second, the -40 dBFS tone: peak ~-40.0, rms ~-43.0, no overruns ({lv})", out)

        out = g.cmd("audio rec /micrec.wav 2", "\nok", 60) + g.cmd("", "zz", 2)
        m = re.search(r"recorded (\d+) frames \(2 s\) at 16000 Hz, 16-bit mono, gain 24 dB; peak (-?[\d.]+) dBFS.*clipped (\d+), overruns (\d+)", out)
        check(m is not None and m.group(1) == "32000" and m.group(3) == "0" and m.group(4) == "0",
              "`audio rec /micrec.wav 2`: 32000 frames at 16000 Hz, nothing clipped, no overruns", out)
        out = g.cmd("audio play /micrec.wav", "underruns", 60)
        check(re.search(r"played 32000 frames \(2\.0 s\) at 16000 Hz", out) is not None, "the recording plays back as a 16 kHz WAV of 32000 frames", out)

        def stream(dest, rx, label):
            rx.take()
            out = g.cmd(f"audio stream {dest}", "\n", 20) + g.cmd("", "zz", 1)
            check("microphone ON -> " + dest in out and "ok" in out, f"`audio stream {dest}` started", out)
            st = g.cmd("audio", "usage:", 10)
            check("microphone ON" in st, f"{label}: `audio` shows the microphone ON", st)
            time.sleep(4)
            out = g.cmd("audio stream stop", "ok", 20)
            time.sleep(1)
            ds = rx.take()
            s = mic_recv.Stream()
            for d in ds:
                s.feed(d)
            freq, peak, rms = mic_recv.analyse(s.samples()[1600:], s.rate)   # past the filter's settling
            check(s.datagrams >= 120 and s.bad == 0 and s.seq_gaps == 0 and s.gap_frames == 0 and s.rate == 16000,
                  f"{label}: {s.datagrams} datagrams, in order, no gaps, 16000 Hz, {s.frames()} frames", out)
            check(abs(freq - 440) <= 3 and 4600 <= peak <= 5800 and 3300 <= rms <= 4100,
                  f"{label}: a {freq:.1f} Hz tone, peak {peak} (expect ~5190 = -16 dBFS), rms {rms:.0f}")
            check(re.search(r"failed 0,", out) is not None, f"{label}: no datagram failed to send (the first one included: the next hop is found before it)", out)
            check("microphone off" in g.cmd("audio", "usage:", 10), f"{label}: off again after `audio stream stop`")
            return s

        stream(f"10.0.2.2:{PORT4}", rx4, "IPv4")
        stream(f"[fec0::2]:{PORT6}", rx6, "IPv6")

        g.cmd("audio gain 0", "ok", 10)
        rx4.take()
        g.cmd(f"audio stream 10.0.2.2:{PORT4}", "ok", 20)
        time.sleep(3)
        g.cmd("audio stream stop", "ok", 20)
        time.sleep(1)
        s = mic_recv.Stream()
        for d in rx4.take():
            s.feed(d)
        _, peak0, _ = mic_recv.analyse(s.samples()[1600:], s.rate)
        check(290 <= peak0 <= 370, f"`audio gain 0`: peak {peak0} (expect ~328 = -40 dBFS, 24 dB below)")
        g.cmd("audio gain 24", "ok", 10)

        g.cmd("useradd bob 1001", "ok", 30)
        g.cmd("su bob", "ok (", 30)
        out = g.cmd("audio mic 1", "\n", 10) + g.cmd("", "zz", 1)
        out2 = g.cmd(f"audio stream 10.0.2.2:{PORT4}", "\n", 10) + g.cmd("", "zz", 1)
        g.cmd("exit", "\n", 10)
        check("needs CAP_MIC" in out and "needs CAP_MIC" in out2, "a user without CAP_MIC can neither listen nor stream", out + out2)
        out = g.cmd("seclog", "lost to ring overflow", 20) + g.cmd("", "zz", 2)
        check(out.count("MIC") >= 6 and "CAP_DENIED" in out, f"security log: microphone on/off recorded ({out.count('MIC')} MIC entries), the refusal too", out[-600:])
        out = g.cmd("dhdl query dma", "claims refused", 10)
        check("dma channels the firmware grants" in out and "uart tx" in out, "`dhdl query dma` lists the channel claims (the UART's)", out)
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
