# When something goes wrong: diagnosis

## The quick health check

```text
$ diagnose
```

heap use, scheduler counters, interrupts, mutex waits, the power supply
(`under_voltage now=0 since_boot=0` — anything else means a weak supply,
the most common cause of strange Pi behaviour), CPU load.

## Who uses the CPU and memory?

```text
$ tasks          # state, CPU ticks, stack headroom, budgets, lock counters
$ profile        # CPU use by task over the profile period
$ heap           # kernel heap and per-subsystem arenas
```

## The board reset by itself

After a watchdog or hang reset the boot log prints the reason and the last
interrupt entries. Ask again any time:

```text
$ resetreason
$ blackbox             # the previous boot's last interrupts (where the CPU was)
$ blackbox console     # the previous boot's last console output
```

`blackbox console` is the flight recorder: the console ring buffer sits in
RAM that is never cached and survives the reset, so you see the lines the
board printed just before it died. The health monitor's verdict names the
task that hung and, for a deadlock, the task it was waiting for.

## A fatal error

```text
$ crashlog       # the last fatal error: type, address, registers, task
$ incident       # what changed, failed or was refused, in one report
$ seclog         # logins, refusals, updates
```

## Network trouble

```text
$ wifi           # link state, signal, rates
$ wifi link      # detailed
$ ifconfig
$ netstat        # ARP cache and TCP connections
$ fw status      # the firewall's drop counters
```

`net` tells you which network carries the traffic and whether the internet
answers or only the local network; `netlog` shows every change of the
connection since boot (and earlier ones in `/logs/netlog-*.log`).

**Up on the console, gone on the network.** If the board answers on the
UART but nothing reaches it over WiFi (no ping, `ip neigh` on the PC says
FAILED), look at `wifi link`. A `replay_drop` counter that keeps climbing
means the board is dropping the access point's broadcasts. That includes
ARP and IPv6 neighbour discovery, so nothing can find it, although its
unicast link still works. This is what the real board did on 2026-12-24
after the access point changed its group key twice:

```text
wifi: group key rekey handled (keyid=1, reply 2/2 sent)
wifi: group key rekey handled (keyid=2, reply 2/2 sent)
wifi: replay drop GROUP pn=000000000001 stored=000000001D31 fc0=0x08 retry=0
...
wifi link: UP bssid=C8:A7:0A:C6:DD:78 own=80:1F:02:AA:14:60
  tx=321 rx_ok=12598 keepalives=0 replay_drop=1394 mic_fail=1 ...
```

The cause was one replay counter shared by every group key. Frames still
sent under the old key, with high numbers, made every frame under the new
key look old. Each key ID has its own counter now (`wifi selftest`:
"group replay per key ID"). If you ever see this pattern again,
`wifi drop` on the console re-joins with fresh keys; automatic re-join
takes it from there.

