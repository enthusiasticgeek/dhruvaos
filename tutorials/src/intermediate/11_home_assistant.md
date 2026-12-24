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
$ mqtt ha <broker>[:port] [<user> <password>]
```

The port defaults to 1883. This is from the QEMU test
(`test/qemu_mqtt_ha_test.py`, broker on the PC at 10.0.2.2, port 11897):

```text
dhruva> mqtt ha 10.0.2.2:11897 hauser Ha-pw-2026
critconfig: refusing to store a secret -- no device key (`devkey provision`); the legacy key is a public constant
mqtt ha: the password is used until reboot but not kept (no device key: `devkey provision`)
mqtt ha: on, broker 10.0.2.2:11897 (with a login) -- not connected
mqtt ha: sessions 0, messages published 0, failed attempts 0
dhruva> mqtt ha
mqtt ha: on, broker 10.0.2.2:11897 (with a login) -- connected, publishing (to 10.0.2.2)
mqtt ha: sessions 1, messages published 6, failed attempts 0
dhruva> sshd
sshd: running, port 22, 0 sessions this boot -- usage: sshd start|stop|status
```

The task connects within a second or two: the 6 messages are the 4
configs, `online` and the first state. sshd is still running beside it.

The two warnings are about storage. The setting is kept, and after a
reboot the task starts by itself. The password is stored encrypted with the
board's device key. The QEMU board has none, so it uses the password until
the next reboot and says so. On a provisioned board (`devkey status`) the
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
mqtt ha: on, broker 10.0.2.2:11897 (with a login) -- connected, publishing (to 10.0.2.2)
mqtt ha: sessions 1, messages published 7, failed attempts 0
dhruva> mqtt ha
mqtt ha: on, broker 10.0.2.2:11897 (with a login) -- not connected
mqtt ha: sessions 1, messages published 8, failed attempts 0 (last: the broker refused or did not answer CONNECT -- login?)
```

Right after the command, the old session is still connected (message 8 is
its `offline`). A moment later the new login has been tried and refused.

| Last step | Meaning |
|---|---|
| `TCP connect` | no broker at that address and port (or a firewall) |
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
mqtt ha: on, broker [fec0::2]:11897 (with a login) -- not connected
mqtt ha: sessions 1, messages published 8, failed attempts 1 (last: TCP connect)
dhruva> mqtt ha
mqtt ha: on, broker [fec0::2]:11897 (with a login) -- connected, publishing (to [fec0::2])
mqtt ha: sessions 2, messages published 14, failed attempts 1
```

`(to ...)` is the broker the running session is connected to. Right after a
change it can still be the old one for a moment.

## 6. Turn it off

```text
dhruva> mqtt ha off
mqtt ha: off, broker [fec0::2]:11897 (with a login) -- saying goodbye ("offline") to [fec0::2]
mqtt ha: sessions 2, messages published 15, failed attempts 1
```

The board publishes `offline` itself, disconnects cleanly, and stays off
after a reboot. Home Assistant shows the sensors as unavailable. `mqtt ha on`
reconnects with the kept settings.

## Limits (for now)

- **No TLS to the broker yet.** The login and the readings cross the network
  in clear text, so use it on your own network. The TLS client needs scratch
  memory per connection first (on the roadmap). For TLS today, use
  `mqtt pub ... tls` from the console.
- **Sensors only.** Nothing comes back from Home Assistant, so there are no
  switches or buttons yet.
- **One broker.**
- **"no device key" can be wrong.** The settings live in the board's
  critical-config table, which holds 31 entries. On a board that has used
  every one (WiFi, access point, SSH keys and passwords, Bluetooth link keys
  ...), the setting can't be kept, and today the message wrongly blames the
  device key. A larger table is next on the roadmap.

Under the hood: `kernel/services/mqtt_ha.vani` (the task),
`kernel/net/tlsd.vani` `stream_ctx_use` (a connection of its own for a
background task), `vendor/mqtt` (`mqtt_build_connect_full`: will, login) and
`vendor/json` (the writer).
