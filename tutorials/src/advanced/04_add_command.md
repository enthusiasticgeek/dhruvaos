# Adding a shell command

All kernel code is vāṇī. The shell lives in `kernel/app/shell.vani`.

## 1. Add the command

In `shell_exec_line_body` (or the dispatch function it calls), add a block:

```vani
if shell_cmd_is(line_buf, cmd_end, "hello") {
  let _ = uart_puts("hello, ");
  let _ = uart_put_i64(uptime_ms() / 1000);
  return uart_puts(" s since boot\n");
}
```

`line_buf` holds the typed line, `cmd_end` the end of the first word;
`shell_find_space`, `shell_word_matches` and `shell_parse_decimal` pick
out arguments.

## 2. Decide who may run it

If it changes the system, give it a capability in
`shell_cmd_required_cap` (e.g. `CAP_SYS`); otherwise every logged-in user
may run it. If it is a test or demo, list it in `shell_cmd_is_test_only` so
product builds leave it out.

## 3. Follow the kernel's rules

- **No per-call heap allocation.** The kernel heap is never freed; a
  command that allocates on every run leaks. Use a persistent scratch
  buffer or a `static` array.
- **Respect the layers.** Portable code (`kernel/app`, `net`, `wifi`, ...)
  reaches hardware only through a HAL contract in `kernel/hal/*.vani`; a
  new cross-layer call needs a `// contract:` line there, or the build's
  layer gate fails.
- **Bound every copy.** Check lengths from outside against the destination
  before copying.
- **Do not hold a lock while sleeping**, and keep interrupt-masked sections
  short (microseconds).

## 4. Document and test it

Add it to `docs/COMMANDS.md`, and add or extend a QEMU test in `test/` that
runs it and checks the output (see [Testing](05_testing.md)). Run
`vanic check kernel/kernel_main.vani` first: it catches type errors in a
fraction of a full build's time.

Next: [testing](05_testing.md).
