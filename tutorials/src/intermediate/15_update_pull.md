# Pulling kernel updates over HTTPS (SUIT)

[Updating the kernel](01_kernel_update.md) *pushes* an image to one board:
you connect to it and send. A fleet works the other way round. You put the
update on a web server once, and each board *pulls* it. `update pull` does
that. The board fetches a small signed description of the update, a
**SUIT manifest**, checks it, and only then fetches the kernel it names.

Bottom line: the board installs only an image that **your kernel-signing
key signed**, from a manifest **your key signed**, that is **newer** than
the last one it installed and **meant for this kind of board**. Everything
travels over TLS 1.3 to a server whose certificate comes from your CA. The
same trial boot as every other update brings the old kernel back if the
new one cannot reach the network.

## What gets checked, in order

1. **The manifest is intact.** Its authentication digest (SHA-256) must
   match.
2. **You signed it.** The digest carries a COSE_Sign1 EdDSA signature, which
   must verify against the board's trusted kernel-signing key (the one
   `kernelsig setkey` stored).
3. **It is for this board.** The manifest must name DhruvaOS's vendor ID
   and this board's class ID, and ask for both to be checked. A manifest
   for another board type is refused before anything is downloaded.
4. **It is new.** Its sequence number must be larger than that of the last
   manifest installed. The same manifest again is "up to date", with no
   download. A replayed older one is refused.
5. **It installs by fetching and checking an image.** The install sequence
   must fetch an `https://` URL and check the image digest.

Then the image. The URL serves the same signed container
`kernel_upload_net.py` sends (header, Ed25519 and optional SLH-DSA
signatures, kernel). Its header must carry the image digest and size the
manifest names. From there on the push path's own code runs: it writes the
inactive slot, checks the image's own signatures, its digest and
anti-rollback version, then commits and activates. A forged manifest
therefore cannot install anything your image key did not sign.

## On the server side

Any HTTPS server works, as long as its certificate is issued by a CA the
board trusts. The test PKI makes one:

```text
$ python3 test/tls_pki.py server updates           # server_updates_cert.pem / _key.pem
$ python3 test/tls_pki.py ca-pubkey                # for `update ca` on the board
```

Make the signed container and the manifest in one step, then put both
files on the server. The sequence number must grow with every release:

```text
$ python3 test/suit_manifest.py --image build/dhruva_real_hw.img --dku-out kernel.dku \
      --seq 12 --uri https://192.168.1.73:8443/kernel.dku -o kernel.suit
kernel.dku: DKU2 (Ed25519 + SLH-DSA) container for build/dhruva_real_hw.img
kernel.suit: 278 bytes, sequence 12, image 2319460 bytes sha256=d7c3e8934a0e985177666bb3fa2d67394f48cec144a6d0b8a1aadd78a8bb8cbe, https://192.168.1.73:8443/kernel.dku
```

The container is signed with the same keys as `kernel_upload_net.py`
uses (Ed25519, plus SLH-DSA when its key exists: a board with a
post-quantum key requires both), and the manifest with the Ed25519 key.

`test/suit_manifest.py --ids` prints the vendor and class IDs it writes;
the board has the same ones built in.

## On the board

Once:

```text
$ update ca <the CA's public key>
```

The server can be an IPv4 address, an `[IPv6]` address or a host name;
names are looked up with the board's DNS servers (`net dns`, or the
ones DHCP gave).

Then, from the console:

```text
$ update pull https://192.168.1.73:8443/kernel.suit
```

or from SSH, for a board without a console. The session ends, the board
pulls, and with `reboot` it restarts into the new kernel once it is
installed:

```text
$ ssh root@board update pull https://192.168.1.73:8443/kernel.suit reboot
```

What the board prints. This is from the QEMU test, whose server is
`10.0.2.2`; the pull itself is the same on the board:

```text
$ update pull https://10.0.2.2:18443/m5.suit
update pull: manifest OK -- signed by the trusted key, sequence 5, image 204833 bytes
update pull: fetching the image into slot B
update pull: OK slot=b activated
update pull: installed and activated (sequence 5) -- `reboot` to run it (trial boot: back to this kernel if the new one cannot reach the network)
$ update pull https://10.0.2.2:18443/m5.suit
update pull: up to date -- the manifest's sequence number 5 is not newer than the last installed (5)
```

