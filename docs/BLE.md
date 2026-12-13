# DhruvaOS Bluetooth Low Energy stack

Status and plan. Started 2026-12-01 with the goal of a full BLE host stack,
written entirely in vani. Since 2026-12-12 a new host core
(`kernel/bt/host/`) runs every layer end to end in QEMU over a virtual
controller; the older central code (`kernel/bt/central.vani`) still drives
the real dongle until the new host is verified on it.

## Hardware

The radio is a USB HCI dongle, a Broadcom part (manufacturer 0x000F,
BD_ADDR 5C:F3:70:...; earlier notes called it CSR-type). It reports HCI
version 6, which is Bluetooth 4.0. It sits behind the LAN9512 hub as USB device 4, so
every transfer is a split transaction. A 4.0 controller supports:

- LE encryption, legacy pairing, and `HCI_LE_Encrypt`, which runs AES-128
  in the controller.
- LE Secure Connections only if the host does the P-256 ECDH itself.
- 27-byte LE ACL buffers: everything above that is fragmented by the host.

Plugging the dongle in reboots the board, a power dip. After reboot the
hub-port re-attach recovery and on-demand scanning keep it stable.

## Host architecture (kernel/bt/host/, 2026-12-12)

| File | Role |
|---|---|
| `bth.vani` | Transport switch (virtual / USB), HCI command execution, event handling, connection table (4), ACL reassembly, L2CAP fixed channels (ATT, LE signalling, SMP), fragmentation to the controller's buffer size, credit flow control |
| `bth_vctl.vani` | Virtual controller below HCI (see Testing) |
| `bth_gatt_db.vani` | GATT server database and ATT server |
| `bth_gattc.vani` | ATT receive dispatch, GATT client |
| `bth_gap.vani` | Advertising, scanning, connect, disconnect |
| `bth_smp.vani` | Security Manager: legacy and Secure Connections pairing, keys, bonds |
| `bth_smp_sc.vani` | SC toolbox: AES-CMAC and P-256 on little-endian values, f4/f5/f6/g2, self-test |
| `bth_svc.vani` | Local services and application callbacks |
| `bth_hid.vani` | HID service (keyboard role) and HOGP host |
| `bth_coc.vani` | L2CAP LE credit-based channels |
| `bth_priv.vani` | Privacy: IRK, ah(), resolvable private addresses |
| `bth_bonds.vani` | Bonds in the critical config store (encrypted under the device key) |
| `bth_cmds.vani` | `ble host / hscan / hconnect / hpair / hdisconnect / bonds` |
| `bth_loop.vani` | `ble loop`, the end-to-end self-test |

One receive path: `bth_poll()` takes the next packet from the controller
and routes it (events to GAP/SMP/flow control, ACL through reassembly to
ATT, signalling or SMP), so traffic of several connections and channels
interleaves. Nothing below `bth_poll()` waits for anything: handlers send
(an L2CAP send that needs controller credits reads the controller itself,
applies only Number Of Completed Packets and keeps the rest for
`bth_poll()`), and HCI commands an event needs (the LTK reply, starting
encryption) are deferred to `bth_pump()`, the top-level step. The kernel's
stack checker proves the call graph acyclic (`#[bounded(N)]` recursion is
not usable on this bare-metal target).

## Layers

