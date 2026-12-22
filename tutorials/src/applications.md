# What you can build

DhruvaOS turns a Raspberry Pi 1 Model B into a small, dependable appliance:
it boots in seconds, survives power cuts, updates itself over the network
and keeps hard limits on how long anything can delay anything else. Below
are projects it suits today, each with the features and pages it uses.
Everything listed here works on the Pi 1 B with no extra parts unless the
project says so.

## Bluetooth speaker or music box

Old Pi + headphones or a powered speaker = a Bluetooth speaker for your
phone, or a player for WAV files.

- Phone → board: `bt on`, `bt sink on`, pair "DhruvaOS" and play.
- Files: copy WAVs to the bulk store with scp and `audio play /bulk/song.wav`.
- Board → a Bluetooth speaker: `bt play <address>`.
- Pages: [Sound out of the headphone jack](intermediate/04b_audio.md),
  [Bluetooth](intermediate/05_bluetooth.md), [the bulk store](intermediate/03b_bulk.md).

## Sensor or data logger

Read a sensor on the GPIO header on a schedule and keep every reading, even
through power cuts, then fetch the log over the network.

- One-wire or custom-timed sensors: the bit-bang engine
  ([GPIO](intermediate/04_gpio.md)) times pulses to the microsecond.
- Storage: DharaFS for small rolling logs (crash-safe, every write is
  whole or absent), the bulk store for months of data.
- Fetch: `scp -O root@board:/bulk/log.csv .` from the PC.
- Or publish each reading to an MQTT broker (Home Assistant, Node-RED, a
  cloud service) over TLS with post-quantum key exchange:
  [MQTT](intermediate/08_mqtt.md).
- A complete sampler + logger in two tasks, ready to adapt:
  [Your own tasks](advanced/07_tasks.md) (`app start templog`; it reads the
  chip's own temperature, so it needs no sensor at all).
- Needs: the sensor (a few dollars) on jumper wires.

## Remote switch or controller

Turn relays, LEDs or motors on and off from a script on your PC, securely.

- Or subscribe to commands from an MQTT broker (`mqtt sub ... mtls`): only
  boards holding a certificate from your CA can connect.

- `ssh root@board "gpio 17 write 1"` from any script -- see
  [Your own commands and protocols](advanced/06_commands_protocols.md).
- Pins the system needs are protected, so a typo cannot cut off the
  console or the card; driving a pin needs the GPIO capability.
- Needs: a relay module for mains loads (never wire mains to the header).

## Doorbell, alarm or notifier

A GPIO input (button, reed switch, PIR sensor) plays a sound out of the jack
or types a message on a paired computer.

- `gpio 4 in`, `gpio 4 pull up`; react with `audio tone` / `audio play`.
- `ble service on` + `ble typeln ...` makes the board a Bluetooth keyboard.

## Bluetooth keyboard or macro pad

The board pairs with a PC or phone as a keyboard and types text or keys,
for example triggered by buttons on the header.

- [Bluetooth](intermediate/05_bluetooth.md): `ble service on`, `ble typeln`.

## Offline file box

A private, verifiable store for backups and media on the rest of the SD
card: up to 2 TiB, a SHA-256 for every file, copies in and out over scp.

- [The bulk store](intermediate/03b_bulk.md). Not encrypted: encrypt
  sensitive files before copying them in.

## Field device with its own WiFi

The board starts its own access point, so a phone or laptop can connect
where there is no network, and you can set up WiFi from a phone over
Bluetooth.

- [The board as a WiFi access point](intermediate/06_access_point.md).

## Your own network service

Answer your own protocol on a TCP port, or run commands over SSH from
other machines.

- [Your own commands and protocols](advanced/06_commands_protocols.md),
  with a ready template (`protodemo`).

## Learning and teaching real-time systems

Priorities, CPU budgets, priority inheritance, a watchdog that resets on a
deadlock, latency you can measure: all visible from the shell.

- [Real-time: priorities, budgets, latency](advanced/02_realtime.md).

## What it is not for

- **Linux programs, Python, desktop apps** -- DhruvaOS runs its own kernel
  code (written in vāṇī), not Linux binaries.
- **Video, cameras, HDMI desktops** -- out of scope on the Pi 1 B.
- **Recording sound** -- the Pi 1 B has no audio input.
- **Heavy networking** -- expect about 0.4-0.5 MB/s over WiFi (encryption
  runs in software on a 700 MHz core).

Next: [What you need](what_you_need.md).
