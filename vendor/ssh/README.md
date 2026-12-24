# ssh

SSH-2.0 transport + userauth + connection protocol, pure vāṇी,
hardware-agnostic. Built for [Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos)'s
Pi 1 kernel (real, passwordless remote-debugging access), matching the
same "extract the pure protocol logic into a shared kosh package"
discipline as `vani-tls13`.

## Scope

Fixed algorithm set, no negotiation among alternatives — this targets
one specific, modern, secure configuration rather than general-purpose
SSH server compatibility:

- KEX: `curve25519-sha256`
- Host key: `ssh-ed25519`
- Cipher (both directions): `chacha20-poly1305@openssh.com` — AEAD, so
  no separate MAC algorithm
- Userauth: `publickey` only (no passwords)

## Verification methodology

Every wire-format detail (exchange hash construction, key derivation,
`chacha20-poly1305@openssh.com` packet framing including its two
*different* padding-alignment rules for the unencrypted vs. AEAD
phases) was verified against a **real, unmodified OpenSSH 10.0
client**, not just RFC/spec text. A from-scratch Python reference
implementation was built first specifically to nail down exact byte
layout — 3 real protocol bugs were found and fixed against the real
client this way (a missing outer string-wrap on the host-key blob in
the exchange hash, and the two padding-formula differences above).
Once the Python reference completed a full real handshake +
passwordless publickey auth + `exec` channel against real `ssh`, this
package's own vani functions were cross-verified against that proven
reference using generated test vectors (see this repo's own commit
history for the exact vectors and native-LLVM-link probe technique
used, since `vanic run`'s JIT can't resolve this package's
unimplemented `extern "C"` heap-pointer symbols standalone).

## Dependencies

Vendored at `./vendor/<name>`, direct relative `use`, not `vani.toml`
`[deps]` — see `vani-tls13`'s own README for why (BUG-234).

