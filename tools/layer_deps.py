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
            if d and layer_of(d) in SPECIFIC:
                uses[lay][n] += 1
                where[(lay, n)].add(os.path.relpath(f, K))
    total = 0
    for lay in PORTABLE:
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
    print(f'total portable->hardware references: {total}')
    if '--check' in args and total:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
