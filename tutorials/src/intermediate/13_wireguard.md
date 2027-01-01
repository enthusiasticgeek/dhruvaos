# WireGuard: reach the board from anywhere

The board can dial a WireGuard server (a VPS, your home router, a PC) and
keep an encrypted tunnel to it. The tunnel sits under the board's services,
so they need no change to use it, even when the board sits behind NAT on
someone else's network: the board opens the tunnel outward and keeps it
alive. Tested through the tunnel so far: ping both ways and syslog; SSH,
kernel updates and MQTT take the same path but have not been run through it
yet.

WireGuard is small and fixed: one handshake (Noise IK: Curve25519,
ChaCha20-Poly1305, BLAKE2s), keys that change every two minutes, every
packet authenticated, nothing negotiable to get wrong.

## On the server

A Linux server with the standard tools (`wg`, `wg-quick`):

```text
# /etc/wireguard/wg0.conf on the server
[Interface]
Address    = 10.66.0.1/24
ListenPort = 51820
PrivateKey = <the server's private key: wg genkey>

[Peer]
# the board
PublicKey  = <the board's public key: `wg pubkey` on the board>
AllowedIPs = 10.66.0.2/32
```

Open UDP port 51820 on the server's firewall. If the server is behind a
router, forward UDP 51820 to it.

## On the board

```text
$ wg genkey
wg: new key; public key DfyAFhzMNPvPZIgn/RNmsx16tbaFH7ldLZ1+7HlMTQg=
$ wg address 10.66.0.2/24
$ wg peer k+mio/d3v/E8Xosddu1U6f5oS3ZgCsWBu73DQUuiMkc= 203.0.113.5:51820 10.66.0.0/24 25
$ wg up
```

- `wg genkey` makes the board's key pair. The private key is stored
  **encrypted with the device key** and never shown; a board without a
  device key refuses to store it (`a device key is needed for secrets`).
  Give the printed public key to the server.
- `wg address`: the board's address inside the tunnel.
- `wg peer <server public key> <server address:port> <allowed net>
  [keepalive]`: the server, which tunnel addresses may be reached through
  it, and a keepalive in seconds. Behind NAT use 25: without traffic, NAT
  boxes forget the mapping after a minute or two and the server could no
  longer reach the board. An IPv6 server is `[2001:db8::5]:51820`.
  (Before 2027-01-01 the board sent to an IPv6 server but never took its
  replies, so no handshake completed over IPv6. Fixed, and now tested.)
- `wg up` connects, and the setting is kept: after a reboot the tunnel
  comes back by itself.

```text
$ wg
wg: up, public key DfyAFhzMNPvPZIgn/RNmsx16tbaFH7ldLZ1+7HlMTQg=
  address 10.66.0.2/24
  peer k+mio/d3v/E8Xosddu1U6f5oS3ZgCsWBu73DQUuiMkc=
    endpoint 10.0.2.2:51830, allowed 10.66.0.0/24, keepalive every 5 s
    handshake 21 s ago, handshakes 1 (initiations 1), sent 13, received 3, dropped 2
```

(That is from the QEMU test, whose peer is at `10.0.2.2:51830`.)

From the server, the board is now `10.66.0.2`:

```text
server$ ping 10.66.0.2
server$ ssh root@10.66.0.2
```

and the board reaches the server as `10.66.0.1` (`ping 10.66.0.1`,
`syslog 10.66.0.1`, an MQTT broker on the server, ...).

## A preshared key (optional)

WireGuard can mix a 32-byte secret shared by both ends into every
handshake, on top of the key pairs. Use it if you want a second, symmetric
layer, for instance against a future quantum computer breaking
Curve25519. Make one on the server and give the same key to both ends:

```text
server$ wg genpsk
server$ # and in wg0.conf, under [Peer]:  PresharedKey = <that key>
$ wg psk <that key>
wg: preshared key set
```

Like the private key, it is stored encrypted with the device key and
never shown; `wg` only says `preshared key`. `wg psk off` removes it. If
only one end has it, no handshake completes (the QEMU test checks both
cases).

## Post-quantum: a new preshared key every two minutes (`wg pq`)

