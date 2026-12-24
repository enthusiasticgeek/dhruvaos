# Shipping a product: the software bill of materials

Every build writes `build/dhruvaos.spdx.json`: a **software bill of
materials** (SBOM) in the SPDX 2.3 format. It lists everything your product
contains and everything that built it, with versions, licenses and
checksums. In the EU, the Cyber Resilience Act requires an SBOM and a way
of handling vulnerabilities for products with software in them, sold from
December 2027. If you build a product on DhruvaOS, this file is your
starting point.

```text
$ ./build.sh
...
sbom: /home/you/dhruvaos/build/dhruvaos.spdx.json -- 26 packages (19 kosh), 26 relationships (SPDX 2.3)
Built /home/you/dhruvaos/build/dhruva.elf
```

## What is in it

A real build's packages (name, version, license):

```text
  DhruvaOS kernel                              b5634f0-dirty  Apache-2.0
  DhruvaOS stage0 boot loader                  b5634f0-dirty  Apache-2.0
  aes                                          0.2.0          Apache-2.0
  chacha20_poly1305                            0.2.1          Apache-2.0
  ...
  json                                         0.1.1          Apache-2.0
  ssh                                          0.2.2          Apache-2.0
  tls13                                        0.2.2          Apache-2.0
  libgcc (arm-none-eabi)                       14.2.1         GPL-3.0-or-later WITH GCC-exception-3.1
  rtl8192cufw_TMSC.bin (Realtek RTL8188CU/RTL8 NOASSERTION    LicenseRef-Realtek-rtlwifi-firmware
  vanic (vāṇी compiler)                        0.9.8-dev      Apache-2.0
  LLVM llc                                     19.1.7         Apache-2.0 WITH LLVM-exception
  arm-none-eabi-gcc (assembler, linker driver) 14.2.1         GPL-3.0-or-later
```

And how they relate:

| Relationship | Meaning |
|---|---|
| kernel CONTAINS each kosh package | the crypto, protocol and codec libraries compiled in (`vendor/`) |
| libgcc STATIC_LINK kernel | GCC's support routines (e.g. division) linked into the image; the GCC runtime library exception allows that in any product |
| firmware RUNTIME_DEPENDENCY_OF kernel | the WiFi chip's firmware: not in the image, it lives on the SD card (`fetch_wifi_firmware.sh`) and is loaded into the dongle at run time. Realtek's license allows redistribution in binary form |
| vanic, llc, gcc BUILD_TOOL_OF kernel | what turned the source into the image, with the compiler's git commit |

`b5634f0-dirty` is the git version of the source the image came from.
`-dirty` means the tree had uncommitted changes, so build releases from a
clean tree.

## Why you can trust the checksums

- The kernel and stage0 entries carry the SHA-256 of the built files.
- Each kosh package carries the checksum the **registry published** for that
  version (kosh-index). Before writing anything, the tool checks that every
  `vendor/<name>` is identical to its package repository
  (`tools/vendor_sync.py --check`). If someone edited a vendored copy, the
  build stops instead of writing an SBOM that lies.

## Checking an SBOM

```text
$ python3 tools/sbom.py --check build/dhruvaos.spdx.json
sbom: structure OK
```

This checks the SPDX 2.3 required fields, that IDs are unique and that
every relationship points at a package that exists. The file is standard
SPDX JSON, so vulnerability scanners that read SPDX can match the
packages against advisories.

## When you change things

- **A new kosh package** in `vendor/` appears automatically, with its
  version and license from its `vani.toml`.
- **Your own application code** is part of the kernel image (DhruvaOS links
  applications in), so it is covered by the kernel entry. If it uses
  third-party code, vendor that code as its own package so it gets its own
  entry.
- **Other firmware** your product loads must be added to `tools/sbom.py`.
  The WiFi blob shows how: its download location, license and checksum.
