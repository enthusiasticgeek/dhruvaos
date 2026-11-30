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
#   5. runtime_stubs.o supplies strlen/dprintf/exit -- vani's own
#      generated runtime support code assumes a hosted libc provides
#      these (str_len_bytes() calls strlen(); the compiler-inserted
#      bounds-check panic path calls dprintf()+exit()), so any bare-metal
#      vani program needs them from somewhere.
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
BUILD_DIR="${ROOT}/build"
VANIC="${VANIC:-/home/virgo/source/vani-compiler/target/release/vanic}"
CPU="arm1176jzf-s"
TRIPLE="armv6-none-eabi"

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
# boot/rpi1/runtime_stubs.c) each deserve their own gate too, but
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
# test/asm_safety_audit.py --boot-dir boot --vani kernel/kernel_main.vani`).
python3 "${ROOT}/test/asm_safety_audit.py" \
  --boot-dir "${ROOT}/boot" --vani "${ROOT}/kernel/kernel_main.vani"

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

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/rpi1/boot.S" -o "${BUILD_DIR}/boot.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/mmu_init.S" -o "${BUILD_DIR}/mmu_init.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/context_switch.S" -o "${BUILD_DIR}/context_switch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/irq_entry.S" -o "${BUILD_DIR}/irq_entry.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/fiq_entry.S" -o "${BUILD_DIR}/fiq_entry.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/swi_entry.S" -o "${BUILD_DIR}/swi_entry.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/rpi1/vectors.S" -o "${BUILD_DIR}/vectors.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/sdcard_state.S" -o "${BUILD_DIR}/sdcard_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_buf.S" -o "${BUILD_DIR}/dharafs_buf.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_state.S" -o "${BUILD_DIR}/dharafs_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_ecc_state.S" -o "${BUILD_DIR}/dharafs_ecc_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_wear_state.S" -o "${BUILD_DIR}/dharafs_wear_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_suspect_state.S" -o "${BUILD_DIR}/dharafs_suspect_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_lscache_state.S" -o "${BUILD_DIR}/dharafs_lscache_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/hwdetect_state.S" -o "${BUILD_DIR}/hwdetect_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/shell_state.S" -o "${BUILD_DIR}/shell_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/governor_state.S" -o "${BUILD_DIR}/governor_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_power_state.S" -o "${BUILD_DIR}/usb_power_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/pmccntr_state.S" -o "${BUILD_DIR}/pmccntr_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/uart_clock_state.S" -o "${BUILD_DIR}/uart_clock_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/throttled_state.S" -o "${BUILD_DIR}/throttled_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/log_state.S" -o "${BUILD_DIR}/log_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dhdl_state.S" -o "${BUILD_DIR}/dhdl_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wifi_config_state.S" -o "${BUILD_DIR}/wifi_config_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wifi_radio_state.S" -o "${BUILD_DIR}/wifi_radio_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/ble_config_state.S" -o "${BUILD_DIR}/ble_config_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/ble_radio_state.S" -o "${BUILD_DIR}/ble_radio_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/netif_state.S" -o "${BUILD_DIR}/netif_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/arp_state.S" -o "${BUILD_DIR}/arp_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/scratch_state.S" -o "${BUILD_DIR}/scratch_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/tcp_state.S" -o "${BUILD_DIR}/tcp_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dhcp_state.S" -o "${BUILD_DIR}/dhcp_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dhcp_server_state.S" -o "${BUILD_DIR}/dhcp_server_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/kernlog_state.S" -o "${BUILD_DIR}/kernlog_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/uart_rx_budget_state.S" -o "${BUILD_DIR}/uart_rx_budget_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/mailbox_state.S" -o "${BUILD_DIR}/mailbox_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_msd_state.S" -o "${BUILD_DIR}/usb_msd_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_net_state.S" -o "${BUILD_DIR}/usb_net_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_bt_state.S" -o "${BUILD_DIR}/usb_bt_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_wifi_state.S" -o "${BUILD_DIR}/usb_wifi_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wifi_efuse_state.S" -o "${BUILD_DIR}/wifi_efuse_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wifi_txtrace_state.S" -o "${BUILD_DIR}/wifi_txtrace_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/kernelupload_state.S" -o "${BUILD_DIR}/kernelupload_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/critical_config_state.S" -o "${BUILD_DIR}/critical_config_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_hub_state.S" -o "${BUILD_DIR}/usb_hub_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/usb_hid_state.S" -o "${BUILD_DIR}/usb_hid_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/fw_state.S" -o "${BUILD_DIR}/fw_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/auth_state.S" -o "${BUILD_DIR}/auth_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/ssh_auth_state.S" -o "${BUILD_DIR}/ssh_auth_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/media_crypto_state.S" -o "${BUILD_DIR}/media_crypto_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/fault_inject_state.S" -o "${BUILD_DIR}/fault_inject_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/diag_ring_state.S" -o "${BUILD_DIR}/diag_ring_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/gatt_state.S" -o "${BUILD_DIR}/gatt_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/gatt_server_state.S" -o "${BUILD_DIR}/gatt_server_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dirindex_state.S" -o "${BUILD_DIR}/dirindex_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/fsqueue_state.S" -o "${BUILD_DIR}/fsqueue_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/snapshot_state.S" -o "${BUILD_DIR}/snapshot_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/x25519_scratch.S" -o "${BUILD_DIR}/x25519_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/ed25519_scratch.S" -o "${BUILD_DIR}/ed25519_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/pki_state.S" -o "${BUILD_DIR}/pki_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/aead_hkdf_scratch.S" -o "${BUILD_DIR}/aead_hkdf_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wpa2_hmac_state.S" -o "${BUILD_DIR}/wpa2_hmac_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/aes_ccmp_scratch.S" -o "${BUILD_DIR}/aes_ccmp_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/eapol_key_scratch.S" -o "${BUILD_DIR}/eapol_key_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wpa_ptk_scratch.S" -o "${BUILD_DIR}/wpa_ptk_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/wpa_handshake_state.S" -o "${BUILD_DIR}/wpa_handshake_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/keccak_scratch.S" -o "${BUILD_DIR}/keccak_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/mlkem_scratch.S" -o "${BUILD_DIR}/mlkem_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/tls13_scratch.S" -o "${BUILD_DIR}/tls13_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/ssh_scratch.S" -o "${BUILD_DIR}/ssh_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/stack_canary.S" -o "${BUILD_DIR}/stack_canary.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/dharafs_crypto2_state.S" -o "${BUILD_DIR}/dharafs_crypto2_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/fb_state.S" -o "${BUILD_DIR}/fb_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/crashlog_scratch.S" -o "${BUILD_DIR}/crashlog_scratch.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/csprng_state.S" -o "${BUILD_DIR}/csprng_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/uart_tx_ring_state.S" -o "${BUILD_DIR}/uart_tx_ring_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm \
  "${ROOT}/boot/uart_capture_state.S" -o "${BUILD_DIR}/uart_capture_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm ${DMA_UART_STATE_CFLAGS:-} \
  "${ROOT}/boot/dma_uart_state.S" -o "${BUILD_DIR}/dma_uart_state.o"

