#!/usr/bin/env python3
"""Build gate: every table the assembly indexes by task number holds a word
per task slot (CONFIG_MAX_TASKS).

Found 2026-12-06: swi_last_num_table stayed at 16 words after the move to 64
task slots. Task 19's supervisor calls wrote over sd_rca, the next symbol,
and every SD write failed from then on. The vani tables were sized from
config_sizes.vani; the assembly one was a literal nobody saw.

A candidate is a symbol loaded with `ldr rN, =sym` and then indexed as
`[rN, rM, lsl #2]` within the next few lines. Each one must either have an
ELF size of at least 4 * CONFIG_MAX_TASKS bytes, or be listed in NOT_PER_TASK
(indexed by something else) with the reason.

Usage: asm_task_table_check.py <dhruva.elf> <max_tasks> <file.S>...
"""
import re
import subprocess
import sys

NOT_PER_TASK = {
    "mmu_page_table": "L1/L2 descriptors, indexed by address",
    "lr_capture_ring": "diagnostic ring, indexed by its own cursor",
    "mmu_l2_table_data": "small-page descriptors, indexed by page",
}


def candidates(paths):
    found = {}
    for p in paths:
        lines = open(p, errors="replace").read().splitlines()
        for i, line in enumerate(lines):
            m = re.search(r"\bldr\s+(r\d+),\s*=(\w+)", line)
            if not m:
                continue
            reg, sym = m.group(1), m.group(2)
            for nxt in lines[i + 1:i + 5]:
                if re.search(r"\[\s*%s\s*,\s*r\d+\s*,\s*lsl\s*#2\s*\]" % reg, nxt):
                    found.setdefault(sym, f"{p}:{i + 1}")
                    break
                if re.search(r"\bldr\s+%s\s*," % reg, nxt) or re.search(r"\bmov\s+%s\s*," % reg, nxt):
                    break   # register reloaded: no longer the table address
    return found


def main():
    elf, max_tasks, srcs = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
    sizes = {}
    out = subprocess.run(["arm-none-eabi-nm", "-S", elf], capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        f = line.split()
        if len(f) == 4:
            sizes[f[3]] = int(f[1], 16)
    need = 4 * max_tasks
    bad = 0
    for sym, where in sorted(candidates(srcs).items()):
        if sym in NOT_PER_TASK:
            continue
        sz = sizes.get(sym)
        if sz is None:
            print(f"asm task tables: {sym} ({where}) has no ELF size -- add `.size {sym}, (CONFIG_MAX_TASKS * 4)` or list it in NOT_PER_TASK")
            bad += 1
        elif sz < need:
            print(f"asm task tables: {sym} ({where}) is {sz} bytes, needs {need} (a word per task slot, CONFIG_MAX_TASKS={max_tasks})")
            bad += 1
    if bad:
        print(f"asm task tables: FAIL ({bad})")
        return 1
    print(f"asm task tables: all per-task tables indexed from assembly hold {max_tasks} slots (PASS)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
