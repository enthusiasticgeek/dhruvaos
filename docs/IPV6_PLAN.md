# IPv6 on DhruvaOS (plan and status, 2026-12-23)

The user asked for IPv6 "for everything available in the network stack":
the board's own addresses, ping, DNS, NTP, SSH/SCP, the TLS server and
client, MQTT, network kernel updates, the firewall, and the access point /
router.

## Where the stack starts from

Every layer above Ethernet is IPv4-shaped: TCP connection slots, UDP/TCP
endpoints, ARP, the firewall rules, DNS, NTP, the router's connection table
store 32-bit addresses and parse headers at fixed offsets (L4 at byte 34).
The October 2026 scoping estimated ~13,000 lines to convert it all. Those
are also the modules that were hardened, fuzzed and board-tested this month
(netfuzz, clientfuzz, tlsc deep fuzz, MQTT QoS, SSH-only updates).

## Design: native IPv6 below, an internal translator under TCP/UDP

```text
             sshd  tlsd  tlsc/mqtt  scp  dns  ntp  kernelupload    (unchanged)
                 \    |      |       |    |    |    /
                  TCP / UDP / endpoints (32-bit addresses, unchanged)
                               |
            IPv4 frames  <---->+<----> translator (net/ipv6.vani)
                               |        IPv6 peer <-> stand-in 0.255.x.y
                               |        checksums recomputed, MSS sized
             ARP <-- IPv4      |        IPv6 firewall (stateful) first
                               |
            native IPv6 (net/ipv6.vani): ICMPv6, Neighbor Discovery,
            router advertisements, SLAAC, DAD, neighbor cache, ping6
                               |
                    Ethernet (WiFi / LAN9512 / usb-net / access point)
```

1. **Native IPv6 core** -- what only IPv6 has: EtherType 0x86DD, the IPv6
   header and extension-header walk, ICMPv6 (echo, errors, Packet Too Big),
   Neighbor Discovery (NS/NA, RS/RA, solicited-node multicast), duplicate
   address detection, SLAAC with RFC 7217 stable-privacy interface IDs (a
   secret from the CSPRNG kept in the critical config store, never the MAC),
   default routers and prefixes from RAs (lifetimes honoured), RDNSS (RFC
   8106) for DNS, a bounded neighbor cache with states, `ping6`, `ip6`.
2. **The translator** -- each IPv6 peer gets a stable stand-in IPv4
   address from 0.255.0.0/16 ("this network": RFC 1122 forbids it as a
   destination on any wire, so it can never collide with a real peer),
   from a bounded table (LRU, an entry pinned while a TCP connection or
   endpoint uses it). Received IPv6 TCP/UDP to one of the board's
   addresses: checksum verified, IPv6 firewall applied, frame rewritten in
   place as IPv4 from the stand-in, and the ordinary receive path continues.
   Sent IPv4 to a stand-in: rewritten as IPv6 (source = the board's address
   of matching scope), L4 checksum recomputed over the IPv6 pseudo-header.
   ARP lookups of a stand-in resolve through the neighbor cache to the IPv6
   next hop (the peer if on-link, else the default router). TCP MSS for a
   stand-in peer is 1440 (the IPv6 header is 20 bytes longer). This is the
   CLAT half of 464XLAT (RFC 6877), inside one host: every hardened TCP/UDP
   service gets IPv6 without being rewritten.
3. **IPv6 policy** -- the IPv6 firewall runs before translation: inbound
   only to listening services and established flows; ICMPv6 filtered as RFC
   4890 recommends (NDP only with hop limit 255 from the link; echo
   rate-limited); extension headers: Hop-by-Hop / Destination options with
   only padding are skipped, anything needing processing, and Routing
   type 0, is dropped (RFC 5095); fragments are dropped and counted
   (reassembly is a later step -- TCP/DNS/NTP do not need it here).
4. **Names and time** -- DNS AAAA queries (`nslookup6`/name resolution
   returns IPv6), DNS servers from RDNSS; NTP to an IPv6 server.
