# GPIO and bit-banged protocols

## Pins you may use

The header pins and the ACT LED (pin 16) are *user pins*. Pins the system
needs — the UART console (14, 15) and the SD card / HDMI lines (46-53) —
are reserved and refuse every command, root included, so a typo cannot cut
off the console or the card.

Reading needs a login; driving a pin needs `CAP_GPIO` (root has it).

## Basic use

```text
$ gpio                      # every user pin: mode, level, owner
$ gpio 17 out
$ gpio 17 write 1           # LED on pin 17 on
$ gpio 17 write 0
$ gpio 4 in
$ gpio 4 pull up
$ gpio 4 read
```

`gpio claim 17` reserves the pin for your session until `gpio release 17`.

## Bit-banging a protocol

For protocols with microsecond timing (a WS2812 LED strip, a one-wire
sensor, a custom serial line) DhruvaOS runs small **pin programs** with
cycle-counted delays:

```text
$ gpio bb loop 8; set 17; delay 500ns; clr 17; delay 500ns; end; sample 4
gpio bb: ok, 1 sample(s), 15 us
```

This sends 8 pulses at 1 MHz on pin 17, then samples pin 4 (output from
the Pi 1 B).

| Statement | Meaning |
|---|---|
| `set 17,18` / `clr 17` | drive pins high / low in one register write |
| `low 2` / `float 2,3` | open drain (I2C): drive low / release to the pull-up |
| `delay 2us` | wait (ns, us, ms), measured on a timeline: no drift |
| `sample 4` | record pin levels (up to 128 samples) |
| `wait 4 high 1ms` | wait for a level, fail after the timeout |
| `loop 8` ... `end` | repeat |

A program runs with interrupts off for at most **500 µs** (100 µs with
`gpio bb precise ...`, which also stops the scheduler tick for jitter-free
timing). Longer protocols are split into several programs. This cap is
what keeps every other task's latency bounded.

Keep a program in a file and run it (four 40 µs pulses on the ACT LED,
160 µs in all):

```text
$ write /prog/pulse loop 4; set 16; delay 20us; clr 16; delay 20us; end
ok
$ gpio run /prog/pulse
gpio bb: ok, 0 sample(s), 160 us
```

> **QEMU** has no cycle counter, so delays fall back to the 1 MHz timer and
> run many times slower; programs that fit on the board can hit the cap
> there (`gpio bb: aborted at the hard time cap`). Time protocols on the
> board.

`docs/GPIO.md` has the measured timings.

Next: [I2C and SPI on any pins](04c_i2c_spi.md).
