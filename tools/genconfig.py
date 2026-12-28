#!/usr/bin/env python3
"""Kernel config -> vani. Reads config/<board>.conf (key=value, # comments)
and writes kernel/config/config_gen.vani:

  - a `const CONFIG_<X>: i64` per CONFIG_ key (y=1, n=0, numbers as-is) --
    feature code tests these; LLVM folds a disabled branch away;
  - `use "../board/<BOARD>/modules.vani";` -- the board's driver, board and
    arch modules (porting = a new board/<name>/ directory + a .conf).

Usage: python3 tools/genconfig.py config/rpi1.conf [--print KEY]
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse(path):
    cfg = {}
    for raw in open(path):
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        k, v = (x.strip() for x in line.split('=', 1))
        cfg[k] = v
    return cfg


# Every kernel config key, its default, and what it needs. A key missing
# from the .conf takes its default; an unknown CONFIG_ key is an error (a
# typo must not silently leave a feature at its default).
KNOWN = {
    'CONFIG_NET': 'y',       # IPv4 stack
    'CONFIG_TLS': 'y',       # TLS 1.3 (tlsd, `kernelupload net`)
    'CONFIG_SSH': 'y',       # SSH server
    'CONFIG_WIFI': 'y',      # WiFi client
    'CONFIG_BLE': 'y',       # Bluetooth LE host
    'CONFIG_UI': 'y',        # framebuffer desktop + HID input
    'CONFIG_DHARAFS': 'y',   # filesystem
    'CONFIG_TICK_HZ': '1000',
    'CONFIG_TICKLESS': 'y',
    'CONFIG_CPU_LITTLE_ENDIAN': 'y',   # CPU data byte order (arch fact; n = big-endian)
    'CONFIG_DCACHE': 'y',    # data cache for the board's cacheable RAM (hal/memory.vani)
    'CONFIG_MEDIA_CRYPTO_DEFAULT': 'y',   # DharaFS media encryption on by default once a device key exists
    'CONFIG_FW_DEFAULT_DENY': 'y',        # inbound firewall: deny unless established/listening/allowed
    'CONFIG_CONSOLE_LOGIN': 'n',          # UART console starts logged out (login required)
    'CONFIG_CONSOLE_IDLE_S': '600',       # console login: idle seconds before an automatic logout
    'CONFIG_MEM_PROTECT': 'y',
    'CONFIG_MAX_TASKS': '16',             # task slots (power of two, 8..128; scheduler/credential/profile tables)
    'CONFIG_HEAP_MB': '1',                # kernel heap, MB (1..256); placed at the board's MEM_HEAP_BASE
    'CONFIG_TICK_START': '0',             # TEST builds only: the scheduler tick counter's value at boot (e.g. 2^31-30000, 2^32-30000: wrap tests)
    'CONFIG_TASK_PAGETABLES': 'y',        # per-task page tables + ASIDs (arch/armv6/pagetables.vani); `pagetables off` at run time
    'CONFIG_ARENA_NET_KB': '128',         # subsystem arenas (core/arena.vani): budgets reserved from the heap at boot
    'CONFIG_ARENA_USB_KB': '32',
    'CONFIG_ARENA_BLE_KB': '32',
    'CONFIG_ARENA_FS_KB': '32',
    'CONFIG_ARENA_APP_KB': '32',
    'CONFIG_TEST_CMDS': 'y',              # test/demo shell commands + fault injection; n = product build (config/rpi1-product.conf)
    'CONFIG_SSHD_AUTOSTART': 'y',         # start sshd at boot when an authorized key exists            # page tables/exception stacks/credentials not user-writable
}
REQUIRES = {
    'CONFIG_TLS': ['CONFIG_NET'],
    'CONFIG_SSH': ['CONFIG_NET'],
    'CONFIG_WIFI': ['CONFIG_NET'],
}
# Not switchable yet: the kernel update path (kernelupload), the persistent
# config and the crash log are built on these.
MANDATORY = ['CONFIG_NET', 'CONFIG_DHARAFS']


def main():
    cfg = parse(sys.argv[1])
    if '--print' in sys.argv:
        k = sys.argv[sys.argv.index('--print') + 1]
        print(cfg.get(k, KNOWN.get(k, '')))
        return 0
    for k in ('BOARD', 'ARCH', 'CPU', 'TRIPLE'):
        if k not in cfg:
            sys.exit(f'genconfig: {sys.argv[1]} is missing {k}')
    board_mod = os.path.join(ROOT, 'kernel', 'board', cfg['BOARD'], 'modules.vani')
    if not os.path.exists(board_mod):
        sys.exit(f'genconfig: no {board_mod}')
    for k in cfg:
        if k.startswith('CONFIG_') and k not in KNOWN:
            sys.exit(f'genconfig: {k}: unknown config key (known: {", ".join(KNOWN)})')
    for k, v in KNOWN.items():
        cfg.setdefault(k, v)
    for k in MANDATORY:
        if cfg[k] != 'y':
            sys.exit(f'genconfig: {k}=n is not supported yet (the kernel update path and persistent config need it)')
    for k, deps in REQUIRES.items():
        for d in deps:
            if cfg[k] == 'y' and cfg[d] != 'y':
                sys.exit(f'genconfig: {k}=y needs {d}=y')
    mt = int(cfg['CONFIG_MAX_TASKS'], 0)
    if mt < 8 or mt > 128 or (mt & (mt - 1)):
        sys.exit(f'genconfig: CONFIG_MAX_TASKS={mt}: must be a power of two, 8..128 (task indices are masked, not branched, in the scheduler; 255 marks a free mutex)')
    hmb = int(cfg['CONFIG_HEAP_MB'], 0)
    if hmb < 1 or hmb > 256:
        sys.exit(f'genconfig: CONFIG_HEAP_MB={hmb}: must be 1..256 (MB; the board map must hold it: checked at boot)')
    arenas = {k: int(cfg[k], 0) for k in cfg if k.startswith('CONFIG_ARENA_')}
    if any(v < 0 or v > 65536 for v in arenas.values()):
        sys.exit(f'genconfig: CONFIG_ARENA_*_KB must be 0..65536: {arenas}')
    if sum(arenas.values()) * 2 > hmb * 1024:
        sys.exit(f'genconfig: arenas total {sum(arenas.values())} KB: must leave at least half of CONFIG_HEAP_MB={hmb} for the boot heap')
    if cfg['CONFIG_NET'] == 'y' and arenas.get('CONFIG_ARENA_NET_KB', 0) < 64:
        sys.exit('genconfig: CONFIG_NET=y needs CONFIG_ARENA_NET_KB >= 64 (endpoint queues)')
    hz = int(cfg['CONFIG_TICK_HZ'], 0)
    if hz < 100 or hz > 1000 or 1000000 % hz:
        sys.exit(f'genconfig: CONFIG_TICK_HZ={hz}: must be 100..1000 and divide 1000000 (whole-microsecond ticks)')
    out = ['// GENERATED by tools/genconfig.py from ' + os.path.relpath(sys.argv[1], ROOT) + ' -- do not edit.',
           f'// board {cfg["BOARD"]}, arch {cfg["ARCH"]}, cpu {cfg["CPU"]}', '']
    for k, v in cfg.items():
        if not k.startswith('CONFIG_'):
            continue
        val = 1 if v == 'y' else 0 if v == 'n' else int(v, 0) if re.fullmatch(r'0x[0-9a-fA-F]+|\d+', v) else None
        if val is None:
            sys.exit(f'genconfig: {k}={v}: expected y, n or a number')
        out.append(f'const {k}: i64 = {val};')
    # 2026-12-04: anti-rollback security version (one source: kernel/SECURITY_VERSION)
    svn = int(open(os.path.join(ROOT, 'kernel', 'SECURITY_VERSION')).read().strip())
    out.append(f'const KERNEL_SECURITY_VERSION: i64 = {svn};')
    out += ['', f'use "../board/{cfg["BOARD"]}/modules.vani";', '']
    # 2026-12-05: sizing constants as plain literals, in their own file that
    # kernel_main includes FIRST (vani array lengths must name an earlier,
    # literal-valued const)
    n = mt
    sizes = ['// GENERATED by tools/genconfig.py -- do not edit. Literal sizing consts.',
             f'const TASK_SLOTS: i64 = {n};',
             f'const TASK_TABLE_BYTES: i64 = {n * 4};          // a u32 per task',
             f'const TASK_SET_WORDS: i64 = {(n + 31) // 32};          // a bit per task',
             f'const TASK_SLOTS_X8_BYTES: i64 = {n * 8};',
             f'const TASK_SLOTS_X32_BYTES: i64 = {n * 32};',
             f'const TASK_SLOTS_PLUS1_X32_BYTES: i64 = {(n + 1) * 32};',
             f'const TASK_GPIO_RES_BYTES: i64 = {n * 132 * 4};',
             f'const MUTEX_WAITER_BYTES: i64 = {4 * ((n + 31) // 32) * 4};      // 4 mutexes x a bit per task',
             f'const RQ_MAP_BYTES: i64 = {32 * ((n + 31) // 32) * 4};      // 32 priority levels x a bit per task (core/sched_rq.vani)',
             f'const TASK_SET_BYTES: i64 = {((n + 31) // 32) * 4};          // a bit per task, in bytes',
             f'const PMEM_TAB_BYTES: i64 = {n * 288};          // core/pmem.vani: 288 bytes per task',
             f'const CON_LINE_TAB_BYTES: i64 = {(n + 1) * 256};          // core/console.vani: a 256-byte line buffer per task + one shared',
             f'const CON_Q_TAB_BYTES: i64 = {(n + 1) * 8};          // core/console.vani: quiet-console line state per task + one shared',
             f'const HEAP_BYTES: i64 = {hmb << 20};          // CONFIG_HEAP_MB',
             f'const HEAP_BYTES_U: u32 = {hmb << 20};',
             f'const HEAP_SECTIONS: u32 = {hmb};            // 1 MB units (page-table split pool size)',
             '']
    sdst = os.path.join(ROOT, 'kernel', 'config', 'config_sizes.vani')
    os.makedirs(os.path.dirname(sdst), exist_ok=True)   # generated-only directory: absent in a fresh clone
    stext = '\n'.join(sizes)
    if not os.path.exists(sdst) or open(sdst).read() != stext:
        open(sdst, 'w').write(stext)
    dst = os.path.join(ROOT, 'kernel', 'config', 'config_gen.vani')
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    text = '\n'.join(out)
    if not os.path.exists(dst) or open(dst).read() != text:
        open(dst, 'w').write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
