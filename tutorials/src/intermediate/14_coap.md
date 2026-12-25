# CoAP: the board's sensors over REST-on-UDP

CoAP (RFC 7252) is HTTP's small cousin for constrained devices: `GET` a
resource and get its representation, in one UDP datagram each way. Zephyr,
RIOT and Contiki speak it, as do libcoap, aiocoap, Node-RED and Home
Assistant integrations. MQTT pushes values to a broker; CoAP lets any
client ask the board directly, with no broker in between.

## Turn it on

```text
$ coap on
coap: serving on UDP 5683 (and the All-CoAP-Nodes group 224.0.1.187), read-only
  requests 0, duplicates answered from the cache 0, multicast 0, malformed 0, resets 0
```

The setting is kept across reboots; `coap off` stops it and closes the port.
`coap` alone shows the counters.

## What the board serves

| Resource | Content | Example |
|---|---|---|
| `/.well-known/core` | the resource list (CoRE Link Format, RFC 6690) | `</sensors/temp>;rt="temperature-c";...` |
| `/sensors/temp` | SoC temperature, degrees C (text) | `42.236` |
| `/sys/uptime` | seconds since boot (text) | `126` |
| `/sys/info` | name and OS (text) | `DhruvaOS on dhruvaos (Raspberry Pi 1 Model B)` |
| `/sys/status` | all of it as one CBOR map (Content-Format 60) | `{"os": "DhruvaOS", "host": "dhruvaos", "temp_mc": 42236, "uptime_s": 133}` |

Every resource is **read-only**. Plain CoAP has no authentication, so a
writable resource (a GPIO pin, a setting) would be a remote control for
anyone on the network. `POST`, `PUT` and `DELETE` get `4.05 Method Not
Allowed`. Writes will come with OSCORE or DTLS.

## From a PC

