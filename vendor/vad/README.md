# vani-vad

Energy-based **voice activity detection** for the vāṇī compiler: it splits
an audio stream into speech and silence, so a device sends, records or
wakes up only while someone is talking. Pure vani, hardware-agnostic,
heap-free, integer only. Written for the DhruvaOS voice assistant (an
INMP441 microphone on a Raspberry Pi 1 B), usable on anything.

```toml
[deps]
vad = { registry = "kosh", version = "^0.1" }
```

## How it works

Cut the audio into fixed blocks (10-30 ms), compute each block's mean
square energy (`vad_energy_s16le` does it for 16-bit samples) and call
`vad_feed` once per block:

| Result | Meaning |
|---|---|
| `VAD_SILENCE()` | no speech |
| `VAD_START()` | an utterance began; the `onset_blocks - 1` blocks before this one were speech too (keep a short pre-roll and send it first) |
| `VAD_SPEECH()` | still inside the utterance (short pauses between words included) |
| `VAD_END()` | the utterance ended (hangover elapsed, or `max_blocks` reached); this block is not speech |

- **Noise floor**: the mean of the first `init_blocks` blocks, then it
  follows the energy down fast (`down_shift`) and up slowly (`up_shift`;
  three steps slower while speech is going on). A noise that starts and
  stays, such as a fan, is learned within seconds and does not hold the
  detector in "speech".
- **Loud block**: energy above the floor by `ratio_q8 / 256` and above the
  absolute `min_energy` (a silent room does not trigger on its own hiss).
- **Onset** `onset_blocks` loud blocks in a row (single clicks ignored);
  **hangover** `hangover_blocks` quiet blocks in a row; **max_blocks** bounds
  an utterance, so a caller streaming speech never streams forever.

`vad_init_default(st, block_ms)` picks speech settings for any block
length from 5 to 100 ms: onset 40 ms, hangover 600 ms, at most 15 s an
utterance, 200 ms of calibration, loud = 4x the floor (+6 dB) and at least
energy 1600 (rms 40 of 32767, about -58 dBFS).

## API

| Function | |
|---|---|
| `vad_init(st, onset, hangover, max_blocks, init_blocks, ratio_q8, min_energy, up_shift, down_shift)` | 0, or -1 for a parameter out of range |
| `vad_init_default(st, block_ms)` | speech defaults |
| `vad_feed(st, energy)` | one block in, one result out |
| `vad_energy_s16le(buf: [u8; 8192], off, n)` | mean square of n s16le samples (n <= 4096) |
| `vad_in_speech`, `vad_calibrated`, `vad_noise_floor`, `vad_last_energy`, `vad_utterances`, `vad_forced_ends`, `vad_utterance_blocks`, `vad_onset_blocks`, `vad_ready` | read-outs |

State: one caller-owned `[i32; 24]` per stream.

## Scope decisions

- **Energy only, no spectrum.** No FFT, no band-energy or zero-crossing
  features, no neural model: O(1) work per block and a few hundred bytes of
  stack, so it fits a real-time audio task on a 700 MHz ARMv6 with
  `#[bounded_stack]`/`#[wcet]` on every function. It separates speech from
  steady noise well; it cannot tell speech from other loud non-stationary
  sounds (music, a door). Put a better classifier behind it (on the device
  or the receiver) if that matters.
- **The caller owns the samples and the pre-roll.** The library never sees
  or buffers audio, so it has no sample-format or block-size limits beyond
  the energy helper.
- **No wake word.** That is a different problem (keyword spotting).

## Test

```sh
vanic run test/host_test.vani    # 7 checks: onset, pause inside an utterance,
                                 # exact hangover, clicks, fan noise, max length,
                                 # min energy, energy helper, bad parameters
```
