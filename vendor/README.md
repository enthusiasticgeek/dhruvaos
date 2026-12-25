# vendor/ -- kosh packages, kept identical to their published repos

Each `vendor/<name>/` is a copy of the kosh package repo
`~/source/vani-<name>` (published to the kosh registry from there):
`src/*.vani` plus its top-level files (vani.toml, README, LICENSE,
NOTICE). The only mechanical difference: a package's own nested
dependency copies (`use "../vendor/<dep>/src/..."`) point at the sibling
`vendor/<dep>/` here (`use "../../<dep>/src/..."`), so each dependency
exists once.

**Never edit files here.** A fix goes into the package repo first (its
tests, `vanic audit-safety`, a version bump, `vanic publish`), then:

```sh
python3 tools/vendor_sync.py --check   # drift report, exit 1 if any
python3 tools/vendor_sync.py           # copy every package back
python3 tools/vendor_sync.py ssh       # just one
```

and the kernel build + QEMU suite. The kernel includes `src/core.vani`
for the crypto/protocol packages whose `lib.vani` would bring
colliding self-test names or extern declarations (aes, chacha20_poly1305,
crypto_hash, csprng, curve25519, ieee80211, p256, slhdsa, ssh, tls13) and
`src/lib.vani` for gpio, galois, netstack, http, mqtt, json, blake2s, cbor. `core.vani` of ssh,
tls13 and slhdsa leaves `buf_read_byte`/`buf_write_byte` undeclared; the
kernel declares them.

History: until 2026-12-12 these were hand-edited copies that drifted
both ways (kernel-side WiFi fixes never reached vani-ieee80211, package
attributes never reached the kernel, ssh's user-name fix lived only
here). That day every package was reconciled, the fixes were merged into
the repos and published, and this tool replaced hand copying.
