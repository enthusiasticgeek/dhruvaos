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
audio: output PWM 3.5 mm jack, volume 50%; last playback 264600 frames at 44100 Hz, underruns 0
```

## What to expect

- **Quality:** the jack is driven by the chip's PWM, not a real audio
  converter, so expect about 12 bits at 44.1 kHz (more at lower rates; the
  `bits` figure says). Fine for speech and music, with a little hiss.
- **Underruns:** a gap happens if the board cannot refill its buffers in
  time (about 70 ms of sound is queued). The count is printed after every
  playback and should be 0.
- **One thing at a time:** playback runs in the command that started it.
  Over SSH the session waits until the sound ends.
- **No microphone:** the Pi 1 B has no audio input.

## Sound from your phone

With `bt on` and `bt sink on` (see [Bluetooth](05_bluetooth.md)), pair the
phone with "DhruvaOS" and pick it as the audio output: what the phone plays
comes out of the jack. While a phone is playing, `audio tone` and
`audio play` say the output is busy. When the stream ends the board prints
`bt sink: audio out ... underruns ..., frames dropped ...`.

For Bluetooth speakers (the board as the source) see [Bluetooth](05_bluetooth.md). How it works:
`kernel/drivers/audio/bcm2835_pwm.vani` (PWM + DMA ring) and
`kernel/services/audio.vani` (tone, WAV).

Next: [Bluetooth](05_bluetooth.md).
