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
