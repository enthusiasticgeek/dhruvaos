#!/usr/bin/env python3
"""Layer-dependency report for the DhruvaOS kernel (docs/ARCHITECTURE.md).

Indexes every top-level fn/const in kernel/**/*.vani by the layer of the
file that defines it, then finds, for each portable layer (net, wifi, bt,
fs, core, services, app, crypto), the references it makes to names
defined in a board-specific layer (drivers, board, arch). Each such
reference is a place where portable code still knows the hardware -- the
work list for the HAL contracts (kernel/hal/).

Usage: python3 tools/layer_deps.py [--detail LAYER] [--max N]
  --check   exit 1 if any portable layer references drivers/board/arch
            directly (for use as a build gate once the count reaches 0)
"""
import collections
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
K = os.path.join(ROOT, 'kernel')
PORTABLE = ['net', 'wifi', 'bt', 'fs', 'core', 'services', 'app', 'crypto']
SPECIFIC = ['drivers', 'board', 'arch']


def layer_of(path):
    rel = os.path.relpath(path, K)
    top = rel.split(os.sep)[0]
    if top.endswith('.vani'):
        return 'top'     # kernel_main.vani (boot sequence), kernel_main_rpi4.vani
    return top


def strip(src):
    src = re.sub(r'//[^\n]*', '', src)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', src)


def main():
    args = sys.argv[1:]
    files = [f for f in glob.glob(os.path.join(K, '**', '*.vani'), recursive=True) if 'rpi4' not in os.path.basename(f)]
    defined = {}
    for f in files:
        for m in re.finditer(r'^(?:pure )?(?:fn|const|static|extern "C" fn) ([A-Za-z_]\w*)', open(f).read(), re.M):
            defined.setdefault(m.group(1), f)
    # HAL contract names (kernel/hal/*.vani `// contract: name(...)` lines)
    # are the sanctioned interface: boards implement them, portable code
    # may call them.
    contracts = set()
    sigs = {}
    for f in files:
        for m in re.finditer(r'^(?:pure )?(?:fn|const|static|extern "C" fn) ([A-Za-z_]\w*)([^\n{]*)', open(f).read(), re.M):
            sigs.setdefault(m.group(1), (f, m.group(2).strip().rstrip(';').strip()))
    bad_contract = []
    norm = lambda t: re.sub(r'\s+', '', t)
    for f in sorted(glob.glob(os.path.join(K, 'hal', '*.vani'))):
        for m in re.finditer(r'^//\s*contract:\s*([A-Za-z_]\w*)(.*)$', open(f).read(), re.M):
            n, rest = m.group(1), m.group(2).strip()
            contracts.add(n)
            where_def = sigs.get(n)
            hal = os.path.relpath(f, K)
            if not where_def or layer_of(where_def[0]) not in SPECIFIC:
                bad_contract.append(f'{hal}: {n} has no implementation in drivers/board/arch')
            elif rest.startswith('(') and rest != '(const)' and '...' not in rest and norm(rest) != norm(where_def[1]):
                bad_contract.append(f'{hal}: {n}{rest}  !=  {os.path.relpath(where_def[0], K)}: {n}{where_def[1]}')
    for b in bad_contract:
        print('CONTRACT MISMATCH', b)
    uses = collections.defaultdict(collections.Counter)     # (layer) -> Counter(name)
    where = collections.defaultdict(set)
    for f in files:
        lay = layer_of(f)
        if lay not in PORTABLE:
            continue
        src = strip(open(f).read())
        for m in re.finditer(r'\b([A-Za-z_]\w*)\b', src):
            n = m.group(1)
            d = defined.get(n)
            if d and layer_of(d) in SPECIFIC and n not in contracts:
                uses[lay][n] += 1
                where[(lay, n)].add(os.path.relpath(f, K))
    # raw peripheral addresses (BCM283x ARM-side 0x20xxxxxx / bus-side
    # 0x7Exxxxxx / BCM2711 0xFExxxxxx) are hardware knowledge too, even
    # without a named reference
    raw = collections.defaultdict(collections.Counter)
    for f in files:
        lay = layer_of(f)
        if lay not in PORTABLE:
            continue
        for m in re.finditer(r'\b0x(20[0-9A-Fa-f]{6}|7[Ee][0-9A-Fa-f]{6}|[Ff][Ee][0-9A-Fa-f]{6})\b', strip(open(f).read())):
            raw[lay][os.path.relpath(f, K)] += 1
    # an `extern "C" fn` declared in a portable layer binds that layer
    # straight to an asm symbol: declarations of arch/board asm belong in
    # arch/<arch>/ or board/<board>/ (and the names in a hal/ contract)
    for f in files:
        lay = layer_of(f)
        if lay not in PORTABLE:
            continue
        for m in re.finditer(r'^(?:pure )?extern "C" fn ([A-Za-z_]\w*)', open(f).read(), re.M):
            bad_contract.append(f'{os.path.relpath(f, K)}: extern "C" fn {m.group(1)} declared in a portable layer (move it to arch/ or board/)')
            print('LAYER VIOLATION', bad_contract[-1])
    total = 0
    for lay in PORTABLE:
        if raw[lay]:
            uses[lay]['<raw peripheral address>'] += sum(raw[lay].values())
            defined.setdefault('<raw peripheral address>', os.path.join(K, 'board', 'raw', 'x'))
            where[(lay, '<raw peripheral address>')].update(raw[lay])
        c = uses[lay]
        total += sum(c.values())
        by = collections.Counter()
        for n, k in c.items():
            by[os.path.relpath(defined[n], K).split(os.sep)[0] + '/' + os.path.relpath(defined[n], K).split(os.sep)[1]] += k
        print(f'{lay:9s} {sum(c.values()):5d} refs to {len(c):4d} hw names   ' + ', '.join(f'{k}:{v}' for k, v in by.most_common(6)))
    if '--detail' in args:
        lay = args[args.index('--detail') + 1]
        mx = int(args[args.index('--max') + 1]) if '--max' in args else 40
        for n, k in uses[lay].most_common(mx):
            print(f'  {k:4d} {n:44s} <- {os.path.relpath(defined[n], K)}   used in {", ".join(sorted(where[(lay, n)]))[:80]}')
    print(f'total portable->hardware references: {total}  ({len(contracts)} HAL contract names allowed)')
    if '--check' in args and (total or bad_contract):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