| Layer | State |
|---|---|
| HCI transport (commands, events, ACL over USB splits) | done; new host on the dongle verified 2026-12-12: init (27-byte ACL, 15 credits), scan (11 advertisers), connect to a real peripheral, MTU 120, discovery of its 5 services / 18 characteristics incl. 128-bit UUIDs and notify descriptors, disconnect |
| HCI over the virtual controller | done 2026-12-12, QEMU-tested |
| GAP central: scan, connect, disconnect | done (new host: virtual; old code: real dongle) |
| GAP peripheral: advertising (flags, name; scan response with the NUS UUID), accepting connections | done 2026-12-12 (virtual) |
| GAP/GATT mandatory services (Device Name, Appearance, Service Changed) | done 2026-12-12 |
| L2CAP fixed channels, fragmentation/reassembly, credits, signalling (parameter update accepted, others rejected) | done 2026-12-12 |
| L2CAP LE credit-based connection-oriented channels: connect request/response, K-frames with SDU segmentation (MTU 512, MPS 240), credits both ways with replenishment, disconnect, PSM refusal | done 2026-12-12 (`bth_coc.vani`); echo server for tests |
| ATT server: MTU exchange, Find Information, Find By Type Value, Read By Type, Read, Read Blob, Read By Group Type, Write Request/Command, notifications, indications + confirmation, permission and encryption checks | done 2026-12-12 |
| GATT client: MTU, full discovery (16- and 128-bit UUIDs, CCCDs), read incl. long values, write, write without response, subscribe, notifications/indications | done 2026-12-12 |
| SMP legacy pairing: Just Works, Passkey Entry (MITM), STK encryption, LTK/EDIV/Rand distribution both ways, bonds, re-encryption with a bond, Security Request, Pairing Failed reasons | done 2026-12-12; bonds persist across reboots (`ble bonds persist on`, QEMU-tested) |
| SMP LE Secure Connections: Just Works, Numeric Comparison; P-256 ECDH with peer-key validation (CVE-2018-5383), f4/f5/f6/g2, DHKey checks, LTK from f5, SC bonds (EDIV 0, looked up by address) | done 2026-12-12 (`bth_smp_sc.vani`), incl. SC Passkey Entry (20 commitment rounds, one per passkey bit; the passkey as r in the DHKey checks). f4/f5/f6/g2 match the spec's sample data; the passkey round protocol is verified in loopback only (both sides share this code), so a phone pairing is its first independent check |
| Privacy: our IRK, resolvable private addresses for advertising (new one per advertising set), Identity Information / Identity Address distribution both ways (legacy and SC), bonds keyed by identity, peers at an RPA resolved through their IRK | done 2026-12-12 (`bth_priv.vani`); central-side RPA (we connect from our public address) and the controller's resolving list **todo** |

## Profiles and services

| Profile / service | State |
|---|---|
| Device Information (manufacturer, model, firmware), server | done 2026-12-12 |
| Battery (level, read + notify), server | done 2026-12-12 |
| Nordic UART Service (BLE "serial"), server and client | done 2026-12-12 (echo mode for tests; console attachment **todo**) |
| HID service (the board as a BLE keyboard: HID Information, boot keyboard Report Map, input Report + Report Reference, Protocol Mode, Control Point; encryption required) | done 2026-12-12 (`bth_hid.vani`, registered on request) |
| HID over GATT host (BLE keyboard/mouse into the UI through `core/hid_input.vani`, the path USB keyboards take): pairs when the Report Map is refused, classifies keyboard/mouse, subscribes to input reports | done 2026-12-12; combined keyboard+mouse devices are not split by report ID yet |

Classic Bluetooth (BR/EDR: SPP/RFCOMM, A2DP and so on) is not part of BLE
and is not planned.

## Peripheral service and the BLE keyboard (2026-12-12)

`kernel/bt/host/bth_service.vani`: a task of its own (slot 14, best-effort
priority, at most 30% CPU) that owns the host while `ble service on` (stored
in the critical config store, default off for power). It brings the host up
on the USB dongle, registers GAP, GATT, Device Information, Battery, NUS and
HID, advertises as "DhruvaOS" (HID UUID + keyboard appearance) while nothing
is connected, and serves connections: Just Works pairing, bonds and their
CCCD values (persisted with `ble bonds persist on`), NUS echo. `ble type` /
`ble typeln` queue text (512 bytes) that the task sends as HID input reports
once the host is encrypted and subscribed: US English layout (letters,
digits, all ASCII punctuation, space, Tab, Enter, Backspace, Escape); other
bytes are counted and skipped. Timing: the USB host controller (shared with
WiFi) is held for at most 20 ms per pass; passes every 20 ms idle, 4 ms
connected, at most 4 keystrokes per pass. The interactive host commands are
refused while the service runs.

