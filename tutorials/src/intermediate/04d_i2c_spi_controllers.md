# I2C and SPI with the hardware controllers

The [bit-banged buses](04c_i2c_spi.md) work on any pins, one program per
byte. The Pi also has real I2C and SPI controllers, and DhruvaOS drives
them with the `i2c` and `spi` commands:
- the hardware makes the clock, so a transfer does not stop interrupts;
- I2C reads a device register in one transfer, with a repeated START;
- SPI runs from 4 kHz to 32 MHz.

Use these for real devices. Keep bit-banging for pins the controllers
don't reach.

## The pins

| Bus | Signal | GPIO | P1 pin |
|---|---|---|---|
| I2C bus 1 | SDA | 2 | 3 |
| I2C bus 1 | SCL | 3 | 5 |
| SPI bus 0 | SCLK | 11 | 23 |
| SPI bus 0 | MOSI (Pi → device) | 10 | 19 |
| SPI bus 0 | MISO (device → Pi) | 9 | 21 |
| SPI bus 0 | CE0 (chip select 0) | 8 | 24 |
| SPI bus 0 | CE1 (chip select 1) | 7 | 26 |

- **I2C:** the Pi 1 B has 1.8 kΩ pull-ups to 3.3 V on GPIO 2 and 3, so
  I2C needs no extra resistors. The bus is numbered 1, as Linux's
  `/dev/i2c-1`. The other two controllers belong to the camera connector
  and HDMI, and DhruvaOS refuses them.
- **Voltage:** every pin is 3.3 V. A 5 V device (an Arduino, say) needs a
  level shifter or a resistor divider on the line that comes back to the
  Pi.

## Who may use them

| Action | Needs |
|---|---|
| `i2c` and `spi` with no arguments (the status) | nothing |
| open, transfer, close | `CAP_GPIO`, like driving a GPIO pin |

- **A bus opens only if all its pins are free.** No other driver may hold
  them, and no other user may have a `gpio claim` on them.
- **While a bus is open, its pins belong to it.** `gpio` refuses to drive
  them, and `gpio` lists them as the bus's.
- **`close` gives the pins back.**

## I2C

In QEMU, attach an AT24C EEPROM at 0x50 and a DS1338 clock at 0x68 to bus 1
(the last section shows how), then:

```
dhruva> i2c
i2c bus 1: I2C1 (BSC1): SDA = GPIO 2 (P1-3), SCL = GPIO 3 (P1-5), 1.8 kOhm pull-ups on the board
  closed, transfers 0, no ACK 0, stretch timeouts 0, timeouts 0
dhruva> i2c open
i2c: bus 1 open at 100000 Hz
dhruva> i2c scan
i2c: scanning bus 1 (0x08..0x77): 0x50 0x68
i2c: 2 device(s)
```

**`i2c open [hz]`** takes 10 000 to 400 000 Hz (100 kHz by default). The
clock is never faster than you ask.

**`scan`** tries every address with a one-byte read, as `i2cdetect -r` does.
It does not use a zero-length write, because that can change some EEPROMs.

### Write, then read back

Most devices take a register address as the first byte written:
- **`write`** sends the address and the data;
- **`get <addr> <reg> [n]`** writes the register address, then reads `n`
  bytes after a repeated START (no STOP in between).

Writing "Hello" to the EEPROM at offset 0:

```
dhruva> i2c write 0x50 0x00 0x48 0x65 0x6C 0x6C 0x6F
i2c: wrote 6 byte(s) to 0x50
dhruva> i2c get 0x50 0x00 5
i2c: 0x50: 0x48 0x65 0x6C 0x6C 0x6F
```

The DS1338 clock keeps seconds, minutes and hours in registers 0-2, in BCD
(0x23 = 23). So this reads 15:15:23:

```
dhruva> i2c get 0x68 0x00 3
i2c: 0x68: 0x23 0x15 0x15
```

**`read <addr> <n>`** reads without writing a register first.

**Nothing at the address:**

```
dhruva> i2c read 0x51 1
i2c: no ACK (nothing at that address, or it refused a byte)
```

**Limits:** a transfer is at most 16 bytes each way, which is the
controller's FIFO. Bytes are written `0x48` or `72`. A repeated byte can be
shortened: `0xFF*8` is eight 0xFF bytes.

