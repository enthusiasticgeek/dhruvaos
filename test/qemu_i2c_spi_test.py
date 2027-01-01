#!/usr/bin/env python3
"""QEMU test: the I2C and SPI subsystems (2027-01-01).

hal/i2c.vani + drivers/i2c/bcm2835_bsc.vani + services/i2c.vani, and
hal/spi.vani + drivers/spi/bcm2835_spi.vani + services/spi.vani, against
QEMU's BCM2835 BSC and SPI0 models with real device models attached:
  I2C bus 1: an AT24C EEPROM at 0x50 (256 bytes) and a DS1338 RTC at 0x68
  SPI0: an N25Q128 serial flash (JEDEC ID 20 BA 18)
Checks: status before open; a closed bus refuses transfers; open / scan
finds exactly the two devices; EEPROM write then read back through a
repeated-START register read (1, 3 and 16 bytes); the RTC's seconds
advance and are valid BCD; a missing address gets no ACK and is counted;
argument limits (17 bytes, address 0x80, bad speed); the bus's pins are
held while open (`gpio` refuses them, the pin list says why) and free
after close; SPI open / JEDEC ID / a 64-byte full-duplex transfer / the
byte counter / bad speed and mode / 65 bytes refused; a user without
CAP_GPIO may read the status but not open or transfer.

Usage: python3 test/qemu_i2c_spi_test.py build/dhruva.elf
"""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="i2cspi_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "at24c-eeprom,bus=i2c-bus.1,address=0x50,rom-size=256",
                          "-device", "ds1338,bus=i2c-bus.1,address=0x68",
                          "-device", "n25q128,bus=spi"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()

    def c(cmd, marker="\n", t=15):
        return g.cmd(cmd, marker, t) + g.cmd("", "zz", 0.5)

    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        time.sleep(3)   # boot config (/config/*) loaded before user checks
        out = c("i2c", "timeouts")
        check("i2c bus 1: I2C1 (BSC1)" in out and "closed" in out, "`i2c` lists bus 1, closed", out)
        out = c("i2c scan", "i2c:")
        check("bus not open" in out, "a closed bus refuses a scan", out)
        out = c("i2c 0 open", "i2c:")
        check("no user bus 0" in out, "bus 0 (camera BSC0) is not a user bus", out)
        out = c("i2c open 5000", "i2c:")
        check("10000..400000" in out, "a speed below 10 kHz is refused", out)
        out = c("i2c open", "Hz")
        check("bus 1 open at 100000 Hz" in out, "`i2c open`: 100 kHz", out)
        out = c("i2c open", "i2c:")
        check("already open" in out, "a second open is refused", out)
        out = c("i2c scan", "device(s)")
        check(re.search(r"\(0x08\.\.0x77\): 0x50 0x68\n", out) is not None and "2 device(s)" in out,
              "scan finds exactly the EEPROM (0x50) and the RTC (0x68)", out)
        # EEPROM: write at offset 0x10, read back with a repeated-START register read
        out = c("i2c write 0x50 0x10 0x41 0x42 0x43", "i2c:")
        check("wrote 4 byte(s) to 0x50" in out, "EEPROM write (address byte + 3 data)", out)
        out = c("i2c get 0x50 0x10 3", "i2c:")
        check("0x50: 0x41 0x42 0x43" in out, "EEPROM reads back what was written (3 bytes)", out)
        out = c("i2c get 0x50 0x11", "i2c:")
        check("0x50: 0x42\n" in out, "a one-byte register read", out)
        data = " ".join(f"0x{v:02X}" for v in range(0xA0, 0xAF))
        out = c(f"i2c write 0x50 0x20 {data}", "i2c:")
        check("wrote 16 byte(s)" in out, "a 16-byte write (the FIFO's size)", out)
        out = c("i2c get 0x50 0x20 15", "i2c:")
        check(f"0x50: {data}\n" in out, "15 bytes read back in one transfer", out)
        out = c("i2c get 0x50 0x1F 16", "i2c:")
        check(re.search(r"0x50: 0x[0-9A-F]{2} 0xA0 .* 0xAE\n", out) is not None, "16 bytes read in one transfer", out)
        # RTC: seconds advance, valid BCD
        out1 = c("i2c get 0x68 0 3", "i2c:")
        time.sleep(2.2)
        out2 = c("i2c get 0x68 0 3", "i2c:")
        m1 = re.search(r"0x68: 0x([0-9A-F]{2}) 0x([0-9A-F]{2}) 0x([0-9A-F]{2})", out1)
        m2 = re.search(r"0x68: 0x([0-9A-F]{2}) 0x([0-9A-F]{2}) 0x([0-9A-F]{2})", out2)

        def bcd_ok(h):
            v = int(h, 16) & 0x7F
            return (v >> 4) <= 5 and (v & 15) <= 9
        check(m1 is not None and m2 is not None and bcd_ok(m1.group(1)) and bcd_ok(m2.group(2))
              and m1.group(1) != m2.group(1),
              f"RTC seconds are BCD and advance ({m1.groups() if m1 else None} -> {m2.groups() if m2 else None})",
              out1 + out2)
        out = c("i2c read 0x51 1", "i2c:")
        check("no ACK" in out, "nothing at 0x51: no ACK", out)
        out = c("i2c read 0x50 17", "usage")
        check("usage" in out, "a 17-byte read is refused", out)
        out = c("i2c write 0x50 0x10*17", "usage")
        check("usage" in out, "a 17-byte write is refused", out)
        out = c("i2c write 0x50 0x30 0xEE*4", "i2c:")
        check("wrote 5 byte(s)" in out, "a repeated byte (0xEE*4)", out)
        out = c("i2c get 0x50 0x30 4", "i2c:")
        check("0x50: 0xEE 0xEE 0xEE 0xEE" in out, "... reads back", out)
        out = c("i2c read 0x80 1", "usage")
        check("usage" in out, "address 0x80 is refused", out)
        out = c("i2c", "timeouts")
        m = re.search(r"open, 100000 Hz, transfers (\d+), no ACK (\d+), stretch timeouts 0, timeouts 0", out)
        check(m is not None and int(m.group(2)) >= 110, "counters: every probe counted, missing addresses as no ACK, no timeouts", out)
        # pins held while open
        out = c("gpio 2 write 1", "gpio")
        check("held by a driver" in out, "`gpio` refuses GPIO 2 while the bus is open", out)
        out = c("gpio", "reserved:")
        check(" 2 " not in out.split("what", 1)[-1][:40] or "I2C1" in out, "pin list marks 2/3 as the I2C bus's (or leaves them out)", out)
        out = c("i2c close", "i2c:")
        check("bus closed" in out, "`i2c close`", out)
        out = c("gpio 2 read", "gpio 2")
        check("gpio 2 =" in out, "GPIO 2 is a user pin again after close", out)
        out = c("i2c open 400000", "Hz")
        check(re.search(r"open at (\d+) Hz", out) is not None and int(re.search(r"open at (\d+) Hz", out).group(1)) <= 400000,
              "400 kHz: the clock is never faster than asked", out)
        c("i2c close", "i2c:")
        # SPI
        out = c("spi", "timeouts")
        check("spi bus 0: SPI0" in out and "closed" in out, "`spi` lists bus 0, closed", out)
        out = c("spi xfer 0x9f", "spi:")
        check("not open" in out, "a closed bus refuses a transfer", out)
        out = c("spi open 50000000", "spi:")
        check("4000..32000000" in out, "50 MHz is refused", out)
        out = c("spi open 1000000 4", "spi:")
        check("mode must be 0..3" in out, "mode 4 is refused", out)
        out = c("spi open", "mode")
        check("bus 0 open at 1000000 Hz, mode 0" in out, "`spi open`: 1 MHz, mode 0", out)
        out = c("spi xfer 0x9f 0 0 0", "received")
        check("received: 0x00 0x20 0xBA 0x18" in out, "the flash answers READ ID with its JEDEC ID (20 BA 18)", out)
        out = c("spi xfer 0x55*64", "received")
        check("sent 64, received:" in out and len(re.findall(r"0x[0-9A-F]{2}", out.split("received:")[-1])) == 64,
              "a 64-byte full-duplex transfer returns 64 bytes", out)
        out = c("spi xfer 0x55*60 1 2 3 4 5", "usage")
        check("usage" in out, "65 bytes are refused", out)
        out = c("spi xfer " + " ".join(["1"] * 61), "not run")
        check("line longer than 127 characters -- not run" in out and "received" not in out,
              "a console line over 127 characters is refused, not run cut short", out)
        out = c("spi", "timeouts")
        check(re.search(r"transfers 2, bytes 68, timeouts 0", out) is not None, "counters: 2 transfers, 68 bytes", out)
        out = c("gpio 9 read", "gpio")
        check("held by a driver" in out, "MISO (GPIO 9) is held while SPI is open", out)
        # a user without CAP_GPIO
        c("useradd bob 1001", "ok")
        c("su bob", "ok (")
        out = c("id", "task=")
        check("uid=1001" in out and "CAP_GPIO" not in out, "switched to bob (no CAP_GPIO)", out)
        out = c("spi", "timeouts")
        check("spi bus 0" in out, "bob may read the SPI status", out)
        out = c("spi xfer 0x9f", "CAP_GPIO")
        check("CAP_GPIO" in out and "received" not in out, "bob may not transfer", out)
        out = c("i2c open", "CAP_GPIO")
        check("CAP_GPIO" in out and "open at" not in out, "bob may not open I2C", out)
        c("exit", "\n")
        c("id", "uid=0")
        out = c("spi close", "spi:")
        check("bus closed" in out, "`spi close`", out)
        out = c("gpio 9 read", "gpio 9")
        check("gpio 9 =" in out, "GPIO 9 is a user pin again", out)
        full = g.since(0)
        bad = [x for x in ("panic", "FATAL", "WATCHDOG:", "Data Abort", "Prefetch Abort") if x in full]
        check(not bad, f"no panic, fault or watchdog verdict ({bad or 'none'})")
    finally:
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "w") as lf:
                lf.write(g.since(0))
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
