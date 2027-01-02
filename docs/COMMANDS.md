# DhruvaOS command reference

Every command the DhruvaOS shell accepts, grouped by area. The shell runs
on the UART console (115200 8N1 on the Pi 1 Model B; `-serial stdio`
under QEMU) and, when enabled, over SSH. Type a command and press Enter.
An unrecognized word prints a short hint.

`docs/DHRUVAOS_MANUAL.md` explains the system behind these commands
(scheduler, memory model, boot), and `docs/DHARAFS_MANUAL.md` covers the
filesystem. When this page and the code disagree, the code wins. Each
command prints its own `usage:` line when given wrong arguments.

## Conventions

- `<x>` is required, `[x]` is optional, `a|b` means one of them.
- **Capabilities.** Commands that change the system need a capability
  that the logged-in user must hold. Root (uid 0) holds all of them.
  Reading status (no argument) is usually open to every user.

  | Capability | Covers |
  |---|---|
  | `CAP_SYS` | reboot, shutdown, fault injection, scheduler and cache settings |
  | `CAP_UPDATE` | kernel and stage0 updates, slot selection, WiFi firmware keys |
  | `CAP_KEYS` | users, device key, critical config, credentials, TLS keys |
  | `CAP_NET_ADMIN` | WiFi, Bluetooth, firewall, network services |
  | `CAP_FS_ADMIN` | `chown`, `fsrepair`, `sdcheck` |
  | `CAP_AUDIT` | security log, crash log, black box, incident report |

- Settings described as "persisted" are stored in the critical config
  store on the card and survive a reboot. Everything else returns to its
  default after a reboot.

## Login and users

| Command | What it does |
|---|---|
| `login <root\|uid> <password>` | Log in on the console. On first boot the shell asks you to set the root password with `passwd root <password>` (8+ characters; the password is not echoed). The console logs out after a period of inactivity. |
| `logout` | End the console session. |
| `passwd <uid> <new_password>` | Set or change a password (root, or the user themself). Stored as a salted PBKDF2-HMAC-SHA256 hash; 8+ characters; weak passwords are refused. |
| `su <user> [<gid> <password>]` | Switch identity. Wrong passwords lock the account out after 3 tries. |
| `exit` | Leave `su` and return to the identity from before the first `su`. |
| `id` | Show the current uid and gid. |
| `who` | Logged-in sessions: tty0 (UART), tty1 (HDMI keyboard), ssh0 (SSH). |
| `users` | List user names. |
| `useradd <name> <uid>` | Add a user name: `a-z0-9_-`, up to 15 characters, starting with a letter, uid > 0. |
| `userdel <name>` | Remove a user name. |
| `sshkey add <uid> <ssh-ed25519 AAAA...\|64-hex-key>` / `sshkey rm <uid>` / `sshkey list` | Manage Ed25519 public keys for SSH login. |

## Files (DharaFS)

