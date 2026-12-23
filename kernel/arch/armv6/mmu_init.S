/* Dhruva Round 38 -- ARMv6 (ARM1176JZF-S) MMU bring-up + W^X page
 * permissions.
 *
 * This project has run with the MMU permanently off since Phase 0 --
 * every page readable, writable, AND executable simultaneously, with
 * no protection of any kind. This file turns the MMU on with a pure
 * IDENTITY map (virtual address == physical address everywhere
 * mapped, so no existing code anywhere in this project needs to
 * change what address it reads/writes/branches to) plus real,
 * LIVE-VERIFIED write protection for code: the code section is
 * read+execute but genuinely never writable -- a deliberate write to
 * it was proven to fault (see below). Data/heap/stack and every
 * peripheral are marked read+write, execute-never (XN=1) -- but
 * unlike the write-protection above, XN enforcement for instruction
 * fetch could NOT be verified as functioning under QEMU's ARM1176
 * model this round, despite real, repeated testing (see "KNOWN
 * LIMITATION" below). The XN bits are kept set anyway -- free on real
 * hardware if that's where the gap actually is, harmless if QEMU
 * simply doesn't enforce it.
 *
 * ARMv6 first-level descriptors work at 1MB ("section") granularity
 * -- no finer boundary is expressible without a second-level (4KB
 * page) table, out of this round's scope. link.ld's own new 1MB
 * ALIGN before .data is what makes a clean code/data split possible
 * at this granularity at all; see that file's own comment.
 *
 * 2026-12-04: the paragraph below is history -- the data cache is now on
 * for the RAM the board's memory map marks cacheable, applied over this
 * table by arch/armv6/cache_policy.vani (hal/memory.vani); this file still
 * builds every RAM mapping non-cacheable first.
 *
 * Deliberately does NOT enable caching (SCTLR bits 2/12 stay clear) --
 * every mapped region uses Normal-Non-cacheable (RAM) or Strongly
 * Ordered (peripherals, fixed from Shareable Device by the 34th SD
 * round follow-up below -- see the peripheral section's own comment)
 * memory types, matching this project's existing cache-off design
 * exactly (round 16-18's memory-ordering work assumed
 * it, and the security roadmap's own DMA/NEON note flags the resulting
 * zero cache-timing-side-channel surface as worth preserving
 * deliberately, not losing by accident here). This round adds
 * permission enforcement only, changing nothing about caching/
 * ordering behavior anywhere in this project.
 *
 * Section descriptor bit layout (ARMv6 short-descriptor format, no
 * LPAE, no TEX remapping -- SCTLR.TRE left clear, the simpler/legacy
 * interpretation):
 *   [31:20] section base address (physical >> 20)
 *   [19]    NS (Non-secure) -- 0
 *   [18]    0 (section, not supersection)
 *   [17]    nG -- 0 (global)
 *   [16]    S (Shareable) -- 0 (single core, doesn't matter)
 *   [15]    APX
 *   [14:12] TEX[2:0]
 *   [11:10] AP[1:0]
 *   [9]     IMP -- 0
 *   [8:5]   Domain
 *   [4]     XN (execute-never)
 *   [3]     C
 *   [2]     B
 *   [1:0]   0b10 (section descriptor type)
 *
 * Every mapping here uses domain 0 (matches DACR below), and
 * APX=1/AP=01 (privileged read-only) for code vs. APX=0/AP=01
 * (privileged read-write) for everything else -- this project runs
 * entirely in privileged CPU modes (SVC/IRQ/Abort), so "unprivileged:
 * no access" is irrelevant; the two states that matter are
 * "privileged read-only" and "privileged read-write". QEMU's own
 * ARM1176 model source wasn't available to cross-check this bit
 * layout against (unlike every other peripheral in this project) --
 * verified instead via this round's own live testing, which caught
 * two real, non-obvious issues along the way rather than trusting the
 * encoding blindly:
 *
 * FOUND AND FIXED: the first attempt used APX=1/AP=11 for read-only
 * (a combination some references describe as valid) and left
 * SCTLR.XP (bit 23) at its reset value. A deliberate write to the
 * read-only code section did NOT fault. Switching the encoding to
 * APX=1/AP=01 alone didn't fix it either -- the actual missing piece
 * was SCTLR.XP itself: bit 23 disables ARMv5's legacy "subpage AP"
 * compatibility scheme in favor of the whole-section AP interpretation
 * this table actually uses. Setting XP made the SAME deliberate write
 * correctly fault with a section-permission status (0x...D in
 * bits[3:0]) -- proof the read-only half of W^X genuinely works, not
 * just present in the table.
 *
 * KNOWN LIMITATION, NOT FIXED: with the identical mechanism now
 * proven correct for AP/APX, a parallel deliberate test -- jumping
 * into the XN=1 data section and expecting a Prefetch Abort -- never
 * faulted. Execution ran straight through the (zero-filled) data as
 * harmless `andeq r0,r0,r0` no-ops for hundreds of KB until it
 * organically hit a byte pattern decoding as a genuine undefined
 * instruction, far past where a working XN check should have stopped
 * it immediately. A bit-position swap between APX and XN was ruled
 * out (the code section still executed correctly with APX=1, which a
 * mistaken XN-at-bit-15 would have prevented).
 *
 * Found AFTER this round's live testing: a local Yocto build tree
 * happened to have QEMU 4.2.0's own source checked out
 * (target/arm/helper.c) -- an older version than the 10.0.11 actually
 * installed and tested against, but real reference material where
 * none was expected to be available. That source's get_phys_addr_v6
 * (reached exactly when SCTLR.XP is set, confirmed by its own caller)
 * matches this file's encoding in every particular that matters here:
 * XN really is bit 4 of the section descriptor; domain_prot==1
 * (client, what this table's DACR sets) takes the normal AP/XN-
 * checked path rather than domain_prot==3's (manager) full-access
 * bypass; APX/AP combine into a 3-bit value whose case 5 (APX=1,AP=01,
 * the code section's own encoding) yields read-only and case 1
 * (APX=0,AP=01, data's encoding) yields read-write, both matching
 * what this round's own write-protection test already proved live.
 * `get_phys_addr_v6` extracts `xn` from the descriptor correctly and
 * passes it into a separate helper, `get_S1prot`, to decide the final
 * protection bits.
 *
 * ROUND 70 UPDATE (2026-09-04): fully root-caused, no longer a
 * "strong inference" -- fetched QEMU's actual source for both the
 * OLD (4.2.0, tag v4.2.0) and CURRENTLY INSTALLED (10.0.11, tag
 * v10.0.0 used as the closest matching public tag) versions directly
 * from github.com/qemu/qemu and read `get_S1prot` in full in both.
 * The exact same logic exists in BOTH, unchanged across more than six
 * years of QEMU history:
 *
 *     } else if (arm_feature(env, ARM_FEATURE_V7)) {
 *         ... (the real XN-combining logic, several lines) ...
 *     } else {
 *         xn = wxn = 0;
 *     }
 *
 * i.e. for any AArch32 core WITHOUT `ARM_FEATURE_V7` set, QEMU's own
 * `get_S1prot` unconditionally DISCARDS whatever `xn` value the
 * caller extracted from the page table, before it ever reaches the
 * final `if (xn || ...) return prot_rw;` decision that would grant or
 * withhold PAGE_EXEC. And `arm1176_initfn` (the exact CPU model
 * `raspi1ap` uses) -- checked in both `target/arm/cpu.c` (v4.2.0) and
 * `target/arm/tcg/cpu32.c` (v10.0.0) -- sets `ARM_FEATURE_V6K`/
 * `VAPA`/`EL3`/etc. but NEVER `ARM_FEATURE_V7`, confirming this
 * override fires for this exact core in both versions.
 *
 * Conclusion: this is not a version-specific regression and not a bug
 * in this file's own encoding -- it's a QEMU TCG emulation scope
 * decision, consistent since at least 2019, that XN enforcement for
 * pre-ARMv7 32-bit cores (ARMv6 and earlier, including ARM1176JZF-S)
 * is simply not modeled. The earlier round's own investigation
 * correctly traced the XN-bit extraction and the AP/APX encoding
 * (both genuinely correct, and the AP/APX half is independently
 * proven by this file's own live write-protection test) but didn't
 * trace one level further into `get_S1prot`'s own separate
 * architecture-version gate, which is what actually discards it.
 *
 * This is now a confirmed QEMU emulation gap, not an open question --
 * but it's still worth confirming against real Pi 1B hardware (once
 * connected, see the project's own hardware-in-loop plan) once that's
 * available, since a real ARM1176 core's XN enforcement is the actual
 * feature this project cares about, not QEMU's emulation of it; the
 * XN bits are kept set in this table regardless, since they're free
 * on real hardware if it does enforce them, and harmless on QEMU
 * either way.
 *
 * ROUND 2026-09-18 (task #253, RTOS true-compliance pass): every AP
 * encoding in this file changed from privileged-only (AP=01) to
 * full-access-both-levels (AP=11) -- code sections stay APX=1 (still
 * genuinely read-only, at BOTH privilege levels now, not just
 * privileged) rather than moving to APX=0, so the existing live-
 * verified W^X guarantee above is unchanged, just extended to cover
 * unprivileged fetch/read too. This is the memory-permission half of
 * real USR-mode task execution (kernel/arch/armv6/swi_entry.S has the other half:
 * a real syscall trap) -- without this change, the CPU's own MMU
 * would fault on the very first instruction fetch or stack access any
 * task made the instant it ran in USR mode, regardless of anything
 * else being correct.
 *
 * Per the ARMv6 ARM's own AP/APX truth table (Table B3-6, the
 * non-legacy interpretation this file's own SCTLR.XP=1 above already
 * selects): APX=1,AP=01 is "privileged read-only, unprivileged NO
 * ACCESS" (this file's old code-section encoding); APX=1,AP=11 is
 * "read-only, BOTH privileged and unprivileged" -- the encoding this
 * file's own header already tried once, years earlier, and found NOT
 * to fault on a privileged write. That earlier finding is NOT
 * contradicted here: it was taken BEFORE SCTLR.XP was identified and
 * set (see "FOUND AND FIXED" above) -- under XP=0, the legacy
 * ARMv5-style 4-way "subpage AP" scheme governs instead, where a bare
 * APX=1/AP=11 in the section descriptor's own single AP field isn't
 * interpreted as this table's simple whole-section scheme at all, so
 * that old test result says nothing about how APX=1/AP=11 behaves
 * under the CURRENT, corrected XP=1 configuration -- re-verified
 * fresh here via a new, dedicated live fault-injection self-test
 * (mmu_usrmode_self_test, this file's own new function below) rather
 * than trusted from either the old finding or the architecture manual
 * alone: confirms BOTH that a privileged write to the now-APX=1/AP=11
 * code section still faults (W^X intact) AND that unprivileged fetch
 * from the same section does NOT fault (the new capability this round
 * actually needs).
 *
 * AP=01 -> AP=11 for every data/heap/stack/MMIO/per-task-domain region
 * (both the section-format 0x1412->0x1C12 encoding and the small-page-
 * format 0x53->0x73 encoding) is architecturally simpler: those were
 * already privileged READ-WRITE, so this purely ADDS unprivileged
 * read-write to the same regions, removing no existing capability.
 * Domain-based cross-task isolation (round 192, mmu_l2_table_task_
 * domains below) is a completely SEPARATE, orthogonal access-control
 * layer checked BEFORE these AP/APX bits ever matter (see that
 * section's own comment: a No-Access domain faults "regardless of
 * what its own AP/APX bits say") -- loosening AP here changes nothing
 * about which domains a task can reach, only whether privilege level
 * additionally restricts access within a domain the DACR already
 * grants. Re-verified live, not just reasoned about: the SAME domain-
 * fault fault-injection self-test round 192 already used (a task
 * writing into a DIFFERENT task's own domain region) still faults
 * identically after this change. */

