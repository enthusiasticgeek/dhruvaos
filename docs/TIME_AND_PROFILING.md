# Time, NTP and profiling (2026-12-05)

## Clock

* **Uptime** is 64-bit microseconds since boot (`uptime`), extended from the
  32-bit 1 MHz counter (which wraps every 71.6 min). It never jumps; every
  interval measurement uses it.
* **Wall clock** = uptime + an offset, set by NTP, an RTC, or `date set
  YYYY-MM-DD HH:MM:SS` (UTC, needs `CAP_SYS`). Before that, timestamps are
  relative to boot (`+123.456`). `date` shows local time and the source.
* **RTC** (`hal/rtc.vani`): the Pi 1 B has none. A board with one sets the
  clock from it at boot, and NTP rewrites it when they differ by more than
  a second.
* Clock steps of more than a second are recorded in the security log
  (`CLOCK_SET`).

## Time zone

`timezone <name | POSIX rule>` (needs `CAP_SYS`, saved in
`/config/timezone`; default UTC). Built-in names include Asia/Kolkata (IST),
Asia/Kathmandu, Asia/Dhaka, Asia/Karachi, Asia/Colombo, Asia/Dubai,
Asia/Singapore, Asia/Shanghai, Asia/Tokyo, Australia/Sydney, Europe/London,
Europe/Berlin/Paris, America/New_York/Chicago/Denver/Phoenix/Los_Angeles,
UTC. Anything else as a POSIX rule, e.g. `EST5EDT,M3.2.0,M11.1.0` or
`<+0545>-5:45`. DST rules use the `Mm.w.d[/time]` form; checked against the
IANA database in `test/qemu_time_test.py`. `date utc <unix seconds>` shows
any instant in local time.

## NTP

`ntp` (status), `ntp sync` (now), `ntp servers <host[:port]> ...` (up to 4,
saved in `/config/ntp`; needs `CAP_NET_ADMIN`). Order tried: the network's
own server (DHCP option 42), then the list, else time.cloudflare.com,
time.google.com, pool.ntp.org, time.nist.gov. Syncs hourly; failures back
off from 64 s to 1 h; never interrupts an SSH session in progress.

NTP is unauthenticated, so the client checks: a random transmit timestamp
echoed back (forgery), replies only from the server queried (firewall),
leap/stratum sanity ("kiss of death"), a plausible year (2026-2099), and a
step of more than an hour from a set clock needs a second, different
server to agree within 2 s. Authenticated time (NTS, RFC 8915) is on the
TODO list.

## Profiling

Every 60 s (`profile period <s>`), task_e samples:

* heap bytes and allocations (`heap` lists allocations tasks made after
  boot, with tick, task and size),
* the DMA pool,
* every task's **exact stack high-water mark**, kernel-mode and user-mode
  stacks (each stack is filled with a pattern when created; the deepest
  overwritten word is found by a privileged scan in 256-word steps),
* network frames and bytes sent/received.

`profile` shows the current numbers, the stack table and the last samples;
`profile now` samples immediately. A line is appended to `/logs/profile-*.log`
(rotated, 4 x 4 KB) whenever the heap or a stack grew, and every 10th sample
otherwise, stamped with UTC wall time (or time since boot). Heap growth
after boot or a growing stack is the early warning for a leak or an
overflow.
