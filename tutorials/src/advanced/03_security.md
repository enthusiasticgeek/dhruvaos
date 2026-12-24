# The security model

## What protects what

| Layer | Mechanism |
|---|---|
| Kernel images | Ed25519 signature (plus optional SLH-DSA, post-quantum); anti-rollback security version; A/B slots with automatic fallback |
| Network updates | TLS 1.3, X25519 + ML-KEM-768 hybrid key exchange, mutual Ed25519 authentication |
| Remote login | SSH with Ed25519 keys only, `mlkem768x25519-sha256`, strict key exchange (Terrapin-safe) |
| Secrets at rest | sealed with a per-device key provisioned once (`test/devkey_provision.py`) |
| The card | optional media encryption (ChaCha20-Poly1305 with tamper detection), `crypto on` |
| Users | passwords as salted PBKDF2 hashes; capabilities per user; Unix file permissions and attributes |
| Network | stateful firewall, inbound denied by default; ICMP and SYN rate limits |
| Memory | kernel memory protection; per-task page tables; stack guard pages; tasks that fault are contained |

## Rules worth knowing

- **Root has every capability.** Give daily users only what they need
  (`/config/capabilities`).
- **Secrets need the device key.** Without it, passwords and WiFi
  credentials stay in RAM only, and the console says so.
- **Reserved pins and the serial console cannot be taken away** by any
  command, so remote recovery always remains possible.
- **The access point never starts at boot**, and every AP session ends by
  itself.
- `seclog` records logins, refusals and updates; `incident` summarises what
  changed or was refused.

## The device key

Secrets (passwords, WiFi credentials, SSH keys) are sealed with a key burned
once into the chip's one-time-programmable memory from your PC
(`test/devkey_provision.py`). `devkey status` says whether the board has it;
`devkey migrate` re-seals secrets stored before the key existed. Burning is
permanent -- keep the PC-side copy of the secret safe and private.

## Where settings are kept: the critical-config store

Settings that must survive anything live outside the filesystem, in the
**critical-config store**: raw blocks on the SD card, two copies of
everything, each entry with its own checksum. This holds the WiFi and access
point credentials, the SSH key and password tables, Bluetooth link keys, the
`mqtt ha` broker and login, and so on. A crash in the middle of a write
leaves the other copy intact. Secrets in it are sealed with the device key.

`critconfig list` shows every entry (names and sizes, never the values) and
how full the store is. From the real board, after `mqtt ha` saved its
broker and password:

```text
dhruva> critconfig list
  wifi_ssid (plain, 18 bytes)
  wifi_password (encrypted, 10 bytes)
  ...
  ble_service (plain, 3 bytes)
  mqtt_ha (plain, 14 bytes)
  mqtt_ha_pw (encrypted, 13 bytes)
critconfig: 33 of 62 entries in use
dhruva> devkey status
devkey: provisioned, root fingerprint 28B9B0EBB31798FD, keys derived
devkey: encrypted critconfig entries: 15 under the device key, 0 under the legacy key
```

The store holds **62 entries in two banks**. Until 2026-12-24 it held 31,
and this board had used every one of them, so new settings were silently
not kept. The second bank uses blocks of its own, so:

- an older kernel (after a rollback to the other slot) still reads the
  first 31 entries and never touches the second bank. It can change its own
  entries but can't add new ones, and nothing is lost when the newer kernel
  boots again;
- a write only rewrites the bank that holds the entry, so writes take no
  longer than before;
- a full store now says so: `critconfig: table full (62 entries in use) --
  not stored`, and commands like `mqtt ha` report that their setting is
  "used until reboot but not kept".

`test/qemu_critconfig_banks_test.py` fills the store past 31, reboots,
corrupts one and then both copies of the second bank, and (with `--old-elf`)
boots a kernel from before the change on the same card.

## Memory protection

On by default: `memprot` (kernel memory), `pagetables` (a page table per
task from the next boot), guard pages under every task stack. A task that
touches memory it may not use is stopped and logged; the rest of the system
keeps running. Turning these off is for diagnosis only.

## Audits

`docs/SECURITY_AUDIT.md` lists the published attacks checked against each
protocol stack (KRACK and FragAttacks for WiFi, Terrapin for SSH, TCP and
DNS spoofing, Bluetooth pairing attacks) and what was fixed. Parsers of anything that comes from outside — the
network, USB devices, the SD card — check every length against the buffer
it is copied into.

Next: [adding a shell command](04_add_command.md).
