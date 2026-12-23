# MQTT: publish and subscribe with a broker

The board talks MQTT v3.1.1 to any broker (Mosquitto, EMQX, HiveMQ, a
cloud service): publish readings, subscribe to commands. There are three ways
to connect:

| Mode | Port | What is protected |
|---|---|---|
| `plain` | 1883 | nothing -- use it only on a network you control |
| `tls` | 8883 | encrypted (TLS 1.3); the board checks the broker's certificate |
| `mtls` | 8883 | the same, and the broker checks the board's certificate: only your boards get in |

With `tls` and `mtls` the key exchange is **X25519MLKEM768**, a hybrid of
classic X25519 and the post-quantum ML-KEM-768 (FIPS 203). A recording of
the traffic cannot be decrypted later even by a quantum computer, as long as
either half holds. Brokers with OpenSSL 3.5 or newer choose it by themselves;
older ones fall back to X25519.

This chapter goes step by step: a broker on your PC, plain MQTT, then the
certificates, TLS, mutual TLS, and how to confirm that the post-quantum key
exchange was really used.

## 1. A broker on your PC

```sh
pc$ sudo apt install mosquitto mosquitto-clients openssl
pc$ sudo systemctl disable --now mosquitto     # we run our own instance, not the system service
pc$ openssl version                            # 3.5 or newer for post-quantum TLS
```

## 2. Plain MQTT (a first test)

`~/mqtt/plain.conf`:

```text
listener 1883 0.0.0.0
allow_anonymous true
```

```sh
pc$ mosquitto -c ~/mqtt/plain.conf -v
pc$ mosquitto_sub -h localhost -t 'garden/#' -v          # a second terminal
```

On the board (192.168.1.242 is the PC in these examples):

```text
$ mqtt pub 192.168.1.242 plain garden/temp 21.5
mqtt: published 4 bytes, acknowledged by the broker (QoS 1)
```

The subscriber prints `garden/temp 21.5`. And the other way round:

```text
$ mqtt sub 192.168.1.242 plain garden/cmd 60
mqtt: subscribed, waiting for messages
```

```sh
pc$ mosquitto_pub -h localhost -t garden/cmd -m water-on
```

```text
mqtt: garden/cmd water-on
mqtt: 1 message(s) received
```

`mqtt sub` listens for the given number of seconds (default 30). The client
ID the broker sees is the board's name (`hostname`).

## 3. Certificates: who trusts whom

Everything uses one small certificate authority (CA) of your own, made by
`test/tls_pki.py` on your PC. It is the same CA that secures kernel
updates, so if you set up network updates you already have it.

| Item | Made by | Used for |
|---|---|---|
| CA key + certificate (`ca_key.pem`, `ca_cert.pem`) | `tls_pki.py init` | signs everything below; **the key never leaves the PC** |
| broker key + certificate | `tls_pki.py server <address>` | the broker proves it is your broker |
| board key | `tlsd keygen` **on the board** | the board's identity; its private key never leaves the board |
| board certificate | `tls_pki.py board <board-pubkey>` | the board proves it is one of yours (mTLS, kernel updates) |
| client key + certificate (`client_*.pem`) | `tls_pki.py init` | PC-side tools (mosquitto_sub/pub) in mTLS |

All files live in `~/.config/dhruva/tls` (mode 0700; keys 0600). All keys
are Ed25519.

**Step 3a -- the CA (once):**

```sh
pc$ python3 test/tls_pki.py init
initialized /home/you/.config/dhruva/tls
```

(If it says *already initialized*, you have a CA: keep using it.)

**Step 3b -- the broker's certificate**, named after the address clients use
to reach it (here the PC's IP address; a host name works too):

```sh
pc$ python3 test/tls_pki.py server 192.168.1.242
/home/you/.config/dhruva/tls/server_192.168.1.242_cert.pem
/home/you/.config/dhruva/tls/server_192.168.1.242_key.pem
```

The name goes into the certificate (as a subject alternative name), so PC
tools can check they reached the right broker. The board checks the CA
signature; it does not need the name.

**Step 3c -- the board's key and certificate** (skip if the board already
does network kernel updates: it has them). On the board:

