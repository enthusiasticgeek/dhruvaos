# DhruvaOS Bluetooth Low Energy stack

Status and plan. Started 2026-12-01 with the goal of a full BLE host stack,
written entirely in vani.

## Hardware

The radio is a USB HCI dongle, a CSR-type part. It reports HCI version 6,
which is Bluetooth 4.0. It sits behind the LAN9512 hub as USB device 4, so
every transfer is a split transaction. A 4.0 controller supports:

- LE encryption, legacy pairing, and `HCI_LE_Encrypt`, which runs AES-128
  in the controller.
- LE Secure Connections only if the host does the P-256 ECDH itself.

Plugging the dongle in reboots the board, a power dip. After reboot the
hub-port re-attach recovery and on-demand scanning keep it stable.

## Layers

| Layer | State |
|---|---|
| HCI transport (commands, events, ACL over USB splits) | done |
| GAP central: scan (`ble scan`) | done |
| GAP central: connect by address + GATT dump + disconnect (`ble connect AA:BB:..`) | done 2026-12-01 (kernel/ble/central.vani) |
| GAP peripheral: advertising, accepting connections | **todo (phase 1)** |
| GAP/GATT mandatory services (Device Name, Appearance, Service Changed) | **todo (phase 1)** |
| L2CAP fixed channels (ATT, signalling: connection parameter update) | done |
| L2CAP LE credit-based connection-oriented channels | **todo (phase 7)** |
| ATT | done |
| GATT client: discovery, read, write, notifications (CCCD) | done |
| GATT server: request handling, notifications | done (needs peripheral role to be reachable) |
| SMP legacy pairing (Just Works, Passkey), encryption, bonding | **todo (phase 3)** |
| SMP LE Secure Connections (P-256 ECDH, AES-CMAC f4/f5/f6/g2) | **todo (phase 4)** |
| Privacy (RPA, IRK resolution), white list, multiple connections | **todo (phase 8)** |

## Profiles and services

| Profile / service | State |
|---|---|
| Nordic UART Service (BLE "serial"), server and client | **todo (phase 2)** |
| HID over GATT host (BLE keyboard and mouse into the UI HID queue) | **todo (phase 5)** |
| Device Information, Battery (client and server) | **todo (phase 6)** |

Classic Bluetooth (BR/EDR: SPP/RFCOMM, A2DP and so on) is not part of BLE
and is not planned.

## Testing

QEMU has no Bluetooth, so every BLE test runs on the real board.

- **Central role:** nearby advertisers will do. `ble scan` marks the
  connectable ones, and `ble connect <addr>` connects, dumps GATT, and
  disconnects.
- **Peripheral role and pairing:** these need a central that can be
  controlled. Options:
  - a second USB Bluetooth dongle on the development PC, driven by BlueZ
    test scripts (the PC has no Bluetooth controller today; its "wireless"
    mouse and keyboard use a proprietary 2.4 GHz receiver);
  - a phone running nRF Connect.
