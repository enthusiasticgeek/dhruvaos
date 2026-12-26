# aes

AES-128 (FIPS-197), pure vāṇी, hardware-agnostic and heap-free.

Extracted from [Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos)'s
Pi 1 kernel, where AES-128 was first written for CCMP (WPA2's own
data-frame encryption: AES-128 in CCM mode, RFC 3610). That original
implementation only ever needed AES in the ENCRYPT direction -- CTR
mode uses AES-encrypt for both encrypting and decrypting the payload,
and CBC-MAC (the other half of CCM) is also encrypt-only. Every
function here takes fixed-size array parameters and returns by value
or writes through a `mut ref` array -- no heap allocator, no
`extern "C"` scratch accessors, no persistent cross-call state. Drop-in
portable to any vāṇी target, with or without a heap.

## What's here

- **AES-128 block cipher, both directions.** Encrypt is the original,
  already FIPS-197 Appendix B-verified implementation, unchanged.
  Decrypt is new -- added because RFC 3394 AES Key Wrap's own *unwrap*
  direction needs it (see below), a real need this package's original
  motivating use case (CCMP) never had. Uses a constant-time,
  table-free S-box construction on both directions (`aes_sbox`/
  `aes_inv_sbox`) rather than a 256-entry lookup table.
- **RFC 3394 AES Key Wrap / Unwrap**, built on the block cipher above.
  Needed to decrypt a WPA2 GTK (Group Temporal Key) out of an
  EAPOL-Key Message 3's own Key Data field, which real access points
  always AES-key-wrap in practice. Bounded to 2..=8 64-bit blocks
  (16..=64 bytes of key material) -- RFC 3394 itself imposes no such
  bound, but this package's own fixed-array design needs one, and
  nothing wrapping/unwrapping a GTK (16 bytes) or IGTK (16/32 bytes)
  ever needs more.

- **Constant-time bitsliced SubBytes (v0.2.0).** All 16 S-boxes of a
  round are computed at once on 8 bit-planes (inversion as x^254 with
  bitsliced GF(2^8) multiplies, then the affine map): branch-free and
  table-free, and ~25x fewer operations than the per-byte `aes_sbox`
  (which stays as the reference). Generated and exhaustively verified
  against `aes_sbox` for all 256 inputs by `gen_bs_sbox.py`. Came back
  from Dhruva OS's vendored copy, where it was written for WPA2 CCMP on
  the Pi 1 (the per-byte S-box was too slow for bulk WiFi).
- **`aes128_encrypt_block_w`** -- encrypt with an already-expanded key
  schedule (expand once, encrypt many blocks).
- **RFC 4493 AES-CMAC (v0.2.0)**, `aes_cmac(key, msg, msg_len, mac_out)`,
  messages up to 256 bytes in a fixed array (`AES_CMAC_MAX_MSG`): enough
  for Bluetooth LE Secure Connections (f4/f5/f6/g2, at most 80 bytes) and
  other fixed-size uses. Out-of-range lengths return -1 and leave the
  output untouched. Constant time (the subkey doubling's conditional XOR
  is a mask).

## Slice API (v0.3.0)

`aes_cmac_slice(key: ref [u8; 16], msg: ref [u8], mac_out: mut ref [u8; 16]) -> i64`
computes AES-CMAC over a message of any length, with no
`AES_CMAC_MAX_MSG` cap. `msg` takes a `[u8; N]`, a `Vec<u8>`, or
`slice(ref buf, lo, hi)`.

`aes_cmac` keeps its signature and calls the slice form. Its stack
budget went up 80 bytes, to 3969, for the extra frame.
`test/host_slice_test.vani` checks the RFC 4493 vectors and compares
every length from 0 to 256 against `aes_cmac`.

## Key wrap on slices (v0.4.0)

| Function | Result |
|---|---|
| `aes_key_wrap_slice(kek: ref [u8; 16], plaintext: ref [u8], out: mut ref [u8]) -> i64` | RFC 3394 wrap: `len(plaintext)` a multiple of 8, at least 16; writes `len + 8` bytes |
| `aes_key_unwrap_slice(kek: ref [u8; 16], ciphertext: ref [u8], out: mut ref [u8]) -> i64` | unwrap; `-1` (and `out` zeroed) when the integrity check fails |

Any length, unlike the fixed-array `aes_key_wrap` (64 bytes at most): an
802.11 message 3 carrying an RSNE, a GTK and an IGTK (management frame
protection) needs 80 bytes. The step counter `t` is XORed into `A` as the
RFC's 64-bit big-endian value. `test/host_kw_slice_test.vani` checks RFC
3394 section 4.1 and Python `cryptography`'s key wrap (an independent
implementation) at 24 to 96 bytes, and that a tampered wrap is refused.

## Correctness

- `aes128_encrypt_block`/`aes128_decrypt_block`: FIPS-197 Appendix B's
  own worked example, both directions, plus a real-vs-tampered-key
  cross-check (a single flipped key bit must NOT produce the same
  ciphertext). Verified fresh against an independent implementation
  (Python's `cryptography.hazmat` AES-ECB) before being hardcoded, not
  recalled from memory.
- `aes_inv_sbox`'s own inverse-affine-then-GF-invert formula was
  confirmed correct by independently computing the TRUE functional
  inverse of this package's own `aes_sbox` (inverting its 256-entry
  output table in a one-off verification script) and checking the
  formula reproduces that exact table for all 256 inputs -- not
  trusted from a remembered formula alone.
- `aes_key_wrap`/`aes_key_unwrap`: RFC 3394's own official 128-bit-KEK
  test vector (Section 4), fetched from the RFC text directly and
  independently cross-checked against Python's
  `cryptography.hazmat.primitives.keywrap` (both agreeing byte for
  byte), plus a negative case (a single flipped ciphertext byte must
  make unwrap fail its own integrity check, not silently return
  garbage plaintext).

All self-tests pass under both `vanic run`'s default backend and
`--backend=llvm` (what Dhruva OS's own kernel build actually uses).

- `aes_cmac`: all four RFC 4493 section 4 examples (0, 16, 40, 64-byte
  messages), cross-checked against Python's
  `cryptography.hazmat.primitives.cmac` before being hardcoded; plus
  rejected lengths (-1, 257) and a one-bit message change that must change
  the MAC (`aes_cmac_self_test`, and through `core.vani` alone in
  `test/host_core_test.vani`).

## Layout

- `src/core.vani` -- the primitives alone (no self-tests), for
  consumers (like Dhruva OS's own kernel) that want the functions
  without vendoring test code.
- `src/lib.vani` -- `core.vani`'s own content plus `aes128_self_test`/
  `aes_key_wrap_self_test`, this package's actual `entry` point.
- `test/host_test.vani` / `test/host_core_test.vani` -- host-runnable
  validation (`vanic run test/host_test.vani`).