```text
$ tlsd keygen
tlsd pubkey 3f1c...e09a
```

On the PC, with that key:

```sh
pc$ python3 test/tls_pki.py board 3f1c...e09a
# board certificate: 272 bytes -> /home/you/.config/dhruva/tls/board_cert.der
tlsd certbegin
tlsd certchunk 3082010c3081bfa0...
...
tlsd certend
```

Paste those lines into the board's shell (or send them over SSH). The last
one must answer `ok, certificate saved (272 bytes)`. Right after a boot the
file system may still be scanning; if `certend` says so, wait a few seconds
and paste them again.

**Step 3d -- tell the board which CA to trust:**

```sh
pc$ python3 test/tls_pki.py ca-pubkey
9b2f...41c7
```

```text
$ mqtt ca 9b2f...41c7
mqtt ca: trusted CA key set (servers must present a certificate it signed)
```

From now on the board accepts a broker only if its certificate was signed by
this CA.

## 4. TLS and mutual TLS on the broker

`~/mqtt/secure.conf` -- one broker, two secure ports (replace `/home/you`):

```text
per_listener_settings true

# TLS: the broker proves itself; anyone may connect
listener 8883 0.0.0.0
allow_anonymous true
certfile /home/you/.config/dhruva/tls/server_192.168.1.242_cert.pem
keyfile  /home/you/.config/dhruva/tls/server_192.168.1.242_key.pem
tls_version tlsv1.3

# mutual TLS: clients must present a certificate signed by your CA
listener 8884 0.0.0.0
allow_anonymous true
cafile   /home/you/.config/dhruva/tls/ca_cert.pem
certfile /home/you/.config/dhruva/tls/server_192.168.1.242_cert.pem
keyfile  /home/you/.config/dhruva/tls/server_192.168.1.242_key.pem
require_certificate true
tls_version tlsv1.3
```

```sh
pc$ mosquitto -c ~/mqtt/secure.conf -v
```

## 5. Test from the PC first

Before involving the board, check the broker with the PC's own tools
(connect to the address the certificate names):

```sh
pc$ T=~/.config/dhruva/tls
pc$ mosquitto_sub -h 192.168.1.242 -p 8883 --cafile $T/ca_cert.pem -t 'garden/#' -v
pc$ mosquitto_sub -h 192.168.1.242 -p 8884 --cafile $T/ca_cert.pem \
        --cert $T/client_cert.pem --key $T/client_key.pem -t 'garden/#' -v
```

Without a client certificate, port 8884 must refuse you:

```sh
pc$ mosquitto_sub -h 192.168.1.242 -p 8884 --cafile $T/ca_cert.pem -t x
Error: The connection was lost.        # good: mutual TLS is enforced
```

If the PC tools say *certificate verify failed* / *hostname mismatch*, you
connected to a name other than the one in the certificate: use that address,
or issue a certificate for the one you use.

**Is it post-quantum?** Ask OpenSSL which key exchange the broker agrees to:

```sh
pc$ echo | openssl s_client -connect 192.168.1.242:8883 -tls1_3 -groups X25519MLKEM768 \
        -CAfile $T/ca_cert.pem 2>/dev/null | grep -E 'Negotiated TLS1.3 group|Verify return'
Negotiated TLS1.3 group: X25519MLKEM768
Verify return code: 0 (ok)
```

If OpenSSL says `no shared group` or the line is missing, the broker's
OpenSSL is older than 3.5: TLS still works, with X25519 only.

## 6. The board over TLS and mutual TLS

Keep a subscriber running (step 5), then on the board:

