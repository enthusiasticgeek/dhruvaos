#!/usr/bin/env python3
"""Make a signed SUIT manifest envelope for a DhruvaOS kernel update.

The board pulls updates (`update pull https://...`): it fetches this
envelope, checks it, then fetches the kernel image it names. The envelope
follows draft-ietf-suit-manifest-38 (the CBOR serialization of RFC 9124):

  SUIT_Envelope (tag 107) {
    2: bstr [ bstr SUIT_Digest(sha-256 of the bstr-wrapped manifest),
              bstr COSE_Sign1 (EdDSA, detached payload = that SUIT_Digest) ],
    3: bstr SUIT_Manifest {
         1: 1, 2: <sequence number>,
         3: bstr common { 2: [[h'00']],
                          4: bstr [ 20 {1: vendor-id, 2: class-id,
                                        3: bstr SUIT_Digest(image), 14: size},
                                    1, 15, 2, 15 ] },          (check vendor, class)
         20: bstr install [ 20 {21: uri}, 21, 2, 3, 15 ] } }   (fetch, check image)

The image URL serves the same signed container `kernel_upload_net.py`
sends (DKU1/DKU2: header, Ed25519 and SLH-DSA signatures, kernel image).
image-digest and image-size describe the kernel image inside it: the
board checks them against the container's own header, and the image's
own signatures decide as for any update. The manifest is signed with the
kernel-signing key (Ed25519, the key in the board's `kernelsig` store).

Only Python's standard library and `cryptography` (as kernel_sign.py).

  python3 test/suit_manifest.py --image build/kernel.img --dku-out kernel.dku \\
      --seq 7 --uri https://192.168.1.73:8443/kernel.dku -o kernel.suit
  python3 test/suit_manifest.py --dku kernel.dku --seq 7 --uri ... -o kernel.suit
  python3 test/suit_manifest.py --ids        # the board's vendor/class ids
"""
import argparse
import hashlib
import os
import struct
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kernel_sign  # noqa: E402

# RFC 4122 name-based identifiers, as the draft recommends: the vendor from
# its domain, the class from the vendor and the board. The board's own copy
# is in kernel/board/rpi1/board_ids.vani.
VENDOR_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "github.com/enthusiasticgeek/dhruvaos")
CLASS_ID = uuid.uuid5(VENDOR_ID, "raspberry-pi-1-model-b kernel")

SHA256 = -16
EDDSA = -8


# ---- a small deterministic CBOR encoder (RFC 8949 4.2.1) ---------------------
class Tag:
    def __init__(self, tag, value):
        self.tag, self.value = tag, value


def _head(major, n):
    if n < 24:
        return bytes([major << 5 | n])
    for ai, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([major << 5 | ai]) + n.to_bytes(width, "big")
    raise ValueError("integer too large")


def cbor(v):
    if v is None:
        return b"\xf6"
    if v is True:
        return b"\xf5"
    if v is False:
        return b"\xf4"
    if isinstance(v, int):
        return _head(0, v) if v >= 0 else _head(1, -1 - v)
    if isinstance(v, (bytes, bytearray)):
        return _head(2, len(v)) + bytes(v)
    if isinstance(v, str):
        b = v.encode()
        return _head(3, len(b)) + b
    if isinstance(v, list):
        return _head(4, len(v)) + b"".join(cbor(x) for x in v)
    if isinstance(v, dict):
        items = sorted((cbor(k), cbor(x)) for k, x in v.items())   # keys in bytewise order of their encodings
        return _head(5, len(items)) + b"".join(k + x for k, x in items)
    if isinstance(v, Tag):
        return _head(6, v.tag) + cbor(v.value)
    raise TypeError(type(v))


