# WiFi, network and time

You need the RTL8188CU USB WiFi dongle (QEMU has no WiFi; its network runs
over a virtual USB Ethernet adapter instead).

## Give the board your network

Either from your phone over Bluetooth (no typing of secrets on the
console; see [Bluetooth](../intermediate/05_bluetooth.md)):

```text
$ wifi setup ble
```

or on the console, after the device key is provisioned (the password is
sealed with it):

```text
$ critconfig set wifi_ssid MyHomeNetwork
$ critconfig set wifi_password <passphrase> --encrypted
$ wifi join
```

The board then joins by itself at every boot, and again with backoff
(5 s up to 5 min) whenever the link drops. `wifi autojoin off` stops that.

## Is it connected?

```text
$ wifi
$ ifconfig
```

`ifconfig` shows the MAC address, the IP address from DHCP, the router, DNS
and NTP servers.

## WiFi or the Ethernet port

The Pi 1B also has an Ethernet port. The board uses one network at a time:
WiFi when it is joined, otherwise the Ethernet port. `net` shows which one
carries the traffic and whether a cable is plugged in:

```text
$ net
net: prefer wifi; traffic on WiFi (192.168.1.239)
net: wired link up, 100 Mbit/s full duplex
net: WiFi joined
```

If the WiFi link drops, the traffic moves to the cable (if one is plugged in)
and the board asks for a new address there; the automatic join brings WiFi
back later.

To use the cable whenever it has a link, and WiFi only as the fallback:

```text
$ net prefer wired
```

With a cable link the board then leaves WiFi and pauses the automatic join;
unplug the cable and the automatic join brings WiFi back within about half a
minute. `net prefer wifi` (the default) goes back. The setting is kept across
reboots. A `wifi join` typed while the cable is preferred still works, until
the cable is plugged in again.

## Internet or only the local network?

The board works fine on a local network with no internet: SSH, kernel
updates, MQTT to a local broker. `net` says which one you have:

```text
$ net
net: dhruvaos, prefer wifi; traffic on WiFi (192.168.1.239)
net: internet reachable (NTP server 162.159.200.1 answered)
net: DNS 192.168.1.1 (from DHCP)
...
```

"local network only" means the board has an address and a router, but no
time server beyond the local network answered. Every change of the
connection is written to the network log, kept across reboots:

```text
$ netlog
2026-12-22T14:03:05Z address 192.168.1.239 on WiFi, router 192.168.1.1, DNS 192.168.1.1
2026-12-22T14:03:06Z internet reachable (NTP server 162.159.200.1 answered)
2026-12-22T15:10:42Z no address (lease lost or being renewed)
...
```

The files are `/logs/netlog-0000.log` and older ones (`cat` them); the log
rotates at 4 KB and keeps four files.

## Name servers and the board's name

DNS servers come from DHCP. To use others (the second one is tried when the
first does not answer):

```text
$ net dns 1.1.1.1 9.9.9.9
$ net dns auto              # back to the ones DHCP gives
```

The board tells the router its name with every DHCP request, so the router's
client list shows it by name:

```text
$ hostname garden-pi
```

Both are kept across reboots.

## Try the network

```text
$ ping 192.168.1.1
$ nslookup example.com
```

The board answers ping from other machines too.

## Time

The board has no battery-backed clock. It sets the time from NTP as soon as
it has a network:

```text
$ date
date: clock not set (no NTP sync yet; `ntp sync`, or `date set`) -- uptime 00:00:51.127
```

After the network is up `date` shows the time. Set your time zone once
(persisted):

```text
$ timezone Asia/Kolkata
$ timezone America/New_York
```

## The firewall

Inbound traffic is denied unless the board expects it (an open
connection, a listening service, DHCP/DNS/NTP replies, rate-limited ping).
`fw status` shows the policy and counters. Add a rule:

```text
$ fw add allow udp any 5000
```

Next: [rebooting and powering off safely](06_power.md).
