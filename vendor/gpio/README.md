# gpio

SoC-agnostic GPIO pull-mode contract for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler).

Every GPIO-capable chip lets a pin's internal pull resistor be configured to roughly
the same 3 states — none, pull-down, or pull-up — but the *register encoding* for
those 3 states is not standardized, not even within one vendor's own product line.
Two concrete, real examples from [Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos)'s
own multi-board port:

- Broadcom BCM2835 (Raspberry Pi 1): `GPPUD` register, `none=0b00, down=0b01, up=0b10`.
- Broadcom BCM2711 (Raspberry Pi 4): `GPIO_PUP_PDN_CNTRL` register,
  `none=0b00, up=0b01, down=0b10` — up/down **swapped** relative to BCM2835, despite
  being the same vendor's own later SoC.

A caller that passes a raw hardware bit pattern across that boundary silently
configures the *opposite* pull direction. This package is the fix: `gpio_pull_none`,
`gpio_pull_down`, and `gpio_pull_up` are the only values any board's own
`gpio_set_pull`/`gpio_get_pull` function should accept or return. Each board owns a
small, private translation table mapping these 3 canonical values to and from its own
real register bits — the canonical values themselves never change, so porting to a
brand new board (not a Raspberry Pi, not even Broadcom) only ever means writing *that
board's own* translation table against this same contract, never touching any other
board's driver, and never inventing a new set of magic numbers for callers to get
wrong.

## Add to your project

```toml
# vani.toml
[deps]
gpio = { registry = "kosh", version = "^0.1" }
```

```sh
vanic add gpio
vanic build
```

## Usage

```vani
use "gpio/src/lib.vani";

// A board's own driver: translate the canonical contract to its real hardware bits.
fn gpio_pull_to_hw(pull: u32) -> u32 {
  if pull == gpio_pull_up() {
    return 1 as u32; // this board's own "up" bit pattern
  }
  if pull == gpio_pull_down() {
    return 2 as u32; // this board's own "down" bit pattern
  }
  return 0 as u32;
}

fn gpio_set_pull(pin: i64, pull: u32) -> i64 {
  let hw: u32 = gpio_pull_to_hw(pull);
  // ... write `hw` into this board's own pull-control register ...
  return 0;
}
```

Callers everywhere else just say `gpio_set_pull(15, gpio_pull_up())` — never a bare
`1` or `2` — and get the same pull direction regardless of which board's driver is
underneath.

## What this package deliberately does NOT cover

**GPIO function-select** (input/output/alternate-function routing): unlike pull-mode,
that *mechanism* itself varies by chip family, not just its encoding — Broadcom's
BCM28xx line packs a single 3-bit alt-function field per pin, while an STM32 GPIO uses
a 2-bit mode field plus an entirely separate alternate-function-selection register.
There's no single small contract that fits all of them, so that stays a per-board
concern.

**Plain digital write/read** (drive a pin high/low, read its level): universal enough
that every board's own `gpio_write(pin, value)`/`gpio_read(pin)` already agree on that
shape without needing a translation layer like this one.

## Testing

```sh
vanic run test/host_test.vani --backend=c
```

Confirms the 3 canonical values are pairwise distinct — the one invariant every
board's own translation table depends on.

## License

Apache-2.0. See `LICENSE` and `NOTICE`.
