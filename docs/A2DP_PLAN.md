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