# ---- the envelope ---------------------------------------------------------------------
def envelope(key, seq, image_digest, image_size, uri, vendor=VENDOR_ID, cls=CLASS_ID, install_extra=None, sign=True):
    params = {1: vendor.bytes, 2: cls.bytes, 3: cbor([SHA256, image_digest]), 14: image_size}
    common = {2: [[b"\x00"]], 4: cbor([20, params, 1, 15, 2, 15])}
    install = [20, {21: uri}, 21, 2, 3, 15] + (install_extra or [])
    manifest = cbor({1: 1, 2: seq, 3: cbor(common), 20: cbor(install)})
    digest = cbor([SHA256, hashlib.sha256(cbor(manifest)).digest()])     # over the bstr-wrapped manifest
    protected = cbor({1: EDDSA})
    tbs = cbor(["Signature1", protected, b"", digest])
    sig = key.sign(tbs) if sign else bytes(64)
    cose = cbor(Tag(18, [protected, {}, None, sig]))
    return cbor(Tag(107, {2: cbor([digest, cose]), 3: manifest}))


def make_dku(image, key, slh_key=None):
    """The signed container `kernel_upload_net.py` sends, as a file to serve:
    DKU1 (Ed25519) or, with an SLH-DSA key, DKU2 (+ the post-quantum
    signature). Flags 0: a pull always activates."""
    msg = kernel_sign.signed_message(image)
    pq = slh_key is not None
    header = (b"DKU2" if pq else b"DKU1") + struct.pack("<II", len(image), 0) + hashlib.sha256(image).digest() + key.sign(msg)
    if pq:
        header += kernel_sign.slh_sign(msg, slh_key)
    return header + image


def dku_image(dku):
    """(image digest, image length) from a DKU1/DKU2 container's header"""
    if dku[:3] != b"DKU" or dku[3:4] not in (b"1", b"2"):
        raise SystemExit("not a DKU1/DKU2 container")
    total = struct.unpack("<I", dku[4:8])[0]
    return dku[12:44], total


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--image", help="the kernel image (its SHA-256 and size go into the manifest)")
    g.add_argument("--dku", help="or the signed container that will be served (its header gives them)")
    g.add_argument("--ids", action="store_true", help="print the vendor and class ids and exit")
    ap.add_argument("--seq", type=int, help="sequence number: larger than every manifest the board installed before")
    ap.add_argument("--uri", help="https URL the board fetches the container from")
    ap.add_argument("--key", default=kernel_sign.DEFAULT_KEY, help="kernel-signing key (Ed25519 PEM)")
    ap.add_argument("--dku-out", help="with --image: also write the signed container to serve at --uri")
    ap.add_argument("--pq", choices=["auto", "yes", "no"], default="auto", help="SLH-DSA in the container (DKU2): auto = when the key exists")
    ap.add_argument("--slh-key", default=kernel_sign.DEFAULT_SLH_KEY)
    ap.add_argument("-o", "--out", help="output file")
    a = ap.parse_args()
    if a.ids:
        print(f"vendor {VENDOR_ID} ({VENDOR_ID.bytes.hex()})\nclass  {CLASS_ID} ({CLASS_ID.bytes.hex()})")
        return 0
    if not (a.image or a.dku) or a.seq is None or not a.uri or not a.out:
        ap.error("--image or --dku, --seq, --uri and -o are needed")
    if not a.uri.startswith("https://"):
        ap.error("the board fetches over HTTPS only")
    if a.dku_out and not a.image:
        ap.error("--dku-out needs --image")
    if a.image:
        img = open(a.image, "rb").read()
        digest, size = hashlib.sha256(img).digest(), len(img)
        if a.dku_out:
            pq = a.pq == "yes" or (a.pq == "auto" and os.path.exists(a.slh_key))
            with open(a.dku_out, "wb") as f:
                f.write(make_dku(img, kernel_sign.load_key(a.key), a.slh_key if pq else None))
            print(f"{a.dku_out}: {'DKU2 (Ed25519 + SLH-DSA)' if pq else 'DKU1 (Ed25519)'} container for {a.image}")
    else:
        digest, size = dku_image(open(a.dku, "rb").read())
    env = envelope(kernel_sign.load_key(a.key), a.seq, digest, size, a.uri)
    with open(a.out, "wb") as f:
        f.write(env)
    print(f"{a.out}: {len(env)} bytes, sequence {a.seq}, image {size} bytes sha256={digest.hex()}, {a.uri}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
