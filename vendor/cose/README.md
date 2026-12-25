# vani-cose

COSE_Sign1 ([RFC 9052](https://www.rfc-editor.org/rfc/rfc9052)) for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler): parse a
signed message, get the bytes its signature covers, verify with the
primitive you trust. Bounded and heap-free, on slices, on
[vani-cbor](https://github.com/enthusiasticgeek/vani-cbor). Written for
[Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos) (signed update
manifests: SUIT, RFC 9019/9124), useful anywhere COSE is: CWT tokens,
OSCORE, EDHOC, signed sensor data.

**Bottom line:** it does the CBOR side of COSE_Sign1 and nothing else. You
bring the signature check.

## Verify a message

```
use "src/lib.vani";

let st: [u8; 960] = [0 as u8; 960];                  // COSE_S1_STATE_BYTES
if cose_sign1_parse(mut ref st, msg) != COSE_OK { /* not a COSE_Sign1 */ }
if cose_s1_alg(ref st) != COSE_ALG_EDDSA { /* not the algorithm you expect */ }
let tbs: [u8; 512] = [0 as u8; 512];
let n: i64 = cose_sign1_tbs(mut ref tbs, 0, ref st, msg, detached, aad);   // detached: empty slice if attached
let so: u64 = cose_s1_sig_off(ref st);
let sig: ref [u8] = slice(msg, so, so + cose_s1_sig_len(ref st));
// now: your_ed25519_verify(public_key, slice(ref tbs, 0, n), sig)
```

**Check the algorithm before verifying.** A verifier that takes `alg` from
the message and picks the primitive to match can be steered to a weaker
one. Decide which algorithm the key is for, and refuse anything else.

Accessors after a successful parse: `cose_s1_alg`, `cose_s1_tagged`,
`cose_s1_detached`, `cose_s1_has_kid` / `cose_s1_kid_off` /
`cose_s1_kid_len`, `cose_s1_has_content_type` / `cose_s1_content_type`,
`cose_s1_protected_off/len`, `cose_s1_payload_off/len`,
`cose_s1_sig_off/len`. Every range is into your `msg`: nothing is copied.

## Make a message

```
let ph: [u8; 8] = [0 as u8; 8];
let pn: i64 = cose_protected_alg(mut ref ph, 0, COSE_ALG_EDDSA);           // {1: -8}
let tn: i64 = cose_sign1_tbs_parts(mut ref tbs, 0, slice(ref ph, 0, pn), aad, payload);
// sig = your_ed25519_sign(secret, slice(ref tbs, 0, tn))
let mn: i64 = cose_sign1_encode(mut ref out, 0, true, slice(ref ph, 0, pn), kid, payload, false, ref sig);
```

## Errors

`COSE_E_STATE` (state buffer too small), `COSE_E_CBOR` (not well-formed
CBOR, trailing bytes), `COSE_E_SHAPE` (not a 4-element COSE_Sign1, wrong
tag), `COSE_E_HEADER` (alg not an integer, kid not bytes, a label given
twice), `COSE_E_CRIT` (the message lists critical headers), `COSE_E_SPACE`
(output too small), `COSE_E_PAYLOAD` (detached payload missing, or given
for an attached message), `COSE_E_NOT_PARSED`.

## Scope decisions

- **No crypto inside.** The algorithm is named, the to-be-signed bytes
  built, the signature located; verifying is the caller's (Ed25519 from
  vani-curve25519, P-256 from vani-p256, a secure element, ...). That
  keeps this package free of crypto dependencies and usable with any key
  store.
- **COSE_Sign1 only.** Not COSE_Sign (several signers), COSE_Mac0 or
  COSE_Encrypt0. They share this package's parsing approach and can come
  when a user needs them.
- **Critical headers refused.** A message with `crit` (label 2) lists
  headers the receiver must understand; this package understands none
  beyond alg, content type and kid, so it refuses rather than guesses.
- **Lenient CBOR.** Producers need not sort header labels (pycose does
  not); the signature covers the bytes as sent. vani-cbor's lenient mode
  does not catch duplicate keys that are far apart, so this package
  refuses a second alg, crit, content type or kid itself. Indefinite
  lengths are refused.
- **Text labels** are accepted and skipped; text alg values (private use)
  are refused.

## Tests

```
vanic run test/host_test.vani
vanic run test/host_test.vani --backend=c
```

`tools/gen_tests.py` builds the vectors with **pycose** (an independent
COSE implementation): an attached EdDSA message with a kid, a detached
one (as SUIT uses), and an untagged ES256 one with external AAD and
unsorted protected labels. The expected Sig_structures are encoded
independently with cbor2 and confirmed by verifying pycose's signatures
over them with the `cryptography` package. The encoder must reproduce
pycose's message byte for byte. 14 malformed messages must each be
refused with the right error.

## License

Apache-2.0.
