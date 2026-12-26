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
