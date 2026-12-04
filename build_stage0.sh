#!/usr/bin/env bash
# Builds the A/B kernel-slot stage-0 loader (boot/stage0/) -- completely
# independent of build.sh/vanic: stage-0 has no vani dependency at all,
# so it gets its own tiny, fast build pipeline that never needs the
# (slow, llc -O1) real kernel rebuilt just to iterate on this.
#
# Usage: ./build_stage0.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$ROOT/build"
CPU="arm1176jzf-s"

mkdir -p "$BUILD_DIR"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/stage0/stage0_entry.S" -o "${BUILD_DIR}/stage0_entry.o"

# 2026-12-01: stage0 is vani (boot/stage0/stage0.vani; was stage0_main.c +
# sdread.c + sha256.c). stage0_entry.S keeps only the vectors, mode/stack
# setup and machine primitives.
VANIC="${VANIC:-/home/virgo/source/vani-compiler/target/release/vanic}"
"${VANIC}" emit "${ROOT}/boot/stage0/stage0.vani" --backend=llvm -o "${BUILD_DIR}/stage0.ll"
# 2026-12-04: same IR pipeline as build.sh (see its comment): the target
# triple gives opt the 32-bit datalayout, then function-local cleanup.
opt -mtriple=armv6-none-eabi \
  -passes='always-inline,mem2reg,instcombine<no-verify-fixpoint>,simplifycfg,early-cse' \
  "${BUILD_DIR}/stage0.ll" -S -o "${BUILD_DIR}/stage0.inl.ll"
llc -mtriple=armv6-none-eabi -mcpu="${CPU}" -filetype=obj -O1 \
  -function-sections -data-sections \
  "${BUILD_DIR}/stage0.inl.ll" -o "${BUILD_DIR}/stage0_vani.o"
arm-none-eabi-gcc -nostdlib -ffreestanding \
  -Wl,--gc-sections -Wl,-T,"${ROOT}/boot/stage0/link.ld" \
  "${BUILD_DIR}/stage0_entry.o" "${BUILD_DIR}/stage0_vani.o" \
  -lgcc \
  -o "${BUILD_DIR}/stage0.elf"

arm-none-eabi-objcopy -O binary "${BUILD_DIR}/stage0.elf" "${BUILD_DIR}/stage0.img"

echo "Built ${BUILD_DIR}/stage0.elf / ${BUILD_DIR}/stage0.img"
echo "Size: $(stat -c%s "${BUILD_DIR}/stage0.img") bytes"
