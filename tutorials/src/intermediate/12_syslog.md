# Remote syslog: the board's logs on your log server

The board keeps two logs on its SD card: the kernel log (critical events,
faults) and the security audit log (logins, refusals, key and password
changes, updates). With remote syslog every new line of both also goes to
a log collector on your network, as a standard RFC 5424 message over UDP
(RFC 5426). rsyslog, syslog-ng, Graylog, Loki's syslog receiver and most
NAS boxes accept it as they are.

## Turning it on

```text
$ syslog 192.168.1.73
$ syslog [fd12:3456::73]:5514
```

An IPv4 address, or an IPv6 address in brackets, and optionally a port
(514 by default). The setting is kept across reboots. Names are not
looked up: give the address.

```text
$ syslog test
syslog test: queued -- a test message and a kernel-log line go out with the next pass (`syslog` shows the count)
$ syslog
syslog: to 10.0.2.2:15514 (10.0.2.2 port 15514), RFC 5424 over UDP
  sent 18, lost (a log ring wrapped first) 0, send failures 0
$ syslog off
```

## What arrives

From the QEMU test, a collector on the PC (`10.0.2.2` is the PC as QEMU's
network sees it):

```text
<13>1 2026-12-25T12:33:04.803379Z dhruvaos dhruvaos - - - syslog test message from the board
<2>1 2026-12-25T12:33:04.803717Z dhruvaos kernel - - - PT26.015358S [CRITICAL] syslog test (operator)=0x00000012
<85>1 2026-12-25T12:33:15.063315Z dhruvaos security - - - PT26.857430S #3 PASSWD_CHANGE task=5 uid=0
<84>1 2026-12-25T12:33:25.306462Z dhruvaos security - - - PT37.223960S #11 CAP_DENIED task=5 uid=100...
```

| Field | Value |
|---|---|
| `<13>`, `<2>`, `<85>`, `<84>` | facility x 8 + severity: user.notice (the test), kern.crit (the kernel log keeps critical and worse), authpriv.notice, authpriv.warning (failed logins, lockouts, refusals, firewall drop summaries) |
| `1` | RFC 5424 version |
| timestamp | UTC with microseconds once the clock is set (NTP); `-` before -- the board has no battery clock |
| `dhruvaos` | the board's `hostname` |
| `kernel` / `security` / `dhruvaos` | which log (APP-NAME) |
| `- - -` | no process id, message id or structured data |
| the rest | the log line, with its boot-relative time (`PT26.857430S`) |

A minimal collector to try it on a Linux PC (port 5514, so it needs no
root):

```text
$ python3 -c 'import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", 5514))
while True: print(s.recv(4096).decode())'
```

and on the board `syslog <pc-address>:5514`. Open the port in the PC's
firewall first.

## When the collector is away

The board sends from the logs' RAM copies, with a read position of its
own, so a collector that is down for a while gets the lines afterwards.
Until a log's ring wraps: the kernel log holds 8 lines, the security log
64 entries. Whatever was overwritten before it could be sent is counted
as `lost`. The card keeps everything either way.

Lines are sent by the network maintenance task, up to 8 per round, and
it never waits for the network: when the collector's address is not
known yet it asks (ARP / IPv6 neighbour discovery) and sends on the next
round. A collector that does not answer address resolution for 5 rounds
counts as a `send failure`, and the board keeps trying.

## Limits

- UDP: a datagram lost on the way is lost (RFC 5426); there is no
  acknowledgement. TLS transport (RFC 5425) is not implemented yet.
- Address literals only, no DNS names.