```text
$ mqtt pub 192.168.1.242:8883 tls garden/temp 21.5
mqtt: TLS 1.3 up (X25519MLKEM768 post-quantum hybrid, CHACHA20_POLY1305, broker certificate checked) in 3100 ms
mqtt: published 4 bytes, acknowledged by the broker (QoS 1)

$ mqtt pub 192.168.1.242:8884 mtls garden/temp 21.6
mqtt: TLS 1.3 up (X25519MLKEM768 post-quantum hybrid, CHACHA20_POLY1305, broker certificate checked, board certificate sent) in 3200 ms
mqtt: published 4 bytes, acknowledged by the broker (QoS 1)
```

The first line tells you everything that was negotiated: **X25519MLKEM768**
means the post-quantum hybrid was used (`x25519` would mean the broker does
not support it). The broker log (`-v`) shows the board connecting under its
host name.

Receiving works the same way:

```text
$ mqtt sub 192.168.1.242:8884 mtls garden/cmd 60
```

```sh
pc$ mosquitto_pub -h 192.168.1.242 -p 8884 --cafile $T/ca_cert.pem \
        --cert $T/client_cert.pem --key $T/client_key.pem -t garden/cmd -m water-on -q 1
```

## 7. Check that the protection really protects

A security setup is only tested when you have seen it refuse. Two quick
checks:

**A broker with a certificate from another CA** -- the board must refuse it
before sending anything:

```sh
pc$ python3 test/tls_pki.py init --dir /tmp/otherca
pc$ python3 test/tls_pki.py server rogue --dir /tmp/otherca
# start a broker on port 8885 with /tmp/otherca/server_rogue_{cert,key}.pem
```

```text
$ mqtt pub 192.168.1.242:8885 tls garden/temp 1
tls: the server's certificate is NOT signed by the trusted CA -- refused
```

**The mTLS port without the board's certificate** -- use `tls` against the
mTLS port; the broker must refuse the board:

```text
$ mqtt pub 192.168.1.242:8884 tls garden/temp 1
```

No `published` line may appear.

The automated version of all of this (plain, TLS, mTLS, post-quantum, both
refusals, subscribe in both directions) is `test/qemu_mqtt_test.py`; it
runs against a real Mosquitto with a throwaway CA.

## 8. Quality of service: QoS 0, 1 and 2, every message accounted for

MQTT offers three delivery guarantees. The board does all three, and it
never reports a message as delivered unless the protocol proved it.

| QoS | Handshake | Guarantee | Board reports |
|---|---|---|---|
| 0 | PUBLISH | at most once -- no acknowledgement exists | "sent (QoS 0: ... no acknowledgement exists by design)" |
| 1 | PUBLISH -> PUBACK | at least once -- may arrive twice | "acknowledged by the broker (QoS 1)" only after the PUBACK with *this* packet id |
| 2 | PUBLISH -> PUBREC -> PUBREL -> PUBCOMP | exactly once | "delivered exactly once: PUBREC, PUBREL, PUBCOMP (QoS 2)" only after the PUBCOMP |

Pick the QoS word after the mode (default `q1`):

```text
$ mqtt pub 192.168.1.73 plain q2 sensors/door open
mqtt: published 4 bytes, delivered exactly once: PUBREC, PUBREL, PUBCOMP (QoS 2)
$ mqtt sub 192.168.1.73 plain q2 sensors/# 60
mqtt: subscribed (granted QoS 2), waiting for messages
mqtt: sensors/door open
...
mqtt: 5 message(s) received (q0 0, q1 0, q2 5; duplicates suppressed 0; QoS 2 awaiting PUBREL 0)
```

A message is delivered at the **lower** of the publisher's and the
subscriber's QoS: publish at q2 to a q0 subscription and it arrives at q0.
The SUBACK says what the broker granted ("lower than asked" if less).

**When an acknowledgement does not come** (broker overloaded, network
dropped) within 10 s per step, the board says so and the command fails:

```text
mqtt: no PUBACK from the broker -- the message is UNCONFIRMED (QoS 1)
mqtt: the QoS 2 handshake did not complete (no PUBREC or PUBCOMP) -- the message is UNCONFIRMED
```

"Unconfirmed" means exactly that: the broker may or may not have it. Your
script should retry or alert, never assume.

