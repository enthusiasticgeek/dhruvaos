# Sound out of the headphone jack

The Pi 1 B's 3.5 mm jack plays sound with `audio`. Plug in headphones or a
powered speaker; nothing else is needed.

## A test tone

```text
$ audio tone 440 2000
audio: played 88200 frames (2.0 s) at 44100 Hz, 12 bits, underruns 0
```

`audio tone <hz> [ms]` plays a sine wave (20 to 20000 Hz, default one
second). Press any key on the console to stop early.

## Playing a WAV file

Copy the file to the board with scp, into the bulk store (see
[very large files](03b_bulk.md)), then play it:

```text
pc$ scp -O song.wav root@192.168.1.214:/bulk/song.wav
$ audio play /bulk/song.wav
audio: playing 44100 Hz stereo 16-bit, 1058400 bytes -- press a key to stop
audio: played 264600 frames (6.0 s) at 44100 Hz, 12 bits, underruns 0
```

(Output from the Pi 1 B.) A DharaFS stream path works too, for short
clips. The file must be uncompressed PCM WAV: 8 or 16 bits, mono or stereo,
8000 to 48000 Hz. To convert anything else on the PC:

```text
pc$ ffmpeg -i song.mp3 -ac 2 -ar 44100 -sample_fmt s16 song.wav
```

## Volume

```text
$ audio vol 50
audio: volume 50%
ok
$ audio
audio: output 3.5 mm jack (PWM), volume 80%; last playback 0 frames at 0 Hz, underruns 0
```

The volume applies to everything the board plays, on whichever output:
tones, WAV files, and the voice-assistant stream (`audio listen`).

## What to expect

- **Quality:** the jack is driven by the chip's PWM, not a real audio
  converter, so expect about 12 bits at 44.1 kHz (more at lower rates; the
  `bits` figure says). Fine for speech and music, with a little hiss.
- **Underruns:** a gap happens if the board cannot refill its buffers in
  time (about 70 ms of sound is queued). The count is printed after every
  playback and should be 0.
- **One thing at a time:** playback runs in the command that started it.
  Over SSH the session waits until the sound ends.
- **Microphone:** the Pi 1 B has no analog audio input, but an I2S
  microphone works: see [A microphone](04c_microphone.md).

## Jack or Bluetooth speaker

`audio out` chooses where every sound plays. The jack is the default:

```text
$ audio out
audio: output 3.5 mm jack (PWM)
ok
```

A Bluetooth speaker is chosen by its address (find it with `bt inquiry`
while the speaker is in pairing mode; `bt pair` it once):

```text
$ audio out bt AA:BB:CC:DD:EE:FF
```

The board connects and keeps the stream open, sending silence between
sounds, so a voice answer starts without waiting seconds for a reconnect.
`audio out jack` ends it. Players keep their own sample rate; the board
converts to the 44.1 or 48 kHz the speaker agreed to. The converter checks
itself:

```text
$ audio selftest
audio: rate converter 16 kHz -> 44.1 kHz, volume 50: 4408 frames from 1600, ~990 Hz, peak 16383, pieces = one go (PASS)
ok
```

(That is 0.1 s of a 1 kHz tone at half volume, converted in uneven pieces
and once in one go, with identical results.) With classic Bluetooth off,
the choice is refused at once and the jack stays selected:

```text
$ audio out bt 00:11:22:33:44:55
audio: connecting to the speaker (up to 20 s)...
audio: classic Bluetooth is not up -- `bt on` first; the output stays on the jack
```

(From QEMU, which has no Bluetooth dongle. With a speaker on the board,
`audio` should read `output Bluetooth speaker AA:BB:CC:DD:EE:FF (streaming,
44100 Hz)`; that run is still to be done, with a real speaker.) The speaker's own buttons still set its loudness; the board's
`audio vol` scales what it sends.

## Sound from your phone

With `bt on` and `bt sink on` (see [Bluetooth](05_bluetooth.md)), pair the
phone with "DhruvaOS" and pick it as the audio output: what the phone plays
comes out of the jack. While a phone is playing, `audio tone` and
`audio play` say the output is busy. When the stream ends the board prints
`bt sink: audio out ... underruns ..., frames dropped ...`.

For Bluetooth speakers (the board as the source) see [Bluetooth](05_bluetooth.md). How it works:
`kernel/drivers/audio/bcm2835_pwm.vani` (PWM + DMA ring) and
`kernel/services/audio.vani` (tone, WAV), `kernel/services/audio_ep.vani`
(volume, routing, rate conversion).

Next: [Bluetooth](05_bluetooth.md).
