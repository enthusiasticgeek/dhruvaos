# Building from source and build profiles

## Tools

- `vanic`, the vāṇī compiler
  ([vani-compiler](https://github.com/enthusiasticgeek/vani-compiler)),
  built with `cargo build --release`. Point `build.sh` at it with
  `VANIC=/path/to/vani-compiler/target/release/vanic` if it is not at the
  default path set near the top of `build.sh`.
- `arm-none-eabi` binutils (assembler, linker, objcopy), LLVM, Python 3.
- `qemu-system-arm` for the tests.

## Build

```sh
pc$ ./build.sh              # build/dhruva.elf (QEMU and the board)
pc$ ./build_real_hw.sh      # + build/dhruva_real_hw.img and build/stage0.img
```

One binary runs on both: at boot it asks the GPU firmware whether it is on
a real board or in QEMU and configures itself (watchdog, demo tasks, test
writes) accordingly.

A full build takes a while (the whole kernel is one optimised compilation
unit). Before it, `build.sh` runs cheap gates that fail fast:
`tools/layer_deps.py --check` (no portable code touches hardware except
through a HAL contract), the storage-layout check and the scratch-slot
check. `vanic check kernel/kernel_main.vani` type-checks without building.

## Configuration

Features are compile-time switches in `config/<board>.conf`, turned into
vāṇī constants by `tools/genconfig.py`. A disabled feature folds away
completely.

```ini
CONFIG_WIFI=y          # WiFi client
CONFIG_BLE=y           # Bluetooth
CONFIG_UI=y            # HDMI desktop + USB keyboard/mouse
CONFIG_TICK_HZ=1000    # scheduler tick
CONFIG_HEAP_MB=32
CONFIG_MAX_TASKS=64
CONFIG_TEST_CMDS=y     # test/demo commands and fault injection
```

An unknown key is an error (a typo must not silently leave a feature at its
default), and impossible combinations are refused (`CONFIG_WIFI=y` needs
`CONFIG_NET=y`).

## Profiles

| Config file | For |
|---|---|
| `config/rpi1.conf` | development: everything on, test commands included |
| `config/rpi1-product.conf` | a device you ship: test, demo and fault-injection commands removed (`CONFIG_TEST_CMDS=n`) |
| `config/rpi1-minimal.conf` | wired/serial only: no WiFi, Bluetooth, SSH or desktop (tested by `test/qemu_config_minimal_test.py`) |

```sh
pc$ CONFIG=config/rpi1-product.conf ./build_real_hw.sh
```

In the product build `fault`, `demo`, `bench`, the protocol echo demos,
`tcpsink`, `sdmb` and `wifi reg` answer
`not available in this build (product profile: ...)`, and the scheduler's
demo lock cycles are compiled out.

Next: [real-time](02_realtime.md).
