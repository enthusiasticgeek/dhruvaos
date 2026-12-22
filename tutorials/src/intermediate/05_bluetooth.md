# Bluetooth: keyboard, phone setup, audio

You need a Broadcom-based USB Bluetooth dongle.

## Set up WiFi from your phone

```text
$ wifi setup ble
```

The board advertises for a few minutes (`wifi setup ble 10` for 10). Pair
with it from a BLE app on the phone (for example nRF Connect) and write the
SSID and passphrase to the setup service. The board only accepts them over
a **bonded, encrypted** link, stores them sealed with the device key, and
joins. If it refuses, the console says which link check failed.

> **Which dongle:** Android phones only use LE Secure Connections with a
> Bluetooth **4.2 or newer** controller. With an older (4.0) USB dongle the
> phone pairs the weaker legacy way, and the board refuses to take WiFi
> credentials over it (`ble: pairing request ... sc 0` on the console). Use
> a 4.2+ dongle for this, or set up WiFi through the board's own access
> point instead.

## The board as a Bluetooth keyboard

```text
$ ble service on
```

The board advertises as "DhruvaOS". Pair it from a PC or phone like any
keyboard (follow the console if it asks to confirm a passkey), then:

```text
$ ble typeln Hello from the Pi
```

types the text on the paired device. The setting persists across reboots;
`ble bonds` lists paired devices (their keys are stored encrypted).

## Play audio on a Bluetooth speaker

```text
$ bt on
$ bt inquiry 10                 # find the speaker; note its address
$ bt pair AA:BB:CC:DD:EE:FF
$ bt play AA:BB:CC:DD:EE:FF 10 440    # a 440 Hz tone for 10 seconds
$ bt stop
```

Audio streams with A2DP using the SBC codec, encoded on the Pi itself.
The stream runs at a high priority under a CPU budget, so it neither
stutters during WiFi activity nor starves other tasks.

Next: [the access point](06_access_point.md).
