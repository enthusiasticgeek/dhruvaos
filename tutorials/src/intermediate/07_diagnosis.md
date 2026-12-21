# When something goes wrong: diagnosis

## The quick health check

```text
$ diagnose
```

heap use, scheduler counters, interrupts, mutex waits, the power supply
(`under_voltage now=0 since_boot=0` — anything else means a weak supply,
the most common cause of strange Pi behaviour), CPU load.

## Who uses the CPU and memory?

```text
$ tasks          # state, CPU ticks, stack headroom, budgets, lock counters
$ profile        # CPU use by task over the profile period
$ heap           # kernel heap and per-subsystem arenas
```

## The board reset by itself

After a watchdog or hang reset the boot log prints the reason and the last
interrupt entries. Ask again any time:

```text
$ resetreason
$ blackbox             # the previous boot's last interrupts (where the CPU was)
$ blackbox console     # the previous boot's last console output
```

`blackbox console` is the flight recorder: the console ring buffer sits in
RAM that is never cached and survives the reset, so you see the lines the
board printed just before it died. The health monitor's verdict names the
task that hung and, for a deadlock, the task it was waiting for.

## A fatal error

```text
$ crashlog       # the last fatal error: type, address, registers, task
$ incident       # what changed, failed or was refused, in one report
$ seclog         # logins, refusals, updates
```

## Network trouble

```text
$ wifi           # link state, signal, rates
$ wifi link      # detailed
$ ifconfig
$ netstat        # ARP cache and TCP connections
$ fw status      # the firewall's drop counters
```

## Latency trouble

```text
$ latency start 10
$ latency show
```

measures how late a 10 ms periodic task wakes up and names the task that
held a lock longest. See [Real-time](../advanced/02_realtime.md).

That completes the intermediate part. Next:
[Building from source](../advanced/01_build_profiles.md).