5. **Access point and router** -- the board advertises a ULA prefix
   (RFC 4193, random per board) on its access point and wired-inside port:
   phones and PCs on the board's own networks get IPv6 and reach its
   services (SSH to fdXX::1). IPv6 internet for them needs an IPv6 uplink;
   the home network has none (link-local only), so routing/NPTv6 to an
   uplink waits for one -- documented, not silently missing.
6. **Hardening** -- netfuzz IPv6 cases (extension-header chains, NDP
   options with length 0 -- the classic infinite loop -- RA floods, neighbor
   cache exhaustion, Packet Too Big storms), every parser bounds-checked,
   every table bounded, every rate limited and counted.

## What is NOT converted, and why

- The stage0 recovery loader's network update stays IPv4 (a small separate
  stack in the bootloader; the kernel's SSH-only update works over IPv6).
- DHCPv6 address assignment: SLAAC + RDNSS cover the home/QEMU/AP cases;
  stateless DHCPv6 (information request) only if a network advertises "O"
  without RDNSS.
- IPsec / mobile IPv6 / multicast routing: not in scope.

## Testing

- QEMU (`-netdev user,ipv4=on,ipv6=on` -- naming only `ipv6=on` turns
  IPv4 OFF: prefix fec0::/64, host fec0::2, DNS fec0::3): SLAAC address, DAD, ping6 the host, TCP and UDP to the PC over
  IPv6 (MQTT to Mosquitto on ::1, TLS), DNS AAAA, the firewall, fuzz cases.
- Board: the home network is link-local only, so board <-> PC over fe80::
  (WiFi, and the eno1 cable), and the phone on the board's access point
  with the board's ULA prefix.

## Order

1. Native core + `ping6` + `ip6` (QEMU, then board link-local).
2. Translator: TCP/UDP services over IPv6 (SSH, MQTT/TLS, DNS AAAA, NTP).
3. Firewall + fuzzing.
4. RAs on the access point / wired-inside port.
5. Board tests; tutorials.

## Status (2026-12-23)

| Area | State | Test |
|---|---|---|
| Link-local + DAD, SLAAC (RFC 7217 IIDs), routers, RDNSS, neighbor cache | done | `qemu_ipv6_test` |
| `ip6`, `ping6` (global and link-local) | done | `qemu_ipv6_test` |
| Translator (TCP/UDP through the hardened IPv4 services) | done | `qemu_mqtt_test`, `qemu_ipv6_test` |
| MQTT plain / TLS 1.3 / mTLS, X25519MLKEM768, QoS 2 over IPv6 | done | `qemu_mqtt_test` (47 checks, both families) |
| Firewall: same stateful policy for IPv6; `fw6` prefix rules | done | `ip6 selftest` in `qemu_ipv6_test` |
| Hostile input: zero-length ND options, off-link RA, extension headers, fragments, checksums, cache exhaustion, echo flood | done | `ip6 selftest` |
| DNS over IPv6 (server `[addr]:port`, RDNSS fallback) and AAAA (as a stand-in, CNAMEs followed) | done | `qemu_ipv6_test` (fake server on `[::1]`) |
| NTP over IPv6 (`ntp servers [addr]:port`) | done | `qemu_ipv6_test` |
| Inbound IPv6: SSH (key + password), ping6 both ways | done on the real board over WiFi link-local (12-23) | board |
| Kernel update over IPv6 (signed TLS upload, trial boot, confirm) | done on the real board: 255.7 KiB/s, same link-local after the reboot (stable secret) | board, `realhw_deploy_ssh.py --host-key-alias` |
| RAs with a ULA prefix (RFC 4193 from the board secret) on the access point (subnet 1) and wired-inside port (subnet 2); router lifetime 0; NS/NA, RS->RA, echo on the port | done; wired port verified in QEMU (`router wired test`); on the board the RAs go out (counter), PC-side reception being checked; access point needs a phone | `qemu_router_test` |
| Stage0 recovery loader | IPv4 only, by design (see above) | -- |

QEMU caveat: slirp relays DNS for fec0::3 only to an IPv6 nameserver in
the host's resolv.conf. Without one, queries to fec0::3 go unanswered,
which is why the test uses its own server on `[::1]`.

