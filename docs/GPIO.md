# GPIO access and bit-banging (2026-12-04)

DhruvaOS gives users, shell sessions and kernel protocol drivers controlled
access to the board's general-purpose pins, plus a small bit-bang engine for
implementing custom hardware protocols in software.

Code: `kernel/services/gpio.vani` (portable), `kernel/hal/gpio.vani`
(contract), `kernel/board/<board>/gpio_map.vani` (which pins exist and which
users may touch), the board's GPIO driver for register access.

## Who may touch which pin

| Pin class | Read | Drive / configure / bit-bang |
|---|---|---|
| Board-reserved (Pi 1 B: 14/15 UART console, 46-53 HDMI/SD, other internal lines) | nobody | nobody, root included |
| User pins (Pi 1 B: P1 header, P5 header, ACT LED 16) | any logged-in session | `CAP_GPIO` (root has it) |
| User pin named in `/config/gpio` | any logged-in session | `CAP_GPIO` and membership of that pin's group |
| User pin claimed by someone (`gpio claim`, or a driver) | any logged-in session | only the claimer (root may release) |

Reserved pins keep the console (the remote recovery path) and the SD card
safe from a mistyped command. The rule is enforced in one place
(`gpio_pin_access`) for every path: shell, SSH, `/dev`, and drivers.

Grant `CAP_GPIO` (bit `0x40`) to a non-root user in `/config/capabilities`
(`<uid> <mask>` per line, e.g. `1001 64`). Restrict a pin to a group in
`/config/gpio` (`<pin> <gid>` per line). Both files are trusted only if
owned by root and not group- or other-writable, and are read at boot.
Denials are logged in the security log (`seclog`, `CAP_DENIED`).

## Shell

```
gpio                              user pins: mode, level, claim owner, label
gpio <pin> in|out|read|write <0|1>|pull none|up|down
gpio claim <pin> | gpio release <pin>
gpio bb [precise] <program>       run a bit-bang program typed inline
gpio run [precise] <file>         run a program kept in DharaFS
```

`cat /dev/gpio` also shows pin state.

## Bit-bang programs

Statements are separated by `;` or newlines; `#` starts a comment.

| Statement | Meaning |
|---|---|
| `set <pins>` / `clr <pins>` | drive pins high / low in one register write (`17,18,22`) |
| `delay <t>` | busy-wait `t` (`ns`, `us`, `ms`; < 16.7 ms), counted in CPU cycles |
| `sample <pins>` | record the level of those pins (up to 128 samples) |
| `wait <pin> high\|low <t>` | wait for a level, fail with "wait timed out" after `t` |
| `loop <n>` ... `end` | repeat (one level) |

Example: a 1 MHz burst of 8 pulses on pin 17, then sample pin 4:

```
gpio bb loop 8; set 17; delay 500ns; clr 17; delay 500ns; end; sample 4
```

The result shows each sample (the level word masked to the sampled pins)
and the elapsed time.

### Timing and real-time guarantees

* A program is validated before it runs: known statements, only pins the
  caller may drive (or read, for `sample`/`wait`), balanced loops, and a
  worst-case duration bound.
* It runs with interrupts masked, inside a hard time cap: **500 us**
  normally (the scheduler tick, which arrives on FIQ, can still interrupt
  for up to ~30 us), **100 us** in `precise` mode (FIQ masked too, no
  jitter). A longer protocol is split into several programs (for example,
  one per byte), which keeps every other task's latency bounded.
  While a program runs, IRQ-driven devices wait: the UART's 16-byte
  receive FIFO holds ~1.4 ms of console input at 115200 baud (more than the
  cap), and USB transfers are retried by the device, so nothing is lost --
  WiFi throughput simply dips while programs run back to back.
* Delays run on a **timeline**: each `delay t` ends exactly `t` after the
  previous delay ended (or the program start, or the last `wait`), counted
  in CPU cycles at the clock the governor last applied. The cost of the
  `set`/`clr`/`sample` statements between delays is absorbed, so periods
  are cycle-accurate as long as those statements fit inside the delays.
  The reported elapsed time comes from the independent 1 MHz system timer.
  (Without a working cycle counter, e.g. under QEMU, delays fall back to
  the 1 MHz timer.)

Measured on the Pi 1 B at 700 MHz (2026-12-05):

| Program | Expected | Measured |
|---|---|---|
| precise `loop 20; delay 2us; end` | 40 us | 40 us |
| precise `loop 40; set 17; delay 500ns; clr 17; delay 500ns; end` (1 MHz square wave) | 40 us | 44 us (incl. ~4 us fixed setup) |
| `loop 100; set 17; delay 1us; clr 17; delay 1us; end` (FIQ on) | 200 us | 201 us |
| `delay 400us` | 400 us | 401 us |
| `loop 200; set 17; clr 17; end` (no delays) | -- | 96 us (~2 MHz toggling) |

Each statement costs ~0.1-0.2 us, so the shortest exact half-period is
~0.5 us (a ~1 MHz square wave); asking for less (e.g. 300 ns halves) runs
at the statement rate instead.

### From kernel code

Protocol drivers encode the program words themselves (see the `GBB_*`
op codes in `services/gpio.vani`) and call `gpio_bb_run(prog, nwords,
precise)`, then read `gpio_bb_sample(k)` / `gpio_bb_elapsed_us()`.
`gpio_claim_for(pin, uid)` reserves pins for the driver. Tasks reach the
engine through a supervisor call (SWI #14), because interrupts can only be
masked in privileged mode.

## Porting

A new board supplies `gpio_pin_count`, `gpio_pin_user_ok`, `gpio_pin_label`
(its pin map), the per-pin and per-bank register functions, and
`cpu_cycle_count`/`cpu_clock_hz`. The boot self-check
(`gpio_map_self_check`) refuses a map that offers the console or storage
pins.
