# SNMP: monitoring the board from a network manager

SNMP is what network monitoring tools speak: Zabbix, LibreNMS, PRTG,
Nagios, Cacti and plain `snmpget`/`snmpwalk` all read devices through it.
The board runs an SNMP **agent**: it answers questions about itself
(uptime, name, interface and traffic counters). It is not a manager, and
it never queries other devices.

## Secure only

The board speaks **SNMPv3 with authentication and privacy (authPriv)** and
nothing else:

- every message carries an HMAC-SHA-256 tag (RFC 7860), so nobody can
  forge or alter a request or an answer;
- every request and answer is encrypted with AES-128 (RFC 3826), so nobody
  on the network can read what was asked or answered;
- SNMPv1 and v2c are refused. Their "community string" is a password sent
  in clear text with every request.

The agent is **read-only**. A Set request gets `noAccess`.

## Set it up

One user, with an authentication password and a privacy password (8 to 64
characters each, no spaces):

```text
$ snmp user monitor <auth password> <privacy password>
snmp: localizing the keys to this engine (SHA-256 over 1 MiB per password)...
snmp: user set; net-snmp: snmpget -v3 -l authPriv -u <name> -a SHA-256 -A <auth> -x AES -X <priv> <board> sysUpTime.0
$ snmp on
```

Making the keys takes about 20 seconds on a Raspberry Pi 1. It happens
once per `snmp user`; afterwards each request costs a few milliseconds.
The passwords are not stored. RFC 3414 turns each one into a key
*localized* to this board's engine ID: SHA-256 over a megabyte of the
password, then hashed with the engine ID. Only those keys are kept, and
they are encrypted under the device key. A key copied off one board is
useless on another. `snmp user remove` deletes the user; until there is
one, every request is refused.

Optional descriptive fields:

```text
$ snmp contact ops@example.org
$ snmp location garage shelf 2
```

`snmp on`, the user and these fields are kept across reboots; `snmp off`
stops the agent and closes UDP 161.

## What the board answers

| Group | OID | Objects |
|---|---|---|
| system | 1.3.6.1.2.1.1 | sysDescr, sysObjectID, sysUpTime, sysContact, sysName (the host name), sysLocation, sysServices |
| interfaces | 1.3.6.1.2.1.2 | ifNumber, and one ifTable row for the active interface (wlan0, ap0 or eth0): index, name, type, MTU, MAC address, admin/oper status, octets and packets in and out |
| snmp | 1.3.6.1.2.1.11 | snmpInPkts, snmpInBadVersions, snmpInASNParseErrs |
| snmpEngine | 1.3.6.1.6.3.10.2.1 | engine ID, boots, time, maximum message size |
| usmStats | 1.3.6.1.6.3.15.1.1 | the six USM error counters (wrong digests, unknown users, ...) |

Get, GetNext and GetBulk all work, so `snmpwalk` lists everything.

## From a PC

These are from the real board, a Raspberry Pi 1 on WiFi. The PC has
net-snmp installed (`apt install snmp`; `MIBS=""` keeps the output
numeric without MIB files):

```text
$ snmpget -v3 -l authPriv -u monitor -a SHA-256 -A <auth> -x AES -X <priv> 192.168.1.239 \
      1.3.6.1.2.1.1.1.0 1.3.6.1.2.1.1.3.0 1.3.6.1.2.1.1.5.0
iso.3.6.1.2.1.1.1.0 = STRING: "DhruvaOS on Raspberry Pi 1 Model B"
iso.3.6.1.2.1.1.3.0 = Timeticks: (210395) 0:35:03.95
iso.3.6.1.2.1.1.5.0 = STRING: "dhruvaos"
```

That took 0.15 s, including discovery. A walk:

```text
$ snmpwalk -On -v3 -l authPriv -u monitor -a SHA-256 -A <auth> -x AES -X <priv> 192.168.1.239 1.3.6.1
.1.3.6.1.2.1.1.1.0 = STRING: "DhruvaOS on Raspberry Pi 1 Model B"
.1.3.6.1.2.1.1.2.0 = OID: .1.3.6.1.4.1.32473.1
.1.3.6.1.2.1.1.3.0 = Timeticks: (210441) 0:35:04.41
.1.3.6.1.2.1.1.4.0 = ""
.1.3.6.1.2.1.1.5.0 = STRING: "dhruvaos"
.1.3.6.1.2.1.1.6.0 = ""
.1.3.6.1.2.1.1.7.0 = INTEGER: 72
.1.3.6.1.2.1.2.1.0 = INTEGER: 1
.1.3.6.1.2.1.2.2.1.1.1 = INTEGER: 1
.1.3.6.1.2.1.2.2.1.2.1 = STRING: "wlan0"
.1.3.6.1.2.1.2.2.1.3.1 = INTEGER: 71
.1.3.6.1.2.1.2.2.1.4.1 = INTEGER: 1500
.1.3.6.1.2.1.2.2.1.6.1 = Hex-STRING: 80 1F 02 AA 14 60
.1.3.6.1.2.1.2.2.1.7.1 = INTEGER: 1
.1.3.6.1.2.1.2.2.1.8.1 = INTEGER: 1
.1.3.6.1.2.1.2.2.1.10.1 = Counter32: 120404
.1.3.6.1.2.1.2.2.1.11.1 = Counter32: 668
.1.3.6.1.2.1.2.2.1.16.1 = Counter32: 57656
.1.3.6.1.2.1.2.2.1.17.1 = Counter32: 418
.1.3.6.1.2.1.11.1.0 = Counter32: 23
.1.3.6.1.2.1.11.3.0 = Counter32: 0
.1.3.6.1.2.1.11.6.0 = Counter32: 0
.1.3.6.1.6.3.10.2.1.1.0 = Hex-STRING: 80 00 7E D9 05 70 E3 F1 AB 00 00 00 00
.1.3.6.1.6.3.10.2.1.2.0 = INTEGER: 1
.1.3.6.1.6.3.10.2.1.3.0 = INTEGER: 2104
.1.3.6.1.6.3.10.2.1.4.0 = INTEGER: 1400
.1.3.6.1.6.3.15.1.1.1.0 = Counter32: 0
.1.3.6.1.6.3.15.1.1.2.0 = Counter32: 0
.1.3.6.1.6.3.15.1.1.3.0 = Counter32: 0
.1.3.6.1.6.3.15.1.1.4.0 = Counter32: 2
.1.3.6.1.6.3.15.1.1.5.0 = Counter32: 0
.1.3.6.1.6.3.15.1.1.6.0 = Counter32: 0
.1.3.6.1.6.3.15.1.1.6.0 = No more variables left in this MIB View (It is past the end of the MIB tree)
```

Over IPv6 (the board's link-local address, through the PC's WiFi
interface), a wrong password, SNMPv2c, and a write:

```text
$ snmpget -v3 -l authPriv -u monitor -a SHA-256 -A <auth> -x AES -X <priv> \
      "udp6:[fe80::b52a:3cb0:1c57:15f0%wlx5cf370243a37]" 1.3.6.1.2.1.1.5.0
iso.3.6.1.2.1.1.5.0 = STRING: "dhruvaos"
$ snmpget -v3 -l authPriv -u monitor -a SHA-256 -A wrong-password-1 -x AES -X <priv> 192.168.1.239 1.3.6.1.2.1.1.5.0
snmpget: Authentication failure (incorrect password, community or key)
$ snmpget -v2c -c public 192.168.1.239 1.3.6.1.2.1.1.5.0
Timeout: No Response from 192.168.1.239.
$ snmpset -v3 -l authPriv -u monitor -a SHA-256 -A <auth> -x AES -X <priv> 192.168.1.239 1.3.6.1.2.1.1.5.0 s other
Error in packet.
Reason: noAccess
```

The board's view afterwards:

```text
$ snmp
snmp: agent on UDP 161, SNMPv3 only, read-only, authPriv (HMAC-SHA-256-192 + AES-128)
  engine ID 80007ED90570E3F1AB00000000, boots 1, time 2157
  user monitor
  messages 43, answered 36, reports 6, writes refused 1
  refused: v1/v2c 1, malformed 0, unknown engine 5, unknown user 0, not authPriv 0, wrong digest 1, outside time window 0, decryption 0
```

"unknown engine 5" counts the discovery requests: net-snmp sends one
before its first real request each run.

## How the security works

- **Engine ID:** `80 00 7E D9 05` followed by the board's serial number
  (the RFC 3411 format with enterprise number 32473, which IANA reserves
  for examples and documentation).
- **Engine boots and time:** boots counts reboots and is kept in the
  config store; time is seconds since boot. A request must carry the
  board's boots and a time within 150 seconds of its own, so a captured
  request cannot be replayed later or after a reboot.
- **Discovery:** a manager first sends an empty request and the board
  answers with a Report carrying its engine ID, boots and time. net-snmp
  and pysnmp do this by themselves.
- **Refusals** answer with the RFC's Report, if the request asked for one:
  unknown engine, unknown user, a level below authPriv, a wrong digest
  (a wrong auth password), a time outside the window, or a decryption
  failure (a wrong privacy password). The time report is authenticated,
  so the manager can trust the time in it. `snmp` shows a counter for
  each reason.

## How it was tested

`test/qemu_snmp_test.py` (QEMU, 40 checks) drives the agent with three
independent managers:

- one written from the RFCs for the test (`test/snmp_v3.py`, its key
  localization checked against pysnmp and against RFC 3414 A.3.2);
- net-snmp's `snmpget` and `snmpwalk` with SHA-256 and AES;
- pysnmp, when it is installed.

It checks, over IPv4 and IPv6:

- discovery;
- that answers are encrypted (no plaintext on the wire);
- the whole walk, in order, ending with endOfMibView;
- GetBulk;
- the noSuchObject and noSuchInstance exceptions, and Set refused;
- every refusal Report;
- that SNMPv2c gets no answer;
- after a reboot: engineBoots went up by one, and the old boots value is
  refused.

The BER/DER encoding is a new kosh package, `vani-ber` (X.690, 103 host
checks against pyasn1).

## Limits

- One user, no VACM views: the user reads everything listed above.
- No traps or informs: the board only answers.
- The ifTable row counts all frames the network stack handled, not per
  interface.
