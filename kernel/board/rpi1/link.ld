/* Dhruva Phase 0/2 linker script -- BCM2835 / Pi 1 Model B.
 *
 * UPDATED (2026-10-11, A/B kernel-slot feature): was 0x8000 (the fixed
 * physical address GPU firmware loads the file named `kernel.img` at)
 * until this feature introduced a real second boot stage. 0x8000 is
 * now permanently occupied by boot/stage0/ (its own link.ld) -- the
 * tiny, rarely-changed loader that decides which of two kernel
 * payload slots to read off raw SD blocks and chain-loads this real
 * kernel into RAM at the address below, then jumps here directly
 * (not via a GPU-firmware load). See boot/stage0/stage0_main.c and
 * the plan this came from for the full design.
 *
 * 0x00200000 (2MiB) chosen and verified with real margin, not
 * guessed: measured via `arm-none-eabi-readelf -S` against the
 * pre-relocation build, this kernel's own .text/.rodata/.data/.bss
 * footprint is ~2.85MiB, so shifted by this same base this image now
 * spans roughly 0x200000-0x4D0000 (~2-5MiB) -- comfortably clear of
 * the fixed 0x00A00000 (10MiB) base where per-task MMU-domain stacks
 * already live (kernel/rt/runtime.vani's dhruva_alloc_stack_domain),
 * over 5MiB of untouched margin. No gpu_mem= override exists in
 * build/config.txt, so the GPU's reserved region is carved from the
 * TOP of RAM, never the bottom -- 0x200000 is safe on this board's
 * RAM size regardless of split.
 */

ENTRY(_start)