/* 2026-12-04: the MMU tables live in .kpriv -- 4 KB pages that user mode
 * can neither read nor write once mem_protect_apply runs (link.ld groups
 * the section; arch/armv6/cache_policy.vani sets the pages' AP). Still
 * zeroed with .bss (link.ld puts it inside the zeroed range). */
.section ".kpriv", "aw", %nobits
.align 14   /* 16KB alignment -- TTBR0's own base-address field
             * requires bits[13:0] to be zero for a full, non-split
             * (N=0) first-level table. */
.global mmu_page_table
mmu_page_table:
    .space 16384   /* 4096 x 4-byte descriptors, covering the entire
                    * 4GB physical address space at 1MB granularity.
                    * Zero-initialized by boot.S's own clear_bss loop
                    * (this lives in .bss like everything else) --
                    * bits[1:0]=00 is the "fault on any access"
                    * encoding, so anything NOT explicitly set below
                    * is unmapped and faults immediately rather than
                    * silently doing something wrong. */

/* Round 76 -- per-task stack guard pages (docs/RTOS_GAP_ANALYSIS.md's
 * "No per-task memory or stack protection" gap, directly motivated by
 * a real stack overflow this project found: a 512-byte task stack
 * silently corrupted adjacent heap memory and crashed somewhere else,
 * minutes later, with a misleading fault address, rather than faulting
 * at the moment of overflow). ORIGINALLY covered Section 1
 * (0x00100000-0x001FFFFF), back when that's where .data/.bss/the
 * heap/task stacks actually started -- see task #163's own real-
 * hardware finding below for why this now covers Section 2 instead. A
 * 1MB SECTION descriptor is one uniform permission for the whole
 * megabyte, no finer boundary expressible (this file's own original
 * comment already flagged this as "out of this round's scope" back at
 * round 38). This second-level ("coarse") page table gives that ONE
 * section 4KB ("small page") granularity instead -- 256 entries x 4
 * bytes, ARMv6's own coarse-table size for exactly a 1MB region -- so
 * `dhruva_alloc_stack_guarded` (boot/rpi1/runtime_stubs.c) can install
 * one no-access guard page directly before each task's own stack,
 * entirely at runtime, well after this table is first built (task
 * stacks don't even exist yet at boot-time mmu_init -- they're carved
 * from the heap much later, during kernel_main's task_create calls).
 * Every entry defaults to the exact same RW/XN small-page permissions
 * this section's own descriptor already used (see mmu_init's own loop
 * below) -- nothing about this section's behavior changes until a
 * guard page is explicitly installed.
 *
 * TASK #163 FIX (first real-hardware boot, 2026-09-12): this table
 * used to live at Section 1 (0x00100000-0x001FFFFF), matching where
 * link.ld's own `. = ALIGN(0x100000)` placed .data/.bss back at round
 * 38, when .text+.rodata totaled ~113KB. This project's own code has
 * grown enormously since (SSH, TLS, crypto, netstack, DHCP server,
 * HTTP, MQTT, and more) -- .text alone is ~1.37MB as of this fix,
 * pushing link.ld's own (deliberately self-adjusting) ALIGN(0x100000)
 * to round .data/.bss up to the SECOND 1MB boundary (0x00200000), not
 * the first. mmu_init's own hardcoded page table was never updated to
 * match: Section 1 stayed marked execute-never (this table's own
 * original job), while `kernel_main` itself now links at 0x00164a00 --
 * SQUARELY inside that execute-never section. Calling it, immediately
 * after mmu_init enables the MMU, would fault the instant the CPU
 * tries to fetch kernel_main's own first instruction -- a Prefetch
 * Abort before uart_init() ever has a chance to run, indistinguishable
 * from a silent hang. This is EXACTLY the "KNOWN LIMITATION" this
 * file's own header already documented as unverifiable: QEMU never
 * enforces XN for this CPU model at all (confirmed by reading QEMU's
 * own source, see the header comment's ROUND 70 UPDATE) -- so this
 * mismatch was completely invisible across this entire project's
 * QEMU-only testing history, and could only ever surface on genuine
 * ARM1176 silicon, on the very first real boot.
 *
 * Fixed the same way round 71 and round 108 both already fixed an
 * identical "code/data outgrew a hardcoded boundary" class of bug in
 * THIS SAME FILE: Section 1 is now plain CODE (matching Section 0's
 * own encoding, see mmu_init's own comment below), and this coarse
 * table -- the guard-page-capable data region -- moved to Section 2
 * (0x00200000-0x002FFFFF), matching where .bss/the heap/task stacks
 * actually start today. Same open-ended limitation as round 71/108's
 * own fixes: if .text+.rodata ever grows past 2MB total, this exact
 * same class of bug will recur at the new boundary -- watch for it,
 * the same way this comment is watching for it now. */
.align 10   /* 1KB alignment -- an ARMv6 coarse (L2) page table's own
             * base-address field requires bits[9:0] zero. */
.global mmu_l2_table_data
mmu_l2_table_data:
    .space 1024   /* 256 x 4-byte small-page descriptors, exactly
                   * covering Section 2's own 1MB (256 x 4KB) --
                   * TASK #163 FIX (2026-09-12): shifted from Section 1,
                   * see mmu_init's own Section 1/2 comments below. */

