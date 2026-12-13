# vani-crc

Standard IEEE 802.3/zlib CRC32 (reflected, polynomial 0xEDB88320) for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler).

No Kosh dependencies -- v0.1.0 is a standalone package.

## Add to your project

```toml
# vani.toml
[deps]
crc = { path = "../vani-crc" }
```

(Use `{ registry = "kosh", version = "^0.1" }` instead once this package is
published to the Kosh registry; `path` works today for local development
without needing a publish step.)

## Why this exists

A completely standard, well-known algorithm with zero project-specific
logic -- extracted from Dhruva OS's own from-scratch `kernelslot_crc32`
(three independent from-scratch implementations of the same algorithm
already existed in that project alone: the kernel itself, its host-side
Python tooling, and its stage-0 C loader, because there was no shared
library any of them could link against). Same motivation as
`vani-galois`: once more than one consumer needs the same generic,
hardware-agnostic logic, it belongs in its own package instead of being
copied again.

## API (v0.1.0)

```
fn crc32(buf: ref [u8; 512], len: i64) -> u32
```

Fixed `[u8; 512]` buffer, matching this ecosystem's "no generics, fixed
arrays" convention (the same shape `vani-galois`'s `bch_encode` uses).
`len` selects how many of those bytes actually participate (must be
`<= 512`) -- pass the real length of your record, not `512`, when you're
checksumming fewer bytes than the full buffer.

Byte-for-byte compatible with Python's `zlib.crc32` and any other
conformant CRC32 (IEEE 802.3) implementation -- confirmed via known-answer
tests (see "Verifying this package" below).

No lookup table: this is a bit-by-bit implementation, intentionally
simple rather than fast. Every known caller in this ecosystem checksums
at most one small, fixed-size record per call (e.g. DharaFS's own
512-byte blocks), not a streaming multi-megabyte workload -- if a future
consumer needs real throughput, a table-driven variant is a separate,
backwards-compatible addition (same function name, same results, just
faster), not a reason to complicate this one.

## Verifying this package

`test/host_core_test.vani` (`vanic run test/host_core_test.vani`, also
passes `--backend=c`) checks known-answer vectors against Python's
`zlib.crc32`: the empty string (`0`), `"123456789"` (`0xCBF43926`,
possibly the single most commonly cited CRC32 test vector), `"The quick
brown fox jumps over the lazy dog"` (`0x414FA339`), and `"a"`
(`0xE8B7BE43`) -- plus a check that `len` genuinely bounds which bytes
participate (a 4-byte prefix must NOT produce the same result as the
full 9-byte string that prefix comes from).

## Changelog

- **0.2.0 (2026-12-12)** -- table-driven variant: `crc32_byte(crc, b)`
  (one byte into a running register, for callers that read data through
  their own accessor) and `crc32_tab(buf, len)` (same result as `crc32`),
  one table lookup per byte instead of eight shift/xor steps.
  `crc32_table_self_test()` rebuilds the table from the polynomial and
  compares. Motivated by DhruvaOS fingerprinting ~2.4 MB of kernel code at
  boot (~0.5 s bit by bit).
- **0.1.0** -- initial release.
