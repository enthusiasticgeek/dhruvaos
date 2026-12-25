# vani-blake2s

[BLAKE2s](https://www.rfc-editor.org/rfc/rfc7693) for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler): one-shot
and streaming hashing (1 to 32 byte digests, optional key up to 32 bytes),
HMAC-BLAKE2s-256, and the WireGuard key-derivation function. Pure vani,
no heap, no extern code. Written for WireGuard in
[Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos).

All buffers are slices, so one function serves every size and every access
is bounds-checked against the real length.

## Add to your project

```toml
[deps]
blake2s = { registry = "kosh", version = "^0.1" }
```

## Use

```
let out: [u8; 32] = [0 as u8; 32];
let none: [u8; 1] = [0 as u8; 1];
let _ = blake2s(mut ref out, slice(ref none, 0, 0), ref msg);   // unkeyed BLAKE2s-256

// streaming: a 112-byte state buffer (BLAKE2S_STATE_BYTES)
let st: [u8; 112] = [0 as u8; 112];
let _ = blake2s_init(mut ref st, 32, ref key);    // key may be empty
let _ = blake2s_update(mut ref st, slice(ref buf, 0, n));
let _ = blake2s_final(mut ref st, mut ref out);

let _ = hmac_blake2s(mut ref out, ref key, ref data);
// WireGuard KDF_n, n = 1..3 (outputs 32 bytes each)
let _ = wg_kdf(2, mut ref c, mut ref k, mut ref unused, ref chaining_key, ref input);
```

| Function | Returns |
|---|---|
| `blake2s_init(st, outlen, key)` | 0, or -1 for outlen outside 1..32, a key over 32 bytes, or a state under 112 bytes |
| `blake2s_update(st, data)` | 0 |
| `blake2s_final(st, out)` | outlen, or -1 if `out` is shorter than outlen |
| `blake2s(out, key, data)` | `len(out)` (1..32), or -1 |
| `hmac_blake2s(out, key, data)` | 32, or -1 if `out` is under 32 bytes |
| `wg_kdf(n, o1, o2, o3, key, input)` | 0, or -1 for n outside 1..3 or a short output |

## Tests

```
vanic run test/host_test.vani
vanic run test/host_test.vani --backend=c
```

The vectors are RFC 7693 Appendix B (`"abc"`) and Appendix E (the
self-test grand hash over digest lengths 16/20/28/32 and input lengths
0..1024, keyed and unkeyed), the BLAKE2 reference keyed KAT, uneven
streaming splits, parameter rejection, and HMAC / WireGuard KDF values from
Python's `hashlib` and `hmac` (`tools/vectors.py` regenerates them).

## License

Apache-2.0.
