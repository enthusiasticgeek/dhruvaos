# Portability audit (2026-12-05)

Goal: every DhruvaOS / DharaFS feature works on other boards and CPU
families (other ARM cores, RISC-V, x86; 32- and 64-bit; MMU or MPU or no
protection hardware) by adding a board/arch implementation, never by
editing portable code -- without giving up speed or safety. A HAL call is
an `#[inline]` function, so the abstraction costs nothing at run time.

What is already in place: portable layers (net, wifi, bt, fs, core,
services, app, crypto) name no driver/board/arch function and no
peripheral address -- `tools/layer_deps.py --check` gates every build
(0 references today, 289 contract names). The standalone DharaFS library
(`~/source/dharafs`) reaches hardware only through consumer hooks and
encodes on-card integers byte by byte (endian-safe).

The findings below are what that gate cannot see.

## Findings, by impact

| # | Finding | Where | Blocks | Fix (abstraction) | Effort |
|---|---|---|---|---|---|
| 1 | **Task count fixed at 16**, tied to the 16 ARMv6 MMU domains (domain per task stack) | `core/sched_pick`, `sched`, `sched_mutex`, `sched_tasks`, `cred`, `runtime` (stack registry), `console` (capture), `services/profile`; asm scheduler tables | more tasks on any board; any CPU without 16 domains | `CONFIG_MAX_TASKS` (board config: 16..256+, bounded by RAM); tables sized by it; priority-bitmap picker (O(1) per priority level, WCET independent of task count) | large -- **done**: 64 slots (2026-12-06 O(1) ready queues, 2026-12-07 per-task page tables + ASIDs, `arch/armv6/pagetables.vani`); 48 tested at once by `test/qemu_many_tasks_test.py` |
| 2 | **Memory isolation is ARMv6-specific** (DACR domains, `mem_domains_open_save`, 1 MB domain regions) and in core code by name | `core/runtime.vani` (stack domains, scan), `arch/armv6/*` | Cortex-M/R (MPU), RISC-V (PMP / Sv39), ARMv7/8 | `hal/isolation.vani` contract: `iso_space_create/destroy`, `iso_region_map(task, base, len, rights)`, `iso_device_grant(task, dev)`, `iso_switch(task)`, `iso_access_ok(task, addr, len, wr)`, `iso_caps()`. ARMv6 implements it with per-task page tables + ASIDs (domains freed for device groups); MPU and PMP ports with regions; no-MMU boards with software checks, reported as such | large |
| 3 | **Pointers stored as 32-bit words** (`ref_addr(x) as u32`, `u32_to_ptr`, address tables) | 829 sites, mostly generated state modules (`core/state/scratch_state`, `crypto/state/*`, `net/state/ssh_scratch`) + `core/runtime` | any 64-bit CPU (Pi 3/4/5 in AArch64, RISC-V 64, x86-64) | a pointer-sized storage type from the arch (`PTR_BYTES`, `ptr_store/ptr_load`); regenerate the state modules (tools/asm_state_to_vani.py) pointer-size aware | medium (mostly mechanical) |
| 4 | **Board bring-up in the portable boot sequence**: `kernel_main.vani` calls `sdhost_init`, `dwc2_init`, `mmu_init`, `fb_*`, `stage0` helpers directly (~50 calls) | `kernel/kernel_main.vani` | every new board edits kernel_main | `board_init_early/late()`, `storage_init()`, `net_hw_init()` contracts in `hal/platform.vani`; the Pi 1 order moves to `board/rpi1/init.vani` | medium |
| 5 | **CPU mode/flag bits read in core code** (`cpu_cpsr_get() & 0x1F == 0x10` for "am I a task", `& 0x80` for "IRQs masked"; CPSR mode names in crash/black-box output) | `core/runtime` (3), `core/sched_sleep`, `services/crashlog`, `app/rtprobe` | any non-ARM CPU | contracts `cpu_in_task_mode()`, `cpu_irqs_masked()`, `cpu_mode_name(v)` | small |
| 6 | **Block size 512 assumed** in DhruvaOS's DharaFS copy (96 uses); storage contract has no block size | `fs/dharafs.vani`, `hal/storage.vani` | eMMC/UFS/NVMe 4 KB sectors, raw NAND (2-4 KB pages) | `STORAGE_BLOCK_BYTES` from the block-device contract; DharaFS records its block size in the on-card header and refuses a mismatch | medium |
| 7 | **Page/section/cache-line sizes as literals** (4096, 1 MB, 32) in portable code (31 sites) | `core/runtime`, `services/profile`, `crypto` | cores with 64-byte lines / 16 KB-64 KB pages | `MEM_PAGE_BYTES`, `CACHE_LINE_BYTES` consts from `hal/memory.vani` | small |
| 8 | **System calls numbered and dispatched in ARM asm** (`swi #0`, r7 = number); privileged "trampolines" per call | `arch/armv6/swi_entry.S` (+ callers through contract names) | the mechanism is arch-specific by nature; the risk is the call *table* | keep the trap in arch code, move the table (number -> handler, argument-buffer rules) to a portable `core/syscall.vani` so every arch gets the same calls and the same `uaccess` checks | medium |
| 9 | **Hard-coded RAM layout numbers** in core (task domains at `0x00A00000`, 1 MB apart) | `core/runtime.vani` | other RAM maps | `MEM_TASK_DOMAINS` (added 12-05) + the isolation contract; remove the literals | small |
| 10 | **Clocks/timer assumptions**: 1 MHz free-running counter, 32-bit wrap, cycle counter present | `core/clock`, `services/gpio`, `services/profile` | timers of other widths/rates, no cycle counter | `timer_hz()`, `timer_width_bits()`; `cpu_cycle_count` optional with timer fallback (already done in the GPIO engine) | small |
| 11 | Comments describe `delay(161000)` as ~50 ms (CPU-cycle era); `delay()` is now wall-clock microseconds (161 ms) | `net/dns`, `app/shell` (ping) | nothing functional | fix the comments, express waits in ms constants | trivial |

Not findings (hardware-specific by design, and correctly placed): stage0
(the Pi's first-stage loader), `arch/armv6/*.S` (context switch, vectors,
cache/MMU primitives), `drivers/*` (BCM2835 SD, DWC2 USB, PL011, RTL8188CU),
`board/rpi1/*` (pin map, memory map, storage layout).

## Order (each step behaviour-preserving, QEMU-tested, deployed with the
other slot as fallback)

1. Small contracts: #5, #7, #9, #10, #11.
2. `CONFIG_MAX_TASKS` + priority-bitmap picker (#1), ARMv6 still domains,
   max 15 isolated tasks reported honestly.
3. `hal/isolation.vani` (#2) with the ARMv6 page-table + ASID
   implementation: isolation for any task count; domains become device
   groups (protection stage 2: mailbox/OTP, power/watchdog, SD, USB,
   GPIO per task).
4. Portable syscall table (#8).
5. Board init out of kernel_main (#4).
6. Pointer-size-aware state (#3) -- prerequisite for a 64-bit port.
7. Storage block size (#6) -- on-card format change, with a migration path.

Speed and safety rules for every step: HAL calls inline; WCET and stack
gates stay on (`#[wcet]`, `#[bounded_stack]`, task stack-depth check);
each step re-runs the full QEMU suite and the real-HW checks.