A fixed preshared key has two drawbacks:
- it must reach the board somehow, typically typed over the serial cable;
- if it ever leaks, everything recorded with it can be decrypted.

`wg pq` removes both. Every two minutes the board and the server agree a
**fresh** preshared key with ML-KEM-768, the post-quantum key exchange
standardised as FIPS 203 and already used by the board's SSH and TLS. The
key goes into WireGuard, and a new handshake uses it at once. An attacker
now has to break both X25519 and ML-KEM.

**Nothing secret travels.** Each side has an ML-KEM key pair, and only the
public halves are exchanged, once, with `scp`. scp rides on SSH, which is
post-quantum too. A board reachable only over Wi-Fi can therefore be set
up completely.

**The server side** is `test/wgpq_peer.py`, in this repository. It needs
Python with `cryptography` and OpenSSL 3.5 or later (for ML-KEM).

### 1. Check the implementation

```text
$ wg pq selftest
wg pq selftest (known answers from test/wgpq_peer.py, OpenSSL 3.5 ML-KEM):
  ok    static key pair from a seed (FIPS 203 KeyGen(d, z) = OpenSSL's)
  ok    the responder's static key pair
  ok    message 1 (ephemeral key, encapsulation to the responder, MAC)
  ok    message 2 (two encapsulations, the responder's tag)
  ok    message 2 accepted: the responder held its private key
  ok    message 3 (the initiator's tag)
  ok    message 4 (the acknowledgement)
  ok    both sides derive the same preshared key
  ok    message 2 with one bit changed is refused
wg pq selftest: PASS
```

### 2. Make the keys and swap the public halves

On the board:

```text
$ wg pq key
wg pq key: /wgpq.pub (1184 bytes, fetch it with scp), fingerprint DE4E 0D9F 8E97 CD3C C395 CB94 6EFB 11CA
```

This stores the board's key seed encrypted with the device key, so a device
key must exist.

On the server:
1. Make the server's key.
2. Fetch the board's public key, then send the server's to the board.
3. Check both fingerprints.

```text
server$ python3 test/wgpq_peer.py genkey ~/wgpq
~/wgpq/wgpq.seed (secret, 0600) and ~/wgpq/wgpq.pub
server$ scp -O root@<board>:/wgpq.pub board.pub
server$ scp -O ~/wgpq/wgpq.pub root@<board>:/pc.pub
server$ python3 test/wgpq_peer.py fingerprint board.pub
de4e 0d9f 8e97 cd3c c395 cb94 6efb 11ca
server$ python3 test/wgpq_peer.py fingerprint ~/wgpq/wgpq.pub
f8ee 29fa fbf7 799e 4d7a 4310 e878 348b
```

The board's fingerprint must match what `wg pq key` printed.

Back on the board, name the WireGuard peer slot (`wg` lists them) and the
server's UDP port:

```text
$ wg pq peer 0 /pc.pub 51845
wg pq peer: slot 0, UDP 51845, fingerprint F8EE 29FA FBF7 799E 4D7A 4310 E878 348B
  (compare it with the PC's: python3 test/wgpq_peer.py fingerprint wgpq.pub)
```

Both fingerprints match: each side holds the other's real key. The board
keeps the server's key in `/config/wgpq_peer.pub`, with its hash in the
config store. If that file is changed later, `wg pq on` refuses it.

### 3. Run it

On the server, as root, pointed at the Linux WireGuard interface and the
board's WireGuard public key:

```text
server$ sudo python3 test/wgpq_peer.py serve --seed ~/wgpq/wgpq.seed --peer board.pub \
          --port 51845 --wg-if wg0 --wg-peer <board's WireGuard public key>
```

It sets each new key with `wg set`, passing the key through a pipe, so it
never touches disk or appears in a command line. Open UDP 51845 on the
server's firewall.

On the board:

```text
$ wg pq on
wg pq: on, peer slot 0, UDP 51845, every 120 s
  exchanges 0, given up 0, refused datagrams 0
  WireGuard with this peer: held down until the first exchange completes
$ wg up
```

**While `wg pq` is on, no WireGuard handshake with that peer starts or is
answered before the first post-quantum key exists.** The tunnel is
post-quantum from its first packet, or it is not up. Seconds later:

