# Introduction

<p align="center"><img src="images/logo.png" alt="DhruvaOS logo" width="240"></p>

DhruvaOS is a small operating system for the **Raspberry Pi 1 Model B**,
written in [vāṇī](https://github.com/enthusiasticgeek/vani-compiler). It
aims to behave as much like a real-time OS as a hobby project can:
priority-based scheduling with bounded latency, a crash-safe filesystem
(DharaFS), and a kernel that can always be replaced over the serial line
or the network, even when the new one fails to boot.

It is meant for DIY devices: a sensor logger, a GPIO controller, a small
network service, an audio source. The Pi 1 B is old and cheap, and often
sitting unused in a drawer; DhruvaOS gives it a second life instead of the
landfill.

[What you can build](applications.md) lists project ideas with the pages
each one needs.

## How these tutorials are organised

- **Beginner** — run it in QEMU, then on the board; files, users, WiFi,
  powering off safely. No programming needed.
- **Intermediate** — kernel updates, SSH/SCP, large files, GPIO,
  Bluetooth, the access point, and finding out what went wrong.
- **Advanced** — building your own image, the real-time model, the
  security model, adding a command, and the test suites.
- **FAQ** — short answers to the questions people ask first.

Every console example shows real output. Lines starting with `$` are what
you type at the DhruvaOS shell; `pc$` is a shell on your Linux PC.

The complete command list is in
[docs/COMMANDS.md](https://github.com/enthusiasticgeek/dhruvaos/blob/master/docs/COMMANDS.md);
these pages teach the commands in a sensible order.