**While the bus is open, GPIO 2 and 3 are not yours:**

```
dhruva> gpio 2 write 1
gpio 2: not a user pin (reserved by the board, or held by a driver: an open I2C/SPI bus, the microphone)
dhruva> i2c close
i2c: bus closed
```

| Error | Meaning |
|---|---|
| no ACK | no device at the address, or it refused a byte |
| clock-stretch timeout | a device held SCL low too long |
| timeout | a line is stuck low: check the wiring and the pull-ups |

## SPI

```
dhruva> spi open 1000000
spi: bus 0 open at 1000000 Hz, mode 0
dhruva> spi xfer 0x9f 0x00*3
spi: cs0 sent 4, received: 0x00 0x20 0xBA 0x18
dhruva> spi
spi bus 0: SPI0: SCLK = GPIO 11 (P1-23), MOSI = GPIO 10 (P1-19), MISO = GPIO 9 (P1-21), CE0 = GPIO 8 (P1-24), CE1 = GPIO 7 (P1-26)
  open, 1000000 Hz, mode 0, transfers 1, bytes 4, timeouts 0
dhruva> spi close
spi: bus closed
```

**`spi open [hz] [mode]`:**
- **hz:** 4 000 to 32 000 000 (1 MHz by default). The controller divides
  250 MHz by an even number, and the clock is the nearest rate at or below
  what you ask.
- **mode:** 0-3, i.e. clock polarity × 2 + clock phase. Mode 0 is the most
  common (clock idles low, data read on the rising edge).

**`spi xfer [cs0|cs1] <byte>...`** is full duplex:
- every byte sent brings one back, and all of them are printed;
- the chip select stays low for the whole transfer;
- up to 64 bytes (`0x00*8` repeats a byte, handy for reading).

In the example, 0x9F is the flash chip's "read ID" command. Its first reply
byte comes while the command is still going out, so it is 0x00. Then comes
the JEDEC ID: 0x20 (Micron), 0xBA 0x18 (N25Q128, 16 MB).

## From vāṇī

The commands are thin wrappers. A driver for a device calls the same
contract functions (`kernel/hal/i2c.vani`, `kernel/hal/spi.vani`), for
example to read a temperature register:

```vani
static W: [u8; 16];
static R: [u8; 16];

fn read_temp_reg() -> i64 {
  if i2c_open(1 as u32, 100000 as u32) != 0 { return 0 - 1; }
  let _ = buf_write_byte(addr_ref(W), 0 as u32, 0x00 as u32);     // register 0
  let n: i64 = i2c_xfer(1 as u32, 0x48 as u32, addr_ref(W), 1, addr_ref(R), 2);
  let _ = i2c_close(1 as u32);
  if n != 2 { return 0 - 1; }
  return ((buf_read_byte(addr_ref(R), 0 as u32) as i64) << 8) | (buf_read_byte(addr_ref(R), 1 as u32) as i64);
}
```

`i2c_xfer` returns the number of bytes read, or a negative code:
- −1 no ACK;
- −2 clock stretch;
- −3 timeout;
- −4 bad arguments;
- −5 not open.

`spi_xfer(bus, cs, tx, rx, n)` returns `n` or a negative code.

## Trying it in QEMU

QEMU emulates both controllers, and real chips can be attached to them:

```
qemu-system-arm -M raspi1ap -nographic -kernel build/dhruva.elf \
  -drive file=sd.img,if=sd,format=raw \
  -device at24c-eeprom,bus=i2c-bus.1,address=0x50,rom-size=256 \
  -device ds1338,bus=i2c-bus.1,address=0x68 \
  -device n25q128,bus=spi
```

`test/qemu_i2c_spi_test.py` runs every example on this page and more:
- the error paths;
- the pin holding;
- a user without `CAP_GPIO`.

QEMU's I2C model cannot do a repeated START. It sends STOP + START instead,
which these devices accept. The real controller does a true repeated START.

**A long line:** the console takes 127 characters per line (SSH takes 200).
A longer line is refused with "line longer than 127 characters -- not run".
It is never run cut short, because half an `i2c write` could do harm.