SECTIONS
{
    . = 0x00200000;

    /* TASK #163 FIX (first real-hardware boot, 2026-09-12): ARMv6 has
     * no VBAR -- the vector table must live at address 0 (low vectors,
     * the reset default) or not work at all. This USED to be a
     * genuinely separate output section linked at VMA 0x0 -- valid for
     * QEMU's own `-kernel` ELF loader, which places each of an ELF's
     * segments at its own independent address, but WRONG for real Pi
     * firmware, which loads `kernel.img` as ONE flat, contiguous raw
     * binary at a single fixed address (0x8000) with no concept of a
     * second, disjoint load address. `objcopy -O binary` faithfully
     * reproduces the ELF's own VMA layout as one contiguous file
     * spanning from the LOWEST to HIGHEST address across every
     * section -- confirmed by direct measurement: kernel.img's own
     * first 32 bytes are genuinely the vector table's own encoding
     * (`ldr pc, [pc, #24]`, repeated 8 times), not `_start`'s real
     * code. Real firmware loading that file at its own fixed 0x8000
     * would put the vector table AT the entry point instead of
     * `_start`'s real boot code -- the CPU would execute the reset
     * vector's own `ldr pc,[pc,#24]`, load its literal-pool value
     * (`_start`'s own address, a link-time constant, 0x8000), and jump
     * right back to the SAME physical address it's already executing
     * from: a silent, tight infinite loop, never reaching ANY of this
     * kernel's own code -- not uart_init(), not even this file's own
     * earlier cache-invalidation fix. Invisible under QEMU by
     * construction (QEMU's own multi-segment ELF loading sidesteps
     * this raw-binary-specific constraint entirely), so this survived
     * completely undetected across every prior fix this same
     * investigation already made.
     *
     * Fixed the same way every well-known bare-metal Pi 1 reference
     * handles this (confirmed directly against dwelch67/raspberrypi's
     * own blinker05 example, and its own README's explicit reasoning:
     * "our program is loaded at address 0x8000... I have made [an
     * exception table] there anyway"): the vector table now lives
     * AT the real entry point (0x8000, where firmware both loads AND
     * jumps), immediately followed by the real boot code (renamed
     * `boot_entry`, see boot.S) -- and `boot_entry`'s own first action
     * is to explicitly copy this table down to address 0x0 at
     * runtime, matching that same reference's own proven technique,
     * since address 0 is where the CPU's own hardware actually reads
     * exception vectors from, but is NOT where real firmware can be
     * told to load anything for a plain raw-binary kernel.img. */
    .vectors : { KEEP(*(.vectors)) }

    .text.boot : { *(.text.boot) }
    .text : { *(.text*) }
    .rodata : { *(.rodata*) }
    /* 2026-11-30: exidx/extab moved here from after the boot stacks.
     * Read-only, never read at run time (see the note at the end), and
     * placed after .bss they made the flat kernel image carry the whole
     * zero-filled gap + .bss: 4.1 MB on the wire for ~2 MB of content. */
    .ARM.exidx : { __exidx_start = .; *(.ARM.exidx*) __exidx_end = .; }
    .ARM.extab : { *(.ARM.extab*) }
    . = ALIGN(4);
    /* .data's initial image is stored right here (its load address) and
     * copied to its run address (0x00500000) by boot.S boot_entry before
     * anything touches .data, so the flat binary ends at
     * __data_load + SIZEOF(.data) instead of spanning the 1 MB gap. */
    __data_load = .;

    /* Round 38: push everything writable (.data/.bss -- including the
     * 256KB heap -- /stacks) to the next 1MB boundary, so the MMU's
     * page table (mmu_init.S) can mark 0x00000000-0x000FFFFF read+
     * execute-only (vectors+.text.boot+.text+.rodata, ~113KB today,
     * comfortably inside this 1MB with wide margin) and everything
     * from 0x00100000 on read+write-but-never-execute, at ARMv6's own
     * 1MB section granularity -- with no per-file boundary tracking
     * needed beyond this one ALIGN. Real W^X enforcement needs this
     * gap; ARMv6 sections can't express a finer boundary than 1MB
     * without a second-level (4KB page) table, out of this round's
     * scope. Costs unused ADDRESS SPACE only (~896KB here), not
     * physical RAM commitment -- a trivial trade on a 512MB board. */
    __code_end = __data_load + SIZEOF(.data);
    /* 2026-11-26: fixed layout, matching boot/mmu_init.S's section map:
     * sections 2-4 (0x00200000-0x004FFFFF) are the only EXECUTABLE RAM;
     * section 5 (0x00500000-0x005FFFFF) is the guard-page-capable coarse
     * table that .data/.bss/heap/boot stacks must live in. These used to
     * be implicit (ALIGN to the next 1 MB) -- when .text crossed 2 MB the
     * kernel silently landed in an XN section and the data in a section
     * without guard-page support. Now the build fails instead. */
    ASSERT(__code_end <= 0x00500000, "code+rodata+.data image exceed the 3 MB executable window (mmu_init sections 2-4)")
    . = 0x00500000;

    .data : AT(__data_load) { __data_start = .; *(.data*) . = ALIGN(4); __data_end = .; }

    . = ALIGN(4);
    __bss_start = .;
    /* 2026-12-04: .kpriv (MMU tables) and .kuro (credential table) are
     * page-aligned windows at the end of the zeroed range, so the MMU can
     * deny user mode write (or any) access to exactly those 4 KB pages
     * (arch/armv6/cache_policy.vani mem_protect_apply). */
    .bss : {
        *(.bss*) *(COMMON)
        . = ALIGN(4096); __kpriv_start = .; *(.kpriv*) . = ALIGN(4096); __kpriv_end = .;
        __kuro_start = .; *(.kuro*) . = ALIGN(4096); __kuro_end = .;
    }
    __bss_end = .;

    /* 16KB boot stack, growing down from _stack_top. */
    . = ALIGN(16);
    . = . + 0x4000;
    _stack_top = .;

    /* 2026-12-04: IRQ/FIQ/Abort stacks: one page-aligned window that user
     * mode cannot touch (mem_protect_apply) */
    . = ALIGN(4096);
    __kstack_start = .;

    /* 4KB IRQ-mode stack, growing down from _irq_stack_top -- small on
     * purpose: irq_entry.S does minimal work on this stack before
     * calling into vani, which needs headroom of its own but nothing
     * like the 16KB a full task stack gets. (Briefly bumped to 32KB
     * while chasing what turned out to be BUG-229, a vani-compiler bug
     * unrelated to stack size at all -- reverted once the real cause
     * was found and fixed upstream.) */
    . = ALIGN(16);
    . = . + 0x1000;
    _irq_stack_top = .;

    /* Task #246 (RTOS true-compliance pass, 2026-09-18): 4KB FIQ-mode
     * stack, same size class as IRQ's own -- the timer tick is now
     * routed to FIQ (BCM2835's only real interrupt-priority mechanism,
     * confirmed unused: the FIQ vector previously pointed at a crash
     * handler) instead of ordinary IRQ, giving it genuine hardware
     * priority over UART RX -- FIQ automatically masks BOTH further
     * FIQs AND IRQs on entry (ARM architectural guarantee), so this
     * handler can never itself be preempted, and it can preempt an
     * in-progress IRQ handler, which previously never happened (IRQ
     * was the only active exception class, always non-nested). See
     * boot/fiq_entry.S's own header comment for the full design and
     * the real correctness work this required elsewhere
     * (context_switch.S's own scheduler-critical-section masking). */
    . = ALIGN(16);
    . = . + 0x1000;
    _fiq_stack_top = .;

    /* Round 38: 4KB Abort-mode stack, same size class as IRQ's own --
     * boot.S never gave Abort mode a banked sp before now (nothing
     * could trigger a Data/Prefetch Abort worth handling until this
     * round's MMU work made permission faults a real, expected event
     * rather than an unrecoverable bug). fault_data_abort/
     * fault_prefetch_abort (vectors.S) switch to SVC mode before
     * calling into vani, the exact same proven pattern irq_entry.S
     * already uses -- so this stack only needs to hold the handful of
     * raw MRC reads staged before that switch, not a full vani call
     * frame. */
    . = ALIGN(16);
    . = . + 0x1000;
    _abort_stack_top = .;
    . = ALIGN(4096);
    __kstack_end = .;
    ASSERT(_abort_stack_top <= 0x00600000, "data/bss/heap/boot stacks exceed the guard-page section (mmu_init section 5)")

    /* No exception unwinding on bare metal, and no real .ARM.exidx
     * content to keep either -- but libgcc.a's unwind-arm.o (pulled in
     * for __aeabi_ldivmod, needed once Phase 4 task #10's expression
     * evaluator started doing i64 division on a CPU with no hardware
     * divide instruction) references __exidx_start/__exidx_end
     * unconditionally, and ld only auto-defines those at the boundaries
     * of a REAL .ARM.exidx output section -- discarding the section
     * outright (the previous approach here) leaves them undefined.
     * Defining an empty section instead of discarding it satisfies the
     * reference without keeping any actual unwind-table content: this
     * program never throws/unwinds, so the boundary being a zero-length
     * range is exactly correct, not a workaround with a hidden cost. */
    /* .ARM.extab must be kept alongside .ARM.exidx, not discarded:
     * kernel_main.o's own per-function exidx entries (LLVM's default
     * ARM EABI codegen emits these regardless of whether the function
     * ever throws) reference matching extab entries by name, and a
     * dangling reference into a discarded section is a hard link
     * error, not just wasted space. */
    /* (.ARM.exidx / .ARM.extab now sit right after .rodata, above.) */
}
