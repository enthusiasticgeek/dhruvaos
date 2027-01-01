#!/usr/bin/env python3
"""QEMU test: `audio` playback path (2026-12-21, services/audio.vani).

QEMU has no PWM audio, so the driver (drivers/audio/bcm2835_pwm.vani) runs
its clock-paced stand-in there: no sound, but everything else is real --
WAV parsing, file reading from the bulk store with the DharaFS lock per
read, the ring accounting, pacing and the end-of-stream drain.

1. `audio tone 1000 500`: 22050 frames at 44100 Hz, no underruns, and it
   takes about as long as the sound (paced, not instant)
2. a 16-bit stereo 22.05 kHz WAV and an 8-bit mono 8 kHz WAV, uploaded with
   scp into /bulk/: every frame played, no underruns, paced
3. a non-WAV file and an unsupported WAV (24-bit) are refused
4. a key on the console stops a long tone early
5. `audio vol 30` is accepted and shown by `audio`

Usage: python3 test/qemu_audio_test.py build/dhruva.elf
"""
import base64
import os
import re
import struct
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_bulk_test as bt  # noqa: E402  (card image, boot)

PORT = 22252     # unique among the suite's tests (they run in parallel)


def wav(rate, chans, bits, frames):
    import math
    data = bytearray()
    for i in range(frames):
        v = math.sin(2 * math.pi * 440 * i / rate)
        for _c in range(chans):
            if bits == 16:
                data += struct.pack("<h", int(v * 20000))
            elif bits == 8:
                data += bytes([int(128 + v * 100)])
            else:
                data += struct.pack("<i", int(v * 2 ** 22))[:3]
    bpf = chans * bits // 8
    fmt = struct.pack("<HHIIHH", 1, chans, rate, rate * bpf, bpf, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + bytes(data)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="audiotest_")
    ok = True

    def check(cond, label, out=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and out:
            print("   ", out.strip()[-400:].replace("\n", "\n    "))
        ok &= bool(cond)

    def played(out):
        m = re.search(r"audio: played (\d+) frames .* at (\d+) Hz, \d+ bits, underruns (\d+)", out)
        return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None

    sd = os.path.join(tmp, "sd.img")
    bt.make_card(sd)
    bt.PORT = PORT
    keypath = os.path.join(tmp, "root")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", keypath], check=True)
    pub = base64.b64decode(open(keypath + ".pub").read().split()[1])[-32:].hex()
    askpass = os.path.join(tmp, "askpass.sh")
    with open(askpass, "w") as f:
        f.write("#!/bin/sh\necho 'Rootpw12345'\n")
    os.chmod(askpass, 0o700)

    def scp(*args):
        env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
        c = ["scp", "-O", "-P", str(PORT), "-i", keypath, "-o", "StrictHostKeyChecking=no",
             "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1",
             "-o", "ConnectTimeout=120", *args]
        r = subprocess.run(c, capture_output=True, text=True, timeout=600, env=env, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    q, st, cmd = bt.boot(elf, sd, net=True)
    try:
        cmd("", b"zz", 2)
        # 1. tone
        t0 = time.time()
        out = cmd("audio tone 1000 500", b"underruns", 30)
        dt = time.time() - t0
        out += cmd("", b"zz", 1)
        p = played(out)
        check(p == (22050, 44100, 0), f"tone: 22050 frames at 44100 Hz, no underruns ({p})", out)
        check(0.45 <= dt <= 5.0, f"tone: paced like real playback ({dt:.2f} s for 0.5 s of sound)")
        # 2027-01-01: the audio endpoint layer: output named, rate converter
        out = cmd("audio", b"usage:", 10)
        check("output 3.5 mm jack (PWM), volume 80%" in out, "`audio` names the output (the jack) and the volume", out)
        out = cmd("audio selftest", b"ok", 30)
        check(re.search(r"rate converter 16 kHz -> 44\.1 kHz, volume 50: 44\d\d frames from 1600, ~\d+ Hz, peak \d+, pieces = one go \(PASS\)", out) is not None,
              "`audio selftest`: 16 -> 44.1 kHz rate converter (Bluetooth output): frame count, 1 kHz, half level, pieces = one go", out)
        out = cmd("audio out bt 00:11:22:33:44:55", b"\n", 10) + cmd("", b"zz", 2)
        check("classic Bluetooth is not up" in out and "output 3.5 mm jack" in cmd("audio out", b"ok", 10),
              "`audio out bt` with Bluetooth down is refused at once; the output stays on the jack", out)

        # 2. WAVs through scp into the bulk store
        cmd("bulk format", b"ok", 60)
        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", b"dhcp", 10):
            time.sleep(2)
        cmd(f"sshkey add 0 {pub}", b"ok", 30)
        cmd("passwd root Rootpw12345", b"ok", 120)
        check("running" in cmd("sshd start", b"sessions this boot", 20), "sshd running")
        files = {"s16.wav": (22050, 2, 16, 22050), "u8.wav": (8000, 1, 8, 12000),
                 "b24.wav": (8000, 1, 24, 800)}
        for name, (rate, ch, bits, frames) in files.items():
            path = os.path.join(tmp, name)
            with open(path, "wb") as f:
                f.write(wav(rate, ch, bits, frames))
            rc, so = scp(path, f"root@127.0.0.1:/bulk/{name}")
            check(rc == 0, f"scp {name} into /bulk/", so)
        with open(os.path.join(tmp, "junk.wav"), "wb") as f:
            f.write(os.urandom(5000))
        scp(os.path.join(tmp, "junk.wav"), "root@127.0.0.1:/bulk/junk.wav")
        cmd("sshd stop", b"sshd", 20)
        time.sleep(1)
        for name, rate, frames in (("s16.wav", 22050, 22050), ("u8.wav", 8000, 12000)):
            t0 = time.time()
            out = cmd(f"audio play /bulk/{name}", b"underruns", 60)
            dt = time.time() - t0
            out += cmd("", b"zz", 1)
            p = played(out)
            check(p == (frames, rate, 0), f"{name}: every frame played at {rate} Hz, no underruns ({p})", out)
            want = frames / rate
            check(want * 0.9 <= dt <= want + 5.0, f"{name}: paced ({dt:.2f} s for {want:.2f} s of sound)")
        out = cmd("audio play /bulk/junk.wav", b"RIFF/WAVE)", 30)
        check("not a WAV" in out, "a non-WAV file is refused", out)
        out = cmd("audio play /bulk/b24.wav", b"first 4 KB)", 30)
        check("unsupported WAV" in out, "a 24-bit WAV is refused", out)
        out = cmd("audio play /bulk/missing.wav", b"denied)", 30)
        check("no such file" in out, "a missing file is reported", out)

        # 4. a key stops a long tone
        t0 = time.time()
        q.stdin.write(b"audio tone 500 60000\r")
        q.stdin.flush()
        time.sleep(1.5)
        out = cmd("x", b"underruns", 20)
        dt = time.time() - t0
        check("audio: stopped" in out and dt < 15, f"a key stops a 60 s tone ({dt:.1f} s)", out)
        cmd("", b"zz", 2)

        # 5. volume
        out = cmd("audio vol 30", b"ok", 20)
        check("volume 30%" in out, "audio vol 30", out)
        out = cmd("audio", b"usage", 20)
        check("volume 30%" in out, "`audio` shows the volume", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
