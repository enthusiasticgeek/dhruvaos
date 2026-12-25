# Home Assistant: the board appears by itself

[Home Assistant](https://www.home-assistant.io) finds devices through
**MQTT discovery**: a device publishes a small JSON description of each of
its sensors to `homeassistant/...`, and Home Assistant creates the entities.
No YAML and no integration to install. One command on the board:

```text
$ mqtt ha 192.168.1.73 hauser <password>
```

Home Assistant then shows a device **dhruvaos** (the board's host name) with
four sensors:

| Sensor | Unit | Source |
|---|---|---|
| Uptime | s | time since boot |
| CPU temperature | °C | the SoC's own sensor (firmware) |
| CPU busy | % | the scheduler's busy measurement (what `tasks` shows) |
| Heap used | B | kernel heap in use |

The values are refreshed every 30 s. If the board loses power or the
network, the broker marks it **unavailable** within the keep-alive time
(90 s), without the board having to say anything.

## How it works

A **background task** (`mqtt-ha`, priority 3) keeps one MQTT connection to
the broker. Unlike `mqtt pub`/`mqtt sub`, it doesn't take the network from
the console or end SSH sessions. It has its own TCP connection slot, its own
memory and its own receive queue, so sshd, the console and the task all use
the network at once.

What it publishes:

| Topic | Retained | Payload |
|---|---|---|
| `homeassistant/sensor/<host>/uptime/config` (also `temp`, `cpu`, `heap`) | yes | the discovery config (JSON) |
| `dhruvaos/<host>/availability` | yes | `online`; the broker publishes `offline` (the MQTT *will*) if the board disappears |
| `dhruvaos/<host>/state` | yes | `{"uptime":..,"temp_mc":..,"cpu":..,"heap":..}` every 30 s |

The configs are **retained**, so Home Assistant finds the board even when it
starts after the board. All four sensors read the one state message, each
through its `value_template`. The JSON is built with the `json` kosh
package's writer, so it is always well formed: strings escaped, `°C`
encoded as UTF-8.

## 1. A broker with a login

Home Assistant's MQTT integration normally uses the **Mosquitto broker
add-on**; create a user for the board in Home Assistant (Settings → People →
Users, or the add-on's `logins`). Or run Mosquitto on a PC:

```sh
pc$ sudo apt install mosquitto mosquitto-clients
pc$ mosquitto_passwd -c ~/mqtt/passwd hauser          # asks for the password
```

`~/mqtt/ha.conf`:

```text
listener 1883 0.0.0.0
listener 1883 ::
allow_anonymous false
password_file /home/you/mqtt/passwd
```

```sh
pc$ mosquitto -c ~/mqtt/ha.conf -v
pc$ mosquitto_sub -h localhost -u hauser -P <password> -v -t 'homeassistant/#' -t 'dhruvaos/#'
```

## 2. Turn it on

```text
$ mqtt ha <broker>[:port] [plain|tls|mtls] [<user> <password>]
```

`plain` is the default (port 1883); for `tls` and `mtls` see section 6. This is from the QEMU test
(`test/qemu_mqtt_ha_test.py`, broker on the PC at 10.0.2.2, port 11897):

```text
dhruva> mqtt ha 10.0.2.2:11897 hauser Ha-pw-2026
critconfig: refusing to store a secret -- no device key (`devkey provision`); the legacy key is a public constant
mqtt ha: the password is used until reboot but not kept (critical-config store: -3)
mqtt ha: on, broker 10.0.2.2:11897 plain (with a login) -- not connected
mqtt ha: sessions 0, messages published 0, failed attempts 0
dhruva> mqtt ha
mqtt ha: on, broker 10.0.2.2:11897 plain (with a login) -- connected, publishing (to 10.0.2.2:11897 plain)
mqtt ha: sessions 1, messages published 2, failed attempts 0 (last: publishing)
dhruva> sshd
sshd: running, port 22, 0 sessions this boot -- usage: sshd start|stop|status
```

The task connects within a second or two and is still sending its first
messages here (4 configs, `online`, the first state). `(to ...)` is the
session's own broker, port and mode. sshd is still running beside it.

The two warnings are about storage. The setting is kept, and after a
reboot the task starts by itself. The password is stored encrypted with the
board's device key. The QEMU board has none (`-3`), so it uses the password
until the next reboot and says so. On a provisioned board (`devkey status`) the
password is kept.

The subscriber on the PC sees (one of the four configs; a line is wrapped
here):

```text
homeassistant/sensor/dhruvaos/temp/config {"name":"CPU temperature","unique_id":"dhruvaos_dhruvaos_temp",
  "state_topic":"dhruvaos/dhruvaos/state","availability_topic":"dhruvaos/dhruvaos/availability",
  "value_template":"{{ (value_json.temp_mc / 1000) | round(1) }}","unit_of_measurement":"°C",
  "device_class":"temperature","state_class":"measurement","expire_after":120,
  "device":{"identifiers":["dhruvaos_dhruvaos"],"name":"dhruvaos","manufacturer":"DhruvaOS","model":"Raspberry Pi 1B"}}
dhruvaos/dhruvaos/availability online
dhruvaos/dhruvaos/state {"uptime":40,"temp_mc":25000,"cpu":44,"heap":4301808}
dhruvaos/dhruvaos/state {"uptime":71,"temp_mc":25000,"cpu":84,"heap":4324888}
```

(QEMU's firmware model always answers 25 °C. CPU busy is high because QEMU
emulates the whole board on one PC thread.)

## 3. In Home Assistant

Settings → Devices & services → MQTT → **dhruvaos**. The four sensors are
there with their units and icons (from `device_class`); history graphs work
at once, since each sensor has a `state_class`. Rename the device or the
entities there as you like: the `unique_id`s stay the same, so the names
survive board reboots.

## 4. When something is wrong

`mqtt ha` (or `mqtt ha status`) says what the last attempt failed at:

```text
dhruva> mqtt ha 10.0.2.2:11897 hauser wrongpw
...
mqtt ha: on, broker 10.0.2.2:11897 plain (with a login) -- connected, publishing (to 10.0.2.2:11897 plain)
mqtt ha: sessions 1, messages published 7, failed attempts 0
dhruva> mqtt ha
mqtt ha: on, broker 10.0.2.2:11897 plain (with a login) -- not connected
mqtt ha: sessions 1, messages published 8, failed attempts 1 (last: the broker refused or did not answer CONNECT -- login?)
```

Right after the command, the old session is still connected. A moment
later it has said `offline` (message 8) and the new login has been tried
and refused.

| Last step | Meaning |
|---|---|
| `TCP connect` | no broker at that address and port (or a firewall) |
| `TLS handshake -- certificate, \`mqtt ca\`, or mTLS identity?` | the broker's certificate isn't from your CA, or the broker wanted the board's certificate (`mtls`) |
| `sending CONNECT` | the connection dropped right after opening |
| `the broker refused or did not answer CONNECT -- login?` | wrong user or password, or the broker requires a login you didn't give |
| `publishing` | the connection broke while publishing |

The task retries by itself, waiting 5 s, then 10, 20, 40, and at most 60 s
between attempts. A new `mqtt ha ...` takes effect at once: the old session
ends (with `offline`) and the next one uses the new settings.

## 5. An IPv6 broker

Brackets around the address, as everywhere on the board:

```text
dhruva> mqtt ha [fec0::2]:11897 hauser Ha-pw-2026
...
dhruva> mqtt ha
mqtt ha: on, broker [fec0::2]:11897 plain (with a login) -- not connected
mqtt ha: sessions 1, messages published 8, failed attempts 1 (last: TCP connect)
dhruva> mqtt ha
mqtt ha: on, broker [fec0::2]:11897 plain (with a login) -- connected, publishing (to [fec0::2]:11897 plain)
mqtt ha: sessions 2, messages published 14, failed attempts 1
```

`(to ...)` is the broker the running session is connected to. Right after a
change it can still be the old one for a moment.

## 6. TLS and mutual TLS

The login and the readings cross the network in clear text with `plain`.
With `tls` the connection is TLS 1.3, and the board checks the broker's
certificate against the CA key you gave it with `mqtt ca` (as for `mqtt
pub ... tls`, see [MQTT](08_mqtt.md)). With `mtls` the broker also checks
the board's own certificate (`tlsd keygen`, then the certificate from your
CA). The key exchange is the post-quantum hybrid X25519MLKEM768 when the
broker offers it. The port defaults to 8883.

From the QEMU test (a broker with TLS on 18897 and mutual TLS on 18898):

```text
dhruva> mqtt ca 5d3e51b969a38aecf34d89003f0d28f1e784820852bff2eae8d2a501cf5dea04
mqtt ca: trusted CA key set (servers must present a certificate it signed)
dhruva> mqtt ha 10.0.2.2:18897 tls hauser Ha-pw-2026
...
dhruva> mqtt ha
mqtt ha: on, broker 10.0.2.2:18897 tls (with a login) -- connected, publishing (to 10.0.2.2:18897 tls)
mqtt ha: sessions 3, messages published 22, failed attempts 1
dhruva> mqtt ha 10.0.2.2:18898 mtls hauser Ha-pw-2026
...
mqtt ha: on, broker 10.0.2.2:18898 mtls (with a login) -- connected, publishing (to 10.0.2.2:18898 mtls)
mqtt ha: sessions 4, messages published 29, failed attempts 3
```

**From the real board** (2026-12-24: a Mosquitto on a PC at 192.168.1.73
with TLS on 18898 and mutual TLS on 18899; the last one over IPv6 to the
PC's link-local address):

```text
dhruva> mqtt ha 192.168.1.73:18898 tls hauser Ha-board-2026
...
mqtt ha: on, broker 192.168.1.73:18898 tls (with a login) -- connected, publishing (to 192.168.1.73:18898 tls)
mqtt ha: sessions 2, messages published 13, failed attempts 15
dhruva> mqtt ha 192.168.1.73:18899 mtls hauser Ha-board-2026
...
mqtt ha: on, broker 192.168.1.73:18899 mtls (with a login) -- connected, publishing (to 192.168.1.73:18899 mtls)
mqtt ha: sessions 3, messages published 20, failed attempts 15
dhruva> mqtt ha [fe80::64a1:584a:46a3:4b0c]:18898 tls hauser Ha-board-2026
...
mqtt ha: on, broker [fe80::64a1:584a:46a3:4b0c]:18898 tls (with a login) -- connected, publishing (to [fe80::64a1:584a:46a3:4b0c]:18898 tls)
mqtt ha: sessions 4, messages published 27, failed attempts 15
```

and the PC's subscriber, with the Pi's real CPU temperature this time:

```text
dhruvaos/dhruvaos/state {"uptime":3170,"temp_mc":45464,"cpu":36,"heap":4359424}
```

(The 15 failed attempts are from before: the PC's firewall still blocked
the port, then the PC missed the board's ARP request, see
[diagnosis](07_diagnosis.md).)

A broker that wants a certificate the board doesn't send (`tls` at a
mutual-TLS port) refuses it, and the status says so:

```text
mqtt ha: on, broker 10.0.2.2:18898 tls (with a login) -- not connected
mqtt ha: sessions 3, messages published 23, failed attempts 2 (last: TLS handshake -- certificate, `mqtt ca`, or mTLS identity?)
```

**Two TLS connections at once.** The background task's handshake runs
beside anything else: in the test, the console publishes over TLS while
the task's own handshake is under way, and both work:

```text
dhruva> mqtt pub 10.0.2.2:18899 tls q1 console/x hello-console
mqtt: TLS 1.3 up (X25519MLKEM768 post-quantum hybrid, CHACHA20_POLY1305, broker certificate checked) in 274 ms
mqtt: published 13 bytes, acknowledged by the broker (QoS 1)
```

This works because each connection keeps its own TLS state, and the
ML-KEM key exchange (which works in shared scratch memory) is taken in
turns, first come first served. `crypto mlkem` shows it: two tasks run
ML-KEM key exchanges for a few seconds, each checking that both sides
derived the same secret:

```text
dhruva> crypto mlkem 3
crypto mlkem: two tasks running ML-KEM-768 round trips for 3 s...
crypto mlkem: round trips 7 + 7, wrong secrets 0, lock waits 41 -- both ran, took turns, every secret matched (PASS)
```

On the real board (a Pi 1 is much slower than QEMU, so fewer round trips
and more waiting):

```text
dhruva> crypto mlkem 10
crypto mlkem: two tasks running ML-KEM-768 round trips for 10 s...
crypto mlkem: round trips 52 + 52, wrong secrets 0, lock waits 311 -- both ran, took turns, every secret matched (PASS)
```

`diagnose` counts the waits since boot (`crypto: ML-KEM lock waits ...`).

## 7. Turn it off

```text
dhruva> mqtt ha off
mqtt ha: off, broker [fec0::2]:18897 tls (with a login) -- saying goodbye ("offline") to [fec0::2]:18897 tls
mqtt ha: sessions 5, messages published 36, failed attempts 3
```

The board publishes `offline` itself, disconnects cleanly, and stays off
after a reboot. Home Assistant shows the sensors as unavailable. `mqtt ha on`
reconnects with the kept settings.

## Limits (for now)

- **Sensors only.** Nothing comes back from Home Assistant, so there are no
  switches or buttons yet.
- **One broker.**

Under the hood: `kernel/services/mqtt_ha.vani` (the task),
`kernel/net/tlsd.vani` `stream_ctx_use` (a connection of its own for a
background task; TLS state per connection), `kernel/crypto/glue.vani`
`mlkem_lock` (the ML-KEM ticket lock), `vendor/mqtt` (`mqtt_build_connect_full`: will, login) and
`vendor/json` (the writer).
