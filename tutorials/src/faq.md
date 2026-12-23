# FAQ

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
see [Sound out of the headphone jack](intermediate/04b_audio.md), and it
streams to Bluetooth speakers. It cannot record: the Pi 1 B has no audio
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