arm-none-eabi-gcc -c -mcpu="${CPU}" -marm -nostdlib -ffreestanding \
  "${ROOT}/boot/rpi1/runtime_stubs.c" -o "${BUILD_DIR}/runtime_stubs.o"

# kernel_main.ll was already produced by the merged `vanic emit
# --stack-depth-max=...` call near the top of this script -- see that
# call site's own comment for why the separate `stack-depth`
# invocation that used to precede it (and the separate `emit` that
# used to follow, right here) are both gone now.

# ROUND 2026-09-18 (task #253 Phase 3): explicit -O1, not llc's own
# default (-O2) -- found live, via direct disassembly, not guessed:
# at the default optimization level, specific vani-generated IR
# shapes in this single enormous kernel_main basic block (thousands
# of live ranges, no internal branches) triggered a real register
# mixup in llc's own register allocator -- a later call site loaded
# an unrelated EARLIER local's value instead of its own real argument
# (confirmed twice, on two different call sites, as more code was
# added to this same function -- see RTOS_GAP_ANALYSIS.md's own task
# #253 entry for the full investigation, including why this was
# NOT root-caused to vani-compiler's own IR generation, confirmed
# correct/deterministic, nor cleanly reproduced in earlier isolated
# single-optimization-level re-testing). An isolated repro at -O0/-O1
# on the exact same broken IR did NOT reproduce the mixup; applying
# -O1 here (instead of chasing a full root cause in a third-party
# backend under real time pressure) is a genuine, empirically-
# verified mitigation, not a guess -- confirmed by re-running the full
# QEMU regression suite clean after this change. Costs some amount of
# codegen quality (not measured) for real, load-bearing correctness;
# worth revisiting if this project's own build ever migrates off this
# LLVM version or this function ever gets meaningfully smaller.
# 2026-11-30: plus mem2reg -- promotes vani locals from stack slots to SSA
# registers (no other optimization). Real HW, 4 MB WiFi kernel upload:
# TLS decrypt 3.52 -> 2.28 s, SHA-256 2.65 -> 1.89 s, TCP 2.24 -> 1.76 s;
# kernel text -284 KB. Verified with the full QEMU battery (phase4 18/18 +
# 13 suites + heap_stress + shell_interactive_check) and on the board. If a
# miscompile is ever suspected, drop `,mem2reg` first (one-word revert).
# 2026-11-29: inline ONLY the functions vanic itself marks `alwaysinline`
# (its runtime bounds-check/trap helpers) before codegen. llc never
# inlines, so every array access cost a real call (68 in one ChaCha20
# block, 32 in one SHA-256 compression) -- the bulk of the crypto/RX
# cost on the Pi 1B. No other IR optimization runs: the -O1 rationale
# above (llc -O2 register-allocation mixup) is untouched, and stack
# depth can only shrink (the inlined helpers are leaf functions with no
# locals).
opt -passes=always-inline,mem2reg "${BUILD_DIR}/kernel_main.ll" -S -o "${BUILD_DIR}/kernel_main.inl.ll"
llc -mtriple="${TRIPLE}" -mcpu="${CPU}" -filetype=obj -O1 \
  -function-sections -data-sections \
  "${BUILD_DIR}/kernel_main.inl.ll" -o "${BUILD_DIR}/kernel_main.o"

