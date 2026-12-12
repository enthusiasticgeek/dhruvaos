# p256

NIST P-256 (secp256r1) elliptic-curve Diffie-Hellman, pure vāṇी,
hardware-agnostic, heap-free, constant time in secret data.

Written for Bluetooth LE Secure Connections pairing in
[Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos) (the Bluetooth
specification fixes that key exchange to P-256), as a generic package so any
vani program needing P-256 ECDH can share one implementation.

## API

All byte strings are 32 bytes, big-endian (SEC 1).

```
struct P256Result { ok: i64, x: [u8; 32], y: [u8; 32] }

fn p256_public_key(priv_key: ref [u8; 32]) -> P256Result          // priv * G
fn p256_ecdh(priv_key: ref [u8; 32], peer_x: ref [u8; 32],
             peer_y: ref [u8; 32]) -> P256Result                 // x = shared secret
fn p256_point_valid(x: ref [u8; 32], y: ref [u8; 32]) -> bool     // < p and on the curve
fn p256_scalar_valid(k: ref [u8; 32]) -> bool                     // 1 <= k < n
fn p256_self_test() -> i64                                        // 0 = PASS (lib.vani only)
```

`ok` is 0 for an invalid private scalar, an invalid peer point, or a result
at infinity. `p256_ecdh` **always** validates the peer point first: using an
off-curve point leaks the private key (the Bluetooth "invalid curve" attack,
CVE-2018-5383).

## How

- Field elements: `[u32; 8]` little-endian limbs in Montgomery form.
  Multiplication is word-level Montgomery (CIOS) with `u64` intermediates and
  fixed loop counts; addition/subtraction reduce with masks, not branches.
- Points: projective (X:Y:Z) with the complete addition formulas for a = -3
  (Renes, Costello, Batina 2016, Algorithm 4). One formula covers every pair
  of inputs, doubling and the point at infinity included, so the scalar
  multiplication -- a Montgomery ladder with masked swaps -- has no
  data-dependent branches. Doubling uses the same formula (P + P).
- Inversion: Fermat (a^(p-2)); the exponent is public.

## Correctness

The operation sequence (formulas, ladder) was prototyped in Python and checked
against affine arithmetic and Python `cryptography` (random scalars, ECDH both
ways) before being written in vani. `p256_self_test` (run by
`test/host_test.vani` on the default and LLVM backends) checks:

- RFC 5903 section 8.1 P-256 ECDH: both public keys, the shared secret from
  both sides;
- the Bluetooth Core v5.3 Vol 3 Part H 2.3.5.6.1 Secure Connections sample:
  the debug public key and the DHKey;
- 1 * G = G;
- rejections: an off-curve peer point (direct and through `p256_ecdh`), a
  coordinate equal to p, scalars 0 and n.

A deliberately corrupted expected value makes the test fail (checked).

## Scope decisions

- **ECDH only.** No ECDSA (signing needs a nonce source and hashing; nothing
  using this package needs it yet).
- **No point compression.** Uncompressed (x, y) only, as BLE and most
  protocols send.
- **Constant time** for the private scalar and field values; the validity
  checks on public inputs return early (they are public).
- **Speed is secondary.** Doubling reuses the complete addition formula
  (about 12 field multiplications instead of 8); one ECDH is ~512 additions.
- **Cryptographic caveat.** There are unconfirmed reports (December 2026) of
  weaknesses in P-256, and quantum attacks on all 256-bit curves keep getting
  cheaper. Use P-256 where a protocol requires it (BLE Secure Connections);
  prefer hybrid post-quantum key exchange where you have the choice.

## Layout

- `src/core.vani` -- the primitives (no self-test), for consumers that only
  want the functions.
- `src/lib.vani` -- `core.vani` plus `p256_self_test`.
- `test/host_test.vani` -- `vanic run test/host_test.vani`.
