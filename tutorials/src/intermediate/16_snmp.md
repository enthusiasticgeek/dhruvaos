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
$ snmp user monitor auth-pass-1 priv-pass-1
snmp: localizing the keys to this engine (SHA-256 over 1 MiB per password)...
snmp: user set; net-snmp: snmpget -v3 -l authPriv -u <name> -a SHA-256 -A <auth> -x AES -X <priv> <board> sysUpTime.0
$ snmp on
```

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
