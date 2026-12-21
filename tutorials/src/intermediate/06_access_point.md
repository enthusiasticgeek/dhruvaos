# The board as a WiFi access point

Without a router — in the field, or to set a device up — the board can run
its own WiFi network for a limited time. It serves addresses by DHCP and
answers at **192.168.4.1** (SSH, ping). It has no internet uplink.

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

Next: [diagnosis](07_diagnosis.md).