**Receiving QoS 2 exactly once.** A broker that does not get the board's
PUBREC sends the PUBLISH again (with the DUP flag). The board remembers the
packet id of every QoS 2 message until the broker's PUBREL releases it, so
a repeat is acknowledged again but not delivered twice ("duplicates
suppressed"). It holds up to 32 such ids -- more than Mosquitto's default
of 20 messages in flight; a broker that leaves more than 32 unreleased is
misbehaving and the board closes the connection.

### Counting everything: `mqtt burst` and `mqtt stats`

`mqtt burst` publishes numbered messages (`seq=1/20` ... `seq=20/20`) on one
connection and reports how many were confirmed:

```text
$ mqtt burst 192.168.1.73 plain q2 test/burst 20
mqtt: burst QoS 2: 20 of 20 sent, 20 confirmed (PUBCOMP), 0 unconfirmed, in 412 ms
```

On the PC, count what arrived -- each sequence number exactly once:

```sh
mosquitto_sub -h 127.0.0.1 -t test/burst -q 2 -C 20 | sort -t= -k2 -n | uniq -c
```

`mqtt stats` keeps the totals since boot, so nothing goes missing silently:

```text
$ mqtt stats
mqtt stats (since boot):
  published: q0 20 sent (no acknowledgement by design) | q1 21 sent, 21 PUBACK | q2 21 sent, 21 PUBREC, 21 PUBCOMP | unconfirmed 0
  received:  q0 5 | q1 3 (DUP flag 0) | q2 10 (duplicates suppressed 0, PUBREL answered 10) | malformed 0
```

What to check: every q1 `sent` has its `PUBACK`, every q2 `sent` its
`PUBREC` and `PUBCOMP`; `unconfirmed` and `malformed` are 0 on a healthy
network. Two tests hold the board to this: `test/qemu_mqtt_test.py`
(Mosquitto: bursts at each QoS, every sequence number exactly once) and
`test/qemu_mqtt_qos_test.py` (a scripted broker that retransmits, repeats
PUBREL, reuses ids, withholds acknowledgements and sends malformed packets,
checking every byte the board sends back).

## Limits and caveats

- **Key exchange:** X25519MLKEM768 preferred, X25519 as the fallback. Cipher:
  TLS_CHACHA20_POLY1305_SHA256 (OpenSSL's default list includes it).
- **Certificates:** Ed25519 keys, signed directly by your CA (no
  intermediate CAs). The board does not check names or dates: it trusts
  exactly what your private CA signed. Keep `ca_key.pem` safe -- whoever has
  it can make a broker your boards trust.
- **Changing the CA:** run `mqtt ca <new key>` on every board, and issue the
  boards new certificates (step 3c) for mTLS.
- **QoS 0, 1 and 2** for publish and subscribe (section 8); messages up to
  400 bytes; one topic filter per subscription (`+` and `#` work, the broker
  expands them). Clean session only: nothing in flight survives a
  reconnect, so an unconfirmed message must be sent again by you.
- **It takes the network for its run**, like a kernel upload. So `mqtt` runs
  from the console or `/config/startup`, not inside an SSH session.
- **The handshake takes about 3 seconds** on a Pi 1 (the post-quantum key
  generation and the signatures); publishing on an open connection is fast.
  Connect for a burst of messages rather than one connection per reading.
- `plain` sends everything, the topic and the message, readable by anyone on
  the network.
- **A misbehaving broker can't crash the board.** A packet that doesn't add
  up (a topic or packet id running past the packet's end, a bad length
  field, QoS 3) is dropped without an ack, and the board closes the
  connection, as MQTT 3.1.1 section 4.8 requires:
  `mqtt: malformed packet from the broker -- connection closed (MQTT 4.8)`.
  If you see it with a real broker, something in the path is corrupting
  traffic: try `tls`, which detects that. `test/qemu_clientfuzz_test.py`
  points a deliberately hostile broker and TLS server at the client on every
  suite run.
