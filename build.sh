#!/usr/bin/env bash
# Dhruva Phase 0+1 build: boot.S + context_switch.S + kernel_main.vani ->
# dhruva.elf, bootable under `qemu-system-arm -M raspi1ap` with zero
# physical hardware.
#
# Pipeline, and why each step is shaped this way:
#   1. Assemble boot.S natively with arm-none-eabi-gcc.
#   2. Emit kernel_main.vani as LLVM IR (vanic's C --no-std emission has
#      an unrelated bug -- unconditionally includes <pthread.h>/<sched.h>
#      even in no-std mode -- so the LLVM path is used instead).
#   3. Lower to an ARM object file with -function-sections/-data-sections:
#      vani's LLVM emission always includes its entire builtin-runtime
#      helper library (string/math/threading functions) regardless of
#      whether the program actually calls them, and plain GlobalDCE won't
#      prune them since they carry external linkage on purpose (for
#      cross-module linking). Per-function sections let the *linker*
#      prune by real reachability from _start instead.
#   4. Link with --gc-sections against the custom linker script, which
#      also discards .ARM.exidx/.ARM.extab (C++ exception-unwind tables
#      neither boot.S nor kernel_main.vani need, but that pull in an
#      unresolvable personality-routine symbol if left in).
#   5. The runtime the generated code expects (strlen/memcpy/dprintf, the
#      panic handler behind exit) is vani too: kernel/core/runtime.vani
#      (2026-12-01; was boot/rpi1/runtime_stubs.c). kernel/arch/armv6/rt_prim.S holds
#      only its logic-free machine primitives.
#   6. -lgcc at link time -- ARMv6 (arm1176jzf-s) has no hardware
#      integer-divide instruction, so any `/` on an i64 (first needed by
#      Phase 4 task #10's expression evaluator; nothing before it ever
#      divided) compiles down to a call to `__aeabi_ldivmod`. That's a
#      *compiler support* routine, not part of libc -- arm-none-eabi's
#      own libgcc.a supplies it and is safe to link into a freestanding
#      build (no OS/libc dependencies of its own), unlike pulling in a
#      real libc would be.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${BUILD_DIR:-${ROOT}/build}"   # override to build elsewhere (e.g. while a test suite uses build/)
VANIC="${VANIC:-/home/virgo/source/vani-compiler/target/release/vanic}"
# Kernel configuration (docs/ARCHITECTURE.md): board, CPU, LLVM target and
# feature switches come from config/<board>.conf; tools/genconfig.py turns it
# into kernel/config/config_gen.vani (consts + the board's module list).
CONFIG="${CONFIG:-${ROOT}/config/rpi1.conf}"
python3 "${ROOT}/tools/genconfig.py" "${CONFIG}"
CPU="$(python3 "${ROOT}/tools/genconfig.py" "${CONFIG}" --print CPU)"
TRIPLE="$(python3 "${ROOT}/tools/genconfig.py" "${CONFIG}" --print TRIPLE)"
# 2026-12-05: board config values the assembly needs too
MAX_TASKS="$(python3 "${ROOT}/tools/genconfig.py" "${CONFIG}" --print CONFIG_MAX_TASKS)"
HEAP_MB="$(python3 "${ROOT}/tools/genconfig.py" "${CONFIG}" --print CONFIG_HEAP_MB)"
ASM_DEFS="-DCONFIG_MAX_TASKS=${MAX_TASKS} -DCONFIG_HEAP_MB=${HEAP_MB}"
# 2026-12-22: ALIGN_CHECK=1 -> SCTLR.A on: every unaligned access faults
# ("alignment fault" in the abort report). QEMU honours SCTLR.A although it
# performs unaligned accesses correctly otherwise -- so this is how the QEMU
# suite finds the unaligned accesses that only the real board gets wrong.
# Test builds only (use BUILD_DIR=... so build/ stays the normal kernel).
if [ "${ALIGN_CHECK:-0}" = "1" ]; then ASM_DEFS="${ASM_DEFS} -DCONFIG_ALIGN_CHECK=1"; fi

mkdir -p "${BUILD_DIR}"

