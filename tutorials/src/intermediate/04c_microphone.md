# A microphone: listen, record, stream to the PC

An I2S MEMS microphone such as the INMP441 connects straight to the Pi 1 B.
It needs no amplifier and no analog-to-digital converter: the microphone
sends digital samples, and the BCM2835's PCM block reads them by DMA. Uses:
a voice assistant (the board streams speech to the PC, which runs speech
recognition), sound-level monitoring, recording.

## Wiring (Pi 1 B rev 2)

A full wiring sheet with a diagram, what to solder, meter checks before
power and the sources the pinout was checked against: `docs/MIC_WIRING.html`
(open it in a browser).

The PCM pins are on the P5 header: eight holes next to P1, with no header
fitted. Solder a 2x4 header there first. P5 is meant to be fitted from the
underside, so check each pin with a meter before you connect anything.

| INMP441 | Pi 1 B | Signal |
|---|---|---|
| SCK | P5 pin 3 (GPIO 28) | PCM_CLK, bit clock from the Pi |
| WS | P5 pin 4 (GPIO 29) | PCM_FS, left/right word select from the Pi |
| SD | P5 pin 5 (GPIO 30) | PCM_DIN, data into the Pi |
| L/R | GND | left half of each frame |
| VDD | 3.3 V (P1 pin 1, or P5 pin 2) | never 5 V |
| GND | GND (P1 pin 6, or P5 pin 7) | |

The Pi drives SCK at 64 x the sample rate: 1.024 MHz at 16 kHz. The
microphone accepts 0.5 to 3.2 MHz, so 8000 to 48000 Hz all work. The SD
line floats in the half-frame the microphone does not use; the driver turns
on the Pi's pull-down (the datasheet suggests 100 k).

While the microphone is on, the kernel holds GPIO 28-30: `gpio` refuses
them and shows them as "microphone I2S (held while capturing)".

## Who may listen

The microphone needs the capability `CAP_MIC`. Root has it. Grant it to
another user in `/config/capabilities` (`1000 128`). Every time the
microphone goes on or off it is written to the security log, so you can
see later who listened and when:

```text
$ seclog
...
PT22.029637S #2 MIC task=5 uid=0 a=0x00000001 b=0x00000000
PT25.033474S #3 MIC task=5 uid=0 a=0x00000000 b=0x00000000
```

`a=1` is on, `a=0` off; `b` is the uid it was opened for. A user without
the capability is refused, and the refusal is logged too:

```text
$ audio mic 1
audio: needs CAP_MIC
```

`audio` always says whether the microphone is on:

```text
$ audio
audio: output PWM 3.5 mm jack, volume 80%; last playback 0 frames at 0 Hz, underruns 0
audio: microphone off, capture gain 24 dB, last overruns 0
```

## How loud is it?

```text
$ audio mic 3
mic: peak -39.7 dBFS, rms -43.2 dBFS, overruns 0
mic: peak -40.2 dBFS, rms -43.2 dBFS, overruns 0
mic: peak -40.2 dBFS, rms -43.2 dBFS, overruns 0
audio: microphone off
```

One line a second, measured on the microphone's own 24-bit samples before
any gain. 0 dBFS is the loudest the microphone can report. The INMP441
reads -26 dBFS at 94 dB SPL (very loud), so normal speech at arm's length
sits around -60 to -45 dBFS. A key on the console stops early.

(This transcript is from QEMU, which has no PCM hardware: its driver
supplies a 440 Hz tone at -40 dBFS, so the numbers are exact and the tests
can check them.)

## Recording a WAV file

```text
$ audio rec /micrec.wav 2
audio: recorded 32000 frames (2 s) at 16000 Hz, 16-bit mono, gain 24 dB; peak -39.7 dBFS, rms -43.2 dBFS, clipped 0, overruns 0
ok
$ audio play /micrec.wav
audio: playing 16000 Hz mono 16-bit, 64000 bytes -- press a key to stop
audio: played 32000 frames (2.0 s) at 16000 Hz, 13 bits, underruns 0
```

`audio rec <path> <seconds> [rate]` writes 16-bit mono WAV. Use
`/bulk/<name>` for long recordings (see [very large files](03b_bulk.md)),
or a DharaFS path for short ones. Copy it off with scp. A key stops the
recording early and saves nothing: a WAV header states its length up front.

Between the microphone and the file:

1. A DC-blocking filter removes the microphone's constant offset.
2. The capture gain (`audio gain <0..48>`, in dB, default 24) lifts speech
   to a useful level.
3. Each sample is cut from 24 to 16 bits. A sample too loud for 16 bits is
   clipped and counted. If you see clipped samples, lower the gain.

`overruns` counts samples lost because nothing read the microphone in
time. The hardware keeps about one second of audio at 16 kHz, so a busy SD
card or network moment loses nothing. Lost samples are never hidden: they
are counted here, and a stream marks them.

## Streaming to the PC

For a voice assistant the audio goes to the PC as it is captured. On the
PC, start the receiver from the source tree:

```text
pc$ python3 test/mic_recv.py --port 5005 --out mic.wav --seconds 30
listening on 0.0.0.0 port 5005; on the board: audio stream <this PC>:5005
```

On the board:

```text
$ audio stream 10.0.2.2:15540
audio stream: microphone ON -> 10.0.2.2:15540 at 16000 Hz; sent 0 datagrams (0 frames), failed 0, overruns 0
ok
$ audio stream stop
audio stream: off; sent 292 datagrams (93440 frames), failed 0, overruns 0
ok
```

Use your PC's address and port, for example `audio stream 192.168.1.73:5005`.
IPv6 works the same way with the address in brackets:

```text
$ audio stream [fec0::2]:15541
audio stream: microphone ON -> [fec0::2]:15541 at 16000 Hz; sent 0 datagrams (0 frames), failed 0, overruns 0
ok
$ audio stream stop
audio stream: off; sent 285 datagrams (91200 frames), failed 1, overruns 0
ok
```

The stream runs in a task of its own, so the console stays free. It sends
one UDP datagram every 20 ms: 320 samples at 16 kHz, 656 bytes. Each
datagram carries a sequence number and the index of its first sample. When
samples or datagrams are lost, the receiver fills the gap with silence, so
`mic.wav` keeps real time, and it reports how much it filled. `failed 1`
above is the first datagram, sent before the board had found the PC's IPv6
neighbour address. It is counted, and the next datagram's sample index
shows the gap.

From `mic.wav` (or from `test/mic_recv.py`'s `Stream` class in your own
program) the audio goes to the recognizer of your choice. The datagram
format is documented at the top of `test/mic_recv.py`.

The stream is not encrypted: keep it on a network you trust. Sending it
through the WireGuard tunnel is not tested yet (docs/TODO.md).
