# FAQ

### Why DhruvaOS when FreeRTOS and Zephyr exist?

FreeRTOS is a kernel you build a system around (TCP, TLS, MQTT, updates
are libraries you add and glue together), for microcontrollers. Zephyr is
a full RTOS for hundreds of boards, mostly microcontrollers. Both are C,
mature, widely deployed and well supported: for a product, use them.

DhruvaOS is one integrated system for one board, the Raspberry Pi 1 B:
SSH and TLS 1.3 with post-quantum key exchange, signed A/B updates with
automatic rollback, WiFi (client and access point), Bluetooth LE and
Classic audio, IPv6, MQTT / Home Assistant, a crash-safe file system, all
built in and tested together. It is written in vāṇī, whose compiler checks
bounds, each task's worst-case stack and per-function timing budgets: an
overflow is a build error, not a crash in the field. Comparison table and
examples: [Why DhruvaOS](why.md).

### When should I not use DhruvaOS?

For products or anything safety-related (it is a hobby project: not
certified, no vendor support), on other boards or microcontrollers, when
you need Linux software (Python, packages, containers), high throughput,
a large driver ecosystem, a stable API, or video playback. See
[Why DhruvaOS](why.md#when-not-to-use-dhruvaos).

### What does the name mean?

ध्रुव (*dhruva*, written ध + ् + र + ु + व) is Sanskrit for fixed or
constant, and the name of the pole star. Its file system DharaFS is named
after धारा (*dhārā*), a steady stream.

### Why a Raspberry Pi 1 Model B?

It is cheap, widely available second-hand, and usually sitting unused in a
drawer. A single-core ARM at 700 MHz with 512 MB is plenty for a sensor
logger, a controller or a small network service, and a simple machine is
easier to make predictable. Reusing it keeps it out of the e-waste pile.

### Can I use it in QEMU only?

Yes, except for WiFi, Bluetooth, GPIO and real timing. The tutorials'
beginner part works entirely in QEMU.

### How big can files be? Can I store videos or a music library?

Yes, in the **bulk store**: a partition of its own on the card, up to
2 TiB. Files go in and out with `scp -O ... board:/bulk/<name>`, and each
can be as large as the partition. See
[Very large files](intermediate/03b_bulk.md).

DharaFS itself (configuration, keys, logs, small data) keeps up to 20 KB
per file, about 1.5 MB per stream in practice, and about 3.3 MB in total.

### File, stream or bulk store: which one holds my data?

| Size | Where | What happens |
|---|---|---|
| up to 20 KB | an ordinary DharaFS file (`write`, `scp`) | written in one piece, replaced atomically |
| 20 KB to about 1.5 MB | a DharaFS stream (`stream write`; `scp` to a normal path does it for you) | 4 KB segments behind a manifest written last: old or new version, never mixed. A replacement needs room for both versions in DharaFS's 3.3 MB |
| more | the bulk store, `/bulk/<name>` | its own partition up to 2 TiB, written once in 32 KB units with a CRC per block; its list of files is kept in DharaFS |

The 20 KB limit is DharaFS's per-file size; streams get past it inside
DharaFS; the bulk store is outside DharaFS altogether. Keep settings and
secrets in DharaFS (it can encrypt them), big data in `/bulk/`.

### Can I keep .mp4 (H.264 / H.265), .mp3 or .wav files?

Yes, in the bulk store: it keeps any file byte for byte, whatever the
format (`scp -O video.mp4 root@board:/bulk/video.mp4`). DharaFS is too
small for them (a minute of 1080p H.264 is 50 to 100 MB). Short clips up
to about 1.5 MB fit a stream.

Playing is another matter: `audio play` plays uncompressed PCM WAV (8 or
16 bits, mono or stereo, 8 to 48 kHz). There is no MP3, AAC, H.264 or
H.265 decoder; convert audio on a PC (`ffmpeg -i song.mp3 -ac 2 -ar 44100
-c:a pcm_s16le song.wav`). Video can be stored and copied, not shown.

### Can it play YouTube or other videos?

Not on the board itself: there is no browser and no video decoder, and the
HDMI output is a text console and simple desktop.

It can be the **speaker** for a video playing on your phone, tablet or PC:
`bt on`, `bt sink on`, pair the device with "DhruvaOS" and pick it as the
audio output. The device plays YouTube (or any app) and decodes the video
and sound itself; the sound comes over Bluetooth (A2DP, SBC) to the board
and out of its 3.5 mm jack into headphones or powered speakers. Expect a
short delay: the board does not send Bluetooth delay reports yet, so the
app's lip sync uses its default compensation.

This is Bluetooth Classic audio, not BLE: the board's BLE side is for the
keyboard, the Nordic UART service and WiFi setup. The board cannot pass the
sound on to a Bluetooth speaker: as an audio source (`bt play`) it only
sends a test tone. For a Bluetooth speaker, pair the phone with the
speaker directly.

### Do I format the bulk store as FAT32, exFAT, NTFS or ext4?

No. It has its own format (DhruvaOS's bulk store, not DharaFS and not any
PC file system). `flash_sd_card.sh` creates its partition (MBR type
`0xDA`); on the board, `bulk format` formats it once. Never format it on a
PC -- if Windows or macOS offers to format the card when you plug it in,
cancel. A PC cannot open it; copy files with `scp` through the board. The
card's FAT32 partition is only the boot partition.
[Who formats it](intermediate/03b_bulk.md#who-formats-it----and-is-it-ext4-ntfs-or-fat32)

### Is the bulk store encrypted?

No. It checks integrity (a CRC per block, a SHA-256 per file), but the data
is stored in the clear, and a deleted file stays on the card until it is
overwritten. Keep secrets in DharaFS. If the card can be taken, encrypt the
files before copying them in.

### Can it play sound? Record it?

It plays: `audio tone` and `audio play` (WAV files) drive the 3.5 mm jack,
see [Sound out of the headphone jack](intermediate/04b_audio.md); as a
Bluetooth audio receiver it plays what a phone sends; to a Bluetooth
speaker it can send a test tone. It cannot record: the Pi 1 B has no audio
input. A microphone would need extra hardware (an I2S microphone, which on
this board means soldering a header, an SPI ADC, or a USB sound card, which
needs USB isochronous transfers the USB driver does not have yet).

### Will I lose data if I pull the power?

You will not get a corrupted or half-written file: after the next boot each
file is either its old or its new version. The last seconds of writes may
be lost. Use `shutdown` and wait for `SAFE TO POWER OFF` when you can.

### Can a bad kernel update brick the board?

No. Updates go to the inactive slot and are checked before activation; a
kernel that fails to boot three times is abandoned and the previous one
boots. The serial console can always install another kernel.

### I forgot the root password.

There is no way to reset it remotely, on purpose: anyone who could reset it
could take over the board. If SSH with your key still works, log in and set
a new one with `passwd root <new>`. Otherwise reinstall the card from a PC
(physical access is the recovery path). A documented recovery procedure
that keeps your data is on the roadmap.

### Why does my phone not reach the board on its access point?

Android sends traffic over mobile data when the WiFi network has no
internet. Turn mobile data off while testing.

### Why does `ssh` fail with "no matching key exchange method"?

The board offers only the post-quantum hybrid key exchange
`mlkem768x25519-sha256`, available from OpenSSH 9.9. Update the PC's
OpenSSH.

### Why is `scp` refused?

Use `scp -O` (the classic SCP protocol). Newer OpenSSH uses SFTP by
default, which the board does not implement.

### Does it support Python / Linux programs?

No. DhruvaOS is not Linux. Programs are kernel tasks or shell commands
written in vāṇī; see [Adding a shell command](advanced/04_add_command.md).

### Which WiFi and Bluetooth dongles work?

WiFi: RTL8188CU-based USB dongles (for example the Edimax EW-7811Un).
Bluetooth: Broadcom-based USB dongles. Others are not supported yet.

### How fast is it?

Interrupt handlers finish within tens of microseconds; scheduler wake-up
latency is measured with `latency show`. Network throughput is modest — the
Pi 1 encrypts WiFi traffic partly in software — about 1-2 Mbit/s.

### Where do I report a bug or contribute?

On GitHub. See `CONTRIBUTING.md`: run the QEMU suite before sending a
change, and describe what you tested on hardware.