# Round 176: static stack-budget gate, added after round 166's Pi 4/5
# boot-stack overflow (27032 bytes needed vs. a 16KB budget) went
# undetected until a live QEMU boot corrupted unrelated memory --
# `vanic stack-depth` existed the whole time but was only ever run by
# hand, after the fact, while debugging. 14336 (14KB) is boot/rpi1/
# link.ld's own 16KB (0x4000) boot stack minus a 2KB margin (smaller
# absolute margin than Pi 4/5's -- this board's own real headroom is
# already comfortable at ~7.9KB measured, and 16KB total leaves less
# room for a large margin to begin with). Bump both this number and
# link.ld's own allocation together if a real budget increase is ever
# needed; don't just raise one to silence the other. Covers the boot-
# time call chain reachable from kernel_main -- the same class of bug
# round 166 hit. Pi 1's dynamically-created tasks (task_create, each
# with its own real, MMU-guard-page-protected 4096-byte stack via
# dhruva_alloc_stack_guarded -- see that function's own comment in
# kernel/core/runtime.vani) each deserve their own gate too, but
# gating all 4 dynamic tasks (task_custom_demo/task_mutex_demo_low/
# task_mutex_demo_high/task_fsq) plus the 6 fixed built-in ones
# (task_a..task_f) would add real cost to every single build.
# Deliberately left as a documented gap rather than silently skipped --
# run manually before any round that adds real depth to one of those
# task bodies:
#   vanic stack-depth kernel/kernel_main.vani --entry=<task_fn> --max=3584 (dynamic tasks, 4096-byte stack minus margin)
#
# PERFORMANCE (2026-10-11): this gate used to run here as its own
# `vanic stack-depth` invocation, a wholly separate process from the
# `vanic emit` call further below -- each one independently re-paid
# the full lex+parse+typecheck(+SMT) cost for the exact same file.
# `emit`'s own `--stack-depth-entry=`/`--stack-depth-max=` flags (added
# the same day, once that double cost was identified) run this SAME
# gate check against the IR `emit` already produced for itself, so the
# check and the real build output now come from ONE `vanic` invocation
# -- see that call, moved up to here so a budget failure is still
# caught before any of the C-file compilation below runs.
"${VANIC}" emit "${ROOT}/kernel/kernel_main.vani" --backend=llvm \
  --stack-depth-entry=kernel_main --stack-depth-max=14336 \
  -o "${BUILD_DIR}/kernel_main.ll"

# ASM safety audit gate, added after a from-scratch full-codebase audit
# (test/asm_safety_audit.py) found 2 real #[stack_cost] underestimates
# that the stack-depth gate above can't see on its own -- that gate
# trusts whatever number an extern fn declares; this one cross-checks
# the declared number against the real push{...} in the .S file that
# actually defines it. Also statically scans every boot/*.S file for
# (a) reads of a register still clobbered by a call to a known
# register-clobbering helper (e.g. mem_barrier's documented r0/r1
# zeroing) and (b) push/pop stack imbalance. Exits 1 on any DEFINITE
# finding, which -- combined with `set -euo pipefail` above -- halts
# the build; REVIEW findings are printed but non-fatal. Run it by hand
# any time an .S file changes without a full build (`python3
# test/asm_safety_audit.py --boot-dir boot --boot-dir kernel --vani kernel`).
python3 "${ROOT}/test/asm_safety_audit.py" \
  --boot-dir "${ROOT}/boot" --boot-dir "${ROOT}/kernel" --vani "${ROOT}/kernel"

# 2026-12-23: WCET of the assembly primitives. vanic now treats an extern
# without a declared cost as UNBOUNDED (it used to cost 0 cycles + the
# call); tools/asm_wcet.py computes each primitive's longest path and the
# declared #[wcet(cycles=N)] must still cover it (after an .S edit: run
# `python3 tools/asm_wcet.py --write`). ~1 min (one vanic estimate pass).
python3 "${ROOT}/tools/asm_wcet.py" --check

# Layering gate (docs/ARCHITECTURE.md, 2026-12-02): portable layers (net,
# wifi, bt, fs, core, services, app, crypto) may reach hardware only
# through the HAL contract names in kernel/hal/*.vani, every contract
# name must have a drivers/board/arch implementation, and a contract's
# written signature must match it. Fails the build otherwise.
python3 "${ROOT}/tools/layer_deps.py" --check
# 2026-12-04: each dhruva_scratch_slot id belongs to one file (shared
# persistent buffers silently wipe each other)
python3 "${ROOT}/tools/scratch_slot_check.py"

# Storage-layout gate (2026-12-04): the board's raw block map
# (kernel/board/<board>/storage_layout.vani) has no overlaps, stays below
# the first partition, matches hal/storage.vani, and the copies in the PC
# card tools / stage0 / asm agree with it. Fails the build otherwise.
python3 "${ROOT}/tools/storage_layout_check.py" "${CONFIG}"

