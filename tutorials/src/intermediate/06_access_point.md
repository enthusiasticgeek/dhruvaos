# The board as a WiFi access point

Without a router — in the field, or to set a device up — the board can run
its own WiFi network for a limited time. It serves addresses by DHCP and
answers at **192.168.4.1** (SSH, ping). With a network cable in its Ethernet
port it can also share that connection with the stations (see
[Internet for the stations](#internet-for-the-stations) below).

## Configure it once

```text
$ wifi ap config MyDevice-AP a-long-passphrase 6
```

SSID, a WPA2 passphrase of 8-63 characters, and an optional channel (1-11).
The passphrase is stored encrypted.

## Run it

```text
$ wifi ap test 300
wifi ap: starting -- the board leaves the home network until the test ends (UART stays)
wifi ap: up -- SSID "MyDevice-AP", WPA2-PSK, channel 6, for 300 s, then back to the home network
```

Connect a laptop or phone, then:

```sh
pc$ ping 192.168.4.1
pc$ ssh root@192.168.4.1
```

The first client gets 192.168.4.10. When the time is up (10-600 s), or on
`wifi ap stop`, the board returns to your home network by itself. The
access point **never starts at boot**, so a mistake cannot lock you out of
the board.

> **Phones:** Android keeps using mobile data on a WiFi network without
> internet. Turn mobile data off, or the phone's ping goes over the mobile
> network instead.

`wifi ap` shows the state and counters: stations, handshakes, DHCP leases,
frames received and sent.

## WPA3 and protected management frames

By default the access point is WPA2-PSK. Phones from the last few years
(an S24, a recent iPhone or laptop) also speak WPA3, which is stronger in
two ways:

- **SAE instead of PSK.** With WPA2, anyone who records one phone joining
  can try passphrases offline at full speed until one fits. SAE is a
  password-authenticated key exchange: a recording is useless for
  guessing, and every connection gets fresh keys.
- **Protected management frames (802.11w).** With WPA2, anyone can send a
  forged "deauthenticate" frame and knock a phone off the network. WPA3
  stations sign them, and the board ignores forged ones.

```text
$ wifi ap security transition
wifi ap security: WPA2/WPA3 transition (WPA2-PSK + WPA3-SAE, PMF capable)
  SAE commits 0, confirmed 0, failed 0; unprotected management frames dropped 0, SA Queries 0 (unanswered 0)
$ wifi ap test 300
wifi ap: up -- SSID "MyDevice-AP", WPA2/WPA3 transition (WPA2-PSK + WPA3-SAE, PMF capable), channel 6, for 300 s, then back to the home network
```

- `transition` is what most routers call "WPA2/WPA3": a WPA3 phone uses
  SAE with protected frames, and an old laptop still joins with WPA2. The
  passphrase is the same for both.
- `wpa3` admits SAE stations only.
- `wpa2` goes back to the default.

The setting is kept across reboots; change it while the access point is
stopped. `wifi ap` shows how each station joined, for example
`station 5e:01:02:03:04:05 connected (WPA3-SAE, PMF)`.

`wifi ap selftest` checks the WPA3 code without a radio. A simulated
station inside the kernel goes through SAE (checked against the IEEE
802.11-2020 Annex J.10 test vectors), a wrong password, the WPA3 4-way
handshake with the group and management-frame keys, a forged
deauthentication (dropped), the SA Query that protects a connected
station from a forged re-association, and a real protected
deauthentication:

```text
$ wifi ap selftest
ap_wpa3_self_test: PASS (SAE: IEEE 802.11-2020 J.10 vectors; a station: SAE, wrong password refused, AKM-8 4-way with GTK + IGTK, forged deauth dropped, SA Query, protected deauth, no-PMF refused) in 10832 ms
```

### How fast the board answers a phone

A phone starts WPA3 with an SAE commit and resends it after about a second
if nothing comes back. The first over-the-air try with an S24 (2026-12-26)
failed: the Pi 1 needed ~2.2 s before its own commit went out. `wifi ap
security` now shows where the time goes for the last exchange, and the
test-build command `wifi ap saebench` times the pieces. On the real board:

```text
$ wifi ap saebench
sae bench (us per operation):
  p256_mul (Montgomery limbs): 13 us
  p256_legendre_vartime (Jacobi): 2650 us
  p256_is_square (Euler, a full exponentiation): 31020 us
  sae_rand_fe (CSPRNG, 32 bytes): 6723 us
  one round's hashing (HMAC + KDF-256): 3910 us
  one scalar multiplication (p256_ecdh): 544348 us
$ wifi ap security
  ...
  last SAE: password element 129 ms, our commit sent at 641 ms, our confirm at 1538 ms
```

What changed to get there:

- The password element ("hunting and pecking", 40 rounds whatever the
  password) used a full exponentiation per round to test for a square:
  ~1 s. Each round now computes the Legendre symbol of the value blinded
  by a random square and a random known square or non-square (IEEE
  802.11-2020 12.4.4.2.2, as hostapd does). The symbol of a blinded value
  says nothing about the value, so it may take variable time. The
  square root is taken once, at the end. All the blinding randomness comes
  from one CSPRNG call. 993 ms -> 129 ms.
- Our commit goes out as soon as it exists; the keys are derived after it.
  Our confirm follows at once instead of after the station's.
- What is left is the scalar multiplication behind our commit (~0.5 s).

Over the air the first numbers were much worse (password element 816 ms,
commit 3 s, confirm 7.5 s): with the access point running, the CPU had
no idle time at all. Two regressions from 2026-12-25 were behind it: the
WiFi receive queue had silently stopped defaulting to on, so the radio
was polled back to back (~150,000 USB interrupts a second), and sshd
counted frames waiting on the unused wired port as "pending" and never
slept. With both fixed (the access point now receives through the same
interrupt-driven queue as the station) and the SAE arithmetic at a raised
priority, a real phone's exchange took:

```text
  last SAE: password element 45 ms, our commit sent at 166 ms, our confirm at 413 ms
```

The phone then said "incorrect password" -- while WPA2 with the same
password worked. The board's SAE arithmetic matched an independent
implementation (`test/qemu_sae_interop_test.py`, Python from the standard,
real addresses included), so the fault was in what the access point fed
it: on the first start after a boot, reading the stored security setting
overwrote the first byte of the passphrase SAE uses. `wifi ap saepw`
(test builds) prints the length and SHA-256 of the passphrase SAE holds,
to compare with `printf %s <passphrase> | sha256sum`:

```text
$ wifi ap saepw
wifi ap saepw: length 12, sha256 <SHA-256 of the passphrase, 64 hex digits>
```

With that fixed, the S24 joined in transition mode and chose WPA3:

```text
wifi ap: up -- SSID "dhruva-wpa3", WPA2/WPA3 transition (WPA2-PSK + WPA3-SAE, PMF capable), channel 6, for 600 s, then back to the home network
wifi ap: station B6:8F:03:B5:DE:8B connected (WPA3-SAE, management frames protected)
wifi ap: DHCP lease 192.168.4.10 to station slot 0
$ wifi ap security
wifi ap security: WPA2/WPA3 transition (WPA2-PSK + WPA3-SAE, PMF capable)
  SAE commits 1, confirmed 1, failed 0; unprotected management frames dropped 0, SA Queries 0 (unanswered 0)
  last SAE: password element 44 ms, our commit sent at 166 ms, our confirm at 415 ms
```

And WPA3 only (WPA2 stations refused, management frame protection
required). The phone had forgotten the network, so it came back with a new
random address:

```text
$ wifi ap security wpa3
wifi ap security: WPA3-SAE only (PMF required)
$ wifi ap test 600
wifi ap: up -- SSID "dhruva-wpa3", WPA3-SAE only (PMF required), channel 6, for 600 s, then back to the home network
wifi ap: station AA:12:94:C1:4F:5D connected (WPA3-SAE, management frames protected)
wifi ap: DHCP lease 192.168.4.10 to station slot 0
$ wifi ap stop
wifi ap: stopped (stopped by `wifi ap stop`) -- back to station mode, re-joining the home network
DHCP: BOUND ip=192.168.1.239 server=192.168.1.1
```

Not implemented:

- hash-to-element (H2E), which only 6 GHz requires;
- anti-clogging tokens;
- WPA3 when the board joins a network as a station (the home router here
  is WPA2-only).

## Internet for the stations

The board can route: stations' traffic goes out of the **Ethernet port**
with the board's own address there (NAT, like a home router), and only the
replies come back. Nobody outside can open a connection to a station.

```text
$ router on
router: on -- the next `wifi ap test` shares the wired uplink with its stations
$ wifi ap test 600
wifi ap: up -- ...
router: up -- stations 192.168.4.0/24 -> uplink 192.168.1.57 via 192.168.1.1, DNS 192.168.1.1 (DHCP on the uplink)
```

The board asks your wired network for an address by DHCP, and gives the
stations itself as their router and your network's DNS server. Then a
laptop on the access point can browse, `ssh` out, update packages. While it
runs:

```text
$ router
router: on (routing, uplink 192.168.1.57 via 192.168.1.1)
router: uplink wired Ethernet (LAN9512) -- link up, 100 Mbit/s full duplex, MAC b8:27:eb:xx:xx:xx
router: forwarded out 1532, in 2210 (ICMP errors 0); dropped: table full 0, TTL 0, fragments 0, ...
  tcp  192.168.4.10:51544 -> 140.82.112.4:443 as :51544 established
  udp  192.168.4.10:40121 -> 192.168.1.1:53 as :40121
```

What it does, in short:

| | |
|---|---|
| Translated | TCP, UDP, ping (ICMP echo), and ICMP errors about those (so traceroute and path-MTU discovery work) |
| Not forwarded (counted) | IP fragments, other protocols (VPN tunnels such as GRE/IPsec), packets whose TTL runs out |
| Connections | 64 at once; an idle one is forgotten after 2 h (TCP), 60 s (UDP), 30 s (ping) |
| Inbound | only replies to what a station started |
| Speed | about 1-2 Mbit/s: the Pi 1 B encrypts WiFi in software |

`router` alone shows the state, the link of the Ethernet port (handy to see
whether the cable is in) and the live connections. `router off` makes the
next access point local-only again.

> **Uplink = the Ethernet port.** The WiFi dongle cannot be on your home
> WiFi and be the access point at the same time (yet), so the board leaves
> your WiFi while the access point runs, and the internet comes from the
> cable.

### Try it without hardware

QEMU has no WiFi radio, so `router test` puts a simulated station behind
the router instead, and sends real traffic through it to your PC:

```text
$ router test 10.0.2.2 7001 7002
router: up -- stations 192.168.4.0/24 -> uplink 10.0.2.15 via 10.0.2.2, DNS 10.0.2.3 (the board's lease)
router test: PASS UDP: station 192.168.4.10:5353 -> PC and back, addresses/port/checksums translated
router test: PASS TCP: SYN out, SYN-ACK back to the station (port + checksum translated)
router test: PASS TCP: data through the connection, echoed back by the PC
...
router test: all passed
```

with a UDP echo server on port 7001 and a TCP echo server on port 7002 of
the PC (`10.0.2.2` is the PC as QEMU's network sees it). Add `dhcp` to have
the router fetch its own uplink address, as it does for the access point.
`test/qemu_router_test.py` runs exactly this in the QEMU suite.

Next: [diagnosis](07_diagnosis.md).

## The other way round: wired devices online through the board's WiFi

`router wired on` turns the Pi's Ethernet port into a small network of its
own (192.168.5.0/24) and sends its traffic out through the board's WiFi --
for a device that only has an Ethernet port, or to keep an untrusted device
on a segment of its own that nothing outside can reach.

```text
$ router wired on
router: up -- wired devices 192.168.5.0/24 (DHCP .10-.13, NO gateway offered) -> the board's link 192.168.1.239 via 192.168.1.1
router: wired DHCP lease 192.168.5.10 (no gateway offered)
$ router wired off
```

- The board hands out 192.168.5.10-13 and answers ARP and ping on
  192.168.5.1. Connections go out with the board's WiFi address
  (NAT); nothing outside can start a connection to a wired device.
- **No default gateway is offered unless you ask for it**
  (`router wired on gateway`). A laptop or PC plugged in therefore keeps its
  own default route (usually its WiFi) and only reaches 192.168.5.0/24
  through the cable -- safe to plug into a computer you are working on.
  With `gateway`, a device with only the cable is fully online through the
  board.
- It needs the board on WiFi and `net prefer wifi` (with `net prefer wired`
  the cable is the board's own uplink instead).
- Throughput is limited by the board's WiFi and software encryption: expect
  around 1-2 Mbit/s.

**Testing with a PC without risking its connection.** Make sure the PC's
wired profile can never take the default route, then route just one address
through the board:

```sh
nmcli connection modify "Wired connection 1" ipv4.never-default yes ipv6.never-default yes ipv4.route-metric 2000 ipv6.route-metric 2000
# cable in, `router wired on` on the board, then:
sudo test/wired_client_pc_test.sh eno1 1.1.1.1
```

The script refuses to run if the default route is on the cable, checks the
lease, pings the board, routes 1.1.1.1 through it (ping + HTTP), removes the
route again and confirms the default route never changed.

