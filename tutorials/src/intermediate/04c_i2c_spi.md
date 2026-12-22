# I2C and SPI on any pins

Most sensors, displays and memory chips speak **I2C** or **SPI**. DhruvaOS
talks to them by *bit-banging*: the [GPIO bit-bang engine](04_gpio.md)
toggles and samples header pins on a timeline accurate to the microsecond.
This works on any user pins, and the programs also run in QEMU, which reads
output pins back, so you can check the waveforms without hardware.

There are two ways to write it:

- **Shell programs** (`gpio bb ...`) for fixed patterns: a bus check, a
  START/STOP, reading a byte with a `loop`. A shell line holds 127
  characters, so a program must fit in one line.
- **vāṇī** when the bits vary (writing a byte means 8 different bits): build
  the same program in code and run it. `kernel/app/busdemo.vani` is a
  complete example behind the `busdemo` command (test builds).

## The pins

| Bus | Signal | GPIO | Header pin (P1) |
|---|---|---|---|
| I2C | SDA | 2 | 3 |
| I2C | SCL | 3 | 5 |
| SPI | CE0 (chip select) | 8 | 24 |
| SPI | MISO (device -> Pi) | 9 | 21 |
| SPI | MOSI (Pi -> device) | 10 | 19 |
| SPI | SCLK | 11 | 23 |

These are the Pi's usual I2C and SPI pins, so existing breakout boards plug
straight in, but any user pins work. The Pi 1 B has 1.8 kΩ pull-up
resistors on GPIO 2 and 3, as I2C needs.

## Open drain: `float` and `low`

An I2C line is **open drain**: every chip may only pull it low or let go,
and a resistor pulls it high. Driving it high with `set` could short a chip
that pulls it low at the same moment (an ACK, clock stretching). Two
statements do it properly:

| Statement | Meaning |
|---|---|
| `low 2` | pin 2 becomes an output driven low (the level is cleared first, so no high glitch) |
| `float 2,3` | pins 2 and 3 become inputs: the pull-up raises the line |

## I2C from the shell

**Bus check.** Release both lines and read them; both must be high:

```text
$ gpio bb float 2,3; delay 5us; sample 2,3
gpio bb: ok, 1 sample(s), 9 us
  s0=0x0000000C
```

`0x0C` is bits 2 and 3: both lines high (the Pi 1 B). If either reads 0
with nothing driving it, a pull-up is missing or a chip is holding the bus.

**START and STOP.** A START is SDA falling while SCL is high; a STOP is SDA
rising while SCL is high:

```text
$ gpio bb float 2,3; delay 5us; low 2; delay 5us; low 3; delay 5us; float 3; delay 5us; float 2; sample 2,3
gpio bb: ok, 1 sample(s), 23 us
  s0=0x0000000C
```

## SPI from the shell

SPI mode 0: chip select low, then for each bit the clock rises (both sides
sample) and falls. Reading a byte keeps MOSI fixed, so a `loop` does it:

```text
$ gpio bb clr 11; clr 8; loop 8; set 11; sample 9,11; delay 5us; clr 11; delay 5us; end; set 8
gpio bb: ok, 8 sample(s), 81 us
  s0=0x00000800
  ...
  s7=0x00000800
```

Each sample is the pin levels at a rising edge: bit 11 (`0x800`) is the
clock, high as it should be, and bit 9 is the data bit from the device. MSB
first, so the byte is bit 9 of s0..s7. Nothing is connected here, so it
reads 0x00. (Pi 1 B; 81 µs at about 100 kHz.)

## In vāṇī: `busdemo`

When the bits to send change, build the program in code. The heart of
`busdemo` is a small program builder and one program per byte:

```vani
// statements, as in the text form: an opcode word, then a pin mask
fn bd_op(op: u32, pin: i64) -> i64 { let _ = bd_w(op << (24 as u32)); return bd_w((1 as u32) << (pin as u32)); }
fn bd_delay(ns: u32) -> i64 { return bd_w((GBB_DELAY << (24 as u32)) | ns); }

// one SPI byte, MSB first
let k: i64 = 7;
while k >= 0 {
  let _ = bd_op(if ((out >> k) & 1) == 1 { GBB_SET } else { GBB_CLR }, BD_SPI_MOSI);
  let _ = bd_delay(5000);
  let _ = bd_op(GBB_SET, BD_SPI_SCLK);                 // rising edge: both sides sample
  let _ = bd_sample2(BD_SPI_MISO, BD_SPI_MOSI);
  let _ = bd_delay(5000);
  let _ = bd_op(GBB_CLR, BD_SPI_SCLK);
  k = k - 1;
}
let r: i64 = gpio_bb_run(addr_ref(BD_PROG), words, false);   // then gpio_bb_sample(0..7)
```

The I2C byte is the same shape with `GBB_LOW` / `GBB_FLOAT` on SDA and SCL,
plus a ninth clock in which SDA is released and sampled: the device's ACK
(0 = acknowledged).

### On the board

```text
$ busdemo spi 0xA5 0x3C
spi: sent 0xA5 (MOSI read back 0xA5), received 0x00
spi: sent 0x3C (MOSI read back 0x3C), received 0x00
$ busdemo i2c scan
i2c: scan done, 0 device(s) on SDA 2 / SCL 3
$ busdemo i2c write 0x50 0x10 0xAB
i2c: address 0xA0  SDA read back 0xA0  NACK
i2c: 0 of 3 byte(s) acknowledged
```

(Pi 1 B with nothing attached: the MOSI line carries each byte, the I2C
address byte appears on SDA, and with no chip at 0x50 nobody acknowledges.
With a chip attached, `scan` lists its address and the write is ACKed. A
jumper wire from MOSI (pin 19) to MISO (pin 21) makes `received` equal
`sent`: a loopback test.)

### In QEMU

```text
$ busdemo i2c scan
i2c: bus lines read low while released (SDA 0, SCL 0) -- no pull-up resistors (QEMU has none: try `pp`), or a device is holding the bus
$ busdemo i2c write 0x50 0x10 0xAB pp
i2c: push-pull test mode -- never use it on a real bus
i2c: address 0xA0  SDA read back 0xA0  NACK
i2c: data    0x10  SDA read back 0x10  NACK
i2c: data    0xAB  SDA read back 0xAB  NACK
i2c: 0 of 3 byte(s) acknowledged
```

QEMU has no pull-ups, so the bus check refuses, which is exactly what it
should do on a bus without resistors. `pp` drives the lines push-pull
instead of open drain so QEMU can read the waveform back. Use it to test
your program logic, never on a real bus. `test/qemu_busdemo_test.py` checks
all of this in the QEMU suite.

## Limits

- **Each program runs with interrupts off** for at most 500 µs, so
  `busdemo` runs one program per byte (about 100 µs at 100 kHz) and the
  rest of the system runs between bytes. Devices do not mind gaps between
  bytes.
- **About 100 kHz.** Standard-mode I2C and slow SPI are fine; 400 kHz I2C
  and fast SPI devices are possible with shorter delays, but test on the
  board (QEMU's timing is much slower).
- **No clock stretching** in `busdemo`: a slow I2C device that holds SCL low
  needs a `wait 3 high 1ms` after releasing SCL (it times out in QEMU,
  where released lines read low).
- **Reading I2C** works the same way: release SDA, clock, sample, and drive
  the ACK yourself (low to ask for more, released for the last byte). Add
  it to `busdemo` as an exercise; the write and scan show every piece.

Next: [Sound out of the headphone jack](04b_audio.md).
