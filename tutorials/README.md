# DhruvaOS tutorials (mdBook)

The source of the DhruvaOS tutorial book: beginner → intermediate →
advanced, then an FAQ. Every console example was captured from a real
session (QEMU `raspi1ap`, or the Pi 1 Model B where the hardware matters).

```sh
cargo install mdbook          # once
cd tutorials
mdbook serve --open           # live preview
mdbook build                  # HTML in tutorials/book/
```

When a command changes, update the chapter that shows it and re-capture
its output. `docs/COMMANDS.md` stays the complete reference; these pages
teach in order.
