# DhruvaOS RAM map (Pi 1B, ARM side), 2026-11-30

| Range | Use | Mapping (kernel/arch/armv6/mmu_init.S) |
|---|---|---|
| 0x00000000-0x000FFFFF | vectors, stage0 at 0x8000 (boot only) | section 0, code |
| 0x00100000-0x001FFFFF | boot page tables | section 1 |
| 0x00200000-0x004FFFFF | kernel code + rodata (linker ASSERT: <= 0x500000) | sections 2-4, code, cached |
| 0x00500000-0x005FFFFF | .data/.bss/boot stacks, MMU tables (.kpriv), credentials (.kuro) (linker ASSERT: <= 0x600000), guard pages. The heap left this section 2026-12-05 | section 5, coarse table |
| 0x00600000-0x006CFFFF | DharaFS directory index (kernel/fs/state/dirindex_state.vani) | sections 6-9, RW, non-cacheable |
| 0x006D0000-0x006D0813 | SD write diagnostics: `sdmb trace` SDEDM transition capture, per-fill-SWI masked-time stats (kernel_main.vani SDTR) | " |
| 0x006D0814-0x006D0FFF | free | " |
| 0x006D1000-0x006D10FF | `ble scan` distinct-address table (kernel_main.vani BLE_SCAN_SEEN) | " |
| 0x006D1100-0x006D110F | BLE event-endpoint halt clears; hotplug re-attach attempts per hub port 1..3 (kernel_main.vani) | " |
| 0x006D1110-0x006D1FFF | free | " |
| 0x006D2000-0x006D8DFF | kernel runtime state + buffers: allocator counters, ~120 runtime variables, device keys, mailbox buffers, SD batch buffers, WiFi RX-queue DMA, TLS reorder buffers (kernel/core/runtime.vani; zeroed by rt_init) | " |
| 0x006D8E00-0x006DFFFF | free | " |
| 0x006E0000-0x006E13FF | USB split routes, split-control + HID poller state, DMA buffers, report ring (kernel/drivers/usb/hidq.vani; cleared by usb_hidq_init at boot) | " |
| 0x006E1B00-0x006E1B7F | hrtimer deadlines / valid mask / stats (kernel/core/hrtimer.vani) | " |
| 0x006E1F00-0x006E1F3F | free (the UART TX queue indices moved to 0x009F1000 on 2026-12-21) | " |
| 0x006E1F40-0x006E1F4F | scheduler prelude sample counter / last tick, tick-cost sum / count (kernel_main.vani) | " |
| 0x006E1F50-0x006E1F7F | tickless idle: on / active / skipped / skips / ended-early, then catch-up + worst-gap diagnostics TL_* (kernel_main.vani) | " |
| 0x006E2000-0x006E5FFF | free (the UART TX queue ring moved to 0x009FC000 on 2026-12-21) | " |
| 0x006E1A00-0x006E1AFF | wake-up latency probe state (kernel/app/rtprobe.vani) | " |
| 0x006F0000-0x006F0FFF | display/input UI state (kernel/app/ui/ui.vani; cleared by ui_init at boot) | " |
| 0x00700000-0x009DFFFF | **optional-subsystem arena** (kernel/app/ui/ui.vani): terminal scrollback 256 KB + console mirror ring 32 KB, carved only when the display is first enabled | " |
| 0x009F0000-0x009F043F | BLACKBOX header + hang record + interrupt ring (survives watchdog reset) | section 9: never cached (`MEM_PERSIST_*`) |
| 0x009F1000-0x009F102B | UART TX queue head/tail/ready/drops/high-water/re-kicks, flight-recorder magic / previous head / valid (kernel/drivers/uart/uart_txq.vani) | " |
| 0x009F8000-0x009FBFFF | flight recorder: the previous boot's console ring, copied by uart_txq_init (`blackbox console`) | " |
| 0x009FC000-0x009FFFFF | UART TX queue ring, 16 KB: the last 16 KB of console output, still in RAM after a watchdog reset | " |
| 0x00A00000-0x018FFFFF | per-task stack domains, 1 MB each | sections 10-24 |
| 0x01900000-0x019FFFFF | DMA pool (`MEM_DMA_POOL_*`, `dma_alloc_coherent`): USB DMA scratch + RX ring, HID poller DMA buffers, DMA-UART control block, mailbox bounce buffer | section 25, never cached |
| 0x01A00000-0x01AFFFFF | **guard section** (unmapped): a run off the end of the DMA pool or before the heap faults | none |
| 0x01B00000-(+CONFIG_HEAP_MB) | **kernel heap** (`MEM_HEAP_BASE`, 32 MB on rpi1: 0x01B00000-0x03AFFFFF), never-free bump allocator (`dhruva_alloc_bytes`, zeroes on allocation). Whole sections, RW, never executable, write-back cached; a section is split into 4 KB pages (pool in .kpriv) when a guard page is installed in it (`mmu_guard_page_install`). Checked at boot (aligned, below `MEM_RAM_END`, nothing else mapped there) | sections 27.. (cache_policy.vani `mem_heap_map`) |
| heap end-(+1 MB) | guard section (unmapped): heap overrun faults, `incident` names it | none |
| up to 0x1BFFFFFF | free (~370 MB with a 32 MB heap): planned arenas, DMA pool v2, camera frame pool (docs/ISOLATION_AND_MEMORY_PLAN.md) | unmapped |
| 0x1C000000-0x1FFFFFFF | VideoCore RAM: framebuffer (allocated by the GPU, released by `ui display off`) | sections 448-511, RW, non-cacheable |
| 0x20000000-0x20FFFFFF | peripherals | device |

Data cache (2026-12-04, `CONFIG_DCACHE`): the board map
(`kernel/board/rpi1/memory_map.vani`) marks 0x00500000-0x018FFFFF
cacheable -- sections 5-8 and the task stack domains are write-back
cached; section 9 (BLACKBOX, read after a reset), the DMA pool and
VideoCore RAM never are. Kernel code/rodata (sections 0-4) were already
cacheable. Anything a device or the GPU reads or writes must come from the
DMA pool (or use `dma_sync_for_*`, hal/memory.vani).

Kernel state that is not at a fixed address (driver/subsystem state, scratch
pointers, small tables) lives in `.bss`/`.data` as vani `static` storage, one
module per subsystem under `kernel/state/` (2026-12-01; formerly
`boot/*_state.S`). The linker places it; `arm-none-eabi-nm build/dhruva.elf |
grep __vani_static_` lists each block and its address. Storage that asm must
address directly is a `#[no_mangle] static` with the asm's original name
(e.g. `uart_capture_active`).