**Link up, nothing gets through.** Once, on 2026-12-26, the real board's
link stayed "up" after a deauthentication and two re-joins, but every
unicast frame failed the MIC (its pairwise keys no longer matched the
router's) and nothing could be sent, until a reboot. The board now notices
this by itself: when 16 unicast frames in a row fail the MIC, or nothing
unicast arrives for 60 s and the router does not answer an ARP request,
the link is declared dead. The WiFi dongle is reset (its firmware is
reloaded) and the board re-joins. `wifi breakkey` (test builds only)
breaks the pairwise key on purpose. On the real board:

```text
$ wifi breakkey
wifi breakkey: unicast frames now fail the MIC; the detector should reset the link
netlog: 2026-12-26T14:24:26Z wifi: no unicast frame from the router for 85 s, and it did not answer ARP -- link dead: resetting the dongle and re-joining
wifi link: DOWN (reason=7) -- netif back on wired/loopback
USB: re-enumerating the WiFi dongle (asked by the WiFi layer)
...
USB: RTL8188CU firmware loaded and started
...
wifi: link down -- joining automatically (attempt 3)
wifi join: CONNECTED (4-way handshake complete, TK/GTK installed)
DHCP: BOUND ip=192.168.1.239 server=192.168.1.1
```

About 40 s from the detection to the new lease. `wifi link` counts these
resets (`dead_link_resets=`). `wifi mgmtlog` keeps the last 16
management frames other than beacons and probes, so after any drop it
shows what the router sent before it.

**The board can't reach one PC, but the PC reaches the board.** `ping
<pc>` on the board says `could not resolve`, while other hosts answer and
the PC's own SSH session works. That PC is missing broadcasts, so it never
sees the board's ARP request. A PC whose WiFi driver lost its group key in
the same kind of rekey does exactly that (seen 2026-12-24 with an
`rtl8xxxu` USB adapter). On the PC, `avahi-resolve -4 -n <other host>.local`
times out too. Re-joining the PC's WiFi fixes it (NetworkManager:
`nmcli connection up <connection>`). Since 2026-12-24 the board also
learns the address of any host that ARPs it (RFC 826), so a PC that has
talked to the board recently is reachable even while it misses
broadcasts.

**Two devices with the same address.** Before the board uses an address
from DHCP it asks the network, three times, whether anyone has it already
(RFC 5227). If someone answers, the board turns the address down and asks
for another one (QEMU, a second host answering for 10.0.2.15):

```text
DHCP: checking that 10.0.2.15 is free (ARP probes, RFC 5227)
DHCP: 10.0.2.15 is already used by 02:00:00:00:00:78 -- declined (DHCPDECLINE), new request in 10 s
DHCP: asking for another address
DHCP: checking that 10.0.2.15 is free (ARP probes, RFC 5227)
DHCP: BOUND ip=10.0.2.15 server=10.0.2.2
```

Later, if another device starts using the board's address, the board
keeps it and says who did it:

```text
ARP: address conflict: 02:00:00:00:00:78 also claims 10.0.2.15 -- defended (announcement sent), address kept
$ acd
acd: address conflict detection (RFC 5227) on
  declined (in use while probing): 1, conflicts while bound (defended): 2
  last conflict: 10.0.2.15 claimed by 02:00:00:00:00:78
```

Find that MAC address in your router's client list: that device has a
fixed address inside the DHCP range. The board keeps its address on
purpose: it must stay reachable for kernel updates, and giving the address
up would let any device on the network take it off-line. `acd off` skips
the probing (about 4-7 s at each new lease) until the next reboot.

## File system trouble

```text
$ fsstat               # space, log position, garbage collection
$ fsrepair             # check and repair (root); run it after an unclean power cut if files look wrong
$ catchup              # a garbage-collection pass now
$ sdckpt               # crash checkpoints an earlier failure saved on the card
```

**Bursts of `SD: read wedge detected` with `stale FIFO word(s)`.** Two
tasks drove the card controller at once. Every SD transfer must come from
the task holding the DharaFS mutex, and `tasks` counts any that don't:

```text
lock assert: SD I/O without the DharaFS mutex 5064x, last task 14 block 8240
mutex 3: free, waiters none; longest hold 19037 ms by task 4 (ended at tick 6674697)
```

This is the real board on 2026-12-24, while a phone paired over BLE: the
Bluetooth task (14) saved the bond to the critical-config blocks
(8224-8271) without the mutex while garbage collection (task 4) was using
the card under it. That gave 51 controller resets, a 2 s stall, and a
failed pairing. Since then every critical-config access takes the mutex,
and the Bluetooth saves wait for a moment when it is free. Any `lock
assert` line is a bug: report the task and block it names.

Right after a boot, writes may be refused for a few seconds ("recovery scan
still in progress"): the file system is finding the end of its log. Wait and
retry; nothing was written.

## USB trouble (WiFi dongle, Bluetooth, keyboard)

```text
$ usbstat              # controller state
$ usbhubpowercycle     # power the USB hub off and on: every device enumerates again
$ wificreds            # do the stored WiFi credentials decrypt? (hashes only, never the secret)
```

## Seeing more at boot

`bootlog verbose` shows the full boot diagnostics on the console (kept
across reboots; `bootlog quiet` again). `bootdebug on` runs about 90
early-boot self-tests at the next boots -- slow, for diagnosis only.

## Latency trouble

```text
$ latency start 10
$ latency show
```

measures how late a 10 ms periodic task wakes up and names the task that
held a lock longest. See [Real-time](../advanced/02_realtime.md).

That completes the intermediate part. Next:
[Building from source](../advanced/01_build_profiles.md).