| Command | What it does |
|---|---|
| `ls [prefix]` | List every path starting with `prefix`, or all paths. `ls /dev` lists device files. |
| `cat <path>` | Print a file, permission-checked as the current user. `cat /dev/<name>` reads a device. |
| `catv <path>` | Like `cat`, and also check the SHA-256 written by `writev`. Prints `INTEGRITY FAILURE` on a mismatch. |
| `write <path> <text>` | Create or replace a file (mode 0644, owned by the current user). |
| `writev <path> <text>` | Like `write`, and also store `<path>.sha256` for `catv`. |
| `rm <path>` | Delete a file. |
| `mv <old-path> <new-path>` | Rename. Atomic across a power loss. |
| `log <name> <text>` | Append a line to `/logs/<name>-NNNN.log`. Rolls over to a new numbered file near 3.5 KB. |
| `chmod <path> <mode-decimal>` | Set the mode in decimal, e.g. `420` = 0644 = `rw-r--r--`. Owner or root only. |
| `chown <path> <uid> <gid>` | Change the owner. Root only. |
| `attr <path> [<immutable\|append\|system> <on\|off>]` | Show or set attributes. Owners may set `immutable`/`append`; only root clears them. |
| `verify <path>` | Check `<path>` against an Ed25519 signature in `<path>.sig`. |
| `stream write <path> <bytes> [seed]` / `stream read <path> [seed]` / `stream rm <path>` | Large files stored as 4 KB segments behind a manifest. A crash mid-write keeps the previous version. `write` stores a test pattern; `read` verifies it when given the seed. |
| `bulk` / `bulk info` / `bulk ls` / `bulk verify <name> [seed]` / `bulk rm <name>` / `bulk format` / `bulk fill <name> <bytes> [seed]` | The bulk store for files of megabytes to hundreds of gigabytes, in its own partition (docs/BULK_STORE.md). `ls` shows each file's size and SHA-256. `verify` reads the whole file and checks every block's CRC and the SHA-256. `format` (root) starts an empty store in milliseconds. `fill` (test builds only) writes a pattern file. Over SSH: `scp -O file user@board:/bulk/name`. |
| `audio` / `audio tone <hz> [ms]` / `audio play </bulk/name \| stream>` / `audio vol <0..100>` | Sound out of the 3.5 mm jack (PWM + DMA, services/audio.vani). `tone` plays a sine; `play` a PCM WAV (8/16-bit, mono/stereo, 8000..48000 Hz) from the bulk store or a stream at its own rate. Any console key stops playback. Prints frames played and underruns. |
| `audio mic [s]` / `audio rec </bulk/name \| stream> <s> [rate]` / `audio gain [0..48]` / `audio stream <a.b.c.d:port \| [v6]:port> [rate] [vad]` / `audio stream stop` | Microphone (I2S on the P5 header, hal/audio.vani audio_in_*), needs CAP_MIC; on/off written to the security log (MIC). `mic`: peak/rms dBFS once a second. `rec`: 16-bit mono WAV, default 16000 Hz. `gain`: capture gain in dB (default 24). `stream`: UDP to the PC, 20 ms datagrams with sequence and sample index (receiver: test/mic_recv.py), IPv4 or IPv6, its own task. `vad`: speech only (voice activity detection, kosh package vad): 200 ms pre-roll, start/end flags per utterance (receiver: `test/mic_recv.py --utterances DIR`, or the assistant loop `test/voice_loop.py`). Tutorial "A microphone". |
| `audio vad [s]` | The voice detector on the microphone, live (16 kHz, 20 ms blocks): each utterance's start and end, once a second the level, the learned noise floor and the state. For setting `audio gain` and checking the room. CAP_MIC. |
| `audio testsignal <tone \| bursts>` | QEMU only: what the simulated microphone hears -- the steady 440 Hz tone at -40 dBFS (default) or speech-like bursts (every 2 s: 1.2 s at -60 dBFS, 0.8 s of the tone). Refused on a real microphone. |
| `audio listen <port> [from <host>]` / `audio listen stop` / `audio listen` | Play a stream from the PC through the 3.5 mm jack (the voice assistant's answer), CAP_NET_ADMIN (opens the UDP port). Same datagrams as `audio stream` (sender: test/audio_send.py, a WAV or a tone), IPv4 or IPv6; jitter buffer by sample index, lost datagrams played as silence and counted, 200 ms prebuffer, the jack given back between streams; `from` accepts one sender. |
| `audio out [jack \| bt <addr>]` / `audio selftest` | Where every sound plays (services/audio_ep.vani, the audio endpoint layer): the 3.5 mm jack or a Bluetooth speaker (A2DP source fed with PCM; the stream stays up between sounds, rate converted to 44.1/48 kHz). `audio vol` applies to every output. `selftest`: the rate converter. |
| `protodemo [port]` | Test builds: a template for your own TCP protocol (app/protodemo.vani). Answers PING, UPTIME, ECHO <text>, QUIT on one connection (default port 7000); see the tutorial "Your own commands and protocols". |
| `busdemo spi <byte>...` / `busdemo i2c scan` / `busdemo i2c write <addr> <byte>... [pp]` | Test builds, needs CAP_GPIO: SPI (mode 0, CE0 8 / MISO 9 / MOSI 10 / SCLK 11) and I2C (SDA 2 / SCL 3, open drain, bus check first) by bit-banging, ~100 kHz (app/busdemo.vani; tutorial "I2C and SPI on any pins"). `pp` = push-pull test mode for emulators without pull-ups. |
| `fsstat` | Space used, free and reclaimable on the card. |
| `catchup` | Run a filesystem garbage-collection pass now (root). |
| `fsrepair [selftest]` | Check and repair the filesystem (root). |
| `crypto on\|off\|status` | At-rest encryption of the card (ChaCha20-Poly1305 with tamper detection), switched live. |
| `fslock [wide\|narrow]` | How long shell file commands hold the filesystem lock. Diagnostic. |

## System status

| Command | What it does |
|---|---|
| `uptime` | Time since boot. |
| `date` / `date set YYYY-MM-DD HH:MM:SS` / `date utc <unix seconds>` | Show or set the UTC clock (2026-2099). NTP corrects it when reachable. |
| `timezone [<Region/City \| POSIX rule>]` | Show or set the local time zone, e.g. `Asia/Kolkata`, `America/New_York`, `EST5EDT,M3.2.0,M11.1.0` (setting needs CAP_SYS). |
| `ntp` / `ntp sync` / `ntp kick` / `ntp servers <host[:port]> ...` | NTP status, sync now, or set up to 4 servers (none = built-in list). A server may be an IPv6 address or `[ipv6]:port`. |
| `tasks` | Every task: priority, state, CPU use, stack headroom, budget, lock misuse counters. |
| `diagnose` | One-shot health report: heap, scheduler, IRQs, mutex contention, recent activity, kernel-log queue, console counters. |
| `heap` | Kernel heap use. |
| `latency start [period_ms]` / `stop` / `reset` / `show` / `nohz on\|off` | Scheduling-latency measurement. `show` also names the task holding a lock the longest. |
| `profile` / `profile period <5..86400 s>` | CPU profile by task. |
| `watchdog` | Hardware watchdog and health gate state (the watchdog is fed only while no task is hung). |
| `resetreason` | Why the board last reset. |
| `blackbox [live]` | The previous boot's event ring, or this boot's with `live`. |
| `crashlog` | The last fatal error record. |
| `seclog` | Recent security events (logins, refusals, updates). |
| `incident` | Integrity report: what changed, failed or was refused. |
| `bootlog [verbose\|quiet]` | Show boot diagnostics on the console. Default quiet; persisted. |
| `bootdebug [on\|off]` | Run the full set of early-boot self-tests at the next boots. Slow; off in production; persisted. |
| `eval <expr>` | Integer calculator (`+ - * / ( )`). Overflow and divide-by-zero are reported. |
| `bench` | Timing micro-benchmarks of the software crypto paths (CCMP). |
| `ready` | Prints a fixed marker. Scripts use it to confirm the console is in sync. |

## Scheduling and memory

| Command | What it does |
|---|---|
| `prio <task> <0-3>` | Change a task's priority (0 = highest). |
| `budget` / `budget <task> <budget_ms> <period_ms>` / `budget <task> off` | CPU budgets: a task may use at most `budget_ms` of every `period_ms`. |
| `sched [picker linear\|o1]` | Show the scheduler, or choose the task picker. |
| `demo [on\|off]` | The lock-protocol demo tasks (priority ceiling, inheritance). Off on the board. |
| `pagetables [on\|off]` | Per-task page tables from the next boot. |
| `memprot on\|off` | Kernel memory protection (on by default). |
| `cachectl data on\|off` | The CPU data cache. |
| `pmem [test <pages> \| lockprobe]` | Pageable memory for best-effort tasks: status, a write/verify test, or a lock check. |
| `dhdl list` / `dhdl query <name>` / `dhdl set <name> <value>` | Live state of each subsystem (sd, gpio, display, dma, ram, usb, ethernet, wifi, ble, clock, net, ipc, audio, power, update, loglevel), also readable as `/dev/<name>`. Settable (software policy only): `loglevel <mask>`, `net 0\|1` (prefer WiFi / wired), `audio <0..100>` (volume), `update <100..600>` (trial window, s). |

## Power and reset

| Command | What it does |
|---|---|
| `reboot` | Flush the filesystem and restart. |
| `shutdown` | Flush the filesystem and stop, so power can be removed safely. **Always use it before unplugging.** |
| `usbpowercycle` / `usbhubpowercycle` | Reset the USB controller, or cut the root port's VBUS, and enumerate again. |
| `usbhubreset` | Reset the USB hub chip itself (Pi 1B: the LAN9512, via LAN_RUN) and enumerate everything again (root). |

## Kernel updates (A/B slots)

The board keeps two kernel slots and boots the active one. A new kernel is
always written to the inactive slot, checked, and only then activated, so
the running kernel can always be replaced over UART or the network.

| Command | What it does |
|---|---|
| `kernelslot status` / `version` | Active slot, each slot's version and signature state. |
| `kernelslot activate <a\|b>` | Boot that slot next. A slot that fails to boot is rolled back. |
| `kernelslot allowdowngrade` | Allow the next activation to go to an older version. |
| `kernelslot trialwindow [seconds]` | How long a newly activated kernel has to reach the network (DHCP + router) before the board goes back to the previous slot (default and maximum 600, at least 100; kept). `kernelslot status` and `netlog` show the trial. |
| `kernelupload net [port]` | Receive a signed kernel over TLS (default port 4433) into the inactive slot. Dropped connections resume. Use `test/kernel_upload_net.py` on the PC. |
| `update pull https://<address>[:port]/<manifest>` | Pull a kernel update (2026-12-25): fetch a signed SUIT manifest over HTTPS (server certificate from the CA set with `update ca`), check its digest, its EdDSA signature (the `kernelsig` key), that its sequence number is newer than the last one installed, and that it names this board's vendor and class. Then fetch the image it names (a DKU1/DKU2 container) into the inactive slot, where it is verified and activated like `kernelupload net`. `reboot` to run it (trial boot). The server: an IPv4 or `[IPv6]` address, or a host name (looked up with the `net dns` / DHCP servers). `test/suit_manifest.py` makes manifests (`--dku-out`: the signed container too). |
| `update pull <url> [reboot]` (over SSH) | The same from an SSH session (root + CAP_UPDATE): the session ends, the board pulls; `reboot` starts the new kernel once it is installed. |
| `update ca <hex>` / `update status` | The CA the board trusts for update servers (the same trust anchor as `mqtt ca`); pulls, installs, up to date, refused, and the last installed manifest sequence. |
| `kernelupload netresume [on\|off]` | Resume support for `kernelupload net` (default on). |
| `kernelupload net [port] [reboot]` (over SSH) | The same from an SSH session, for a board with no console (root + CAP_UPDATE): the session ends, the board waits for the uploader; `reboot` starts the new kernel once it is verified and activated. `test/realhw_deploy_ssh.py`. |
| `kernelupload netwindow [start_s floor_B_per_s]` | The upload's time window: open at start (default 120 s), extended by every byte received at the floor rate (default 512 B/s), up to 300 s banked, 2 h per upload. RAM setting. |
| `kernelupload stream <len>` / `commit <len> <sha256>` / `sig1\|sig2 <hex>` / `abort` | Upload over the UART. Used by `test/realhw_deploy*.py`. |
| `kernelupload resumebegin\|resumechunk\|resumeverify\|resumestatus\|resumeabort ...` | Chunked, resumable upload over the UART. |
| `kernelsig status` / `setkey <hex64>` / `setslh <hex64>` / `authorize <len> <sha256>` | Kernel-signing public keys (Ed25519, plus SLH-DSA as a post-quantum second signature). |
| `stage0 status` / `stage0 net` | The first-stage boot loader: show it, or replace it with a signed one over TLS (port 4434). |
| `stage0 cfg show` / `stage0 cfg set <key>=<number>` | The firmware's config.txt on the card (one prepared 512-byte sector): show its settings, or add a display setting into its padding (`disable_overscan`, `hdmi_force_hotplug`, `hdmi_group`, `hdmi_mode`, `overscan_left/right/top/bottom`). A key already set is refused (change it on the card). Read back and checked; the firmware reads it at the next reboot. |

## Keys and configuration

| Command | What it does |
|---|---|
| `critconfig list` / `get <key>` / `set <key> <value> [--encrypted]` | The critical config store: settings that must survive a reboot, outside the filesystem, two copies of everything. `--encrypted` seals the value with the device key. Holds 62 entries in two banks (31 before 2026-12-24); `list` ends with how many are in use, and a full table says so. |
| `devkey status` / `devkey migrate` | The per-device key (provisioned from the PC with `test/devkey_provision.py`). |
| `wificreds` | Check that the stored WiFi credentials decrypt and match (prints hashes, never the secrets). |
| `wifikey begin <len>` / `chunk <hex>` / `commit <len> <sha256>` / `abort` | Load the WiFi firmware/key blob over the UART. |

## Networking

| Command | What it does |
|---|---|
| `ifconfig` | Interfaces: MAC, IP address, DHCP state. |
| `wifi rxq [on\|off]` | The WiFi interrupt-driven receive queue (on by default): state, transfers, drops, interrupts. |
| `ethrx [on\|off]` | The wired NIC's interrupt-driven receive queue (on by default; parked automatically while the WiFi station carries the traffic). |
| `net` | Host name, preference, which network carries the traffic and the address, whether the internet answered (or only the local network), DNS servers, the cable's link, WiFi. |
| `net prefer wifi\|wired` | Prefer WiFi (default; the cable is the fallback) or the Ethernet port whenever it has a link (WiFi is left and joins again when the cable goes). Kept across reboots. |
| `net dns auto\|<ip> [<ip>]` | DNS servers: from DHCP (`auto`, default) or the ones given (the second is tried when the first does not answer). Kept across reboots. |
| `hostname [name]` | The board's name (default `dhruvaos`; letters, digits, `-`): sent to the router with DHCP so it lists the board by name. Kept across reboots. It is also the mDNS name: `<name>.local`. |
| `mdns` / `mdns on\|off` / `mdns selftest` | Multicast DNS (on by default, kept): the board answers as `<hostname>.local` (IPv4 and IPv6 addresses) and advertises its SSH server (`_ssh._tcp`, DNS-SD), on whatever network it is on. Probes the name first; on a conflict it becomes `<name>-2.local`. `off` sends goodbyes. `selftest`: crafted messages through the receive path. |
| `acd` / `acd on\|off` / `acd selftest` | IPv4 address conflict detection (RFC 5227, on by default): a new DHCP address is probed with ARP before use (about 4-7 s), declined if another host has it (a new request follows 10 s later), announced twice, and defended afterwards (the address is kept). Shows the state, how many addresses were declined and how many conflicts were defended, and who had it. `off` (RAM only): use new addresses without probing. |
| `syslog` / `syslog <address>[:port]` / `syslog off` / `syslog test` | Remote syslog: every new kernel-log and security-log line also goes to a collector as an RFC 5424 message over UDP (IPv4 `a.b.c.d[:port]` or `[IPv6][:port]`, port 514 by default; kept across reboots). `test` queues a test message and a kernel-log line. Status: sent, lost (a log ring wrapped before the line was sent), send failures. |
| `wg` / `wg genkey` / `wg pubkey` / `wg address <ip>/<prefix>` / `wg peer <public key> <endpoint> <net>/<prefix> [keepalive s]` / `wg psk <base64> [<peer key>]` / `wg psk off [<peer key>]` / `wg peer remove <key>` / `wg listen <port>` / `wg cookie [auto\|on\|off]` / `wg up` / `wg down` / `wg selftest` | WireGuard (up to 4 peers; initiator and responder): a key pair (the private key stored encrypted with the device key), the board's tunnel address, the server (public key, `a.b.c.d:port` or `[IPv6]:port`, the tunnel range it routes, keepalive), connect / disconnect (kept across reboots), an optional preshared key (stored encrypted), status (handshake age, packets sent / received / dropped, roaming). The board follows the server to a new address or port once an authenticated message comes from there. Traffic to the peer's range goes through the tunnel; every service works through it. `selftest`: handshake and data vectors from an independent implementation. |
| `wg pq` / `wg pq key` / `wg pq peer <slot> <file> [port]` / `wg pq on\|off\|now` / `wg pq interval <s>` / `wg pq selftest` | Post-quantum WireGuard (net/wgpq.vani): a fresh preshared key agreed with ML-KEM-768 every 120 s (30-3600), installed on both sides, then a handshake with it; while on, no WireGuard handshake with that peer until the first key exists. `key`: the board's static ML-KEM key (seed stored encrypted), public key to /wgpq.pub for scp. `peer`: the PC's wgpq.pub (sent with scp), its hash stored so a changed file is refused. PC side: test/wgpq_peer.py. `selftest`: every message against the PC implementation's known answers. |
| `coap` / `coap on` / `coap off` | CoAP server (RFC 7252) on UDP 5683 and the All-CoAP-Nodes group 224.0.1.187, kept across reboots: `/.well-known/core` (discovery), `/sensors/temp`, `/sys/uptime`, `/sys/info`, `/sys/status` (CBOR map, Content-Format 60), read-only (writes get 4.05). IPv4 and IPv6. `coap` shows requests, duplicates answered from the cache, multicast, malformed, resets. |
| `snmp` / `snmp on` / `snmp off` / `snmp user <name> <auth pass> <priv pass>` / `snmp user remove` / `snmp contact <text>` / `snmp location <text>` | SNMPv3 agent on UDP 161 (IPv4 and IPv6), read-only, kept across reboots. Only authPriv: HMAC-SHA-256-192 + AES-128 (net-snmp `-l authPriv -a SHA-256 -x AES`); v1/v2c refused. One user; passwords 8-64 characters, turned into keys localized to the board's engine ID and stored encrypted (the passwords are not kept). Serves system (sysDescr, sysUpTime, sysName = host name, sysContact, sysLocation), ifTable (the active interface), snmp counters, snmpEngine and usmStats. `snmp` shows the engine ID, boots, time, user, and counters for answered, reports, refused writes and each refusal reason. |
| `mcast` | Multicast groups (IPv4 and IPv6, incl. the solicited-node groups) the board reports with IGMPv3/MLDv2, the querier version heard, counters. |
| `netlog` | The network log: every change of the connection (network used, address, router, DNS, wired link, internet reachable or local network only, kernel trial boots). The last 16 lines; all of them in `/logs/netlog-*.log` (rotating, 4 KB x 4). |
| `mqtt pub <broker-ip>[:port] plain\|tls\|mtls [q0\|q1\|q2] <topic> <message>` | Publish to an MQTT broker at QoS 0, 1 (default) or 2: plain TCP (1883), TLS 1.3 with the broker's certificate checked against the trusted CA, or mutual TLS with the board's certificate (8883). Reports "acknowledged" (q1) / "delivered exactly once" (q2) only after the PUBACK / PUBCOMP, else UNCONFIRMED. Console only (takes the network). |
| `mqtt sub <broker-ip>[:port] plain\|tls\|mtls [q0\|q1\|q2] <topic> [seconds]` | Subscribe and print each message (`mqtt: <topic> <payload>`) for the given time (default 30 s); QoS 2 delivered exactly once (retransmissions suppressed). Ends with the count per QoS. |
| `mqtt burst <broker-ip>[:port] plain\|tls\|mtls [q0\|q1\|q2] <topic> <count>` | Publish `count` numbered messages (`seq=<i>/<count>`) on one connection; reports sent / confirmed / unconfirmed. |
| `mqtt stats` | MQTT counters since boot: sent, PUBACK, PUBREC, PUBCOMP, unconfirmed; received per QoS, duplicates suppressed, malformed. |
| `mqtt ca <64-hex>` | The CA public key a TLS broker's certificate must be signed by (`test/tls_pki.py ca-pubkey`). Kept. |
| `mqtt ha <broker>[:port] [plain\|tls\|mtls] [<user> <password>]` | Home Assistant MQTT discovery: a background task (doesn't take the network, sshd keeps running) publishes 4 retained sensor configs (uptime, CPU temperature, CPU busy, heap) under `homeassistant/sensor/<host>/`, `online`/`offline` (MQTT will) on `dhruvaos/<host>/availability` and a JSON state every 30 s. Plain TCP (port 1883 by default), TLS 1.3 with the broker's certificate checked against `mqtt ca`, or mutual TLS with the board's certificate (8883 by default); IPv4 or `[IPv6]`. Kept across reboots (the password encrypted with the device key). Retries 5 s up to 60 s; 90 s without a word from the broker ends the session. |
| `mqtt ha on\|off\|status` | Start or stop it (`off` publishes `offline` and disconnects), or show the broker, the session's own broker, port and mode, sessions, messages and the last failed step (TCP connect, TLS handshake, CONNECT refused, publishing). |
| `ipc` / `ipc selftest` | Message queues and event groups in use (depth, receiver, sent/received, full, timeouts), and per task its critical sections (`cs_enter`/`cs_exit`): count, longest, waits attempted inside. The self-test runs a producer task against the shell, checks the critical-section rule (no wait inside) and that `task_spawn_usr` refuses priorities 0, 4 and 255. |
| `app` / `app start templog [s]` / `app start jitter` / `app start pipeline` / `app start workers` / `app start bank [racy]` / `app start swarm [3..48]` / `app bootcount` | The example applications of the tutorials "Your own tasks", "Shared data under stress" (bank: 4 workers + auditor, critical sections) and "Many tasks" (swarm: up to 48 periodic tasks, rate-monotonic). Not in product builds. |
| `netstat` | ARP cache and TCP connections; the session sender's retransmit counters and, while a session is open, its congestion window, RTT and RTO; DHCP and DNS replies that reached the parsers. |
| `ping <a.b.c.d>` | ICMP echo. |
| `nslookup <hostname> [server]` | DNS lookup. The server may be `a.b.c.d[:port]`, an IPv6 address or `[ipv6]:port`; default: the DHCP/`net dns` server, else one from IPv6 router advertisements. With no A record, AAAA is asked and an IPv6 answer is printed (and usable by commands that take a host). |
| `fw status` / `fw list` / `fw flush` / `fw default <allow\|deny>` / `fw add <allow\|deny> <any\|icmp\|tcp\|udp> <src_ip\|any> <dst_port\|any>` | Packet filter (8 rules). |
| `sshd start\|stop\|status\|fingerprint` | SSH server (logins with Ed25519 keys from `sshkey`). |
| `tlsd status\|keygen\|pubkey\|client <hex64>\|certbegin\|certchunk <hex>\|certend\|serve [port]` | TLS 1.3 server keys, certificate and listener. |
| `tcpsink [port]` | Accept a TCP stream and count it (throughput test). |
| `tcpecho`, `udpecho`, `tlsecho`, `httpecho`, `mqttecho <text>` | Loopback self-tests of each protocol. |
| `tcprtx` | Prove TCP retransmission works by dropping the first SYN. |
| `sshtest` | SSH protocol self-test. |

## WiFi

The board joins the network in `wifi_ssid`/`wifi_password` (critical config; the password stored encrypted) by
itself at boot, and joins again with backoff if the link drops.

| Command | What it does |
|---|---|
| `wifi` | Link state, signal, rates, counters. |
| `wifi join` / `wifi drop` | Join now / leave. |
| `wifi link` | Detailed link report (includes `dead_link_resets`: links found dead and reset). |
| `wifi breakkey` | Test builds: break the pairwise key so the dead-link detector resets the link. |
| `wifi autojoin [on\|off]` | Join at boot and after drops (default on; persisted). |
| `wifi setup [ble [minutes 1-30 \| off]]` | Set WiFi credentials from a phone over Bluetooth LE. |
| `wifi maxrate [<1-54 Mb/s>\|off]` | Highest rate offered at the next join. |
| `wifi listen <channel 1-14>` | Listen on one channel and log what is heard. |
| `wifi rxstats` / `wifi mgmtlog` | Receive counters / the last 16 management frames other than beacons and probes. |
| `wifi rxdiag [reset]` / `wifi rxdiag crc on\|off` / `wifi rxdiag promisc on\|off` | Per-frame receive accounting and capture options. |
| `wifi rxhw on\|off` | Decrypt in the radio chip (default on) or in software. |
| `wifi selftest` | Frame and crypto self-tests (no radio needed). |
| `wifi reg <hex addr> [hex value]` / `wifi reg8 ...` | Read, or write and read back, one radio chip register below 0x1000 (32-bit or 8-bit). Diagnosis only. |
| `wifi ap config <ssid> <passphrase 8-63> [channel 1-11]` | Set up the access point. Stored encrypted. |
| `wifi ap test [seconds 10-600]` | Run the board as an access point (192.168.4.1, with DHCP) for a limited time, then return to the home network automatically. Never starts at boot. |
| `wifi ap stop` / `wifi ap` | Stop the access point early / show its state and counters. |
| `wifi ap security [wpa2 \| transition \| wpa3]` | Access point security, kept across reboots (default `wpa2`). `transition`: WPA2-PSK and WPA3-SAE side by side, management frame protection (802.11w) capable; `wpa3`: SAE only, PMF required. Shows SAE commits/confirms/failures, dropped unprotected management frames, SA Queries and the last exchange's timing (password element, our commit, our confirm). Change it while the access point is stopped. |
| `wifi ap selftest` | Runs a whole simulated WPA3 station against the access point's code (no radio): SAE with the IEEE 802.11-2020 J.10 vectors, a wrong password, the AKM-8 4-way handshake with GTK + IGTK, a forged deauthentication, the SA Query, a protected deauthentication. |
| `wifi ap saepw` | Test builds: length and SHA-256 of the passphrase SAE holds while the access point runs (compare with `printf %s <passphrase> \| sha256sum`). |
| `wifi ap saevec m\|p\|r\|k\|s\|x\|y <value>` / `go` | Test builds: one SAE exchange with given inputs (addresses, password, secrets, the peer's commit), printed for an independent implementation (`test/qemu_sae_interop_test.py`). |
| `wifi ap saebench` | Test builds: what SAE's pieces cost on this CPU (field multiply, Legendre symbol, square test, CSPRNG, hashing, scalar multiplication). |
| `ip6` / `ip6 on\|off` / `ip6 selftest` | IPv6 (on by default): the link-local and SLAAC addresses (RFC 7217 interface IDs), routers, DNS servers from router advertisements, neighbors, counters (translated TCP/UDP, drops by reason). `off`/`on` is kept across reboots. `selftest`: hostile frames and the firewall decisions for IPv6. |
| `ping6 <ipv6-address> [count]` | Ping over IPv6 (default 3). |
| `fw6 add <allow\|deny> <any\|icmp6\|tcp\|udp> <prefix/len\|any> <port\|any>` / `fw6 list` / `fw6 flush` | IPv6 address rules (8, RAM). Port rules with source `any` in `fw` already cover IPv6 peers; with no rule, the stateful policy shared with IPv4 decides. Neighbor Discovery is never filtered. |
| `router on` / `router off` | Share the wired uplink (Ethernet port) with the access point's stations: IPv4 forwarding + NAT, from the next `wifi ap test` (RAM setting, default off). |
| `router wired on [gateway]` / `router wired off` / `router wired test <host> <udp-port> <tcp-port>` | Sides swapped: devices on the Ethernet port (192.168.5.0/24; DHCP .10-.13, ARP and ping on 192.168.5.1) reach the network through the board's WiFi, NAT as above. No default gateway is offered unless `gateway` is given, so a PC plugged in keeps its own default route. Needs the board on WiFi and `net prefer wifi`. `test`: a simulated wired station (QEMU). |
| `router` | Router state, the Ethernet port's link (cable in? speed, MAC), counters and live connections. |
| `router test <host-ip> <udp-port> <tcp-port> [dhcp]` | Self-test with a simulated station behind the router: UDP and TCP through the NAT to echo servers on `<host-ip>`, plus TTL/fragment/ICMP-error cases (QEMU: `10.0.2.2` is the PC). `dhcp`: the router fetches its own uplink address. |

## Bluetooth

| Command | What it does |
|---|---|
| `ble service [on\|off]` | Run the board as a BLE keyboard plus Nordic UART echo, advertising as "DhruvaOS" (persisted; default off). |
| `ble type <text>` / `ble typeln <text>` | Type on the paired host through the BLE keyboard (`typeln` adds Enter). |
| `ble sc [only\|any]` | Show or set LE pairing security: `only` refuses legacy pairing (a peer must offer LE Secure Connections), `any` accepts legacy too (the default). Each pairing logs what the peer asked for. |
| `ble bonds [load\|save\|forget\|persist on\|off]` | Bonded devices. Keys are stored encrypted under the device key. |
| `ble hscan [seconds]` | Scan for BLE devices. |
| `ble hconnect <AA:BB:CC:DD:EE:FF> [public\|random]` / `ble hpair [sc\|legacy]` / `ble hdisconnect` | Connect as central, discover services, pair, disconnect. |
| `ble hadv [seconds] [display] [kbd]` | Interactive peripheral session (advertise, serve, log pairing). |
| `ble host [usb\|virt]` | BLE host state; start it on the USB dongle or the virtual controller. |
| `ble loop [small]` | Full BLE stack self-test against a virtual controller. |
| `ble trace [on\|off]` | Print every L2CAP frame. |
| `bt` / `bt on\|off` | Classic Bluetooth status / power. |
| `bt inquiry [s]` / `bt pair <addr>` / `bt keys [forget]` | Discover and pair classic devices. |
| `bt play <addr> [seconds] [tone Hz]` / `bt stop` | Stream audio (A2DP, SBC) to a speaker or headset. |
| `bt sink on\|off` | Act as an audio sink. |
| `bt trace on\|off` / `bt reset` / `bt loop` | Debugging and self-test. |
| `sbc test\|bench` | SBC/mSBC audio codec check and timing. |

## Display, input, GPIO

| Command | What it does |
|---|---|
| `ui status` / `ui display off\|console\|desktop` / `ui hid on\|off` / `ui res auto\|<w> <h>` | HDMI output mode, USB keyboard/mouse input and resolution. |
| `fb init <w> <h> <bpp>` / `fb status` / `fb fill <x> <y> <r> <g> <b>` | Raw framebuffer access. |
| `hid poll\|status` | USB keyboard/mouse. |
| `gpio` / `gpio <pin> in\|out\|read\|write <0\|1>\|pull none\|up\|down` | GPIO pins 0-53. |
| `gpio claim\|release <pin>` | Reserve a pin for a task. |
| `gpio bb [precise] <program>` / `gpio run [precise] <file>` | Bit-bang a timed pin program, inline or from a file: `set` / `clr` / `low` / `float` (open drain) / `sample` / `delay` / `wait` / `loop ... end`. |
| `i2c` / `i2c [bus] open [hz]\|close\|scan` / `i2c [bus] read <addr> <n>` / `i2c [bus] get <addr> <reg> [n]` / `i2c [bus] write <addr> <byte>...` | I2C with the hardware controller (bus 1 = BSC1, GPIO 2/3; 10-400 kHz; up to 16 bytes each way; `get` = register read with a repeated START; `0xFF*8` repeats a byte). Status needs nothing; the rest CAP_GPIO. Pins held while open (hal/i2c.vani; tutorial "I2C and SPI with the hardware controllers"). |
| `spi` / `spi [bus] open [hz] [mode]\|close` / `spi [bus] xfer [cs0\|cs1] <byte>...` | SPI with the hardware controller (bus 0 = SPI0, GPIO 7-11; 4 kHz-32 MHz, mode 0-3; full duplex, up to 64 bytes). Status needs nothing; the rest CAP_GPIO (hal/spi.vani). |

## Developer and test commands

These exist for testing and diagnosis. Some halt or stress the system on
purpose.

| Command | What it does |
|---|---|
| `rxdiag` | UART receive diagnosis after a stalled `kernelupload stream`: time since the last received byte, overrun count. |
| `fault alloc\|write\|irqburst\|netdrop\|stuck\|stuckceiling\|stuckmutex <n>` | Inject a fault. `alloc` halts the system on purpose. |
| `fault contain [on\|off]` / `fault spawn <n>` / `fault conline <1-16>` | Fault containment and console stress tests. |
| `fault nap <1-60000>` | The shell sleeps that many ms in one call, outside every lock, and prints how long it took. Checks that the overrun supervisor (shell bound 10 s) leaves a voluntary sleep alone (test/qemu_overrun_test.py). |
| `fault busy <100-10000>` | Starts a priority-3 task that computes without sleeping for that many ms, then parks; the shell waits it out and prints the rounds done. `watchdog` must stay healthy: a new task in a slot unused since boot is not a hung task (2027-01-01 real-board reset; test/qemu_watchdog_health_test.py). |
| `fault wakestorm [seconds]` | Event-wake storm: 3 tasks in event waits, 1 in plain 50 ms sleeps, 2 tasks waking random targets every 1-7 ms. Reports wakes delivered, the worst wake-to-run latency, the shortest plain sleep (never under 50 ms: a wake ends only an event wait) and the health verdict (test/qemu_wakestorm_test.py). |
| `trace on [seconds]` / `trace off` / `trace` / `trace save [path]` | Record every task switch and interrupt (with start time and duration) for 1-60 s (default 2) into an 8192-event RAM ring; `save` writes it as a Chrome / Perfetto trace (JSON, default `/trace.json`, a stream: fetch with `scp`) -- open it in ui.perfetto.dev: one lane per task, one for interrupts. Off: no cost but one load per switch. |
| `fault canary` | Clear the shell task's own stack canary for 100 ms, then restore it: the timer tick must note the breach and the maintenance task print `CANARY <mask> <tick>` and log it (core/irqnote.vani). Harmless. |
| `stream` / `stream rm <path>` | Stream counters (segments written/read/deleted, commits, deletes refused) and a cleanup still pending; `rm` removes a stream, or without a manifest every leftover segment of that path (all indices of both sets). |
| `tlsd ccselftest` | TCP congestion control arithmetic against hand-computed RFC 5681 / 6298 / 6582 values. Harmless. |
| `tlsd txdrop N` / `tlsd rxdrop N` | Test-only loss: skip every Nth new outgoing data segment / drop every Nth received stream frame (0 = off, RAM only). |
| `tlsd cctrace on\|off` | One console line per congestion event: fast retransmit, partial ACK, timeout, go-back resend, recovery end. |
| `sdcheck <block> [reads]` | Repeated reads of one SD block (root). |
| `sdclock <hz>` | SD clock (100 kHz-50 MHz; default 25 MHz). |
| `sdmb on\|off\|status\|test [batch]` | SD multi-block transfers: mode and a write/read-back test. |
| `sdckpt`, `sentdump`, `lrdump` | Dump crash checkpoints saved on the card by earlier failures. |
| `usbstat` | USB controller register state. |

## From the PC

Scripts in `test/` drive the board from a Linux PC:

| Script | Purpose |
|---|---|
| `test/realhw_probe.py "<cmd>" 0` | Send one command over the UART. |
| `test/realhw_deploy_net.py <image>` | Upload and activate a kernel over the network. |
| `test/kernel_upload_net.py` | Signed TLS kernel upload (used by the above). |
| `test/devkey_provision.py` | Provision the device key. |