Verified with a Galaxy S24 Ultra (2026-12-12): advertising found, all
services discovered, NUS echo, Just Works and authenticated passkey bonds
(identity address resolved through the phone's IRK), keyboard typing into
Samsung Notes, and a bonded reconnect after a board reboot (bond + CCCD from
the card, no re-pairing). The phone pairs LEGACY with this dongle: Android
appears to withhold Secure Connections from peers whose controller reports
Bluetooth < 4.2 (the BCM20702 reports 4.0); LE Secure Connections is tested
in loopback only.

## Security stance

BLE link encryption is treated as transport hygiene, not as the protection
for anything sensitive:

- Legacy pairing (what is implemented) can be broken by anyone who
  records the pairing exchange; Just Works has no MITM protection at all.
- LE Secure Connections is fixed by the Bluetooth specification to P-256.
  There are unconfirmed reports (December 2026) of weaknesses in P-256 and
  quantum estimates for 256-bit curves have dropped; BLE offers no
  post-quantum option.
- So anything sensitive carried over BLE (a shell over NUS, an upload) is
  to run inside the board's own TLS 1.3 with the hybrid X25519 + ML-KEM-768
  key exchange (as `tlsd` already does over TCP), end to end, on top of
  whatever the link provides.

LE Secure Connections is implemented for interoperability: phones and PCs
require it to pair. Its cryptography comes from kosh packages:

- `vendor/aes` = `vani-aes` v0.2.0: RFC 4493 AES-CMAC added (and the
  kernel's bitsliced S-box, which had drifted from the package, merged
  back into it).
- `vendor/p256` = new `vani-p256` v0.1.0: P-256 ECDH, heap-free, constant
  time (Montgomery field arithmetic, complete addition formulas, Montgomery
  ladder), mandatory peer-point validation. RFC 5903 and the Bluetooth SC
  sample checked. (Repository created locally; not yet on GitHub or kosh.)

f4/f5/f6/g2 are checked against the specification's sample data (as
carried by Linux's SMP self-test, each value reproduced independently with
Python's cryptography before use).

## Testing

**`ble loop`** (QEMU: `test/qemu_ble_loop_test.py`, in the suite) runs the
whole host against itself through the virtual controller
(`bth_vctl.vani`): the controller advertises with its own address, and
connecting to that address creates two linked connections, one where the
kernel is central and one where it is peripheral; ACL data sent on one is
delivered on the other; LE_Start_Encryption raises the LTK request on the
other side and compares the keys, as two real controllers would. 63
checks:

- SMP c1 and s1 against the specification's sample data
- advertising, scan (name, connectable, NUS UUID), connect, disconnect
- MTU exchange, discovery of 6 services incl. 128-bit NUS, reads, error
  responses (invalid handle, write not permitted)
- NUS echo (14 bytes with Write Request, 200 bytes with Write Command)
- Battery notification, Service Changed indication + confirmation
- an attribute that needs encryption refused before pairing, readable after
- legacy: Just Works pairing, bond stored, reconnect and re-encryption
  from the bond without pairing, Passkey Entry with MITM, a wrong passkey
  failing with Confirm Value Failed
- Secure Connections: f4/f5/f6/g2 and P-256 against the spec's sample
  data; Just Works; re-encryption from the SC bond; Numeric Comparison
  (both sides the same 6-digit value, authenticated); Numeric Comparison
  without the user's confirmation failing (0x0C); Passkey Entry (20
  rounds, authenticated); a wrong passkey failing a round's commitment
  (0x04); an off-curve public key refused (DHKey Check Failed)
- HID over GATT: the Report Map refused unencrypted -> pairing -> map read
  and classified as a keyboard -> a key press and release reach the HID
  input queue
- L2CAP credit-based channel: open, a 400-byte SDU (2 K-frames) echoed
  intact, 6 more SDUs through credit replenishment, an unknown PSM refused,
  close on both sides
- privacy: ah() against the spec's sample data; advertising from an RPA
  that resolves with our IRK; pairing with identity exchange; a new RPA,
  and the bond is still found through the IRK and re-encrypts
- no dropped or malformed packets

`ble loop small` makes the controller report 27-byte ACL buffers and 2
credits, like the dongle, so every larger PDU is fragmented and
reassembled and sends wait for credits. (It found the credit-wait stash
too small: 8 slots overflowed while a 400-byte SDU's ~20 fragments came
back; now 48, sized for one maximum SDU, and overflows are counted.) `ble host` shows the host state.

**Real radio:**

- Central role: nearby advertisers will do. `ble host usb`, `ble hscan`
  (connectable ones are marked), `ble hconnect <addr>` (connects, MTU,
  full discovery), `ble hdisconnect` (new host); the older `ble scan` /
  `ble connect` still work.
- Peripheral role and pairing need a central that can be controlled: a
  second USB Bluetooth dongle on the development PC driven by BlueZ (the
  PC has no Bluetooth controller today; its "wireless" mouse and keyboard
  use a proprietary 2.4 GHz receiver), or a phone running nRF Connect.
