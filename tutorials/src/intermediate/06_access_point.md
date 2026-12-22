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