```text
$ wg pq
wg pq: on, peer slot 0, UDP 51845, every 120 s
  this board DE4E 0D9F 8E97 CD3C C395 CB94 6EFB 11CA
  peer       F8EE 29FA FBF7 799E 4D7A 4310 E878 348B
  exchanges 1, given up 0, refused datagrams 0, last new key 16 s ago (285 ms of ML-KEM here)
  WireGuard with this peer: post-quantum preshared key installed
$ ping 10.66.0.1
PING 10.66.0.1
reply from 10.66.0.1 seq=1
```

The server prints `wgpq: new preshared key agreed with <board> (exchange
1)`. These transcripts come from QEMU, as `test/qemu_wgpq_test.py` runs
it.

**Other commands:**
- `wg pq interval <30-3600>` changes how often a new key is agreed.
- `wg pq now` agrees one at once.
- `wg pq off` stops it.

The setting, the keys and the interval survive a reboot. After a reboot
the first exchange brings the tunnel back.

### How it works

Four UDP messages. The board starts each exchange, as it starts WireGuard
handshakes:

| # | From | Carries |
|---|---|---|
| 1 | board | an ephemeral ML-KEM public key, an encapsulation to the server's static key, a MAC |
| 2 | server | an encapsulation to the ephemeral key, one to the board's static key, a tag proving it could decapsulate 1 |
| 3 | board | a tag proving it could decapsulate both |
| 4 | server | an acknowledgement: the server has installed the key |

- **Authentication:** only the holder of each static private key can
  decapsulate what was sent to it, so each side proves who it is.
- **Forward secrecy:** the ephemeral key makes old keys safe even if both
  static keys leak later.
- **Keys:** the preshared key comes from all three shared secrets, through
  WireGuard's own hash and key derivation (BLAKE2s).
- **Fragments:** messages 1 and 2 are about 2.3 KB, so they travel as two
  datagrams each (IP fragments are often dropped by home routers).
- **Retries:** the board repeats an unanswered message every second, up to
  8 times. The server answers a repeat with the same reply.

This is the structure of Rosenpass (static-static plus ephemeral key
encapsulation, the responder confirming first), with ML-KEM in all three
places. It is not Rosenpass's wire format, because Rosenpass needs Classic
McEliece, whose 524 KB public keys are too large for a Pi 1. It has not
been formally verified.

## Several peers, and the board as server

The board keeps up to four peers. Each has its own keys, counters, replay
window and allowed ranges; a packet goes to the peer whose allowed range
matches its destination most precisely (the longest prefix), as in Linux
WireGuard.

The board is also a responder: a peer can dial in. Give it the board's
UDP port (`wg listen`, default 51820, kept across reboots) and configure
that peer without an endpoint (`-`); its address is learned from its first
authenticated handshake:

```text
$ wg listen 51830
$ wg peer <laptop public key> - 10.77.0.0/24
$ wg
wg: up, public key ..., listening on UDP 51830
  address 10.66.0.2/16
  peer Kf/EZAkCZ/0z+nd5VxVr6EoCwiJGLI50MQxYbfhtBmQ=
    endpoint 10.0.2.2:51840, allowed 10.66.0.0/24, keepalive every 5 s
    handshake 42 s ago, handshakes 1 (initiations 1, answered 0), sent 10, received 1, dropped 0
  peer mXNK/8mc4Fp2cfkiPA53pjT5NN5OI/AQ9FVnuPL+fHU=
    endpoint learned 10.0.2.2:51842, allowed 10.77.0.0/24
    handshake 41 s ago (answered), handshakes 1 (initiations 0, answered 1), sent 1, received 4, dropped 1
```

(That is the QEMU test: the first peer is a server the board dials, the
second dialled in.) An answered session carries no data from the board
until the peer's first data message confirmed it (the protocol's rule).
A replayed initiation is ignored: each peer's last handshake timestamp
must grow. An initiation from a key that is not configured is dropped
and counted ("messages for no peer").

- `wg peer <key> <endpoint | -> <net>/<p>[,<net>/<p>...] [keepalive]` adds
  a peer or changes the one with that key (up to 4 ranges per peer).