With [aiocoap](https://aiocoap.readthedocs.io/) (`pip install aiocoap`),
this is the real board answering:

```text
$ aiocoap-client coap://192.168.1.239/.well-known/core
</sensors/temp>;rt="temperature-c";if="sensor";ct=0,</sys/uptime>;ct=0,</sys/info>;ct=0
$ aiocoap-client coap://192.168.1.239/sensors/temp
42.236
```

The same requests from a short Python script (aiocoap's API), including
the error answers:

```text
GET /.well-known/core -> 2.05 Content  </sensors/temp>;rt="temperature-c";if="sensor";ct=0,</sys/uptime>;ct=0,</sys/info>;ct=0
GET /sensors/temp -> 2.05 Content  42.236
GET /sys/uptime -> 2.05 Content  126
GET /sys/info -> 2.05 Content  DhruvaOS on dhruvaos (Raspberry Pi 1 Model B)
GET /no/such -> 4.04 Not Found
POST /sensors/temp -> 4.05 Method Not Allowed
```

Over IPv6 it works the same way. Here the board is reached at its
link-local address, through the PC's WiFi interface (named after the
interface, `%wlx5cf370243a37` on this PC):

```text
$ aiocoap-client "coap://[fe80::b52a:3cb0:1c57:15f0%wlx5cf370243a37]/sensors/temp"
42.236
```

With libcoap: `coap-client -m get coap://192.168.1.239/sensors/temp`.

## Binary values: CBOR

Text is fine for a person; a program that reads several values wants
them typed and in one message. `/sys/status` is a CBOR map (RFC 8949,
Content-Format 60, the format CoAP, COSE and SenML use). It is 49 bytes
here, with integers as integers (`temp_mc` is millidegrees C) and no
parsing of decimal text on the client side.

```text
$ aiocoap-client --pretty-print coap://192.168.1.239/sys/status
# CBOR message shown in Diagnostic Notation
{"os": "DhruvaOS", "host": "dhruvaos", "temp_mc": 42236, "uptime_s": 133}
```

The encoding is **deterministic** (RFC 8949 4.2.1): shortest integer
heads, map keys in bytewise order of their encodings. The same values
always give the same bytes, which matters once a message is signed or
hashed (COSE, OSCORE, SUIT manifests). An independent decoder (Python's
`cbor2`) reads the board's answer and re-encodes it canonically to the
identical bytes:

```text
cbor2: 2.05 Content CBOR {'os': 'DhruvaOS', 'host': 'dhruvaos', 'temp_mc': 41160, 'uptime_s': 126}
re-encoded canonically identical: True a4626f73684468727576614f5364686f7374686468727576616f736774656d705f6d6319a0c868757074696d655f73187e
```

In Python: `cbor2.loads(response.payload)`. In C, any CBOR library
(tinycbor, QCBOR, libcbor); in vani, the same `cbor` kosh package the
board uses (`cbor_init` / `cbor_next`). Asking for text with
`Accept: 0` gets `4.06 Not Acceptable`.

## Discovery by multicast

A client that does not know the board's address can ask every CoAP node
on the network at once: a `GET /.well-known/core` to the group
`224.0.1.187`. The board answers as a non-confirmable message, straight
to the asker (type 1 below is NON). Before answering it waits a random 50-500 ms (RFC 7252's
*Leisure*), so a hundred devices don't all answer at the same instant. A
group request for a resource the board doesn't have gets no answer at all,
not a 4.04: a group with a hundred nodes would otherwise flood the asker
with errors.

```text
multicast reply from 192.168.1.239 after 120 ms: type 1 code 2.05
```

**A Linux PC's firewall usually drops these replies.** The reply comes
from the board's own address, not from the group the request went to, so
conntrack doesn't see it as part of a known flow. Allow inbound UDP from
port 5683 on the LAN if you want multicast discovery from the PC. Unicast
requests are unaffected.

## The protocol details the board gets right

- **CON and NON.** A confirmable request gets its answer *piggybacked* in
  the ACK (same message ID and token). A non-confirmable one gets a NON
  answer with the same token.
- **Duplicates.** When a client retransmits because its first answer was
  lost, the board answers again from a cache of the last 8 responses
  without running the request twice (RFC 7252 4.5). It does not matter
  for read-only resources, but it is the rule that keeps a later writable
  resource from acting twice.
- **CoAP ping.** An empty confirmable message gets a reset (RST), the
  standard liveness check.
- **Options.** An unknown *critical* option (odd number) is refused with
  `4.02 Bad Option` instead of being ignored: the client said the request
  means something different with it. Unknown *elective* options are
  ignored. A proxy request gets `5.05 Proxying Not Supported`. An `Accept`
  the resource can't meet (JSON for a text value) gets `4.06`.
- **Malformed messages.** A confirmable message that can't be parsed gets
  a reset; a non-confirmable one is dropped; other protocol versions are
  ignored.

## How it runs on the board

CoAP has its own task (priority 3, the same level as the shell and SSH).
It owns UDP port 5683 as a network endpoint and sleeps until a datagram
arrives for it. IPv6 requests reach it through the board's IPv6
translator, so one code path handles both. The temperature comes from
the firmware mailbox. The storage task reads it every 10 seconds, so a
request never waits for the firmware.

## Tests

`test/qemu_coap_test.py` (31 checks) runs a client written from RFC 7252
against the board in QEMU: discovery, every resource (the CBOR one decoded and its
deterministic encoding checked), CON/NON, the
duplicate cache, every error code, ping and malformed messages, IPv6 from
a link-local address, multicast discovery (including no answer for a
missing resource), `coap off`. When aiocoap is installed it also checks
the board against aiocoap, an independent implementation. The transcripts
above are from the real board.

## Limits

- Read-only, no security (no OSCORE, no DTLS yet).
- No Observe (RFC 7641), so clients poll. No block-wise transfer
  (RFC 7959): every representation fits in one datagram.
- IPv4 multicast discovery only (no `ff02::fd` group for IPv6 yet).