- [`crypto_hash`](https://github.com/enthusiasticgeek/vani-crypto-hash) — SHA-256 for the exchange hash and key derivation.
- [`curve25519`](https://github.com/enthusiasticgeek/vani-curve25519) — X25519 KEX, Ed25519 host-key sign/verify.
- [`chacha20_poly1305`](https://github.com/enthusiasticgeek/vani-chacha20-poly1305) — `chacha20_block_legacy` (Bernstein's original 64-bit-nonce/64-bit-counter construction, added specifically for this package — SSH does NOT use the RFC 8439 variant `chacha20_block` implements) + the existing `Poly1305Ctx` streaming MAC.

## API (core crypto layer — DONE)

```
// Wire-format helpers
fn ssh_write_u8/u32(buf: mut ref i64, off: i64, v: u32) -> i64
fn ssh_read_u32(buf: mut ref i64, off: i64) -> u32
fn ssh_copy(dst: mut ref i64, dst_off: i64, src: mut ref i64, src_off: i64, n: i64) -> i64
fn ssh_write_string_heap(buf: mut ref i64, off: i64, src: mut ref i64, n: i64) -> i64
fn ssh_write_mpint_heap(buf: mut ref i64, off: i64, src: mut ref i64, src_off: i64, n: i64) -> i64

// Exchange hash (RFC 8731 / OpenSSH kexgen.c) + RFC 4253 7.2 key derivation
fn ssh_kex_hash(vc, vc_len, vs, vs_len, ic, ic_len, is_, is_len, ks, ks_len, qc32, qs32, k_shared32, out32) -> i64
fn ssh_derive_key(k_shared32: mut ref i64, h32: mut ref i64, letter: u32, session_id32: mut ref i64, out: mut ref i64, need_bytes: i64) -> i64

// chacha20-poly1305@openssh.com packet cipher
fn ssh_poly1305_key(main_key32: ref [u8; 32], seqnr: u32) -> [u8; 32]
fn ssh_chacha_length_xor(header_key32: ref [u8; 32], seqnr: u32, data: mut ref i64, off: i64) -> i64
fn ssh_chacha_payload_xor(main_key32: ref [u8; 32], seqnr: u32, data: mut ref i64, off: i64, span_len: i64) -> i64
fn ssh_poly1305_tag(poly_key32: ref [u8; 32], data: mut ref i64, span_len: i64) -> [u8; 16]
```

Message builders and parsers for the transport, userauth (publickey)
and connection layers are in `src/core.vani` (DhruvaOS's sshd uses them
against real OpenSSH clients).

## Parsing peer data (0.2.0)

Every parser of bytes that came from the peer takes the number of
valid bytes and returns `ok: 0` (or -1) instead of reading past them;
the lengths inside SSH messages are the peer's, and the heap-pointer
accessors have no bounds of their own:

```vani
fn ssh_parse_userauth_pubkey_request(payload, payload_len) -> SshUserauthPubkeyRequest   // .ok
fn ssh_parse_channel_open(payload, payload_len) -> SshChannelOpen                         // .ok
fn ssh_parse_channel_request(payload, payload_len) -> SshChannelRequest                   // .ok
fn ssh_parse_channel_data(payload, payload_len) -> SshChannelData                         // .ok
fn ssh_parse_channel_open_confirmation(payload, payload_len) -> SshChannelOpenConfirmation // .ok
fn ssh_parse_ecdh_reply(payload, payload_len) -> SshEcdhReply                             // .ok, Q_S must be 32 bytes
fn ssh_parse_ed25519_blob(blob, blob_len, value_len) -> SshEd25519Blob                    // .ok: "ssh-ed25519", value_len bytes
fn ssh_extract_raw_payload(buf, buf_len, out_payload, out_cap) -> i64                     // -1: bad length/padding, too big
fn ssh_decrypt_enc_packet(mk, hk, seqnr, buf, total_len, out_payload, out_cap) -> i64     // -1: bad MAC/length/padding, too big
fn ssh_build_userauth_signed_data(sid32, payload, end_off, out, out_cap) -> i64           // -1: does not fit
```

A field the parser accepted still has the PEER's length: copy it into a
fixed buffer only after checking it against that buffer's size.
`test/host_parse_test.vani` (`vanic run test/host_parse_test.vani`)
feeds each parser a well-formed message and hostile variants of it
(truncated, lengths past the payload, wrong blob algorithm or value
length, bad padding, output too small).

## Layout

- `src/core.vani` -- everything, WITHOUT `extern "C"` declarations of
  `buf_read_byte`/`buf_write_byte`: the consumer supplies or declares
  them (DhruvaOS vendors this file unchanged).
- `src/lib.vani` -- `core.vani` plus those two declarations, using the
  vendored packages' `lib.vani`; the package entry.

**WCET contract for the accessors (0.2.2).** `src/lib.vani` declares
`#[wcet(cycles=40)] extern "C" fn buf_read_byte/buf_write_byte`: every
`#[wcet]` budget in the package is computed with that cost, and vanic
checks a consumer's own definition against it. A consumer written in vani
supplies them as `#[no_mangle]` functions next to `lib.vani` (vanic
>= 2026-12-23 accepts an extern declaration plus a matching `#[no_mangle]`
definition). Before 0.2.2 an extern cost nothing in the estimate, so the
per-byte parsers' budgets were too low (up to 2x).

## Changelog

- **0.2.2 (2026-12-23)** -- the accessors carry a declared WCET cost
  (`#[wcet(cycles=40)] extern`); 65 budgets re-baselined with it (the
  per-byte readers, e.g. `ssh_read_u32` 94 -> 190 cycles: an extern used
  to cost nothing). `test/host_test.vani` supplies the accessors and links.

- **0.2.0 (2026-12-12)** -- peer-data parsers bounds-checked (API change:
  length/capacity parameters, `ok` fields); `ssh_parse_ed25519_blob`
  checks the algorithm name and value length; packet unwrapping enforces
  RFC 4253 padding and the output capacity; the userauth request exposes
  the user name (`user_off`/`user_len`) so a server can check the key
  against that user's authorized keys; `core.vani` no longer declares the
  buffer helpers.
- **0.1.0** -- initial release.
