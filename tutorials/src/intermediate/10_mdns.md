# Finding the board by name: mDNS and multicast

You don't need to know the board's address. On any network it joins, home
WiFi, a phone hotspot, its own access point or a cable, it answers to its
name with `.local` added:

```text
$ ssh root@dhruvaos.local
$ ping dhruvaos.local
```

This is **Multicast DNS** (mDNS, RFC 6762), the same mechanism printers and
phones use to find each other. No DNS server or router setup is involved.
The board also advertises its SSH server (DNS-SD, RFC 6763), so programs
that browse for SSH servers list it.

## On the board

```text
dhruva> mdns
mdns: dhruvaos.local -- answering, service dhruvaos._ssh._tcp.local port 22
mdns: questions answered 0, messages sent 21, name conflicts 0, malformed refused 0
```

The name is the board's host name (`hostname`, default `dhruvaos`). Change
it and the `.local` name follows:

```text
dhruva> hostname greenhouse
```

`mdns off` stops answering and tells the network the name is gone. The
choice is kept across reboots. `mdns on` starts again.

Under QEMU mDNS starts **off** until you type `mdns on`. QEMU's user
networking (`-netdev user`) sends the guest's multicast out of your PC's
own network, so a QEMU guest would announce `dhruvaos.local` =
`10.0.2.15` to every device at home. On 2026-12-24 test guests did that,
and the real board renamed itself to `dhruvaos-2.local`, then
`dhruvaos-3.local`. If you turn it on under QEMU, give the guest its own
name first (`hostname qemu-test`).

## From your PC

Linux (Avahi), macOS and Windows 10+ resolve `.local` names out of the box.
These are real outputs from the PC next to the board:

```text
$ avahi-resolve -4 -n dhruvaos.local
dhruvaos.local	192.168.1.239
$ avahi-resolve -6 -n dhruvaos.local
dhruvaos.local	fe80::b52a:3cb0:1c57:15f0
$ avahi-browse -rpt _ssh._tcp | grep dhruva
=;wlx5cf370243a37;IPv4;dhruvaos;SSH Remote Terminal;local;dhruvaos.local;192.168.1.239;22;
=;wlx5cf370243a37;IPv6;dhruvaos;SSH Remote Terminal;local;dhruvaos.local;192.168.1.239;22;
$ ssh root@dhruvaos.local hostname
dhruvaos
```

(On macOS: `dns-sd -B _ssh._tcp`. In the file manager of most Linux
desktops the board appears under "Network".)

A plain DNS tool can ask the board directly, without any mDNS software:

```text
$ dig +short -p 5353 @192.168.1.239 dhruvaos.local A
192.168.1.239
```

Asking the mDNS group instead (`@224.0.0.251`) also gets an answer from the
board, but `dig` and most PC firewalls drop it: the reply comes from the
board's own address, not from the group the question went to. This is a
known limit of one-shot mDNS queries (RFC 6762 section 6.7). Use Avahi or
ask the board directly.

## What happens on the network

```text
 board joins a network
   |
   |-- IGMPv3 / MLDv2 report: "I listen to 224.0.0.251 and ff02::fb"
   |-- probe x3 (250 ms apart): "is anyone else dhruvaos.local?"
   |       someone answers -> the board becomes dhruvaos-2.local, probes again
   |-- announce x2 (1 s apart): "dhruvaos.local is 192.168.1.239, fe80::...,
   |       and dhruvaos._ssh._tcp.local is on port 22"
   v
 answering: each question gets an answer over the protocol it came in on
 (IPv4 or IPv6); an address change is announced again
```

- **Both IP versions.** Questions to 224.0.0.251 (IPv4) and ff02::fb (IPv6),
  UDP port 5353. A question for the name gets the IPv4 address (A record)
  and the IPv6 addresses (AAAA: link-local and any address from a router),
  each in its own section so one question is enough.
- **Name conflicts.** If another device already uses the name, the board
  takes `dhruvaos-2.local` and says so on the console:

  ```text
  mdns: the name is in use on this network; now dhruvaos-2.local
  ```

- **Polite on the air.** The same answer goes out by multicast at most once a
  second. An answer the asker already listed as known is left out. A
  question from an ordinary DNS tool (not port 5353) is answered only to the
  asker, with its ID and a short lifetime (10 s).
- **Hostile input.** Names with compression-pointer loops, pointers forward,
  labels past the end and short headers are refused and counted
  (`malformed refused`). `mdns selftest` sends such messages through the
  real receive path:

  ```text
  dhruva> mdns selftest
  mdns selftest: PASS A query for our name: answered (multicast)
  mdns selftest: PASS the same question within 1 s: not answered twice
  mdns selftest: PASS one-shot SRV query from port 40000: answered (unicast, its ID)
  mdns selftest: PASS PTR query with our PTR as a known answer: suppressed
  mdns selftest: PASS pointer loop, forward pointer, short header: refused (no loop)
  mdns selftest: PASS a message from our own address: ignored
  mdns: the name is in use on this network; now dhruvaos-2.local
  mdns selftest: PASS a conflicting A record for our name: renamed, probing again
  mdns selftest: all passed (the name is probed again now)
  ```

## Multicast groups: `mcast`

Many switches and routers only forward multicast traffic to devices that
asked for it (IGMP and MLD "snooping"). The board reports the groups it
listens to:

```text
dhruva> mcast
mcast: IPv4 groups 224.0.0.1 224.0.0.251 (IGMPv3)
mcast: IPv6 groups ff02::1 ff02::1:ff57:15f0 ff02::fb (MLDv2)
mcast: reports sent IGMP 1 MLD 4, queries heard IGMP 1 MLD 0, malformed refused 0
```

- `224.0.0.251` / `ff02::fb`: mDNS.
- `ff02::1:ff57:15f0`: the **solicited-node** group of the board's IPv6
  address. IPv6 neighbor discovery uses it to find the board, so reporting
  it keeps IPv6 working behind a snooping switch.
- `queries heard IGMP 1`: the home router asked which groups are wanted, and
  the board answered. If a router still speaks the older IGMPv2 or MLDv1,
  the board answers in that version and shows `(IGMPv2 querier: v2
  reports)`.

## Try it in QEMU

QEMU's user network drops multicast, so `test/qemu_mdns_test.py` puts the
board's network card on a QEMU hub with two other ports: the user network
(for DHCP and the IPv6 router) and a `dgram` socket that hands raw Ethernet
frames to the test script. The script is then a second computer on the same
cable: it sees the board's reports, probes and announcements, and asks
questions over IPv4 and IPv6.

```text
-device usb-net,netdev=b0 -netdev hubport,id=b0,hubid=0
-netdev user,id=u0,ipv4=on,ipv6=on -netdev hubport,id=b1,hubid=0,netdev=u0
-netdev dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port=21524,remote.type=inet,remote.host=127.0.0.1,remote.port=21525
-netdev hubport,id=b2,hubid=0,netdev=d0
```

## Limits (on purpose, for now)

- **No reverse lookups** (`239.1.168.192.in-addr.arpa` → name).
- **One service**: SSH. Other services (MQTT, CoAP) will be added as they
  come.
- **No mDNS on the router's wired inside port** (`router wired on`). There,
  devices get the board's address from its DHCP server.
