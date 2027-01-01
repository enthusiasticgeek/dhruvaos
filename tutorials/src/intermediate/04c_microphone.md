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
audio stream: off; sent 290 datagrams (92800 frames), failed 0, overruns 0
ok
```

The stream runs in a task of its own, so the console stays free. It sends
one UDP datagram every 20 ms: 320 samples at 16 kHz, 656 bytes. Each
datagram carries a sequence number and the index of its first sample. When
samples or datagrams are lost, the receiver fills the gap with silence, so
`mic.wav` keeps real time, and it reports how much it filled. `failed` counts
datagrams that could not be sent; the stream finds the receiver's next hop
(ARP, or IPv6 neighbour discovery) before its first datagram.

From `mic.wav` (or from `test/mic_recv.py`'s `Stream` class in your own
program) the audio goes to the recognizer of your choice. The datagram
format is documented at the top of `test/mic_recv.py`.

The stream is not encrypted: keep it on a network you trust. Sending it
through the WireGuard tunnel is not tested yet (docs/TODO.md).

## Playing the answer on the board

A voice assistant also needs the way back: the PC turns its answer into
speech and the board plays it. `audio listen` receives the same kind of
datagrams the microphone stream sends, and plays them through the 3.5 mm
jack. The jack has no amplifier: use headphones or a powered speaker.

On the board (opening a UDP port needs `CAP_NET_ADMIN`):

```text
$ audio listen 5006
audio listen: on UDP 5006, waiting; datagrams 0, frames played 0, silence for gaps 0, late dropped 0, restarts 0, underruns 0, malformed 0, other senders 0, output busy 0
ok
```

On the PC, send a WAV file (8- or 16-bit, mono or stereo, 8000 to 48000 Hz),
for example what your speech synthesis wrote:

```text
pc$ python3 test/audio_send.py answer.wav 192.168.1.239:5006
```

or a test tone first:

```text
pc$ python3 test/audio_send.py --tone 440 --seconds 2 192.168.1.239:5006
sent 32000 samples at 16000 Hz (2.0 s) in 100 datagrams to 192.168.1.239:5006
```

While it plays, and after:

```text
$ audio listen
audio listen: on UDP 5006, playing; datagrams 100, frames played 31744, silence for gaps 0, late dropped 0, restarts 0, underruns 0, malformed 0, other senders 0, output busy 0
$ audio listen
audio listen: on UDP 5006, waiting; datagrams 100, frames played 32000, silence for gaps 0, late dropped 0, restarts 0, underruns 0, malformed 0, other senders 0, output busy 0
```

(From QEMU: `test/qemu_listen_test.py`.) Playback starts once 200 ms of
sound have arrived, which absorbs network jitter. Each datagram carries the
index of its first sample:

- A late datagram still lands in its place. When playback reaches a
  sample that has not arrived while later ones have, it waits up to 40 ms
  for it (about 180 ms are still queued for the speaker then, so the wait
  is not heard); only then does the hole play as silence.
- A lost datagram plays as silence and is counted: `silence for gaps`. A
  run with every 7th datagram dropped played all 32000 frames, 4480 of
  them silence, so the answer keeps its timing.
- `late dropped` counts datagrams that arrived after their moment had
  already played.

When 200 ms pass without a datagram, the board plays the last samples and
gives the jack back, so `audio tone` and `audio play` work again between
answers. A new answer starts a new stream.

Anyone on the network can send to an open port. `from` limits it to one
sender; datagrams from anyone else are dropped and counted as
`other senders`:

```text
$ audio listen 5006 from 192.168.1.73
```

`audio listen stop` closes the port.

## Speech only: voice activity detection

A voice assistant does not need the silence between questions. With `vad`
at the end, `audio stream` sends only while someone speaks. The board
cuts the sound into 20 ms blocks and compares each block's energy with the
room's noise floor, which it learns and keeps following (a fan that starts
and stays is learned as part of the room). The detector is the kosh
package `vad` (fixed point, a constant amount of work per block).

First check the room and the gain with `audio vad`. It prints each
utterance's start and end, and once a second the level, the floor and the
state. In QEMU the simulated microphone can play speech-like bursts
(`audio testsignal bursts`: every 2 s, 1.2 s quiet, then 0.8 s of a tone):

```text
$ audio testsignal bursts
audio: test signal: bursts (1.2 s at -60 dBFS, 0.8 s at -40 dBFS)
ok
$ audio vad 7
vad: level -39.0 dBFS, noise floor -39.0 dBFS, quiet
vad: speech START at 1.20 s
vad: level -19.1 dBFS, noise floor -32.2 dBFS, speech
vad: speech END, 1400 ms with the 600 ms hangover
vad: level -39.0 dBFS, noise floor -39.0 dBFS, quiet
vad: speech START at 3.20 s
vad: level -19.1 dBFS, noise floor -32.2 dBFS, speech
vad: speech END, 1400 ms with the 600 ms hangover
vad: level -39.0 dBFS, noise floor -39.0 dBFS, quiet
vad: speech START at 5.20 s
vad: level -19.1 dBFS, noise floor -32.2 dBFS, speech
vad: speech END, 1400 ms with the 600 ms hangover
vad: level -39.0 dBFS, noise floor -39.0 dBFS, quiet
vad: 3 utterance(s) in 7 s, overruns 0
ok
```

(From QEMU: `test/qemu_vad_test.py`.) What the numbers mean:

- Speech starts after two loud blocks in a row (40 ms), so a click does not
  count. A block is loud when it is 4 times the floor's energy (+6 dB) and
  louder than -58 dBFS.
- Speech ends after 600 ms without a loud block, so the pauses between
  words stay inside one utterance. No utterance is longer than 15 s.
- The floor rises slowly while you speak (here to -32 dBFS during 0.8 s of
  a steady tone) and drops back fast in the pauses.

Then stream speech only. On the PC, `--utterances DIR` writes each
utterance to its own WAV file:

```text
pc$ python3 test/mic_recv.py --port 5005 --utterances utt --count 2
listening on 0.0.0.0 port 5005; on the board: audio stream <this PC>:5005 vad
```

On the board:

```text
$ audio stream 192.168.1.73:5005 vad
audio stream: microphone ON -> 192.168.1.73:5005 at 16000 Hz, speech only (vad): quiet, utterances 0, level -inf dBFS, noise floor -inf dBFS, quiet blocks not sent 0; sent 0 datagrams (0 frames), failed 0, overruns 0
ok
$ audio stream
audio stream: microphone ON -> 192.168.1.73:5005 at 16000 Hz, speech only (vad): quiet, utterances 2, level -39.0 dBFS, noise floor -39.0 dBFS, quiet blocks not sent 92; sent 156 datagrams (49920 frames), failed 0, overruns 0
```

The PC prints:

```text
utterance 1: 1.56 s -> utt/utt-001.wav (ended by end flag, silence filled 0 frames)
utterance 2: 1.56 s -> utt/utt-002.wav (ended by end flag, silence filled 0 frames)
2 utterance(s), 0 datagrams missing, 0 malformed
```

(QEMU, with the PC side at 127.0.0.1 and the board reaching it as
10.0.2.2; the addresses above are the ones you would type on the real
network.) Each utterance is 1.56 s: it starts 160 ms before the detector
fired, so the first syllable is not cut off (the board keeps the last
200 ms while it is quiet, 40 ms of which are the onset itself), then 800 ms
of sound and the 600 ms hangover. The first datagram of an utterance
carries a start flag and the last one an end flag (the format is at the top
of `test/mic_recv.py`).

## The whole loop: question in, answer out

`test/voice_loop.py` joins the two directions. It receives the utterances,
turns each into an answer, and sends the answer to `audio listen` on the
board, which plays it on the jack or the Bluetooth speaker (`audio out`).

```text
board mic -> VAD -> UDP -> PC: utterance -> answer -> UDP -> board speaker
```

The answer step is yours to choose. `--cmd "PROG {in} {out}"` runs a program
for each utterance: `{in}` is the utterance as a WAV file, and the program
writes the answer WAV to `{out}`. That is where speech recognition, a
language model and speech synthesis go. Without `--cmd` the answer is the
utterance itself (`--echo`), which tests the whole path without any speech
software.

On the board:

```text
$ audio listen 5006
$ audio stream 192.168.1.73:5005 vad
```

On the PC:

```text
pc$ python3 test/voice_loop.py --board 192.168.1.239:5006 --count 4
voice loop: speech in on port 5005, answers to 192.168.1.239:5006 (echo, half duplex); files in /tmp/voice/loop
utterance 1: 1.56 s (78 datagrams) -> answer 1.56 s at 16000 Hz (answer ready in 1 ms)
utterance 2: 1.56 s -- ignored (it began while the answer was playing; 78 datagrams, ended by end flag)
utterance 3: 1.56 s (78 datagrams) -> answer 1.56 s at 16000 Hz (answer ready in 0 ms)
utterance 4: 1.56 s -- ignored (it began while the answer was playing; 78 datagrams, ended by end flag)
4 utterance(s): 2 answered, 2 ignored (half duplex)
```

And on the board afterwards, both answers played in full:

```text
$ audio listen
audio listen: on UDP 5006, waiting; datagrams 156, frames played 49920, silence for gaps 0, late dropped 0, restarts 0, underruns 0, malformed 0, other senders 0, output busy 0
```

(From QEMU, with the test signal, the addresses and ports changed to the
real network's as above: `test/qemu_voice_loop_test.py`.) The loop
is half duplex. While an answer plays, and for half a second after, new
utterances are ignored, because the microphone hears the speaker and the
assistant would otherwise answer itself. With the test signal every second
burst starts during the previous answer, so answers and ignored utterances
alternate. `--full-duplex` turns this off (for headphones).

Not tried yet: the real microphone (it arrives this week) and a real
recognizer behind `--cmd`.
