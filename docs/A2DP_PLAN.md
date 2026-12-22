# Bluetooth audio (A2DP) on the BR/EDR 4.0 dongle — plan (2026-12-13)

User priorities: RTOS first (no compromise); A2DP playback before the
microphone; fixed CPU budgets. Codec: kosh `sbc` 0.1.0 (vendor/sbc): on the
board 44.1 kHz stereo encode 8.7% / decode 7.9% of real time, mSBC 1.4%.

The host stack (kernel/bt/host) is LE-only today. Classic (BR/EDR) goes in
as layers, each tested in QEMU through the virtual controller
(bth_vctl.vani) before the real dongle:

| Phase | What | QEMU test | Board test |
|---|---|---|---|
| 1 | BR/EDR link: inquiry (+EIR names), Create/Accept_Connection, Secure Simple Pairing (NoInputNoOutput / numeric comparison accept), link keys stored with the bonds, encryption; separate BR/EDR ACL buffer pool; long HCI events (EIR, names: 257 bytes) | `bt loop`: classic connect + SSP + encrypt, both roles in one host | `bt inquiry` sees the phone; pair with the phone |
| 2 | L2CAP on BR/EDR: signalling CID 1 (connect, configure with MTU, information, disconnect), dynamic channels, basic mode; minimal SDP server (A2DP sink + source records, AVRCP target stub only if a peer insists) | `bt loop`: open a channel on PSM 25 both ways, echo | the phone opens SDP + AVDTP to the board |
| 3 | AVDTP signalling: discover, get (all) capabilities, set configuration (SBC: frequency, channel mode, blocks, subbands, allocation, bitpool range), open, start, suspend, close, abort; both roles | `bt loop`: our source configures our sink | phone (source) streams to the board (sink) |
| 4 | Media: RTP (12-byte header) + SBC payload header; sink: decode + statistics (+ optional PWM audio out on the Pi 1 jack); source: a streaming task with a fixed CPU budget feeding frames at the stream's real-time rate from a tone or a WAV/stream file | `bt loop`: tone -> our encoder -> AVDTP -> our sink -> decoder: SNR check | phone -> board (sink); board -> a classic BT speaker (source) |
| later | HFP + mSBC (microphone): SCO over USB isochronous endpoints through the hub's split transactions -- the USB driver supports neither yet; assess separately | | |

Testing on real devices: an Android phone is an A2DP *source* (it does not
act as a speaker), so it tests the board as a *sink*; any classic Bluetooth
speaker/headset (SBC is mandatory) tests the board as a *source*. LE Audio
needs a 5.2 controller -- out of scope on the 4.0 dongle.

RTOS rules: Bluetooth work runs in the BLE/BT service task (best effort,
CPU-budgeted); the media path gets its own budgeted task; nothing in the
hard-RT tasks; every receive path validates lengths before use (peer
input is untrusted); all buffers fixed-size.

## Status 2026-12-14: phases 1-4 built, QEMU-verified (`bt loop`)

Files: `kernel/bt/host/bth_br.vani` (classic link, SSP, link keys),
`bth_l2br.vani` (L2CAP on BR/EDR), `bth_sdp.vani` (SDP server + client),
`bth_avdtp.vani` (AVDTP, SBC endpoints: SEID 1 sink, SEID 2 source),
`bth_a2dp.vani` (media, `bt` command, loopback test); virtual controller
BR/EDR model in `bth_vctl.vani`. USB events/ACL are now reassembled as byte
streams (`bth_usb_next`), so 257-byte classic events and A2DP media frames
split across USB packets arrive whole. Host_Buffer_Size caps ACL to us at
260 bytes; our L2CAP MTU is 256.

`bt loop` (test/qemu_bt_a2dp_test.py): inquiry + EIR name, connect + SSP +
encryption, unknown PSM refused, SDP sink record, AVDTP setup (44.1 kHz joint
stereo 16/8 loudness bitpool 2..53), 300 media packets (600 frames decoded,
none lost, byte digest equal, decoded tone 999 Hz peak 12026), SUSPEND,
CLOSE, disconnect.

### Real-hardware test (board + BR/EDR 4.0 dongle)

Everything runs in the BLE/BT service task; the shell stays free. The
keyboard (`ble service`) and classic can be on together.

1. `bt on` then `bt sink on` (both stored; survive reboots). Within a few
   seconds: `ble service: host up ...` and `bt: classic on -- connectable and
   discoverable as "DhruvaOS"`. `bt` shows the state.
2. **Phone -> board (board is the sink):** on the phone, Bluetooth -> pair
   new device -> "DhruvaOS" (shows as a speaker). Accept the pairing prompt
   (Just Works). Play any audio with the board selected as output. The
   board prints `bt sink: stream started, SBC config 0x...` and, when you
   pause/stop, `bt sink: stream ended after N ms: packets, frames, lost,
   errors, overflows, peak, ~Hz`. A tone app (e.g. 1 kHz) makes the Hz
   figure meaningful. Since 2026-12-21 the sound also plays out of the 3.5 mm jack;
   success = frames decoded, errors 0, lost/overflows small.
   `ble bonds persist on` keeps the link key across reboots.
3. **Board -> classic speaker (board is the source):** put the speaker in
   pairing mode, `bt inquiry` to find its address, then
   `bt play <AA:BB:CC:DD:EE:FF> 10 1000` (10 s of a 1 kHz tone). Progress
   lines: connecting, SDP, streaming config, done with packet counts.
   `bt stop` ends early.
4. If something fails, useful output: `bt`, `ble trace on` (every L2CAP frame
   in/out) before retrying, and the `bt play` step number.

Known limits: one stream at a time; no AVRCP (phones play without it); no
audio output (PWM on the Pi 1 jack is next); USB split-transfer throughput at
~172 media packets/s is untested on the board -- watch `overflows` and `lost`.

### Board results 2026-12-14

- Source verified on real speakers: `bt play` to a Spark GO ("Spark GO
  Audio") gave a continuous 1 kHz tone (1731 packets in 10 s, never behind
  real time, USB send avg 735 us, max 23 ms). First attempt to a BT CORE SPK
  was choppy (1280 packets/10 s): the sender pumped the receive path after
  every packet and an idle pump spends two 2 ms USB NAK budgets; credits
  come back through bth_credit_wait anyway, so the session now pumps every
  20 ms.
- Found on the board, not in QEMU: control-OUT transfers were capped at 128
  bytes (Write_Local_Name is 251) -- the split path now takes 258; the
  critical config table was full of empty bond entries -- they are deleted
  now.
- Speakers are often neither discoverable nor connectable (page timeout):
  pairing mode + a 20 s `bt inquiry` found them.
- Still to test on the board: the sink (phone -> board).
