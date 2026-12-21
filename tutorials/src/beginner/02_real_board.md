# The real board: card, serial cable, first login

## Prepare the SD card

The card holds the GPU firmware, the first-stage loader (*stage0*) and two
kernel slots. `docs/HARDWARE_IN_LOOP.md` has the exact steps; in short:

1. Format the card with one FAT32 partition and copy the Raspberry Pi
   firmware files (`bootcode.bin`, `start.elf`, `fixup.dat`).
2. Install stage0 as `kernel.img`: `./update_stage0.sh /dev/sdX`
   (replace `sdX` with your card — check with `lsblk` first; the wrong
   device is erased).
3. Write the kernel into a slot (the same script, or later over the
   serial line, see [Updating the kernel](../intermediate/01_kernel_update.md)).

## Connect the serial console

Wire the 3.3 V adapter (TX↔RX crossed, GND to GND) and open it at
115200 baud, 8N1:

```sh
pc$ picocom -b 115200 /dev/ttyUSB0
```

Power the board. stage0 prints which slot it boots, then the kernel's boot
log follows, ending in `PASS`.

## Set the root password

```text
$ passwd root <a password of 8+ characters>
```

From now on the console asks you to log in:

```text
$ login root <password>
login ok
```

The console logs out by itself after 10 minutes without input
(`CONFIG_CONSOLE_IDLE_S`). Passwords are stored as salted PBKDF2 hashes,
and repeated wrong passwords lock the account for a while.

> **Device key.** Secrets (passwords, WiFi credentials, Bluetooth bonds)
> are sealed with a per-device key. Until it is provisioned
> (`test/devkey_provision.py` from the PC), DhruvaOS keeps such secrets in
> RAM only and says so: `ok (RAM only -- not persisted: no device key)`.
> Provision it once, early.

## Look around

```text
$ uptime
$ tasks
$ diagnose
```

`diagnose` prints a health report: heap, scheduler, interrupts, power
supply (`under_voltage` tells you if the supply is too weak — a common
cause of trouble on a Pi), and recent activity.

Next: [files](03_files.md).