# Per-task stack-depth gate (user request, 2026-10-18): the kernel_main
# gate above only ever covered kernel_main's own boot-time call chain --
# every real task entry point (task_a..f, the 4 dynamically-created
# demo tasks) was a documented, manual-only gap ("run manually before
# any round that adds real depth to one of those task bodies", this
# file's own comment above). That's exactly how task_fsq's own real
# stack overflow (task #245: 4096 allocated vs. a measured 4152-byte
# worst case) went undetected until someone happened to run the tool
# by hand. test/task_stack_depth_check.py runs `vanic stack-depth
# --format=json` ONCE and checks every real task against its own
# allocated stack size (minus the same 1/8 margin the kernel_main gate
# above already uses), so this can never silently regress again.
python3 "${ROOT}/test/task_stack_depth_check.py" "${VANIC}" "${ROOT}/kernel/kernel_main.vani"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/board/rpi1/boot.S" -o "${BUILD_DIR}/boot.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/arch/armv6/mmu_init.S" -o "${BUILD_DIR}/mmu_init.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/arch/armv6/context_switch.S" -o "${BUILD_DIR}/context_switch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/arch/armv6/irq_entry.S" -o "${BUILD_DIR}/irq_entry.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/arch/armv6/fiq_entry.S" -o "${BUILD_DIR}/fiq_entry.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/arch/armv6/swi_entry.S" -o "${BUILD_DIR}/swi_entry.o"

# 2026-12-04: the security version (anti-rollback) goes into the image's
# identity block (vectors.S); genconfig gives vani the same number.
SECURITY_VERSION="$(tr -dc '0-9' < "${ROOT}/kernel/SECURITY_VERSION")"
arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} -DDHRUVA_SECURITY_VERSION="${SECURITY_VERSION}" \
  "${ROOT}/kernel/board/rpi1/vectors.S" -o "${BUILD_DIR}/vectors.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/drivers/sd/bcm2835_sdhost_fifo.S" -o "${BUILD_DIR}/sdcard_state.o"







































































# 2026-12-01: the kernel runtime is vani (kernel/core/runtime.vani); this
# is only its logic-free machine primitives + the heap arena
arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${ASM_DEFS} \
  "${ROOT}/kernel/arch/armv6/rt_prim.S" -o "${BUILD_DIR}/rt_prim.o"
# 2026-11-30: display/input primitives (the logic itself is vani:
# kernel/drivers/usb/hidq.vani, kernel/app/ui/ui.vani)
# 2026-12-03: -mtriple gives opt the target datalayout (vanic's IR carries
# none, so opt assumed 64-bit pointers and could not prove that
# `ptrtoint ptr to i64` fits in 32 bits). With it, function-local cleanup
# (instcombine/simplifycfg/early-cse) folds vanic's provably-dead i64
# overflow checks on address arithmetic: buf_read_byte 12 -> 2 instructions,
# kernel text -119 KB. Deliberately no IPO inlining, loop transforms or
# vectorizing; MMIO stays `volatile`, so no hardware access is merged.
opt -mtriple="${TRIPLE}" \
  -passes='always-inline,mem2reg,instcombine<no-verify-fixpoint>,simplifycfg,early-cse' \
  "${BUILD_DIR}/kernel_main.ll" -S -o "${BUILD_DIR}/kernel_main.inl.ll"
llc -mtriple="${TRIPLE}" -mcpu="${CPU}" -filetype=obj -O1 \
  -function-sections -data-sections \
  "${BUILD_DIR}/kernel_main.inl.ll" -o "${BUILD_DIR}/kernel_main.o"

arm-none-eabi-gcc -nostdlib -ffreestanding \
  -Wl,--gc-sections -Wl,-T,"${ROOT}/kernel/board/rpi1/link.ld" \
  "${BUILD_DIR}/boot.o" "${BUILD_DIR}/mmu_init.o" "${BUILD_DIR}/context_switch.o" \
  "${BUILD_DIR}/irq_entry.o" "${BUILD_DIR}/fiq_entry.o" "${BUILD_DIR}/swi_entry.o" "${BUILD_DIR}/vectors.o" \
  "${BUILD_DIR}/sdcard_state.o" \
  "${BUILD_DIR}/kernel_main.o" "${BUILD_DIR}/rt_prim.o" \
  -lgcc \
  -o "${BUILD_DIR}/dhruva.elf"

# 2026-12-06: tables the assembly indexes by task number must hold every slot
python3 "${ROOT}/test/asm_task_table_check.py" "${BUILD_DIR}/dhruva.elf" "${MAX_TASKS}" \
  "${ROOT}"/kernel/arch/armv6/*.S "${ROOT}"/kernel/drivers/*/*.S || exit 1

# 2026-12-24: software bill of materials (SPDX 2.3 JSON): every vendored kosh
# package (checked identical to its repo), libgcc, the WiFi firmware, the tools
python3 "${ROOT}/tools/sbom.py" || exit 1

echo "Built ${BUILD_DIR}/dhruva.elf"
echo "Run under QEMU: python3 ${ROOT}/test/qemu_run.py ${BUILD_DIR}/dhruva.elf"