A manifest signed with another key, and a correctly signed manifest whose
image was signed with the wrong key:

```text
update pull: REFUSED -- the manifest signature is not from the board's trusted kernel-signing key

update pull: manifest OK -- signed by the trusted key, sequence 6, image 65541 bytes
update pull: fetching the image into slot A
update pull: FAIL signature not valid for the trusted key -- nothing committed
update pull: REFUSED -- the image was not installed (the reason is above) -- the running kernel is unchanged
```

`update status` keeps count:

```text
update: pulls 12, installed 1, up to date 1, refused 10, server unreachable 0; last installed manifest sequence 5
```

## When it says no

Each refusal names its reason, and the running kernel is never touched:

| The board says | Why |
|---|---|
| `the manifest signature is not from the board's trusted kernel-signing key` | signed with another key |
| `the manifest does not match its digest` | changed after signing |
| `the manifest is for another kind of board` / `another vendor` | the class or vendor ID differs |
| `up to date -- the manifest's sequence number N is not newer ...` | already installed (or an old manifest replayed) |
| `the image is not the one the signed manifest names` | the server serves a different file |
| `FAIL signature not valid ...` then `the image was not installed` | the image's own signature fails |
| `SUIT error -5 -- a manifest feature this board does not handle` | several components, severed members, try-each, copy, swap |
| `only https:// URLs` | plain http would let anyone on the path swap the file |
| `TLS: the server's certificate is not from the CA this board trusts` | wrong server, or `update ca` not set |
| `the server answered HTTP 404 (not 200)` | wrong path |
| `... and the name did not resolve` | no DNS answer for the host name (check `net dns`) |
| `TCP connect to ... failed: no answer (a firewall in the way?)` | the server cannot be reached (counted as "server unreachable") |

## The format

The manifest is a SUIT envelope (draft-ietf-suit-manifest-38, the CBOR
serialization of RFC 9124's information model, in the RFC Editor queue),
the IETF's format for IoT firmware manifests (Nordic's nRF Connect SDK
uses it on the nRF54H series):

```text
107({ 2: << [ << [-16, h'<sha-256 of the manifest>'] >>,
              << 18([ << {1: -8} >>, {}, nil, h'<Ed25519 signature>' ]) >> ] >>,
      3: << { 1: 1, 2: <sequence>,
              3: << { 2: [[h'00']],
                      4: << [ 20, {1: <vendor id>, 2: <class id>,
                                   3: << [-16, h'<image sha-256>'] >>, 14: <image size>},
                              1, 15, 2, 15 ] >> } >>,
              20: << [ 20, {21: "https://.../kernel.dku"}, 21, 2, 3, 15 ] >> } >> })
```

(`<< >>` is a byte string holding CBOR; `-16` is SHA-256, `-8` EdDSA;
commands 1 and 2 check the vendor and class, 20 sets parameters, 21
fetches, 3 checks the image.)

The board parses it with two kosh packages written for this,
[vani-suit](https://github.com/enthusiasticgeek/vani-suit) and
[vani-cose](https://github.com/enthusiasticgeek/vani-cose), on vani-cbor.
vani-suit is tested against the signed examples in the draft itself, and
vani-cose against messages made by pycose. `test/suit_manifest.py` is
checked against cbor2 and pycose.

## Tests

- `test/qemu_update_pull_test.py` (20 checks) runs HTTPS servers on the
  PC. It checks a good manifest over IPv4 (slot B) and then over IPv6
  (slot A), then by host name (a DNS responder on the test's own network
  segment answers `updates.test`), the same manifest again (up to date,
  no download), and thirteen refusals, each leaving the running slot
  unchanged.
- `test/qemu_kernel_update_ssh_test.py` step 2b checks the real kernel
  pulled over `ssh ... update pull ... reboot`: the board reboots by
  itself, the pulled kernel boots on trial, reaches the network and
  confirms.

## Limits

- An interrupted image download starts again from the beginning (the push
  path can resume; HTTP Range is not used yet).
- No periodic polling yet: run `update pull` from a script or over SSH.
- The manifest is signed with Ed25519 only. The image itself can carry the
  post-quantum SLH-DSA signature too, and that check is what decides the
  install.
- One component (the kernel); stage0 updates stay on `stage0 ota`.
