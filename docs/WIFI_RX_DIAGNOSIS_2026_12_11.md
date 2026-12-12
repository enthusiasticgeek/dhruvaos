# WiFi bulk-receive stall: diagnosis tools and findings (2026-12-11)

## Symptom

From 2026-12-11 ~02:30 ET the board could not receive bulk TCP over WiFi:
`kernelupload net` and `tcpsink` stopped after ~4-5 segments (5,557 bytes,
every run). Small exchanges (ssh) still worked. Uploads over the UART
(`test/kernel_upload_resumable.py`) were unaffected.

## What it was not (measured on the board)

| Suspect | Test | Result |
|---|---|---|
| kernel regression | old kernel `aefd7d3` (last good upload) in slot A | identical stall |
| dongle state | physical power cycle | identical stall |
| board RX software | `wifi rxdiag` (every frame's fate, USB -> 802.11 -> TCP) | to_us=9 accepted=9, nothing dropped |
| frames damaged on air | `wifi rxdiag crc on` (deliver bad-FCS frames) | 800 bad-FCS frames, **0** addressed to us |
| AP buffering for a "sleeping" board | beacon TIM for our AID | never set |
| frame size | MSS 536 vs 1460 | same ~4 segments |
| AP transmit rate | `wifi maxrate 24`, `wifi maxrate 1` (AP sent at 54, 24, 11 Mb/s) | identical stall at every rate |

At 1 segment per 0.5 s all data arrives, with ~1/3 retransmitted. The PC's
own traffic through its new access point (range extender `_EXT`, joined
2026-12-10 23:10 ET) is healthy (0.3% retransmissions). Frames for the board
are lost upstream of its antenna -- the open question is whether the
extender or the router drops them; the decisive test (the PC back on the
main router) needs someone at the PC.

## Resolution (2026-12-12 01:00 ET)

Confirmed: the range extender was the cause. With the PC moved back to the
main router (unattended A/B run, same session, same board build):

| | PC via extender `_EXT` | PC on the main router |
|---|---|---|
| `tcpsink` | 4,380 bytes, then 30 s idle | 1,000,000 bytes in 1.8 s (542 KB/s), sha256 match |
| `kernelupload net` (2,288,504 B, signed) | stalled at ~5.5 KB | OK in 4.9 s (459 KB/s), commit verified |

Board counters during the good run: 2,371 frames to us, 2,354 accepted,
17 dropped as 802.11 retries (duplicates), all at 54/36 Mb/s, no TIM
buffering. Nothing on the board needed changing. To keep it working the PC
must stay off the extender: both WiFi profiles autoconnect at priority 0,
so NetworkManager can drift back to `_EXT` (the stronger signal) after any
reconnect; raising the main router profile's autoconnect priority prevents
that (a PC-side setting).

## Loss recovery measured on the board (2026-12-12), and why no SACK

`kernelupload net` of the same 2,288,504-byte image, PC on the main router,
loss injected on the board (`tlsd rxdrop N`: every Nth received frame
dropped):

| injected loss | end-to-end | in-order segments | buffered out of order |
|---|---|---|---|
| 0 | 459 KiB/s | -- | 5-10 |
| 5% (`rxdrop 20`) | 366 KiB/s | 1,208 | 364 |
| 10% (`rxdrop 10`) | 288 KiB/s | 1,016 | 554 |

In-order + out-of-order segments add up to the image's ~1,570 segments in
every run: with the out-of-order buffer and the fixed duplicate-ACK window
the PC already resends only the missing segments. Selective ACK (RFC 2018)
exists to avoid resending data the receiver already holds, so it would save
almost nothing here; the remaining cost is about one round trip per loss.
Not implemented (deliberately): its benefit does not justify a new TCP
option path that QEMU's user-mode network cannot exercise.

Resume after a dropped connection, real board (2026-12-12): connection cut
at byte 1,000,000 (`kernel_upload_net.py --drop-after 1000000`); the board
listened again, answered `AT 1000000`, the rest followed and the commit
verified (`OK slot=a`).

## Tools added (all off or read-only by default)

- `wifi rxdiag [reset]` -- per-frame accounting: USB transfers and bundles,
  802.11 classification (mgmt/ctrl/not-for-us/unprotected...), frames to
  us accepted/dropped, received rate histogram (frames to us, our AP's
  beacons), beacon TIM ("AP holds frames for us"), radio hardware counters
  (RTL8188CU REG_RXERR_RPT via the radio HAL, `wifi_radio_phystat`).
- `wifi rxdiag crc on|off` -- the radio also delivers frames that failed
  FCS; counted (how many claim to be for us, from our AP) and dropped.
- `wifi rxdiag promisc on|off` -- accept-all (RCR AAP + ADF); with hardware
  RX decryption on, other stations' data is still filtered by the chip.
- `wifi maxrate <Mb/s>|off` -- the highest rate offered in the Association
  Request (from the next join); the AP's basic rates are always kept.
- `wifi rxhw on|off` -- chip RX decryption. Off, every frame is decrypted
  in software (slower) and none can be discarded by the chip unseen.
- `diagnose` -- now also: UART RX budget exhaustions and FIFO overruns.
- `tasks` -- now also: "lock misuse: bad unlocks" (refused non-owner unlocks).

## Fixes made along the way

- **Mutex handed to the wrong task (pre-existing, SD-corruption risk).** The
  scheduler's heartbeat eviction wrote a wake-up deadline over a task
  blocked on a mutex (SLEEP_BLOCKED). task_fsq, waiting minutes for the
  DharaFS mutex behind a slow upload, woke without it, its lock call
  returned as if it had succeeded, and its unlock passed the mutex to
  itself -- the upload's SD writes then ran unlocked. Found by
  `qemu_kernel_upload_net_test --rxdrop` (lock assertion). Now: blocked
  tasks are never evicted, `fs_lock` returns only as the owner, and
  `sched_mutex_unlock` refuses a non-owner (counted in `tasks`).
- **Duplicate ACKs shrank the window** to the 4380-byte constant (a tuned
  6-segment window collapsed exactly when loss happened).
- **Resumable network upload** (`kernelupload net`): a connection that drops
  mid-stream keeps what reached the card; the board listens again (3 x 90 s)
  and a resume-capable uploader (header flag bit 1, the default in
  `test/kernel_upload_net.py`) is told `AT <offset>` and sends the rest.
  The commit still re-reads the slot and checks the signed digest.
  Off-switch: `kernelupload netresume off`. Older uploaders are unaffected.
- **Serial commit line truncated / console input lost**: the UART's TX and
  RX share one interrupt, and since the TX queue became interrupt-driven
  (2026-12-01) every TX refill was charged to the RX interrupt budget (80
  per 500 ms, part of the real-time bound). While the board printed (boot,
  DharaFS compaction) its own output used up the budget, RX was masked and
  input was lost (`diagnose`: 695 exhaustions within minutes of boot, no
  input). Now only RX work is charged. The budget itself still bounds real
  input to ~470 bytes per window, so the serial uploaders pace command
  lines (256 bytes / 0.55 s) and resend a commit the board reports as
  garbled; the board counts exhaustions and overruns (`diagnose`).
- `kernelupload resumebegin` after a failed commit re-stitches the uploaded
  image (it used to say ALLDONE, then "nothing to commit").
