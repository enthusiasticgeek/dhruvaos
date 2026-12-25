# TCP under loss: congestion control and the retransmission timer

Everything the board sends over a TCP session goes through one sender:
SSH sessions, `scp`, the TLS server and client, MQTT, kernel updates
pulled over the network. Since 2026-12-25 that sender does what the
standards ask of a TCP on a shared network:

| Rule | What the board does |
|---|---|
| RFC 6298 retransmission timer | RTT measured on one segment at a time, never on a resent one (Karn); RTO = SRTT + 4 RTTVAR, at least 200 ms, 1 s before the first sample, doubled on each timeout up to 60 s |
| RFC 5681 congestion window | starts at min(4 MSS, max(2 MSS, 4380 bytes)), grows one segment per ACK (slow start), then one segment per round trip (congestion avoidance); halves on loss; one segment after a timeout |
| RFC 6582 NewReno | 3 duplicate ACKs resend the lost segment at once; a partial ACK resends the next hole; recovery ends when everything outstanding at the loss is acknowledged |
| RFC 1122 | no progress for 100 s (or 8 timeouts in a row) ends the session |

Before, the sender filled the peer's whole window regardless of loss,
resent 4 segments every 400 ms, and gave up after 4.8 s.

## Watching it

`netstat` shows the counters, and while a session is open the live
state. Run it over SSH to see your own session (QEMU, during an `scp`):

```text
$ ssh root@board netstat
...
session sends: MSS 1460, retransmit timeouts 0, fast retransmits 0
  congestion: cwnd 7174, ssthresh -, srtt 35 ms rttvar 15 ms, rto 200 ms, normal
```

`ssthresh -` means no loss yet (slow start may continue). The last word is
`normal`, `fast recovery` or `resending after a timeout`.

## Checking the arithmetic

```text
$ tlsd ccselftest
tlsd ccselftest: all passed (RFC 5681, 6298, 6582 vectors)
```

It drives the window and timer code with fixed numbers worked out by hand
from the RFCs: for example a first RTT sample of 100 ms must give
SRTT 100 ms, RTTVAR 50 ms and RTO 300 ms, a second one of 200 ms
SRTT 112.5 ms, RTTVAR 62.5 ms, RTO 362.5 ms (RFC 6298 2.2/2.3), and three
duplicate ACKs with 8760 bytes in flight ssthresh 4380 and cwnd 8760
(RFC 6582). Any mismatch prints which rule failed.

## Making loss on purpose

Two test switches (RAM only, off at boot):

- `tlsd txdrop N` skips every Nth new data segment the board sends (it
  stays in the send buffer, so it is recovered like a real loss). The
  receiver then sends duplicate ACKs: fast retransmit and NewReno.
- `tlsd rxdrop N` drops every Nth stream frame the board receives. On a
  download those are mostly ACKs: when the last ACK of a small window is
  lost, only the timer recovers.

`tlsd cctrace on` prints one line per event. From a QEMU download with
`txdrop 25` and `rxdrop 9` (positions are relative to the recovery point,
the highest byte sent when the loss was noticed):

```text
cc fast-rtx una=+-6804 nxt=+0 rtx=+-24792 (rel. recover) cwnd=7782 rto=200 mode=1 x=3
cc timeout una=+-1212 nxt=+0 rtx=+-1212 (rel. recover) cwnd=1460 rto=705 mode=2 x=1
cc go-back una=+-1212 nxt=+0 rtx=+0 (rel. recover) cwnd=1460 rto=705 mode=2 x=0
cc recovered una=+0 nxt=+0 rtx=+0 (rel. recover) cwnd=2672 rto=705 mode=0 x=1212
```

The first line: three duplicate ACKs (`x=3`), 6804 bytes outstanding, the
oldest segment resent, the window set to ssthresh + 3 segments. Then a
timeout: one segment window, the RTO doubled to 705 ms, the lost bytes
resent (`go-back`), and once they are acknowledged the sender is back to
normal with a growing window.

## What the test found while this was built

The QEMU test (`test/qemu_tcp_cc_test.py`) repeats the download under
both kinds of loss. The first version stalled in about one run in three,
and the trace showed why:

```text
cc timeout una=+-1460 nxt=+0 rtx=+-1460 (rel. recover) cwnd=1460 rto=800 mode=2 x=1
cc timeout una=+-1460 nxt=+0 rtx=+-1460 (rel. recover) cwnd=1460 rto=1600 mode=2 x=2
cc timeout una=+-1212 nxt=+0 rtx=+-1212 (rel. recover) cwnd=1460 rto=3200 mode=2 x=1
cc timeout una=+-1460 nxt=+0 rtx=+-1460 (rel. recover) cwnd=1460 rto=6400 mode=2 x=1
```

The window never left one segment and the RTO only grew, to 60 s. With a
single segment in flight every ACK emptied the flight, and the sending
code, seeing nothing in flight, reset its "last acknowledged" mark before
the window code had seen the ACK. The window never grew, recovery never
ended, and no RTT sample could bring the RTO back down. Now an ACK is
always accounted before new data goes out. After the fix, 12 downloads in
a row under the same loss took 3-11 s each and the highest RTO at any
timeout was 2.2 s.

That's the kind of bug only loss finds: with no loss the flight never
drains between ACKs and everything looked fine.

## Limits

- No selective acknowledgement (SACK) and no timestamps: one hole is
  repaired per round trip.
- The window is capped at the 16 KB send buffer.
- Only the session sender has congestion control. The loopback echo
  pair used by self-tests sends one segment at a time anyway.