/* Round 192 (2026-09-12): per-task ARMv6 DOMAIN isolation --
 * docs/RTOS_GAP_ANALYSIS.md's last remaining fault-isolation gap, "no
 * fault containment between tasks" (round 76 above only catches a
 * task overflowing its OWN stack; this catches a task's bug touching
 * ANOTHER task's stack via any other route -- a wild pointer, bad
 * arithmetic, anything -- regardless of adjacency).
 *
 * ARMv6's DOMAIN mechanism is a SEPARATE access-control layer from the
 * AP/APX bits this whole file already uses: each of the 16 hardware
 * domains (a 4-bit field) gets one of Client/Manager/No-Access in
 * DACR (a single 32-bit register, 2 bits per domain), and a memory
 * access whose section/page belongs to a "No Access" domain faults
 * IMMEDIATELY regardless of what its own AP/APX bits say -- an
 * entirely orthogonal, and for this purpose much SIMPLER, mechanism
 * than trying to give every pair of tasks their own AP-bit
 * arrangement. MAX_TASKS is 16 (context_switch.S) and ARMv6 has 16
 * domains -- domain 0 stays exactly what it's always been (kernel/
 * shared: code, global data, the heap, every existing mapping in this
 * file above), permanently Client in DACR (see mmu_init's own DACR
 * write below) so none of THIS file's existing AP/APX-based
 * protection (the W^X code section, round 76's own guard pages, etc.)
 * changes behavior at all. Domains 1-15 are new: one per task INDEX
 * 0-14 (domain = index+1), each covering its own dedicated, otherwise-
 * unused 1MB section (10 through 24, physical 0x00A00000-0x018FFFFF --
 * confirmed unmapped today, sections 3-9 are the round-108 RAM
 * extension and nothing claims anything past section 9 before this).
 * Task index 15 (MAX_TASKS-1, the very last dynamic task_create()
 * slot) has no 16th domain available -- documented, honest, currently-
 * inert limitation: this project's real usage today is 6 fixed + a
 * handful of dynamic tasks, never reaching index 15, and
 * dhruva_alloc_stack_domain (boot/rpi1/runtime_stubs.c) falls back to
 * the OLD shared, unprotected heap allocation for that one slot rather
 * than silently doing something wrong with an out-of-range domain
 * number.
 *
 * context_switch.S's scheduler_pick_next writes a NEW DACR on every
 * scheduling decision: domain 0 always Client, the NEWLY PICKED
 * task's own domain (index+1) Client, every other domain 1-15 left at
 * 0 (No Access, DACR's own reset/default meaning) -- so a task can
 * only ever touch its OWN stack region and the shared domain-0 memory
 * everything legitimately reads/writes (globals, mutex state, the FS
 * queue, ordinary heap allocations), never another task's private
 * stack. QEMU correctly emulates ARMv6 domain-based access control
 * (unlike the XN-bit gap this file's own header already documents at
 * length -- domain checking is architecturally much older than
 * ARMv7's XN-combining logic QEMU's get_S1prot skips for this core),
 * so this is fully regression-testable, verified the same way round
 * 76's guard pages were: a live fault-injection self-test (added
 * temporarily during this round's own verification, see the commit
 * history) that deliberately wrote into a DIFFERENT task's own stack
 * region and confirmed a real Domain Fault (status bits ...9 in
 * DFSR, ARMv6's domain-fault encoding) at exactly that address.
 *
 * Honest limitation: this protects each task's PRIVATE STACK memory
 * only, not arbitrary heap-allocated data structures -- a task with a
 * wild pointer can still corrupt another task's data if that data
 * lives in the shared domain-0 heap (which is most of it). Extending
 * this to per-task heap ARENAS (not just stacks) would be a
 * significantly larger redesign of dhruva_alloc_bytes itself, out of
 * this round's scope -- stacks are the single highest-value target
 * (matching round 76's own original motivation: a real stack-overflow
 * bug, not a heap-corruption one, is what started this whole gap
 * analysis). */
.align 10   /* 1KB alignment, same requirement as mmu_l2_table_data
             * above -- each of the 15 per-domain L2 tables needs its
             * own base-address field to have bits[9:0] zero, and this
             * contiguous block gives each one exactly that by
             * construction (1024-byte stride from a 1024-aligned
             * start). */
.global mmu_l2_table_task_domains
mmu_l2_table_task_domains:
    .space 15360   /* 15 x 256 x 4-byte small-page descriptors -- one
                    * 1KB coarse table per task-index domain (indices
                    * 0-14, domains 1-15), each covering its own 1MB
                    * section. Table i (i=0..14) starts at offset
                    * i*1024 and covers physical 0x00A00000 +
                    * i*0x00100000 through +0xFFFFF. */

.section ".text"

