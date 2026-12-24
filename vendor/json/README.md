# vani-json

A bounded, heap-free JSON ([RFC 8259](https://www.rfc-editor.org/rfc/rfc8259))
pull parser and writer, plus NDJSON line framing, for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler). Written
for [Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos): MQTT payloads,
Home Assistant discovery, trace export, SBOMs.

## Add to your project

```toml
# vani.toml
[deps]
json = { registry = "kosh", version = "^0.1" }
```

The package declares two byte accessors your program supplies (the same
contract as vani-ssh and vani-tls13):

```
#[stack_cost(bytes=64)] #[wcet(cycles=40)]
extern "C" fn buf_read_byte(buf: mut ref i64, offset: u32) -> u32;
#[stack_cost(bytes=64)] #[wcet(cycles=40)]
extern "C" fn buf_write_byte(buf: mut ref i64, offset: u32, value: u32) -> u32;
```

Supply them as `#[inline] #[no_mangle]` vani functions (see
`test/host_test.vani`); vanic checks your definitions against the declared
40 cycles and 64 bytes of stack.

## Parsing: a pull parser

`json_next` returns one token at a time; nothing is built in memory:

```
let _ = json_init(st, 0, 0);                 // st: JSON_STATE_BYTES (96) caller bytes
let t: i64 = json_next(st, doc, n);          // JSON_OBJ_BEGIN
t = json_next(st, doc, n);                   // JSON_KEY
if json_tok_is(st, doc, "temp") {
  t = json_next(st, doc, n);                 // JSON_NUMBER
  if json_num_fits(st, doc) { let v: i64 = json_num_i64(st, doc); }
}
```

| Token | Meaning | Text (`json_tok_start` / `json_tok_len`) |
|---|---|---|
| `JSON_OBJ_BEGIN` / `JSON_OBJ_END` | `{` / `}` | the bracket |
| `JSON_ARR_BEGIN` / `JSON_ARR_END` | `[` / `]` | the bracket |
| `JSON_KEY`, `JSON_STRING` | a key, a string value | between the quotes, escapes raw |
| `JSON_NUMBER` | a number | its text |
| `JSON_TRUE` / `JSON_FALSE` / `JSON_NULL` | literals | the word |
| `JSON_END` | the document is complete | |
| `JSON_ERR_*` (< 0) | an error, **sticky** | `json_err_pos` gives the offset |

Helpers: `json_skip` (skip a value you don't need, nested or not),
`json_str_decode` (escapes resolved, `\u` as UTF-8, into your buffer),
`json_num_is_int` / `json_num_fits` / `json_num_i64` (integers with an
overflow check; a number with a fraction or exponent is left as text),
`json_tok_is` (compare a key or string with a literal), `json_validate`
(check a whole document).

Errors: `JSON_ERR_SYNTAX`, `JSON_ERR_DEPTH`, `JSON_ERR_UTF8`,
`JSON_ERR_TRUNCATED` (the document ended inside a value),
`JSON_ERR_TOO_LONG`, `JSON_ERR_TRAILING` (something after the top-level
value).

## Writing

```
let _ = json_w_init(w, cap);                 // w: JSON_WSTATE_BYTES (96) caller bytes
let _ = json_w_obj_begin(w, out);
let _ = json_w_key(w, out, "temp");
let _ = json_w_i64(w, out, 21);
let _ = json_w_key(w, out, "unit");
let _ = json_w_str(w, out, "C");
let _ = json_w_obj_end(w, out);              // {"temp":21,"unit":"C"}
if json_w_ok(w) { /* json_w_len(w) bytes in out */ }
```

Commas, colons and string escaping are handled by the writer. Running out
of room, or calls in the wrong order (a key outside an object, closing
what is not open), set a sticky error: check `json_w_ok` once at the end.
**Streaming** (0.1.1): after taking `out[0 .. json_w_len(w))` (into a
file or socket), `json_w_drain(w)` starts filling `out` from 0 again while
nesting and commas carry on, so a document of any size goes out through a
small buffer. Check `json_w_len` before each call: one call can add up to
6 x 4096 bytes (a maximal escaped string).

`json_w_str_buf` / `json_w_key_buf` write bytes from a buffer and refuse
invalid UTF-8; `json_w_raw_str` writes pre-encoded JSON (e.g. `2.5`).

## NDJSON

One JSON value per line. Writing: `json_w_newline` after each top-level
value. Reading: `ndjson_line_end(doc, n, p)` finds the end of the line
starting at `p`; parse it with `json_init(st, p, ..)` and
`json_next(st, doc, end)`; `ndjson_blank` tells a blank line.

## Scope decisions

- **Strict.** RFC 8259 numbers (no leading zeros, `+`, `.5`, `NaN`,
  `Infinity`); no raw control characters in strings; only the defined
  escapes; UTF-8 validated per RFC 3629 (no overlong forms, no encoded
  surrogates, nothing above U+10FFFF); `\u` surrogates must pair correctly
  (the I-JSON rule, RFC 7493); nothing but whitespace after the value.
- **No recursion, no heap.** Nesting is an explicit stack in the state
  buffer; the document, state and output are caller buffers.
- **Limits:** depth 64 (or less, the caller chooses); a token, or a run of
  whitespace, at most 4096 bytes (`JSON_MAX_TOKEN`). These constants are
  what make every call statically bounded.
- **Not checked: duplicate keys.** RFC 8259 leaves their meaning open; a
  consumer that cares compares keys itself.
- **No floating point.** Integers are converted with an overflow check; any
  other number is returned as its text.
- **`json_tok_is` compares raw text**: a key written with escapes does not
  match its unescaped form (decode it first with `json_str_decode`).

## Real-time bounds

Every function carries `#[wcet]` and `#[bounded_stack]` (`vanic
audit-safety src/lib.vani`: full coverage). The worst cases follow from the
4096-byte token limit, e.g. `json_next` 18.2M cycles (a maximal token plus
maximal whitespace) and 713 bytes of stack; small calls are cheap
(`json_w_i64` ~24k cycles, `json_w_obj_begin` ~3k). With smaller documents
the real cost is proportional to the bytes read.

## Tests

- `vanic run test/host_test.vani`: valid and invalid documents (each error
  kind), UTF-8 edge cases, depth and token limits, every token type,
  integer edges (i64 min/max, overflow), string decoding, the writer
  (exact output, misuse, overflow, streaming through a 16-byte buffer), NDJSON, and a deterministic mutation
  fuzz loop (3000 documents: the parser always terminates and every token
  span lies inside the document).
- `python3 test/diff_test.py [count] [seed]`: differential test against
  Python's `json`, made strict to the same rules (12,000 generated and
  mutated documents across seeds 1-3, 0 disagreements).

## Changes

- 0.1.1: `json_w_drain` (streaming output).
- 0.1.0: first release.

## License

Apache-2.0. See `LICENSE` and `NOTICE`.
