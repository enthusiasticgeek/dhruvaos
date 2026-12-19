# Protocol-stack CVE audit (2026-12-19)

Each network-facing stack was checked against the published vulnerability
classes that apply to it. "Fixed" items landed in the commit that added this
file; "OK" items were already handled (where the code does it is named so the
next audit can re-check quickly); "Open" items are known and not yet done.

## WiFi / WPA2 (kernel/wifi/link.vani, wpa.vani)

| Class | Result |
|---|---|
| KRACK, pairwise key reinstall (CVE-2017-13077) | OK: after association every EAPOL-Key goes to the group-key handler, which refuses pairwise messages; a retransmitted 4-way message 3 never reinstalls the PTK |
| KRACK, group key reinstall (CVE-2017-13080) | **Fixed**: a retransmitted group message 1/2 carrying the installed GTK reset group replay tracking. Now answered (2/2) but the same key is never reinstalled |
| EAPOL replay counter | OK: `wpa_replay_counter_greater` (strictly greater) on message 3 and group message 1 |
| FragAttacks: plaintext data accepted (CVE-2020-26140/26143) | OK: unprotected data frames are dropped (`wifi_link_parse_mpdu`) |
| FragAttacks: A-MSDU injection (CVE-2020-24588) | OK: A-MSDU frames dropped |
| FragAttacks: fragment cache / mixed key (CVE-2020-24586/24587) | OK: fragmented frames dropped (no reassembly) |
| CCMP PN replay | OK: per-TID and group PN windows, advanced only after the MIC verifies |
| Hardware-decrypted frames | OK: trusted only when the RX descriptor says the chip decrypted it with no ICV error |

## TCP/IP, DHCP, DNS (kernel/net/)

| Class | Result |
|---|---|
| DNS reply overrun (AMNESIA:33 / NAME:WRECK class) | **Fixed**: the UDP length (up to ~1500 bytes) was copied into a 512-byte array -- any host on the LAN could crash the board during a lookup. Replies over 512 bytes are now dropped |
| DNS hostname overrun | **Fixed**: a hostname over 63 characters overran a 64-byte array (`nslookup`, also from ssh) |
| DNS spoofing (RFC 5452) | **Fixed**: replies must come from the queried server, port 53, and echo the question exactly; random 16-bit ID was already in place. **Fixed** (same day): each lookup uses a random source port (49152-65535) and lookups are serialized (DNS_LK) -- the query state was shared, so concurrent lookups (NTP + `nslookup`) could corrupt each other |
| DNS compression-pointer loops | OK: names are skipped structurally, pointers never followed (vendor netstack) |
| IPv4 header options / IHL | OK: `ipv4_header_is_well_formed` (version 4, IHL 5) before TCP's fixed offsets |
| TCP payload bounds | OK: data offset and payload checked against the received length and the caller's buffer |
| Blind RST (CVE-2004-0230, RFC 5961) | OK: only an exactly in-sequence RST closes a connection |
| TCP window from unvalidated segments | **Fixed**: in ESTABLISHED the peer window is taken only from an exactly in-sequence segment (RFC 9293 3.10.7.4); an off-path host knowing the 4-tuple could stall a connection with a zero window |
| Firewall filter copy | OK: copy clamped to 512 bytes (parser reads headers only) |

## Bluetooth classic and BLE (kernel/bt/host/)

| Class | Result |
|---|---|
| KNOB, BR/EDR key size (CVE-2019-9506) | **Fixed**: the host never read the negotiated key length. It now reads it after every Encryption Change and drops a link with fewer than 16 bytes. A controller that cannot report it (unknown command) gets a warning and keeps the link, as on Linux |
| LE key size downgrade (KNOB-LE / BLUFFS class) | **Fixed**: 16-byte keys required (was the spec minimum, 7) |
| Invalid-curve attack (CVE-2018-5383) | OK: `p256_ecdh` validates the peer point (`p256_point_valid`) |
| Passkey reflection (CVE-2020-26558) | **Fixed** for the initiator role (peer echoing our public key is refused). The responder generates its key after the peer's, so it cannot be reflected |
| BlueBorne L2CAP config overflow (CVE-2017-1000251) | OK: configuration options are bounded TLVs (`l2br_config_req`) |
| BlueBorne SDP continuation leak (CVE-2017-0785) | OK: the continuation offset indexes the current response, bounded by its length |
| BIAS (CVE-2020-10135), BLUFFS (CVE-2023-24023) | Open, hardware-limited: the BCM20702 dongle is Bluetooth 4.0, without BR/EDR Secure Connections, so links use P-192 keys (type 4). A 4.2+ controller with Secure Connections Only mode would close these |
| SweynTooth / BrakTooth | Controller firmware (link layer / LMP), not host code |

## SSH (kernel/net/sshd.vani, vendor/ssh)

| Class | Result |
|---|---|
| Terrapin (CVE-2023-48795) | OK: strict KEX (kex-strict-s-v00) with sequence-number resets. **Fixed** (hardening): clients without strict KEX are refused (OpenSSH 9.6+ / PuTTY 0.80+ needed) |

## Next audit targets

TLS server (tlsd), MQTT client, SCP, the USB descriptor parsers (a malicious
USB device), and DharaFS on-card metadata (a tampered SD card). Continuous
fuzzing of every protocol parser under QEMU would catch the overrun class
found here automatically.
