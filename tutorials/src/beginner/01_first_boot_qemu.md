# First boot in QEMU (no hardware)

You can run DhruvaOS on your PC before touching a board. QEMU emulates the
Raspberry Pi 1 (`raspi1ap`), including the SD card and the serial console.

## Start it

Create an empty 64 MB SD-card image and boot the kernel with it:

```sh
pc$ truncate -s 64M sd.img
pc$ qemu-system-arm -M raspi1ap -kernel build/dhruva.elf -serial stdio -display none \
        -drive file=sd.img,if=sd,format=raw,cache=writethrough
```

The boot log scrolls by and ends with a line reading `PASS`. The first boot
formats the filesystem on the empty image; you will see
`DharaFS: background recovery scan complete` a few seconds later. Press
Enter for a prompt.

To quit QEMU press `Ctrl-a` then `x`. Running `shutdown` first is the
polite way (it flushes the filesystem), just as on the board.

## Your first commands

Who am I?

```text
$ id
console: WARNING no root password set -- the console is open as root; `passwd root <password>` enables login
uid=0 gid=0 caps=0x000000FF CAP_UPDATE CAP_KEYS CAP_NET_ADMIN CAP_SYS CAP_FS_ADMIN CAP_AUDIT CAP_GPIO CAP_MIC task=5
```

On a fresh system the console is open as root, and it warns you. Setting a
root password is the first thing to do on a real board (next chapter).

How long has it been running, and who is logged in?

```text
$ uptime
up 00:00:45.116
$ who
tty0 (UART)     root
tty1 (keyboard) 65534
```

`tty0` is the serial console; `tty1` is a USB keyboard on the HDMI
console (nobody, uid 65534, until someone logs in there).

What is running?

```text
$ tasks
slot name      base eff  state                 run_ticks  uid
  0  high      0    0    sleep 746 ticks      4  0
  ...
  4  gc/net    3    3    sleep 3819 ticks      6466  0
  5  shell     3    3    running              590  0
 13  sshd      3    3    sleep 362 ticks      37  0
 15  watchdog  0    0    sleep 355 ticks      88  0
```

Each task has a priority (`base`; 0 is the highest) and a state. The shell
you are typing into is task 5. Priorities and budgets are covered in
[Real-time](../advanced/02_realtime.md).

A calculator, to prove the shell parses what you type:

```text
$ eval (7+5)*3
36
```

## What QEMU does not have

QEMU has no WiFi or Bluetooth radio and no real GPIO pins, and its timing
is not the board's. Everything else — the shell, the filesystem, users,
the network stack over a virtual USB Ethernet adapter — behaves as on the
board, which is why the regression tests run there.

Next: [the real board](02_real_board.md).
