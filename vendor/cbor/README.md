# vani-cbor

A bounded, heap-free [CBOR](https://www.rfc-editor.org/rfc/rfc8949) writer
and pull parser for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler), using
**deterministic encoding** (RFC 8949 section 4.2.1). Written for
[Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos) (CoAP payloads,
compact telemetry), same design as vani-json: no allocation, no recursion,
every loop bounded by the input.

## Add to your project

```toml
[deps]
cbor = { registry = "kosh", version = "^0.1" }
```

## Writing

Each writer takes the output slice and a position and returns the new
position, or -1 if the item does not fit. Errors carry through, so check once
at the end:

```
let out: [u8; 64] = [0 as u8; 64];
let p: i64 = cbor_w_map(mut ref out, 0, 2);
p = cbor_w_text(mut ref out, p, ref key_a);       // keys in bytewise order
p = cbor_w_int(mut ref out, p, 0 - 5);
p = cbor_w_text(mut ref out, p, ref key_b);
p = cbor_w_f64_bits(mut ref out, p, bits);         // shortest exact width
if p < 0 { /* did not fit, or invalid UTF-8 */ }
```

Writers: `cbor_w_uint`, `cbor_w_int`, `cbor_w_bytes`, `cbor_w_text`
(rejects invalid UTF-8), `cbor_w_array`, `cbor_w_map`, `cbor_w_tag`,
`cbor_w_bool`, `cbor_w_null`, `cbor_w_undefined`, `cbor_w_simple`,
`cbor_w_f64_bits` and `cbor_w_head`. For a deterministic map, write keys in
increasing bytewise order of their encodings; `cbor_key_cmp` compares two
encoded keys.

## Parsing

```
let st: [u8; 448] = [0 as u8; 448];               // CBOR_STATE_BYTES
let _ = cbor_init(mut ref st, doc);
let t: i64 = cbor_next(mut ref st, doc);           // CBOR_MAP
t = cbor_next(mut ref st, doc);                    // CBOR_TEXT
if cbor_tok_is(ref st, doc, ref key_a) { ... }
t = cbor_next(mut ref st, doc);                    // CBOR_ARRAY ...
let _ = cbor_skip(mut ref st, doc);                // skip the whole value
```

Token values: `cbor_tok_u64` (integers, counts, tags, simple values),
`cbor_tok_off` / `cbor_tok_len` (strings, as a range of `doc`),
`cbor_tok_head` (0.2.0: where the token's encoding starts, so a string's
whole encoding is `doc[cbor_tok_head .. cbor_tok_off + cbor_tok_len)`), and
`cbor_tok_f64_bits` (floats, widened exactly). `CBOR_END` comes once the
top-level item is complete. `CBOR_ERROR` is sticky, and `cbor_error` gives
the reason.

Rejected input: truncation, reserved additional information, indefinite
lengths and stray breaks, non-shortest integers, lengths or floats,
invalid UTF-8 (overlongs, surrogates, above U+10FFFF), map keys out of
order or duplicated, nesting deeper than 16, element counts larger than
the remaining bytes, two-byte simple values below 32, and trailing bytes.

### Lenient parsing (0.2.0)

Some signed formats are produced by encoders that do not sort map keys or
use the shortest heads (pycose writes COSE header labels in insertion
order). The signature covers the bytes as sent, so the receiver must read
them as they are. After `cbor_init`, call `cbor_set_lenient(mut ref st)`:

- accepted: map keys in any order; integer, length and float heads wider
  than needed (values come out the same);
- still refused: a key equal to the one just before it, indefinite
  lengths, reserved additional information, truncation, invalid UTF-8,
  two-byte simple values below 32, trailing bytes;
- **not detected:** a duplicate key that is not adjacent. Detecting it would
  mean re-scanning the map for every key. A caller that acts on a key
  should refuse a second occurrence itself (vani-cose does for alg, crit,
  content type and kid).

Strict is the default. The writers always produce deterministic output.

## Tests

```
vanic run test/host_test.vani
vanic run test/host_test.vani --backend=c
```

`tools/gen_tests.py` generates the test from RFC 8949 Appendix A (the
deterministic examples): writer output byte for byte, parse-then-re-emit
round trips (including floats, tags, nested maps and arrays), 33
rejection cases, and 12 lenient-mode cases (each is also checked to fail
in strict mode).

## License

Apache-2.0.
