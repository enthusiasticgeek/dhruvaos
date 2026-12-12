# csprng

A minimal hash-based (SHA-256) cryptographic pseudo-random generator,
pure vāṇी, hardware-agnostic and heap-free.

Extracted from [Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos)'s
Pi 1 kernel, where WPA2's own 4-way handshake needs real random bytes
for SNonce (and, if this project ever acts as an AP rather than just a
station, ANonce/GTK) -- a gap this codebase had no answer for at all
(confirmed by search: no CSPRNG existed anywhere in DhruvaOS before
this package). Every function takes fixed-size array parameters and
writes through a `mut ref` array -- no heap allocator, no `extern "C"`
scratch accessors, no persistent cross-call state beyond the two small
arrays (`state`/`counter`) the caller owns and threads through calls
itself. Drop-in portable to any vāṇी target, with or without a heap.

## What's here

Reseed-then-generate-then-ratchet, built on SHA-256 (vendored from
`vani-crypto-hash`, same reason `vani-tls13`/`vani-ssh` vendor it too --
see this package's own `vani.toml`):

- **`csprng_reseed(state, entropy)`** -- mixes 32 bytes of fresh entropy
  into the running 32-byte state via `state = SHA256(state || entropy)`.
  Mixes rather than replaces, so entropy an attacker could predict or
  influence can't move the state to an attacker-chosen value outright.
- **`csprng_generate(state, counter, out, n)`** -- produces up to 64
  bytes of output, one 32-byte `SHA256(state || counter)` block at a
  time (counter incremented after every block), then ratchets `state`
  forward via a fixed domain-separation constant so a later state
  compromise can't recover this call's own already-emitted output
  (Fortuna-style forward secrecy).

This is deliberately **not** a NIST SP 800-90A DRBG (Hash_DRBG/
HMAC_DRBG/CTR_DRBG) -- a simpler, smaller construction in the same
spirit as Fortuna's own generator (hash/cipher a running state with a
counter, ratchet forward for forward secrecy). It's a genuine CSPRNG in
the sense that matters for its actual use case: output is
computationally indistinguishable from random *provided the seed
itself carries real entropy* -- which this package deliberately does
NOT supply. Sourcing real hardware entropy (e.g. BCM2835's own RNG
peripheral on Pi 1, at a genuinely different register layout than Pi
4/5's RNG200) is kept OUTSIDE this package, on the board-specific side
of the same split `vani-aes` already established for AES/CCMP: hardware
register access lives in the consuming kernel, algorithm logic lives
here.

## Correctness

- `csprng_reseed`/`csprng_generate`/the ratchet step: verified against
  values independently computed via Python's `hashlib.sha256`, replaying
  this exact algorithm step by step (fixed all-zero starting state,
  fixed synthetic entropy, two successive `generate` calls spanning the
  ratchet in between) -- not derived from this same vani code.
- Two structural properties any real CSPRNG needs, checked directly:
  different entropy inputs reseed to different states, and two
  successive `generate` calls (with the ratchet between them) never
  produce identical output.

All self-tests pass under both `vanic run`'s default backend and
`--backend=llvm` (what Dhruva OS's own kernel build actually uses).

## Layout

- `vendor/crypto_hash/src/core.vani` -- SHA-256 (plus SHA-512/SHA-1,
  unused here), vendored rather than a `[deps]` entry -- see
  `vani.toml`'s own comment (BUG-234).
- `src/core.vani` -- the primitives alone (no self-tests), for
  consumers (like Dhruva OS's own kernel) that want the functions
  without vendoring test code.
- `src/lib.vani` -- `core.vani`'s own content plus `csprng_self_test`,
  this package's actual `entry` point.
- `test/host_test.vani` / `test/host_core_test.vani` -- host-runnable
  validation (`vanic run test/host_test.vani`).
