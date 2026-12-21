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

No. One ordinary file holds up to 20 KB; a stream up to about 1.5 MB in
practice; the whole filesystem about 3.3 MB, whatever the card size.
DharaFS keeps critical data crash-safe — configuration, keys, logs, small
data — and is not built for media. Files of tens of MB to hundreds of GB
need a separate bulk-data store on the rest of the card, which is on the
roadmap.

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
