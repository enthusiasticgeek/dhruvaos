#!/usr/bin/env python3
"""QEMU test: SPI and I2C by bit-banging GPIO (2026-12-21,
kernel/app/busdemo.vani; tutorial "I2C and SPI on any pins").

QEMU reads output pins back (inputs read 0, no pull-ups), which is enough to
check the waveforms the programs produce:
  - `busdemo spi 0xA5 0x3C 255`: every byte's MOSI read-back equals it
  - `busdemo i2c scan` on a bus without pull-ups: refused with the reason
  - `busdemo i2c write 0x50 0x10 0xAB pp`: every byte (address 0xA0, then
    the data) reads back on SDA in the push-pull test mode, all NACK
  - the shell program language has the open-drain statements `float`/`low`
  - the tutorial's one-line shell SPI read clocks 8 bits, sampling with SCLK high

Usage: python3 test/qemu_busdemo_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


SPI_READ_SHELL = "clr 11; clr 8; loop 8; set 11; sample 9,11; delay 5us; clr 11; delay 5us; end; set 8"


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="busdemo_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, out=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and out:
            print("   ", out.strip()[-500:].replace("\n", "\n    "))
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = cmd("busdemo i2c scan", b"holding the bus", 20)
        check("no pull-up resistors" in out, "I2C scan refuses a bus whose released lines read low", out)
        out = cmd("busdemo spi 0xA5 0x3C 255", b"sent 0xFF", 20) + cmd("", b"zz", 1)
        for v in ("A5", "3C", "FF"):
            check(f"sent 0x{v} (MOSI read back 0x{v})" in out, f"SPI 0x{v}: the MOSI waveform carries the byte", out)
        out = cmd("busdemo i2c write 0x50 0x10 0xAB pp", b"acknowledged", 30)
        check("address 0xA0  SDA read back 0xA0" in out, "I2C address byte 0x50<<1 on SDA", out)
        check("data    0x10  SDA read back 0x10" in out and "data    0xAB  SDA read back 0xAB" in out,
              "I2C data bytes on SDA, in order", out)
        check("0 of 3 byte(s) acknowledged" in out, "nothing acknowledges in QEMU (ACK slot reads high in pp mode)", out)
        out = cmd("gpio bb low 2; sample 2; float 2; sample 2", b"sample(s)", 20) + cmd("", b"zz", 1)
        check("gpio bb: ok, 2 sample(s)" in out, "`float` / `low` statements assemble and run", out)
        out = cmd("gpio bb " + SPI_READ_SHELL, b"sample(s)", 30) + cmd("", b"zz", 1)
        samples = [int(x, 16) for x in re.findall(r"s\d+=0x([0-9A-Fa-f]{8})", out)]
        clk_high = all((x >> 11) & 1 for x in samples)
        check(len(SPI_READ_SHELL) < 120, f"the tutorial's shell SPI read fits one shell line ({len(SPI_READ_SHELL)} chars)")
        check(len(samples) == 8 and clk_high, f"the shell SPI read clocks 8 bits, sampling MISO with SCLK high ({len(samples)} samples)", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
