# Contributing to DhruvaOS

Thanks for your interest. DhruvaOS is a hobby project held to a real-time
OS standard, so these rules are about keeping the system predictable and
always updatable.

## Ground rules

1. **All code in vāṇी.** No C. Assembly only for true CPU primitives
   (exception vectors, context switch), and it must follow the AAPCS: only
   r0-r3 and r12 are scratch.
2. **Root causes, not workarounds.** Don't add retries, delays or pacing to
   hide a bug. Find out why it happens and fix that. Say what the cause was
   in the commit message.
3. **Never break remote updates.** The kernel must stay updatable over UART
   and the network. A change that could stop the board booting or answering
   must be tested on the inactive slot first.
4. **Portable by default.** Shared code goes through the HAL contracts in
   `kernel/hal/`. Board facts live in the per-board map, not in shared code.
   The build checks that shared code uses no hardware addresses.
5. **Bounded everything.** No unbounded loops or waits in kernel paths, no
   per-call heap allocation (the heap never frees; use a buffer allocated
   once at boot), and stack bounds declared with `#[bounded_stack]`.
6. **Keep tested features.** Don't remove working functionality without
   discussing it first.
7. **Don't edit `vendor/`.** Those files are synced from their own kosh
   packages with `tools/vendor_sync.py`. Fix the package and sync.

## Before you send a change

```sh
./build.sh                          # builds and runs the static checks
python3 test/run_qemu_suite.py      # the full QEMU suite must pass
```

For anything that touches drivers, timing, USB, the SD card or networking,
also test on a real Pi 1 Model B. QEMU has missed real bugs before.
`docs/HARDWARE_IN_LOOP.md` explains the setup. When testing on hardware:

- Deploy only to the inactive slot.
- Use `shutdown` before removing power, never cut power during a write.
- Don't run destructive `fault` commands on a board you can't reach
  physically.

## Commits

- One logical change per commit, with a message that says what changed and
  why.
- Update the documentation in the same commit: `docs/COMMANDS.md` for a new
  or changed shell command, and the relevant manual for behaviour changes.
- Never commit secrets: WiFi passwords, device keys, signing keys or OTP
  values.

## New shell commands

Add the command in `kernel/app/shell.vani` (or `kernel/board/<board>/` for
board-only diagnostics). Give it the right capability in `shell_cmd_required_cap`,
print a `usage:` line for bad arguments, and add it to `docs/COMMANDS.md`.

## Reporting bugs and security issues

Open an issue with the exact command, the console output, and the board or
QEMU details. For a security problem, contact the maintainer privately first
instead of filing a public issue.

## License

By contributing you agree your work is licensed under the Apache License 2.0
(see `LICENSE`).
