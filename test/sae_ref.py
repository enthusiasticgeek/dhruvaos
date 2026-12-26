#!/usr/bin/env python3
"""WPA3-SAE (IEEE 802.11-2020 12.4) on group 19 (P-256), hunting-and-pecking,
written from the standard as a reference for the board's implementation
(wifi/sae.vani). Checked at import against IEEE 802.11-2020 Annex J.10 (the
vectors hostapd's sae_tests uses): the commit message (so the PWE), KCK, PMK, PMKID.
Also a Station class for driving the board's access point through SAE."""
import hashlib
import hmac
import struct

P = 2**256 - 2**224 + 2**192 + 2**96 - 1
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B


def ec_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    (x1, y1), (x2, y2) = p1, p2
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    lam = ((3 * x1 * x1 - 3) * pow(2 * y1, -1, P) if p1 == p2 else (y2 - y1) * pow(x2 - x1, -1, P)) % P
    x3 = (lam * lam - x1 - x2) % P
    return (x3, (lam * (x1 - x3) - y1) % P)


def ec_mul(k, pt):
    r = None
    while k:
        if k & 1:
            r = ec_add(r, pt)
        pt = ec_add(pt, pt)
        k >>= 1
    return r


def kdf(key, label, context, bits):
    """KDF-Hash-Length (12.7.1.7.2) with SHA-256: HMAC(key, i || label || context || L), i and L 16-bit LE"""
    out = b""
    i = 1
    while len(out) * 8 < bits:
        out += hmac.new(key, struct.pack("<H", i) + label + context + struct.pack("<H", bits), hashlib.sha256).digest()
        i += 1
    return out[:bits // 8]


def pwe_hnp(mac1, mac2, password, k=40):
    """12.4.4.2.2: the password element by hunting and pecking (all k rounds run)"""
    a, b = max(mac1, mac2), min(mac1, mac2)
    found = None
    for counter in range(1, k + 1):
        seed = hmac.new(a + b, password + bytes([counter]), hashlib.sha256).digest()
        x = int.from_bytes(kdf(seed, b"SAE Hunting and Pecking", P.to_bytes(32, "big"), 256), "big")
        if x >= P:
            continue
        rhs = (x ** 3 - 3 * x + B) % P
        if pow(rhs, (P - 1) // 2, P) != 1:
            continue
        if found is None:
            y = pow(rhs, (P + 1) // 4, P)
            if (y & 1) != (seed[-1] & 1):
                y = P - y
            found = (x, y)
    return found


def i32(v):
    return v.to_bytes(32, "big")


def commit(pwe, rand, mask):
    scalar = (rand + mask) % N
    e = ec_mul(mask, pwe)
    element = (e[0], (P - e[1]) % P)
    return scalar, element


def commit_msg(scalar, element, group=19):
    return struct.pack("<H", group) + i32(scalar) + i32(element[0]) + i32(element[1])


def derive(pwe, rand, own_scalar, peer_scalar, peer_element):
    """-> (KCK, PMK, PMKID) (12.4.5.4)"""
    K = ec_mul(rand, ec_add(ec_mul(peer_scalar, pwe), peer_element))
    keyseed = hmac.new(b"\0" * 32, i32(K[0]), hashlib.sha256).digest()
    ctx = (own_scalar + peer_scalar) % N
    kp = kdf(keyseed, b"SAE KCK and PMK", i32(ctx), 512)
    return kp[:32], kp[32:], i32(ctx)[:16]


def confirm(kck, send_confirm, scalar, element, peer_scalar, peer_element):
    return hmac.new(kck, struct.pack("<H", send_confirm) + i32(scalar) + i32(element[0]) + i32(element[1])
                    + i32(peer_scalar) + i32(peer_element[0]) + i32(peer_element[1]), hashlib.sha256).digest()


def parse_commit(body):
    g = struct.unpack("<H", body[:2])[0]
    s = int.from_bytes(body[2:34], "big")
    e = (int.from_bytes(body[34:66], "big"), int.from_bytes(body[66:98], "big"))
    return g, s, e


# ---- IEEE 802.11-2020 Annex J.10 ------------------------------------------------
_A1 = bytes.fromhex("4d3f2fffe387")
_A2 = bytes.fromhex("a5d8aa958e3c")
_PW = b"mekmitasdigoat"
_RAND = int("992465fd3daa3c60aa6565b7f62a2a7f2e12dd12f198faf4fbed89d7ff1ace94", 16)
_MASK = int("9507a90f777a044d6a0830b91ea3d5dd70bece44e1acffb86983b5e1bf9fb322", 16)
_LOCAL_COMMIT = bytes.fromhex(
    "13002e2c0f0db52440ad146d967114ce005ce1eab0aa2c2e5c2871b774f6c2575c65d5ad9e00829707aa36ba8b859738"
    "fc961d08243505f47c035376d7ac4bc8d7b95083bf43827d0fc31ed778dd3671fd21a46d1091d64b6f9a1e1272621325dbe1")
_PEER_COMMIT = bytes.fromhex(
    "1300591b96f3397fb945100848e7b550543b6720d88337ee93fc49fd6df7e08b5223e71b9bb048d3873f20556953a96c"
    "91536fd8ee6ca9b4a68a148b056a909be03e83ae208f60f8ef5537858074db06687032399862999b511e0a1552a5fea317c2")
_KCK = bytes.fromhex("1e733f6d9bd53256287304338831b09a39406d121017073a5c30db36f36cb81a")
_PMK = bytes.fromhex("4e4dfab1a2dd8ac1a91790f953faaa452ae5c6873ab75b63605ba663f8a7fe59")
_PMKID = bytes.fromhex("8747a600eea3f9f22475df58ca1e5498")
# (hostapd's pwe_19_x/y is the H2E PWE from PT for other addresses, not this one)
_PWE_H2E = (int("c93049b9e64000f848201649e999f2b5c22dea69b5632c9df4d633b8aa1f6c1e", 16),
        int("73634e94b53d82e7383a8d258199d9dc1a5ee8269d060382ccbf33e614ff59a0", 16))


def _self_test():
    pwe = pwe_hnp(_A1, _A2, _PW)          # checked through the commit message (its element is -mask * PWE)
    s, e = commit(pwe, _RAND, _MASK)
    assert commit_msg(s, e) == _LOCAL_COMMIT, "J.10 commit"
    _, ps, pe = parse_commit(_PEER_COMMIT)
    kck, pmk, pmkid = derive(pwe, _RAND, s, ps, pe)
    assert (kck, pmk, pmkid) == (_KCK, _PMK, _PMKID), "J.10 KCK/PMK/PMKID"


_self_test()

if __name__ == "__main__":
    print("sae_ref: IEEE 802.11-2020 J.10 commit (PWE), KCK, PMK, PMKID: OK")
