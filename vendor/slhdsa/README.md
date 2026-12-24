# vani-slhdsa

SLH-DSA signature **verification** (NIST FIPS 205), parameter set
**SLH-DSA-SHA2-128s**, pure mode (empty context string), in pure vāṇी.

SLH-DSA (formerly SPHINCS+) is a *stateless* hash-based post-quantum
signature scheme: its security rests only on SHA-256, and unlike LMS/XMSS
the signer keeps no state, so restoring an old signing-key backup can never
cause a catastrophic one-time-key reuse. That makes it a good fit for
firmware/kernel update signatures, where signing happens on a build machine
and the device only verifies.

```vani
// pk: 32 bytes (PK.seed || PK.root), sig: 7856 bytes, scratch: 64 bytes
let ok: i64 = slhdsa_sha2_128s_verify(pk, msg, msg_len, sig, 7856, scratch);   // 1 = valid
```

Signing (on a build machine):

```sh
openssl genpkey -algorithm SLH-DSA-SHA2-128s -out key.pem
openssl pkeyutl -sign -inkey key.pem -rawin -in message.bin -out sig.bin
openssl pkey -in key.pem -pubout -outform DER | tail -c 32 > pk.bin
```

Cost: about 2,200 SHA-256 compressions per verification (the state after
the 64-byte `PK.seed || 0^48` block is computed once and reused).

## Verification

`test/host_test.vani` (`vanic run test/host_test.vani`, also `--backend=c`)
checks two signatures produced by OpenSSL 3.5 -- an independent FIPS 205
implementation -- and that a one-bit change in R, FORS, the hypertree, the
message or either half of the public key, a swapped message/signature pair
and a short signature are all rejected.

## API notes

Buffers are heap pointers (`mut ref i64`) read with `buf_read_byte` /
written with `buf_write_byte`, which the consumer supplies (as in vani-ssh,
vani-tls13). `src/core.vani` holds the verifier alone for consumers that
already include `crypto_hash`.

## Dependencies

- [`crypto_hash`](https://github.com/enthusiasticgeek/vani-crypto-hash) — SHA-256 (vendored at `./vendor/crypto_hash`).

## WCET contract for the accessors (0.1.2)

`src/lib.vani` declares `#[wcet(cycles=40)] extern "C" fn
buf_read_byte/buf_write_byte`; vanic checks a consumer's own definition
against that cost (none of this package's budgets changed).