arm-none-eabi-gcc -nostdlib -ffreestanding \
  -Wl,--gc-sections -Wl,-T,"${ROOT}/boot/rpi1/link.ld" \
  "${BUILD_DIR}/boot.o" "${BUILD_DIR}/mmu_init.o" "${BUILD_DIR}/context_switch.o" \
  "${BUILD_DIR}/irq_entry.o" "${BUILD_DIR}/fiq_entry.o" "${BUILD_DIR}/swi_entry.o" "${BUILD_DIR}/vectors.o" \
  "${BUILD_DIR}/sdcard_state.o" "${BUILD_DIR}/dharafs_buf.o" \
  "${BUILD_DIR}/dharafs_state.o" "${BUILD_DIR}/dharafs_ecc_state.o" "${BUILD_DIR}/dharafs_wear_state.o" \
  "${BUILD_DIR}/dharafs_suspect_state.o" "${BUILD_DIR}/dharafs_lscache_state.o" "${BUILD_DIR}/hwdetect_state.o" "${BUILD_DIR}/shell_state.o" \
  "${BUILD_DIR}/governor_state.o" "${BUILD_DIR}/usb_power_state.o" "${BUILD_DIR}/pmccntr_state.o" \
  "${BUILD_DIR}/uart_clock_state.o" "${BUILD_DIR}/throttled_state.o" \
  "${BUILD_DIR}/log_state.o" \
  "${BUILD_DIR}/dhdl_state.o" \
  "${BUILD_DIR}/wifi_config_state.o" \
  "${BUILD_DIR}/wifi_radio_state.o" \
  "${BUILD_DIR}/ble_config_state.o" \
  "${BUILD_DIR}/ble_radio_state.o" \
  "${BUILD_DIR}/netif_state.o" \
  "${BUILD_DIR}/arp_state.o" "${BUILD_DIR}/scratch_state.o" \
  "${BUILD_DIR}/tcp_state.o" "${BUILD_DIR}/dhcp_state.o" \
  "${BUILD_DIR}/dhcp_server_state.o" \
  "${BUILD_DIR}/kernlog_state.o" \
  "${BUILD_DIR}/uart_rx_budget_state.o" \
  "${BUILD_DIR}/mailbox_state.o" \
  "${BUILD_DIR}/usb_msd_state.o" \
  "${BUILD_DIR}/usb_net_state.o" \
  "${BUILD_DIR}/usb_bt_state.o" \
  "${BUILD_DIR}/usb_wifi_state.o" \
  "${BUILD_DIR}/wifi_efuse_state.o" \
  "${BUILD_DIR}/wifi_txtrace_state.o" \
  "${BUILD_DIR}/kernelupload_state.o" \
  "${BUILD_DIR}/critical_config_state.o" \
  "${BUILD_DIR}/usb_hub_state.o" \
  "${BUILD_DIR}/usb_hid_state.o" \
  "${BUILD_DIR}/fw_state.o" \
  "${BUILD_DIR}/auth_state.o" \
  "${BUILD_DIR}/ssh_auth_state.o" \
  "${BUILD_DIR}/media_crypto_state.o" \
  "${BUILD_DIR}/fault_inject_state.o" \
  "${BUILD_DIR}/diag_ring_state.o" \
  "${BUILD_DIR}/gatt_state.o" \
  "${BUILD_DIR}/gatt_server_state.o" \
  "${BUILD_DIR}/dirindex_state.o" \
  "${BUILD_DIR}/fsqueue_state.o" \
  "${BUILD_DIR}/snapshot_state.o" \
  "${BUILD_DIR}/x25519_scratch.o" \
  "${BUILD_DIR}/ed25519_scratch.o" \
  "${BUILD_DIR}/pki_state.o" \
  "${BUILD_DIR}/aead_hkdf_scratch.o" \
  "${BUILD_DIR}/wpa2_hmac_state.o" \
  "${BUILD_DIR}/aes_ccmp_scratch.o" \
  "${BUILD_DIR}/eapol_key_scratch.o" \
  "${BUILD_DIR}/wpa_ptk_scratch.o" \
  "${BUILD_DIR}/wpa_handshake_state.o" \
  "${BUILD_DIR}/keccak_scratch.o" \
  "${BUILD_DIR}/mlkem_scratch.o" \
  "${BUILD_DIR}/tls13_scratch.o" \
  "${BUILD_DIR}/ssh_scratch.o" \
  "${BUILD_DIR}/stack_canary.o" \
  "${BUILD_DIR}/dharafs_crypto2_state.o" \
  "${BUILD_DIR}/fb_state.o" \
  "${BUILD_DIR}/crashlog_scratch.o" \
  "${BUILD_DIR}/csprng_state.o" \
  "${BUILD_DIR}/uart_tx_ring_state.o" \
  "${BUILD_DIR}/uart_capture_state.o" \
  "${BUILD_DIR}/dma_uart_state.o" \
  "${BUILD_DIR}/kernel_main.o" "${BUILD_DIR}/runtime_stubs.o" \
  -lgcc \
  -o "${BUILD_DIR}/dhruva.elf"

echo "Built ${BUILD_DIR}/dhruva.elf"
echo "Run under QEMU: python3 ${ROOT}/test/qemu_run.py ${BUILD_DIR}/dhruva.elf"
