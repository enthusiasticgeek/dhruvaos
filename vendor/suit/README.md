# vani-suit

A parser for SUIT firmware-update envelopes
([draft-ietf-suit-manifest-38](https://datatracker.ietf.org/doc/draft-ietf-suit-manifest/),
the CBOR serialization of the [RFC 9124](https://www.rfc-editor.org/rfc/rfc9124)
information model; in the RFC Editor queue) for the
[vāṇी compiler](https://github.com/enthusiasticgeek/vani-compiler). Bounded
and heap-free, on slices, on
[vani-cbor](https://github.com/enthusiasticgeek/vani-cbor). Written for
[Dhruva OS](https://github.com/enthusiasticgeek/dhruvaos), which pulls kernel
updates described by a signed SUIT manifest.

**Bottom line:** it turns a signed update envelope into the facts an
updater checks and acts on. The crypto stays with you: hash the manifest,
verify the COSE signature (with [vani-cose](https://github.com/enthusiasticgeek/vani-cose)),
compare the image digest.

## What an updater does with it

```
let st: [u8; 2560] = [0 as u8; 2560];                         // SUIT_STATE_BYTES
if suit_parse(mut ref st, env) != SUIT_OK { /* refuse */ }

// 1. the manifest is what the authentication digest says
let mo: u64 = suit_manifest_item_off(ref st);
//    sha256(env[mo .. mo + suit_manifest_item_len]) == env[suit_auth_digest_off .. +32]
//    (and suit_auth_digest_alg(ref st) == SUIT_ALG_SHA256)

// 2. the digest is signed by a key you trust
let co: u64 = suit_cose_off(ref st);
let po: u64 = suit_cose_payload_off(ref st);
//    cose_sign1_parse over env[co .. co + suit_cose_len]; check its alg;
//    cose_sign1_tbs with detached = env[po .. po + suit_cose_payload_len];
//    verify with your key

// 3. it is newer than what runs (rollback protection)
//    suit_sequence_number(ref st) > the stored one

// 4. it is for this device: suit_vendor_id_* / suit_class_id_* equal yours,
//    and suit_checks_vendor / suit_checks_class say the manifest asks you to check

// 5. fetch env[suit_uri_off .. +suit_uri_len], check suit_image_size and
//    the SHA-256 against suit_image_digest_*, install
```

Only after steps 1 and 2 may anything in the manifest be trusted. Every
range is into your envelope buffer: nothing is copied.

Note: the authentication digest covers the **bstr-wrapped** manifest, its
CBOR head included (`suit_manifest_item_*`), not just its content
(`suit_manifest_*`). The draft's examples confirm this.

## Accessors

`suit_ok`, `suit_tagged`, `suit_sequence_number`,
`suit_manifest_item_off/len`, `suit_manifest_off/len`,
`suit_auth_digest_alg/off/len`, `suit_auth_blocks`, `suit_cose_off/len`,
`suit_cose_payload_off/len`, `suit_components`,
`suit_component_id_off/len`, `suit_has_image_digest` /
`suit_image_digest_alg/off/len`, `suit_has_image_size` /
`suit_image_size`, `suit_has_uri` / `suit_uri_off/len`,
`suit_has_vendor_id` / `suit_vendor_id_off/len`, `suit_has_class_id` /
`suit_class_id_off/len`, `suit_has_install`, `suit_install_fetches`,
`suit_checks_image`, `suit_checks_vendor`, `suit_checks_class`,
`suit_invokes`, `suit_has_validate`.

Errors: `SUIT_E_STATE`, `SUIT_E_CBOR`, `SUIT_E_SHAPE`, `SUIT_E_VERSION`,
`SUIT_E_UNSUPPORTED`, `SUIT_E_MISSING`. On any error every flag is
cleared.

## Scope decisions

- **One component.** Manifests for several images (draft Example 5) or
  A/B slot choice with try-each (Example 3) are refused as unsupported.
- **Unsupported means refused, never skipped.** Directives this package
  does not model (try-each, run-sequence, write, copy, swap,
  check-content), a component index other than 0, the load and
  payload-fetch sequences, and severed members (install or payload-fetch
  given as a digest, with the sequence elsewhere) all give
  `SUIT_E_UNSUPPORTED`. An updater that skipped a step the author put in
  the manifest could install something the author never meant. Custom
  (negative) commands are skipped: the draft reserves them for
  vendor-specific extensions.
- **No crypto inside.** The caller hashes and verifies with the key store
  it trusts. vani-suit therefore doesn't depend on vani-cose; the caller
  uses both.
- **Lenient CBOR**, as in vani-cose: SUIT producers need not sort keys.
  Manifest and common keys given twice are refused.
- **Stack:** `suit_parse` needs about 2.5 KB of stack (audited:
  `#[bounded_stack(bytes = 2496)]`) plus the 2560-byte state.

## Tests

```
vanic run test/host_test.vani
vanic run test/host_test.vani --backend=c
```

The valid vectors are the **signed examples of draft-ietf-suit-manifest-38
Appendix B**: Example 0 (secure boot) and Example 1 (download and
install, with a URI). Before writing them, `tools/gen_tests.py` checks
each one independently. The authentication digest must equal SHA-256 of
the bstr-wrapped manifest, and the ES256 signature must verify under the
draft's public key (the `cryptography` package). Expected field values come
from cbor2's decode. 18 mutated envelopes must each be refused with the
right error, and 3 must still parse (a custom command, a text member, an
untagged envelope). A mutation check (two expectations corrupted by hand)
confirmed that the test fails when it should.

## License

Apache-2.0. The example envelopes in tools/suit_vectors.py are from the
IETF draft (see NOTICE).