.global mmu_init
mmu_init:
    stmdb sp!, {r4-r7, lr}

    ldr r4, =mmu_page_table

    /* Section 0 (0x00000000-0x000FFFFF): vectors + .text.boot + .text
     * + .rodata -- round 38's own build measured this whole region at
     * ~113KB, comfortably inside this 1MB with wide margin. Read+
     * execute, never write: APX=1,AP=01 (0x8000|0x400) -- "privileged
     * read-only, unprivileged no access" -- not APX=1,AP=11 (tried
     * first; live-tested and found NOT to actually enforce read-only
     * on this core/QEMU model, a real empirical finding this round's
     * own verification caught rather than trusting the encoding
     * blindly). This project runs entirely in privileged CPU modes
     * (SVC/IRQ/Abort), so "unprivileged: no access" is irrelevant --
     * privileged code always gets read+execute here, never write.
     * TEX=001/C=0/B=0 = Normal Non-cacheable (0x1000), XN=0
     * (executable), domain 0, section type. */
    ldr r5, =0x00009C0E
    str r5, [r4, #0]

    /* Section 1 (0x00100000-0x001FFFFF): TASK #163 FIX (2026-09-12) --
     * this project's own .text has grown to ~1.37MB as of this fix
     * (round 38's own ~113KB estimate above is now wildly out of
     * date), so code+rodata now genuinely occupies BOTH Section 0 AND
     * this section -- link.ld's own `. = ALIGN(0x100000)` before
     * .data confirms this by construction, rounding up to the SECOND
     * 1MB boundary now, not the first. This section used to be marked
     * execute-never (it was .data/.bss's own home back at round 38);
     * `kernel_main` itself now links at 0x00164a00, squarely inside
     * it, so leaving it execute-never would fault immediately on any
     * CPU that actually enforces XN the instant boot.S calls
     * `kernel_main` -- real ARM1176 silicon, but invisible under QEMU
     * (see this file's own header, "KNOWN LIMITATION" / "ROUND 70
     * UPDATE": QEMU never enforces XN for this exact CPU model at
     * all). Now the SAME encoding as Section 0 above -- read+execute,
     * never write. See mmu_l2_table_data's own comment for where the
     * guard-page-capable data region moved to instead (Section 2).
     *
     * BUG caught before this fix's own first commit: the flags
     * constant alone (0x00009402) already has base address 0 baked
     * into bits[31:20], correct for Section 0 -- but copying that
     * same bare constant here would leave Section 1's OWN descriptor
     * pointing at physical base 0 too (aliasing Section 0's own
     * memory) instead of its real base 0x00100000, since section
     * descriptors encode their physical base directly in the
     * descriptor value, not implicitly from which table slot they sit
     * in. Every other section-descriptor loop in this file already
     * ORs its own flags constant with the section's real physical
     * base (r7) for exactly this reason -- this single entry is
     * hand-written, not loop-generated, so it needs the same OR done
     * explicitly. */
    ldr r5, =0x00009C02
    orr r5, r5, #0x00100000
    str r5, [r4, #4]

    /* TASK #352 FIX (2026-10-11/12, real-HW dress rehearsal of the A/B
     * kernel-slot feature): Sections 2 AND 3 (0x00200000-0x003FFFFF)
     * are CODE now, not data -- the A/B feature's own Phase 2 moved
     * this kernel's link base from 0x8000 to 0x00200000 (boot/rpi1/
     * link.ld), but this file's page table was never updated to
     * match, still marking Section 2 as the execute-never guard-page-
     * capable data region (the TASK #163 FIX below, which predates
     * the link-base move). Confirmed via `readelf -S build/dhruva.elf`:
     * .text.boot+.text now span 0x00200000-0x003AF630, .rodata extends
     * to 0x003BBAF6 -- i.e. CODE occupies the whole of Section 2 and
     * most of Section 3. Section 4 (0x00400000+) is where .data/.bss
     * (the heap, task stacks) actually start now (confirmed via the
     * same readelf output) -- see that section's own entry below for
     * where the guard-page coarse table moved to.
     *
     * This exact mismatch is WHY the first two real-hardware dress-
     * rehearsal attempts hung with zero UART output after stage0's own
     * "verified, jumping to 0x00200000": the moment mmu_init below
     * enables the MMU, the CPU's very next instruction fetch -- still
     * inside mmu_init itself, trying to return -- resolves to an
     * address inside this now-correctly-must-be-code Section 2, which
     * the PREVIOUS (wrong) table marked execute-never. QEMU's ARM1176
     * model never enforces XN at all (see this file's own header,
     * "ROUND 70 UPDATE" -- confirmed against QEMU's actual source),
     * so this was completely invisible across every one of this
     * session's QEMU-verified A/B chain-load tests; real ARM1176
     * silicon enforces it immediately, faulting before a single byte
     * of output is possible. A raw UART diagnostic added directly to
     * boot_entry's own prologue (kernel/board/rpi1/boot.S, same commit series)
     * narrowed this down precisely: checkpoints through "E" (.bss
     * cleared) printed every time; "F" (mmu_init returned) never did.
     *
     * Plain CODE section descriptor, same encoding as Section 0/1
     * above (read+execute, never write; TEX=001/Normal-Non-cacheable,
     * domain 0). Section 3's own tail (0x003BC000-0x003FFFFF,
     * past .rodata's own end) is genuinely unused today -- marking it
     * executable anyway is harmless (same "comfortable margin" choice
     * Section 0's own original comment already made), not a
     * correctness requirement. */
    /* 2026-11-27: code sections 0 and 2-4 use 0x9C0E = the previous
     * 0x9C02 (APX=1 read-only, TEX=001, AP=11, section) plus C=1,B=1
     * (Normal write-back cacheable) so the instruction cache can hold
     * them; see the SCTLR write at the end of mmu_init. Data stays
     * uncached because SCTLR.C is still clear. */
    ldr r5, =0x00009C0E
    orr r5, r5, #0x00200000
    str r5, [r4, #8]
    ldr r5, =0x00009C0E
    orr r5, r5, #0x00300000
    str r5, [r4, #12]

    /* Section 4 (0x00400000-0x004FFFFF): .data/.bss (includes the
     * heap)/task stacks/.ARM.exidx+extab -- TASK #352 FIX: this is the
     * guard-page-capable coarse-table region that USED to be Section 2
     * (see the TASK #163 FIX comment preserved below for why a coarse
     * table, not a plain section, is needed here) before the A/B
     * feature's own link-base move pushed .data/.bss out to Section 4
     * instead. mmu_guard_page_install's own hardcoded Section-2 base
     * subtraction (below) is updated to match. PAGE TABLE (coarse)
     * descriptor -- see mmu_l2_table_data's own comment above for why
     * (per-task stack guard pages need 4KB granularity a 1MB section
     * can't express). L1 "page table" format: bits[31:10] = L2 table
     * base, bits[8:5] = domain (0, matching every other entry in this
     * table), bits[1:0] = 0b01 (coarse page table type). Populated
     * below with one uniform small-page descriptor per entry (read+
     * write, never execute, Normal Non-cacheable).
     *
     * TASK #163 FIX (2026-09-12, preserved for history): this table
     * used to live at Section 1, moved to Section 2 when .text/.rodata
     * first outgrew Section 0 alone. Same class of bug as THIS fix,
     * one link-address-shift later. */
    /* 2026-11-26: Section 4 (0x00400000-0x004FFFFF) is now CODE too,
     * same read-only/executable encoding as sections 2-3. The kernel's
     * .text grew past 2 MB (2,225,425 bytes): kernel_main itself linked
     * at 0x00403A54, inside what used to be the XN guard-page section,
     * so real hardware took a Prefetch Abort on the very first
     * `bl kernel_main` (QEMU doesn't enforce XN here and booted fine).
     * link.ld now ASSERTs the code window and pins .data to 0x00500000. */
    ldr r5, =0x00009C0E
    orr r5, r5, #0x00400000
    str r5, [r4, #16]
    /* Section 5 (0x00500000-0x005FFFFF): the guard-page-capable coarse
     * table, moved up from Section 4 together with .data/.bss/heap/boot
     * stacks (link.ld pins .data to exactly 0x00500000). */
    ldr r5, =mmu_l2_table_data
    orr r5, r5, #1
    str r5, [r4, #20]

    /* Populate all 256 small-page entries. Small-page descriptor
     * format (DIFFERENT bit layout from the section format above --
     * XN lives at bit[0] here, not bit[4]): bits[31:12] = page base,
     * bits[8:6] = TEX (001 = Normal Non-cacheable, matching every
     * other mapping in this table), bits[5:4] = AP (01 = privileged
     * read-write, same AP=01 choice as every section above), bit[9] =
     * APX (0), bits[1:0] = 0b11 (small page, WITH bit[0]=XN=1 folded
     * into the type field -- 0b10 would mean small page, XN=0,
     * executable; this project's data/heap/stack region must never be
     * executable, same reasoning as this section's own original XN=1).
     * Value per entry (excluding page base) = TEX(0x40) | AP(0x10) |
     * type+XN(0x3) = 0x53. Physical base now 0x00400000 (Section 4,
     * TASK #352 FIX) -- see this section's own comment above. */
    ldr r6, =mmu_l2_table_data
    ldr r7, =0x00500000    /* first page's physical base (Section 5, 2026-11-26) */
    mov r5, #0
mmu_init_l2_data_loop:
    ldr r0, =0x73
    orr r0, r0, r7
    str r0, [r6, r5, lsl #2]
    add r7, r7, #0x1000
    add r5, r5, #1
    cmp r5, #256
    blt mmu_init_l2_data_loop

    /* ROUND 108 FIX (2026-09-07), shifted by TASK #163 (2026-09-12):
     * originally sections 2-9 (0x00200000-0x009FFFFF, 8MB) -- ARM-side
     * RAM headroom beyond the original 2MB (sections 0-1) this project
     * shipped with since round 38. Found live: this project's own
     * image (code + .data/.bss/768KB heap/task stacks, all packed into
     * sections 0-1 by link.ld's own contiguous layout) grew past that
     * original 2MB ceiling for the first time this round (adding the
     * `http` kosh package + the `httpecho` shell command pushed
     * __bss_end from 0x1c9e98 to 0x2c9ea8, i.e. the 768KB heap's own
     * base address landed PAST 0x00200000) -- confirmed via a real
     * Data Abort at exactly address 0x00200000 (a translation fault:
     * that section was never mapped at all, not a permission fault),
     * then confirmed the theory directly via `nm --size-sort -S`
     * showing `dhruva_heap`'s own linked base address already past the
     * boundary. Same fix shape as ROUND 71's own GPU-RAM mapping
     * extension just below (this project's own established precedent
     * for "ran out of mapped space, so map more" rather than trying to
     * shrink the image back under an artificially tight ceiling that
     * has no relationship to this machine's real 512MB of RAM).
     *
     * Now starts at section 3, not 2 -- task #163's own fix moved the
     * guard-page-capable coarse table (formerly section 1) to section
     * 2, so this loop's own start shifted by one to avoid overwriting
     * it; still ends at section 9, one fewer 1MB section of plain
     * read-write RAM than before (7MB instead of 8MB) since section 2
     * now does double duty as the guard-page-capable region. Plain
     * section descriptors (not a coarse page table) since no per-task
     * stack guard page has ever needed 4KB granularity outside section
     * 2 itself. Same read+write/never-execute/Normal-Non-cacheable
     * encoding as section 2's own ORIGINAL (pre-page-table)
     * descriptor: TEX=001 (0x1000) | AP=01 (0x400) | XN=1 (0x10) |
     * section type (0x2) = 0x1412 -- APX left at 0 (not read-only)
     * since this is writable data/heap/stack space, matching every RAM
     * section's own AP=01 (not the read-only APX=1/AP=01 code sections
     * use). */
    /* TASK #352 FIX: starts at Section 5, not 3 -- Sections 2-3 are now
     * code and Section 4 is the guard-page coarse table (see their own
     * entries above), so this generic RAM-extension loop no longer
     * owns sections 3-4. Still ends at section 9 (5 sections of plain
     * RW RAM instead of 7), comfortable headroom before the per-task
     * domains start at Section 10 (0x00A00000). */
    mov r6, #6                 /* 2026-11-26: sections 6-9 (5 is the coarse table) */
    ldr r7, =0x00600000
mmu_init_ram_ext_loop:
    ldr r5, =0x00001C12
    orr r5, r5, r7
    str r5, [r4, r6, lsl #2]
    add r7, r7, #0x00100000
    add r6, r6, #1
    cmp r6, #10
    blt mmu_init_ram_ext_loop

    /* Sections 512-527 (0x20000000-0x20FFFFFF, 16MB): every BCM2835
     * peripheral this project uses falls inside this one block with
     * wide margin -- confirmed by grepping every 0x20...... literal
     * address in this codebase before choosing this range (lowest:
     * 0x20003000 the system timer; highest: 0x20980000 DWC2 USB), not
     * assumed from the datasheet alone.
     *
     * 34th SD round follow-up (2026-09-26): this was Shareable Device
     * memory (TEX=000/C=0/B=1, encoded as 0x00000C06 below -- B=1 is
     * bit 2) until a fresh real-HW log showed something no prior round
     * of this saga had ever produced: DhruvaOS's own existing (until
     * now print-only) post-CMD16 diagnostic reported CURRENT_STATE=13,
     * an SD-spec RESERVED value -- not just "wrong", genuinely
     * undefined -- immediately after a from-scratch, literal C port of
     * real U-Boot's own CMD0-CMD7 sequence (boot/rpi1/
     * uboot_sdhost_full.c) ALSO failed the exact same way (write
     * CMD24 CMD_TIMEOUT) despite matching U-Boot's own command
     * sequencing byte-for-byte. Both driver-logic hypotheses (this
     * project's own hand-written bring-up AND a literal from-scratch
     * transliteration of the reference implementation) now failing
     * identically rules out command sequencing entirely -- exactly the
     * decisive outcome that C port's own header comment predicted for
     * this case, pointing at something more fundamental: memory
     * attributes for the peripheral region itself.
     *
     * Checked against the actual reference this time, not guessed:
     * ~/source/sdwedge-uboot-test (the same real U-Boot build proven
     * to write/read this exact card successfully, round 24) runs WITH
     * its MMU and cache enabled (.config: CONFIG_SYS_DCACHE_OFF is NOT
     * set) -- it is not simply avoiding this class of bug by running
     * with the MMU off, the way this project did before round 38.
     * arch/arm/lib/cache-cp15.c's own mmu_setup() maps the ENTIRE 4GB
     * space (everything except the DRAM banks, which get overridden
     * separately by dram_bank_mmu_setup) with dcache_option DCACHE_
     * OFF -- and arch/arm/include/asm/system.h's final #else branch
     * (the one that applies here: this board is ARM1176/ARMv6, neither
     * CONFIG_ARMV7_LPAE nor CONFIG_CPU_V7A) defines `DCACHE_OFF =
     * 0x12`. Decoded against this exact section-descriptor bit layout
     * (this file's own header above): 0x12 sets ONLY the section-type
     * bits and XN (bit 4) -- TEX, C, AND B are all 0. Per the TEX/C/B
     * table (also confirmed against arch/arm/include/asm/system.h's
     * own CPU_V7A comment block, which documents the same short-
     * descriptor encoding this board uses): TEX=000/C=0/B=0 is Device-
     * nGnRnE, i.e. Strongly Ordered -- NOT Shareable Device. Real
     * U-Boot maps EVERY peripheral on this exact board, SDHOST
     * included, as Strongly Ordered, and additionally marks it XN=1
     * (execute-never) -- this project's own encoding had that bit
     * clear too, an unrelated pre-existing W^X gap for MMIO the file's
     * own original header never caught, closed here as a side effect
     * of matching the reference exactly rather than left half-fixed.
     *
     * The distinction is not academic: Shareable Device memory (B=1)
     * permits the write buffer to hold a posted write after the CPU
     * has already moved on to the next instruction; Strongly Ordered
     * memory (B=0) does not -- every access is guaranteed to actually
     * reach the peripheral, in program order, before the next one is
     * even issued. A hand-rolled polled MMIO driver that reads back a
     * command's own response/status register immediately afterward
     * (exactly this driver's own shape, and exactly where the CURRENT_
     * STATE=13 corruption was observed) is precisely the pattern this
     * distinction matters for. QEMU's own TCG MMIO model has no
     * concept of write buffering or posted-write timing at all --
     * every access is instantaneous from the guest's point of view
     * regardless of memory type -- which is exactly why 34 rounds of
     * QEMU-verified regression testing never surfaced this: it is
     * architecturally invisible under QEMU by construction, real only
     * on physical hardware, matching this entire saga's own repeated
     * QEMU-vs-real-HW divergence pattern one level deeper than any
     * prior round looked. AP=11, same reasoning as the RAM sections
     * above (round 253's own USR-mode access change).
     *
     * FALSIFIED (2026-09-26, same-day real-HW retest): a fresh card
     * flash was byte-verified (md5sum matched build/kernel.img exactly
     * before boot) to confirm this exact fix was genuinely running,
     * not a stale image -- the resulting picocom log was byte-for-byte
     * identical to the pre-fix capture: CURRENT_STATE=13 unchanged,
     * write err=0x20/read err=0x08 unchanged on every block, the
     * independent uboot_sdhost_full.c port's own status unchanged
     * (-8). Strongly Ordered vs Shareable Device memory type is NOT
     * the cause of this symptom, whatever the theoretical write-
     * buffering argument above suggested -- kept as Strongly Ordered
     * anyway since it's still the reference-matching, more
     * conservative choice and costs nothing, but the search for the
     * real cause continues elsewhere. Worth noting for whoever picks
     * this up next: ARM's own architecture guarantees accesses to
     * Device-type memory (Strongly Ordered OR Shareable Device alike)
     * stay in program order for the SAME observer/core issuing them
     * sequentially -- the buffering distinction only matters for
     * OTHER observers (a second core, a DMA engine) seeing completion
     * timing, which was never this driver's situation to begin with
     * (single core, no DMA, synchronous polling). In hindsight the
     * theory was reference-grade evidence of a real divergence from
     * U-Boot, but not causally connected to THIS symptom -- a useful
     * reminder that matching a reference exactly is necessary evidence
     * of nothing beyond itself. */
    mov r6, #512
    ldr r7, =0x20000000
mmu_init_periph_loop:
    ldr r5, =0x00000C12
    orr r5, r5, r7
    str r5, [r4, r6, lsl #2]
    add r7, r7, #0x00100000
    add r6, r6, #1
    cmp r6, #528
    blt mmu_init_periph_loop

    /* ROUND 71 FIX (2026-09-05): sections 448-511 (0x1C000000-
     * 0x1FFFFFFF, 64MB) -- VideoCore ("GPU") RAM, where the HDMI
     * framebuffer round 71 added actually lives. Found live, the hard
     * way: `fb fill` (a plain write to the address the mailbox's own
     * FRAMEBUFFER_ALLOCATE response reported) took a genuine Data
     * Abort (Translation fault) the first time anything in this
     * project ever touched that address range -- this MMU table
     * (round 38) only ever mapped ARM-side RAM (section 0-1) and the
     * peripheral block (512-527); everything else was deliberately
     * left unmapped-therefore-faulting, which is exactly correct
     * EXCEPT that round 38 predates round 71's own framebuffer work
     * by many rounds and had no reason to know this region would ever
     * matter. Confirmed via QEMU's own hw/arm/bcm2835_peripherals.c
     * source (not guessed): `vcram_base = ram_size - vcram_size`
     * with `vcram_size` defaulting to 0x4000000 (64MB,
     * hw/display/bcm2835_fb.c's DEFAULT_VCRAM_SIZE) -- for this
     * machine's actual 512MB total RAM (independently confirmed via
     * the live-observed framebuffer base address itself,
     * 0x1C100000 = vcram_base 0x1C000000 + BCM2835_FB_OFFSET
     * 0x00100000, working the arithmetic backward), that places VC
     * RAM at exactly 0x1C000000-0x1FFFFFFF. This also matches the
     * real hardware target's own confirmed 512MB (Pi 1B rev 2) with a
     * default 64MB GPU memory split. Real DRAM the GPU also uses, not
     * a device register -- Normal Non-cacheable (same memory type as
     * the ARM-side RAM sections above), read+write, execute-never,
     * same AP=01/APX=0 encoding as section 1. Honest limitation: this
     * assumes the confirmed default 64MB VC RAM split; a real Pi's
     * `config.txt` `gpu_mem=` setting configured larger would move
     * data outside this mapped range back into faulting territory --
     * not attempted here since 64MB is this project's own confirmed
     * default on both QEMU and the real target hardware. */
    mov r6, #448
    ldr r7, =0x1C000000
mmu_init_vcram_loop:
    ldr r5, =0x00001C12
    orr r5, r5, r7
    str r5, [r4, r6, lsl #2]
    add r7, r7, #0x00100000
    add r6, r6, #1
    cmp r6, #512
    blt mmu_init_vcram_loop

    /* Round 192: sections 10-24 (0x00A00000-0x018FFFFF), one per
     * task-index domain (index 0-14 -> domain 1-15, see
     * mmu_l2_table_task_domains's own comment above for the full
     * design). Outer loop builds each L1 "page table" descriptor --
     * same coarse-type format as Section 2's own L1 entry above
     * (bits[31:10]=L2 base, bits[1:0]=0b01), but with a REAL,
     * per-table DOMAIN field this time (bits[8:5] = i+1, not the 0
     * every other entry in this file uses) -- this is the one new
     * piece of information this round adds to the page table format
     * itself, everything else about small-page descriptors is
     * unchanged. Inner loop populates that domain's own 256 entries
     * with the exact same RW/XN/Normal-Non-cacheable encoding
     * (0x53, see Section 2's own loop above for the byte-by-byte
     * derivation) every other RAM small-page entry in this file uses
     * -- domain isolation is enforced by DACR at context-switch time
     * (context_switch.S), not by anything different in these
     * descriptors themselves. r6 = domain index (0-14), r7 = this
     * domain's own physical base, r0/r1 = inner-loop scratch. */
    mov r6, #0
mmu_init_domain_outer_loop:
    cmp r6, #15
    bge mmu_init_domain_outer_done

    ldr r7, =mmu_l2_table_task_domains
    mov r0, #1024
    mul r1, r6, r0
    add r7, r7, r1              /* r7 = &mmu_l2_table_task_domains[r6] */

    add r1, r6, #1              /* r1 = domain number (1-15) */
    mov r1, r1, lsl #5          /* r1 = domain field, positioned at
                                 * bits[8:5] */
    orr r1, r1, #1              /* coarse page table type */
    orr r1, r1, r7              /* combine with the L2 table's own base
                                 * address (bits[31:10] -- r7 is already
                                 * 1KB-aligned, so no shift needed, same
                                 * convention Section 2's own L1 entry
                                 * uses) */
    ldr r0, =mmu_page_table
    add r0, r0, #40             /* section 10 * 4 bytes/entry */
    str r1, [r0, r6, lsl #2]

    /* Inner loop: this domain's own 256 small-page entries. */
    ldr r0, =0x00A00000
    mov r1, #0x00100000
    mul r1, r6, r1
    add r0, r0, r1               /* r0 = this domain's own physical base */
    mov r1, #0
mmu_init_domain_inner_loop:
    ldr r2, =0x73
    orr r2, r2, r0
    str r2, [r7, r1, lsl #2]
    add r0, r0, #0x1000
    add r1, r1, #1
    cmp r1, #256
    blt mmu_init_domain_inner_loop

    add r6, r6, #1
    b mmu_init_domain_outer_loop
mmu_init_domain_outer_done:

    /* Invalidate the entire TLB (both I and D) before this table is
     * ever consulted. A cold boot's TLB should already hold nothing
     * valid -- but relying on that rather than saying so explicitly is
     * exactly the kind of assumption this project's own audits keep
     * finding broken elsewhere. */
    mov r5, #0
    mcr p15, 0, r5, c8, c7, 0

    /* TASK #163 FOLLOW-UP (2026-09-13, found comparing against
     * dwelch67/raspberrypi's own proven mmu/novectors.s after this
     * project's second real-hardware boot attempt still failed --
     * rebooting/hanging before ANY UART output, even after the
     * vector-table fix): this file NEVER touched TTBCR or TTBR1,
     * relying entirely on TTBCR.N being 0 at boot -- meaning "TTBR0
     * alone covers the whole 4GB address space, TTBR1 is irrelevant."
     * That is the standard reset/expected value, but it is exactly
     * the same class of unverified handoff-state assumption this
     * project's own boot.S header comment already calls out by name
     * for cache/MMU/TLB state ("don't trust the handoff state, force
     * it clean yourself") -- never actually enforced here for TTBCR
     * specifically. If real GPU firmware (or the ARM1176 core's own
     * reset behavior) ever leaves TTBCR.N nonzero, some portion of
     * the address space -- possibly including this kernel's own
     * 0x8000 entry point -- would resolve through TTBR1 instead,
     * which this file has NEVER initialized, reading whatever
     * arbitrary value happens to be there as a page table base. A
     * single QEMU model is not proof this can't happen on real
     * silicon; QEMU's own ARM1176 model has already been confirmed
     * to diverge from real hardware in this exact category (XN
     * enforcement, this file's own header). Fixed exactly the way
     * dwelch67's own proven start_mmu does: explicitly force TTBCR=0
     * (making "TTBR0 covers everything" the file's own enforced
     * design decision, not an inherited assumption) AND write the
     * SAME table base into TTBR1 too, so the outcome is identical
     * regardless of what TTBCR.N actually is on whatever silicon this
     * runs on -- belt and suspenders, matching the proven reference's
     * own defensive redundancy exactly. Cannot be verified as the
     * actual root cause of the current real-hardware symptom under
     * QEMU (by construction -- QEMU's own model may not even
     * implement the TTBR0/TTBR1 split distinctly for this core), only
     * that it doesn't regress QEMU behavior; real confirmation needs
     * the next real-hardware boot attempt. */
    mov r6, #0
    mcr p15, 0, r6, c2, c0, 2   /* TTBCR = 0: force N=0, TTBR0 covers
                                 * the entire address space */

    /* TTBR0 = page table base. */
    mcr p15, 0, r4, c2, c0, 0
    /* TTBR1 = same table base -- belt and suspenders, see comment
     * above. Harmless even though TTBCR=0 above should make this
     * register's own content irrelevant. */
    mcr p15, 0, r4, c2, c0, 1

    /* DACR: domain 0 = client (0b01) -- access permission is checked
     * per the AP/APX bits in each descriptor above, rather than
     * domain 0 blanket-allowing (manager, 0b11) or blanket-denying
     * (no access, 0b00) everything regardless of those bits.
     *
     * ROUND 192 UPDATE: also grants Client to domains 1-15 (the new
     * per-task-index domains above), NOT just domain 0 -- 0x55555555
     * is 0b01 repeated 16 times, one Client grant per domain. This is
     * intentional and safe: at this exact point in boot, execution is
     * still genuinely single-threaded (mmu_init itself, then
     * kernel_main's own sequential setup code on the plain boot stack)
     * -- there is no "another task" yet for domain isolation to
     * protect against, and dhruva_alloc_stack_domain (boot/rpi1/
     * runtime_stubs.c) needs to freely WRITE into whichever domain
     * region each task's stack is about to occupy while it's still
     * setting them up, well before any task is ever scheduled. Real
     * per-task RESTRICTION first takes effect at the very first
     * scheduler_pick_next call (context_switch.S), which recomputes
     * and overwrites this register on every scheduling decision from
     * then on -- exactly the moment concurrent/preemptive execution
     * actually begins, which is the only point protection needs to
     * start mattering. */
    ldr r5, =0x55555555
    mcr p15, 0, r5, c3, c0, 0

    /* SCTLR: set bit 0 (M, MMU enable) AND bit 23 (XP) -- caches stay
     * off otherwise, per this file's own header comment. XP disables
     * ARMv5's legacy "subpage AP" scheme (four independently-
     * permissioned 1KB subpages per section/page, a much older
     * compatibility feature) in favor of the single whole-section AP
     * interpretation this table actually uses -- omitted from the
     * first version of this function and found live, empirically, as
     * the actual cause of a real bug: a deliberate write to the
     * read-only code section did NOT fault with XP left at its
     * reset value (0, legacy mode), across two different AP encoding
     * attempts, before this bit was identified as the real gap.
     * Because every mapping above is a pure identity map, the very
     * next instruction fetched (the ldmia below) resolves to the
     * exact same physical address it would have without the MMU at
     * all -- no jump discontinuity, seamless enable. */
    mrc p15, 0, r5, c1, c0, 0
    ldr r6, =sctlr_at_entry         /* 2026-12-22: as the firmware/stage0 left it */
    str r5, [r6]
    orr r5, r5, #0x1
    orr r5, r5, #0x800000
    /* 2026-12-22: SCTLR.U (bit 22) -- ARMv6 unaligned access support. With U
     * clear (its value as the firmware/stage0 left it on the Pi 1B) an
     * unaligned word store lands on the aligned word below and an unaligned
     * load rotates: real HW corrupted DharaFS's directory-index snapshot
     * (41-byte entries) this way while QEMU, which does unaligned access
     * correctly, never could. With U set, unaligned LDR/STR to Normal memory
     * behave as written (Linux sets it too); aligned accesses are unchanged. */
    orr r5, r5, #0x400000
#ifdef CONFIG_ALIGN_CHECK
    orr r5, r5, #0x2      /* SCTLR.A: unaligned accesses fault (test builds, build.sh ALIGN_CHECK=1) */
#endif
    /* 2026-11-27: SCTLR.I (bit 12, instruction cache) and SCTLR.Z (bit
     * 11, branch prediction). With every mapping non-cacheable and both
     * off, each instruction fetch went to SDRAM -- measured on the Pi 1B
     * as ~300 ms of software CCMP per 600-byte WiFi frame, enough for the
     * radio's RX FIFO to overflow and TCP to stall. Only the read-only
     * code sections (0, 2-4) are now marked cacheable (C=B=1, see their
     * descriptors); SCTLR.C (bit 2, DATA cache) stays OFF, so on ARM1176
     * every data access remains uncached exactly as before: DMA coherency
     * and the data-side timing properties this file's header describes
     * are unchanged. Code is never written at runtime (the vector table
     * is copied to 0x0 before this, and boot.S invalidated I+D and the
     * branch predictor at checkpoint 1), so the I-cache cannot go stale.
     * The crypto is constant-time (no secret-dependent branches or
     * table lookups), so instruction-cache/branch-predictor state carries
     * no key-dependent signal. */
    orr r5, r5, #0x1800
    mcr p15, 0, r5, c1, c0, 0

    /* TASK #352 FIX (2026-10-12, real-HW dress rehearsal, THIRD attempt):
     * missing CP15 "Flush Prefetch Buffer" (the ARMv6 equivalent of
     * ISB) right after the SCTLR write above. Confirmed against
     * ~/source/sdwedge-uboot-test -- the exact U-Boot build this
     * project already proved boots this exact real board
     * (project memory: round 24) -- arch/arm/include/asm/barriers.h's
     * own `#elif __LINUX_ARM_ARCH__ == 6` branch defines `ISB` as
     * `CP15ISB` = `mcr p15, 0, r0, c7, c5, 4`, and set_cr() (cache-
     * cp15.c's mmu_setup(), the function that writes CR_M to enable
     * the MMU) unconditionally calls isb() immediately afterward.
     * This is the ONE barrier that reference's own mmu_setup() uses
     * anywhere in its MMU-enable sequence (TTBR0/DACR are plain mcr,
     * no barrier) -- real, not a defensive guess.
     *
     * Two earlier fixes this same real-HW dress rehearsal already
     * tried (Section 2/3 XN correction for the A/B kernel-slot link-
     * base move, see this file's own TASK #352 FIX comments above)
     * were real, necessary bugs but did NOT resolve the hang -- a
     * fresh real-HW capture after that fix still showed the identical
     * "ABCDE but never F" RAW_DIAG_PUTC signature (kernel/board/rpi1/boot.S),
     * meaning execution still never returns from mmu_init. QEMU's TCG
     * ARM1176 model has no pipeline/prefetch-buffer simulation at all,
     * so a few already-fetched pre-MMU-enable instructions executing
     * with stale state is invisible under every one of this session's
     * QEMU-verified tests by construction, exactly like the XN gap
     * before it -- same class of QEMU-vs-real-HW divergence this
     * file's header already documents repeatedly, one layer deeper. */
    mov r0, #0
    mcr p15, 0, r0, c7, c5, 4
    ldr r6, =sctlr_set_by_mmu_init   /* 2026-12-22: for cpu_sctlr_get (after the ISB) */
    str r5, [r6]

    ldmia sp!, {r4-r7, lr}
    bx lr

/* i64 mmu_guard_page_install(mut ref i64 addr) -- round 76, the
 * runtime half of the per-task stack guard mechanism (see mmu_l2_
 * table_data's own comment above for the full design). Called from
 * dhruva_alloc_stack_guarded (boot/rpi1/runtime_stubs.c) once per task
 * stack, well after boot -- unlike everything else in this file, this
 * genuinely MODIFIES the live page table at runtime rather than only
 * building it once at boot, since task stacks don't exist yet when
 * mmu_init itself runs.
 *
 * addr MUST be a 4KB-page-aligned address inside Section 4's own
 * 0x00400000-0x004FFFFF range (TASK #352 FIX, 2026-10-12: shifted from
 * Section 2 when the A/B kernel-slot feature's own link-base move
 * pushed .data/.bss out to Section 4 -- see that entry's own comment
 * in mmu_init above for why) -- dhruva_alloc_stack_guarded's own bump-
 * and-align logic (which carves stacks from wherever the heap/.bss
 * actually linked, now naturally Section 4) is what
 * guarantees this; this function does not (and architecturally cannot
 * cheaply) re-verify the range itself, matching this project's own
 * convention of trusting an internal, single-caller contract rather
 * than re-deriving invariants centrally available data already
 * guarantees.
 *
 * Zeroing the small-page descriptor gives bits[1:0]=00, "invalid,
 * fault on any access" -- the identical convention this whole page
 * table already uses for anything unmapped. A single-entry TLB
 * invalidate (TLBIMVA, not a full-TLB flush) is sufficient and cheap
 * even though this runs many times during boot (once per task stack)
 * -- only the one page being newly guarded could possibly have a
 * stale, now-wrong TLB entry from its previous (valid, RW) mapping. */
/* 2026-12-05: section-5 half only; the portable entry
 * mmu_guard_page_install (cache_policy.vani) dispatches here for
 * 0x00500000-0x005FFFFF and splits heap sections itself. */
.global mmu_guard_page_install_s5
mmu_guard_page_install_s5:
    sub r1, r0, #0x00500000   /* 2026-11-26: Section 5 (was 4, TASK #352) -- see mmu_init */
    lsr r1, r1, #12
    ldr r2, =mmu_l2_table_data
    mov r3, #0
    str r3, [r2, r1, lsl #2]!
    /* 2026-12-04: the tables live in cacheable .bss once the data cache is
     * on, but the hardware walker reads RAM (TTBR0 walks uncached): write
     * the descriptor's line back before the TLB can refetch it. */
    mcr p15, 0, r2, c7, c10, 1  /* clean D line by MVA */
    mcr p15, 0, r3, c7, c10, 4  /* DSB */

    mcr p15, 0, r0, c8, c7, 1   /* TLBIMVA: invalidate this one page's
                                 * TLB entry by MVA (r0 still holds the
                                 * page-aligned address unchanged) */
    mov r0, #0
    bx lr

/* i64 mmu_guard_page_install_domain(mut ref i64 addr, i64 task_index) --
 * round 192's own version of mmu_guard_page_install above, targeting
 * one of the 15 per-task-index domain sections (see mmu_l2_table_
 * task_domains's own comment) instead of the single shared Section 2.
 * Same zeroing-the-descriptor mechanism, just computing WHICH of the
 * 15 coarse tables and WHICH page within it from task_index and addr
 * instead of a single hardcoded base. r0/r1 are the real parameters
 * (AAPCS); r4 is genuinely callee-saved here (used as scratch across
 * the whole function body), unlike every leaf helper elsewhere in
 * this file that gets away with r0-r3 alone -- pushed/popped
 * accordingly, the one thing that would otherwise make this an AAPCS
 * violation the instant vani-compiled code (which treats r4 as
 * callee-saved) called it directly. addr and task_index are both
 * trusted, single-caller-contract inputs (dhruva_alloc_stack_domain,
 * boot/rpi1/runtime_stubs.c) exactly like mmu_guard_page_install's own
 * addr parameter above -- not re-validated here. */
.global mmu_guard_page_install_domain
mmu_guard_page_install_domain:
    push {r4}
    mov r2, #1024
    mul r4, r1, r2                 /* r4 = task_index * 1024 */
    ldr r2, =mmu_l2_table_task_domains
    add r4, r4, r2                 /* r4 = &table[task_index] (this
                                    * domain's own L2 table base) */

    mov r2, #0x00100000
    mul r2, r1, r2                 /* r2 = task_index * 0x100000 */
    ldr r3, =0x00A00000
    add r3, r3, r2                 /* r3 = this domain's own physical
                                    * base */
    sub r3, r0, r3                 /* r3 = addr's offset within the
                                    * domain */
    lsr r3, r3, #12                /* r3 = page index (0-255) */

    mov r2, #0
    str r2, [r4, r3, lsl #2]!
    mcr p15, 0, r4, c7, c10, 1  /* clean D line by MVA (see above) */
    mcr p15, 0, r2, c7, c10, 4  /* DSB */

    mcr p15, 0, r0, c8, c7, 1   /* TLBIMVA, same as above */
    mov r0, #0
    pop {r4}
    bx lr

/* ------------------------------------------------------------------
 * Data cache (2026-12-04). Which memory is cacheable is the BOARD's
 * decision (board/<board>/memory_map.vani, HAL hal/memory.vani), applied
 * by arch/armv6/cache_policy.vani on top of the table mmu_init built. The
 * primitives below are the architecture's part: enable/disable, maintenance
 * by address, TLB invalidation. (Replaces the 2026-11-27 task-stack-only
 * toggle, mmu_task_domains_set_cacheable.)
 * ------------------------------------------------------------------ */
.global dcache_enable_seq
dcache_enable_seq:
    mov r0, #0
    mcr p15, 0, r0, c7, c6, 0       /* invalidate entire D-cache */
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mrc p15, 0, r1, c1, c0, 0
    orr r1, r1, #0x4
    mcr p15, 0, r1, c1, c0, 0
    mcr p15, 0, r0, c7, c5, 4       /* ISB */
    bx lr

/* u32 cpu_sctlr_get(void): SCTLR as mmu_init last wrote it (diagnostics).
 * Recorded at boot, not read with mrc: the callers include user-mode tasks
 * (the shell), where a CP15 access is an undefined instruction. */
.global cpu_sctlr_get
cpu_sctlr_get:
    ldr r0, =sctlr_set_by_mmu_init
    ldr r0, [r0]
    bx lr

/* u32 cpu_sctlr_at_entry(void): SCTLR as the kernel found it at mmu_init. */
.global cpu_sctlr_at_entry
cpu_sctlr_at_entry:
    ldr r0, =sctlr_at_entry
    ldr r0, [r0]
    bx lr

    .pushsection .bss
    .align 2
sctlr_at_entry:
    .word 0
sctlr_set_by_mmu_init:
    .word 0
    .popsection

/* u32 mmu_l1_table_addr(void): the first-level table's address (identity
 * mapped, so also its virtual address). */
.global mmu_l1_table_addr
mmu_l1_table_addr:
    ldr r0, =mmu_page_table
    bx lr

/* i64 mmu_tlb_invalidate_all(void): after page-table edits -- DSB so the
 * edits reach RAM first, then the whole TLB and the branch predictor. */
.global mmu_tlb_invalidate_all
mmu_tlb_invalidate_all:
    mov r0, #0
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mcr p15, 0, r0, c8, c7, 0       /* invalidate unified TLB */
    mcr p15, 0, r0, c7, c5, 6       /* invalidate branch predictor */
    mcr p15, 0, r0, c7, c5, 4       /* ISB */
    mov r1, #0
    bx lr

/* Maintenance by address range (u32 addr, u32 len), VA == PA. ARM1176 data
 * cache lines are 32 bytes. Each ends with a DSB, so the operation is
 * complete before the caller touches the device. Harmless with the data
 * cache off.
 *   dcache_clean_range: write dirty lines back (CPU wrote, device reads)
 *   dcache_flush_range: write back + drop
 *   dcache_inval_range: drop (device wrote, CPU reads); a line the range
 *     only partly covers is written back + dropped instead, so data that
 *     shares the line is never lost. */
.global dcache_clean_range
dcache_clean_range:
    add r1, r0, r1
    bic r0, r0, #31
1:  cmp r0, r1
    bhs 2f
    mcr p15, 0, r0, c7, c10, 1      /* clean D line by MVA */
    add r0, r0, #32
    b 1b
2:  mov r0, #0
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mov r1, #0
    bx lr

.global dcache_flush_range
dcache_flush_range:
    add r1, r0, r1
    bic r0, r0, #31
1:  cmp r0, r1
    bhs 2f
    mcr p15, 0, r0, c7, c14, 1      /* clean+invalidate D line by MVA */
    add r0, r0, #32
    b 1b
2:  mov r0, #0
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mov r1, #0
    bx lr

.global dcache_inval_range
dcache_inval_range:
    add r1, r0, r1                  /* r1 = end (exclusive) */
    tst r0, #31
    bic r0, r0, #31
    beq 1f
    mcr p15, 0, r0, c7, c14, 1      /* partial head line: clean+invalidate */
    add r0, r0, #32
1:  tst r1, #31
    bic r1, r1, #31
    beq 2f
    cmp r1, r0
    mcrhs p15, 0, r1, c7, c14, 1    /* partial tail line (not the head's) */
2:  cmp r0, r1
    bhs 3f
    mcr p15, 0, r0, c7, c6, 1       /* invalidate D line by MVA */
    add r0, r0, #32
    b 2b
3:  mov r0, #0
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mov r1, #0
    bx lr

/* ---- 2026-12-04: kernel memory protection (HAL hal/memory.vani) --------
 * u32 kmem_range(u32 which): the linker-placed protected windows, all
 * 4 KB-aligned in section 5 (board link.ld):
 *   0/1 .kpriv  start/end  MMU tables              -> user: no access
 *   2/3 .kuro   start/end  credential table        -> user: read-only
 *   4/5 stacks  start/end  IRQ/FIQ/Abort stacks    -> user: no access
 *   6   code end (__data_load): [MEM_KERNEL_BASE, this) is code + rodata */
.global kmem_range
kmem_range:
    cmp r0, #0
    ldreq r0, =__kpriv_start
    bxeq lr
    cmp r0, #1
    ldreq r0, =__kpriv_end
    bxeq lr
    cmp r0, #2
    ldreq r0, =__kuro_start
    bxeq lr
    cmp r0, #3
    ldreq r0, =__kuro_end
    bxeq lr
    cmp r0, #4
    ldreq r0, =__kstack_start
    bxeq lr
    cmp r0, #6
    ldreq r0, =__data_load       /* 6: end of code + read-only data (2026-12-05) */
    bxeq lr
    ldr r0, =__kstack_end
    bx lr

/* u32 mmu_l2_data_table_addr(void): section 5's coarse table */
/* 2026-12-05: coarse (L2) tables for splitting heap sections into 4 KB
 * pages when a guard page is installed in one -- one per heap MB, so the
 * pool can never run out. In .kpriv: user mode cannot touch page tables. */
.section ".kpriv", "aw", %nobits
.align 10
mmu_l2_heap_pool:
    .space (CONFIG_HEAP_MB * 1024)
.text
.global mmu_l2_heap_pool_addr
mmu_l2_heap_pool_addr:
    ldr r0, =mmu_l2_heap_pool
    bx lr
.ltorg

.global mmu_l2_data_table_addr
mmu_l2_data_table_addr:
    ldr r0, =mmu_l2_table_data
    bx lr

/* u32 cred_table_base(void): the per-task credential table (core/cred.vani),
 * in .kuro: user mode reads it, only privileged code (SWI #13) writes it */
.global cred_table_base
cred_table_base:
    ldr r0, =cred_table_storage
    bx lr
.ltorg

.section ".kuro", "aw", %nobits
.align 5
.global cred_table_storage
cred_table_storage:
    /* (CONFIG_MAX_TASKS + 1) x 48-byte credential entries, then grants,
     * group lists, terminal save areas and the lockdown word (< 1 KB):
     * core/cred.vani computes the offsets from the same count */
    .space ((CONFIG_MAX_TASKS + 1) * 48 + 1024)
.section ".text"

/* D-cache off without losing the running code's own dirty stack lines:
 * clean+invalidate, clear SCTLR.C, then clean+invalidate again (catches
 * anything dirtied between the first clean and the disable -- cache
 * maintenance works with the cache disabled). No memory access in this
 * routine besides those the CPU does itself. */
.global dcache_disable_seq
dcache_disable_seq:
    mov r0, #0
    mcr p15, 0, r0, c7, c14, 0      /* clean+invalidate entire D-cache */
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mrc p15, 0, r1, c1, c0, 0
    bic r1, r1, #0x4
    mcr p15, 0, r1, c1, c0, 0
    mcr p15, 0, r0, c7, c14, 0      /* clean+invalidate again */
    mcr p15, 0, r0, c7, c10, 4      /* DSB */
    mcr p15, 0, r0, c7, c5, 4       /* ISB */
    bx lr
