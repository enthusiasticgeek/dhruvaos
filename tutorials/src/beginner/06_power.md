# Rebooting and powering off safely

```text
$ shutdown
```

waits until the filesystem has written everything, then prints
`SAFE TO POWER OFF`. **Unplug only after that.** DharaFS survives a power
cut by design (you never get a half-written file), but the last few
seconds of writes may be lost, and an SD card mid-write can be damaged by
the cut itself.

```text
$ reboot
```

flushes the filesystem and restarts.

## If the board hangs

A hardware watchdog resets the board when the kernel stops answering, and a
health monitor stops feeding the watchdog when a task hangs (a deadlock or
a task stuck for two minutes). After such a reset the boot log says why,
and these show what happened just before:

```text
$ resetreason
$ blackbox
$ blackbox console
```

`blackbox console` prints the last console output of the previous boot —
the lines the board printed just before it reset. See
[Diagnosis](../intermediate/07_diagnosis.md).

## If a new kernel does not boot

stage0 counts boot attempts. A kernel that fails to boot three times is
abandoned and the previous slot boots again — you cannot brick the board
with a bad kernel update. See
[Updating the kernel](../intermediate/01_kernel_update.md).

That completes the beginner part. Next:
[Updating the kernel](../intermediate/01_kernel_update.md).
