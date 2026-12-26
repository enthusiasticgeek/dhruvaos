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

- One peer, IPv4 inside the tunnel (the server may be reached over IPv4
  or IPv6).
- No cookie replies: a server under load that answers with a cookie is
  not followed yet.
- MTU 1420: TCP's maximum segment is clamped to 1380 in both directions.
- The handshake carries a timestamp the server must see grow. The board
  has no battery clock: after a reboot it uses NTP time once it has it;
  before that, a server that saw a later timestamp ignores the handshake
  until the clock is set (a few seconds after the network comes up).
- Tested against an independent implementation in QEMU; not yet against
  the Linux kernel's WireGuard on the real board.
