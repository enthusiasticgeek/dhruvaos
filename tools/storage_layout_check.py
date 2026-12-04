#!/usr/bin/env python3
"""Board raw-storage layout gate (2026-12-04).

kernel/board/<BOARD>/storage_layout.vani is the one definition of a board's
raw block layout: SDL_<NAME>_BASE / SDL_<NAME>_BLOCKS pairs plus
SDL_FIRST_PARTITION_BASE. This checks, and build.sh fails on any problem:

  1. every region has both halves, a positive size, starts at block >= 1
     (block 0 is the partition table) and ends at or before the first
     partition;
  2. no two regions overlap;
  3. kernel/hal/storage.vani lists exactly the board file's names, so a
     region can't be added on one side only;
  4. the copies that cannot import the vani file agree with it: the PC
     card tools, stage0 (a separate program) and literal block numbers in
     asm -- each listed in COPIES below with the region it must fall in.

Usage: tools/storage_layout_check.py [config/<board>.conf]
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (file, regex with one group = the number, region it must equal/lie in, mode)
#   mode 'base'  -> number == region base
#   mode 'end'   -> number == region base + blocks
#   mode 'size'  -> number == region blocks
#   mode 'in'    -> every match lies inside the region
COPIES = {
    'rpi1': [
        ('flash_sd_card.sh', r'^BOOT_PART_START_SECTOR=(\d+)', 'FIRST_PARTITION', 'base'),
        ('test/kernel_slot_layout.py', r'^SLOT_STATE_BLOCK_A = (\d+)', 'KSLOT_STATE', 'base'),
        ('test/kernel_slot_layout.py', r'^SLOT_A_BASE_BLOCK = (\d+)', 'KSLOT_A', 'base'),
        ('test/kernel_slot_layout.py', r'^SLOT_B_BASE_BLOCK = (\d+)', 'KSLOT_B', 'base'),
        ('test/kernel_slot_layout.py', r'^SLOT_SIZE_BLOCKS = (\d+)', 'KSLOT_A', 'size'),
        ('test/stage0_ota_prep.py', r'^TABLE_BLOCK = (\d+)', 'STAGE0OTA_TABLE', 'base'),
        ('boot/stage0/stage0.vani', r'^const SLOT_STATE_BLOCK_A: u32 = (\d+);', 'KSLOT_STATE', 'base'),
        ('boot/stage0/stage0.vani', r'^const SLOT_A_BASE_BLOCK: u32 = (\d+);', 'KSLOT_A', 'base'),
        ('boot/stage0/stage0.vani', r'^const SLOT_B_BASE_BLOCK: u32 = (\d+);', 'KSLOT_B', 'base'),
        ('kernel/arch/armv6/context_switch.S', r'ldr r0, =(\d+)\s*/\* 2026-11-27', 'SENTINEL_DIAG', 'in'),
    ],
}


def board_of(conf):
    for line in open(conf):
        m = re.match(r'\s*BOARD\s*=\s*(\S+)', line)
        if m:
            return m.group(1)
    sys.exit(f'storage_layout_check: no BOARD= in {conf}')


def main():
    conf = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'config', 'rpi1.conf')
    board = board_of(conf)
    path = os.path.join(ROOT, 'kernel', 'board', board, 'storage_layout.vani')
    if not os.path.exists(path):
        sys.exit(f'storage_layout_check: {os.path.relpath(path, ROOT)} missing (every board defines its layout)')
    vals = {n: int(v, 0) for n, v in re.findall(r'^const (SDL_\w+): i64 = (0x[0-9a-fA-F]+|\d+);', open(path).read(), re.M)}
    errs = []
    if 'SDL_FIRST_PARTITION_BASE' not in vals:
        errs.append('SDL_FIRST_PARTITION_BASE not defined')
    part = vals.get('SDL_FIRST_PARTITION_BASE', 1 << 62)
    regions = {}
    for n in vals:
        m = re.fullmatch(r'SDL_(\w+)_BASE', n)
        if not m or n == 'SDL_FIRST_PARTITION_BASE':
            continue
        r = m.group(1)
        if f'SDL_{r}_BLOCKS' not in vals:
            errs.append(f'{r}: BASE without BLOCKS')
            continue
        regions[r] = (vals[n], vals[f'SDL_{r}_BLOCKS'])
    for n in vals:
        m = re.fullmatch(r'SDL_(\w+)_BLOCKS', n)
        if m and m.group(1) not in regions:
            errs.append(f'{m.group(1)}: BLOCKS without BASE')
    for r, (b, c) in regions.items():
        if c <= 0:
            errs.append(f'{r}: size {c}')
        if b < 1:
            errs.append(f'{r}: starts at block {b} (block 0 is the partition table)')
        if b + c > part:
            errs.append(f'{r}: [{b}, {b + c}) runs into the first partition at {part}')
    order = sorted(regions.items(), key=lambda kv: kv[1][0])
    for (r1, (b1, c1)), (r2, (b2, c2)) in zip(order, order[1:]):
        if b2 < b1 + c1:
            errs.append(f'OVERLAP: {r1} [{b1}, {b1 + c1}) and {r2} [{b2}, {b2 + c2})')
    # 3. the HAL contract lists exactly these names
    hal = os.path.join(ROOT, 'kernel', 'hal', 'storage.vani')
    contract = set(re.findall(r'^//\s*contract:\s*(SDL_\w+)', open(hal).read(), re.M)) if os.path.exists(hal) else set()
    for n in sorted(set(vals) - contract):
        errs.append(f'{n} defined in the board file but not in kernel/hal/storage.vani')
    for n in sorted(contract - set(vals)):
        errs.append(f'{n} in kernel/hal/storage.vani but this board ({board}) does not define it')
    # 4. copies outside vani
    regions['FIRST_PARTITION'] = (part, 0)
    for f, rx, r, mode in COPIES.get(board, []):
        fp = os.path.join(ROOT, f)
        found = [int(x) for x in re.findall(rx, open(fp).read(), re.M)] if os.path.exists(fp) else []
        if not found:
            errs.append(f'{f}: pattern for {r} not found (update COPIES in this tool)')
            continue
        b, c = regions[r]
        for x in found:
            ok = {'base': x == b, 'end': x == b + c, 'size': x == c, 'in': b <= x < b + c}[mode]
            if not ok:
                errs.append(f'{f}: {x} disagrees with {r} {mode} (board file: base {b}, blocks {c})')
    for e in errs:
        print('STORAGE LAYOUT:', e)
    used = sum(c for _, c in regions.values())
    print(f'storage_layout_check: board {board}, {len(regions) - 1} regions, {used} blocks below the first partition at {part}: '
          + ('OK' if not errs else f'{len(errs)} problem(s)'))
    sys.exit(1 if errs else 0)


if __name__ == '__main__':
    main()