- `wg peer remove <key>` removes it.
- `wg psk <key> <peer key>` sets a preshared key for one peer; without
  the peer key, the first peer.

## Under load: cookies

A WireGuard responder that receives more handshakes than it can afford
answers with a *cookie reply* instead. The initiator decrypts it
(XChaCha20-Poly1305), and its next initiation carries a second MAC made
with the cookie. That proves the initiator really is at its source
address before the responder does any expensive work. The board does both
sides:

- as initiator, it follows a server's cookie reply;
- as responder, it sends cookie replies when it is under load. That is
  more than 8 initiations a second with `wg cookie auto`, the default.
  `wg cookie on` makes every initiation need one (for tests), and
  `wg cookie off` never does.

```text
$ wg cookie on
wg cookie: on (every initiation needs a cookie round); sent 0, received 0
```

## How it works on the board

The tunnel sits in the network stack like the IPv6 translator does:

- **Out:** a packet to an address in the peer's allowed range (here
  `10.66.0.0/24`) is not sent on the wire. Its source becomes the tunnel
  address, it is sealed with the current key and a fresh counter, and it
  goes to the server as one UDP datagram.
- **In:** a datagram to UDP 51820 is authenticated first, then checked
  against a 1024-packet replay window, then its inner source must lie in
  the peer's allowed range (WireGuard's *cryptokey routing*: a key may
  speak only for its own addresses). Only then is it delivered, and the
  normal inbound firewall decides like for any other packet.
- **Timers:** a new handshake every 2 minutes, retried every 5 s; keys
  older than 3 minutes are never used; the keepalive.
- **Roaming:** when an authenticated message comes from a new address or
  port (the server moved, or a NAT remapped it), the board sends there
  from then on, and `wg` shows `roamed N time(s), now at ...`. A forged
  message changes nothing, because it never authenticates.
- **Pings through the tunnel** are answered like pings on the wire.
- **Rekeying loses nothing:** like WireGuard everywhere, the board keeps
  up to three sessions per peer. A session it answered waits as *next*
  (sending stays on the current one) until the peer's first message on it.
  The session it replaced stays readable as *previous* for packets still in
  flight. Both sides rekeying at once (crossing handshakes) works too. `wg`
  says "a new answered session waits for its first message" or "previous
  session still received" while that is the case.

`wg selftest` checks the handshake and data steps against fixed vectors
made by an independent implementation (Python, with its key derivation
confirmed by the real `wg pubkey`):

```text
$ wg selftest
wg selftest: all passed (WireGuard handshake and data vectors from an independent implementation)
```

The QEMU test (`test/qemu_wg_test.py`, 29 checks) runs the board against
that independent peer: handshake, ping through the tunnel, an unchanged
service (syslog) through the tunnel, keepalives, a replayed, a forged and
an outside-the-range packet each dropped and counted, the preshared key
(a mismatch fails, a match works), roaming (the peer moves to a new
port, and a forged packet from a third port does not move the
endpoint), and the tunnel back after a reboot, preshared key included.

## Limits

- Up to 4 peers. IPv4 inside the tunnel (the server may be reached over
  IPv4 or IPv6).
- MTU 1420: TCP's maximum segment is clamped to 1380 in both directions.
- The handshake carries a timestamp the server must see grow. The board
  has no battery clock: after a reboot it uses NTP time once it has it;
  before that, a server that saw a later timestamp ignores the handshake
  until the clock is set (a few seconds after the network comes up).
- Tested against an independent implementation in QEMU (handshakes in
  both roles, cookies both ways, the data path, full-size packets, a rekey
  with packets still in flight). On the real board against Linux's
  WireGuard (wireguard-go, interface MTU 1420):
  - handshakes in both directions and ping both ways;
  - 200 KB over TCP into `tcpsink` with its SHA-256 matching (45 KB/s);
  - SSH from the PC to `root@10.99.0.2` through the tunnel (post-quantum
    key exchange, login).

  Two bugs were found that way and fixed. WireGuard pads packets to 16
  bytes, but never past the MTU, so a full-size packet is not a multiple of
  16, and the board refused every one. And the board kept a single session
  per peer, where WireGuard keeps three.
