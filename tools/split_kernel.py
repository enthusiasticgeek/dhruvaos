#!/usr/bin/env python3
"""Move top-level items (fn / const / struct / extern / static) out of
kernel/kernel_main.vani into subsystem files, by name. A mechanical,
behaviour-preserving refactor: verify with tools/ir_equiv.py afterwards.

Each item travels with its leading comment/attribute lines (contiguous,
no blank line in between). Items are appended to the target file in their
original order; kernel_main.vani gets a `use "<target>";` line right after
`use "rt/runtime.vani";` (vani resolves names program-wide, so order of
`use` does not matter for name lookup).

Usage:
  python3 tools/split_kernel.py --list                 # item names with line numbers
  python3 tools/split_kernel.py MAP.txt [--dry-run]

MAP.txt lines:   <target path relative to kernel/>  <regex> [<regex> ...]
  e.g.           net/tcp.vani  ^tcp_  ^TCP_
The first matching rule wins. A header comment for a new target file can
be given with a line:   # header <target> <text...>
"""
import re
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KM = os.path.join(ROOT, 'kernel', 'kernel_main.vani')


def scan_items(lines):
    """-> list of (start, end_exclusive, kind, name). start includes the
    leading comment/attribute block."""
    items = []
    i = 0
    n = len(lines)
    while i < n:
        l = lines[i]
        head = None
        if l.startswith('fn ') or l.startswith('pure fn '):
            m = re.match(r'(?:pure )?fn ([A-Za-z_]\w*)', l)
            head = ('fn', m.group(1))
        elif l.startswith('const '):
            head = ('const', re.match(r'const ([A-Za-z_]\w*)', l).group(1))
        elif l.startswith('static '):
            head = ('static', re.match(r'static ([A-Za-z_]\w*)', l).group(1))
        elif l.startswith('struct '):
            head = ('struct', re.match(r'struct ([A-Za-z_]\w*)', l).group(1))
        elif l.startswith('extern "C" fn ') or l.startswith('pure extern "C" fn '):
            head = ('extern', re.search(r'fn ([A-Za-z_]\w*)', l).group(1))
        if head is None:
            i += 1
            continue
        # leading block: everything since the previous item ended (comments,
        # attributes, blank lines). vani attaches an attribute to the NEXT
        # item even across comments/blank lines, so a `#[stack_cost]` that
        # is separated from its extern by a comment must travel with it.
        s = i
        prev_end = items[-1][1] if items else 0
        while s > prev_end and (lines[s - 1].startswith('//') or lines[s - 1].startswith('#[')
                                or lines[s - 1].strip() == ''):
            s -= 1
        while s < i and lines[s].strip() == '':   # no leading blank lines
            s += 1
        # end of item
        if head[0] in ('fn', 'struct'):
            depth = 0
            seen = False
            j = i
            done = False
            while j < n and not done:
                k = 0
                t = lines[j]
                in_str = False
                while k < len(t):
                    c = t[k]
                    if in_str:
                        if c == '\\':
                            k += 1
                        elif c == '"':
                            in_str = False
                    else:
                        if c == '"':
                            in_str = True
                        elif t.startswith('//', k):
                            break
                        elif c == '{':
                            depth += 1
                            seen = True
                        elif c == '}':
                            depth -= 1
                            if seen and depth == 0:
                                done = True
                                break
                    k += 1
                j += 1
            e = j
        else:
            # ends at the first line whose code (trailing // comment
            # stripped) ends with ';' -- `const X: i64 = 5;  // note`
            j = i
            while j < n and not re.sub(r'\s*//.*$', '', lines[j]).rstrip().endswith(';'):
                j += 1
            e = j + 1
        items.append((s, e, head[0], head[1]))
        i = e
    return items


def main():
    global KM
    args = sys.argv[1:]
    if '--src' in args:
        # move items out of another kernel file (default kernel_main.vani);
        # the `use` lines still go into kernel_main.vani
        i = args.index('--src')
        src_path = os.path.join(ROOT, 'kernel', args[i + 1])
        del args[i:i + 2]
    else:
        src_path = KM
    lines = open(src_path).read().split('\n')
    items = scan_items(lines)
    if args and args[0] == '--list':
        for s, e, k, nme in items:
            print(f'{s + 1}\t{e - s}\t{k}\t{nme}')
        return 0
    dry = '--dry-run' in args
    rules = []
    headers = {}
    for raw in open(args[0]):
        raw = raw.strip()
        if not raw:
            continue
        if raw.startswith('# header '):
            _, _, tgt, txt = raw.split(' ', 3)
            headers[tgt] = txt
            continue
        if raw.startswith('#'):
            continue
        parts = raw.split()
        rules.append((parts[0], [re.compile(p) for p in parts[1:]]))
    moved = {}
    take = set()
    for idx, (s, e, k, nme) in enumerate(items):
        for tgt, pats in rules:
            if any(p.search(nme) for p in pats):
                moved.setdefault(tgt, []).append(idx)
                take.add(idx)
                break
    for tgt, idxs in moved.items():
        print(f'{tgt}: {len(idxs)} items, {sum(items[i][1] - items[i][0] for i in idxs)} lines')
    if dry:
        return 0
    for tgt, idxs in moved.items():
        path = os.path.join(ROOT, 'kernel', tgt)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = []
        if not os.path.exists(path):
            out.append(f'// kernel/{tgt} -- {headers.get(tgt, "split out of kernel_main.vani")}')
            out.append('// (moved verbatim 2026-12-01 by tools/split_kernel.py; see docs/ARCHITECTURE.md)')
            out.append('')
        for i in idxs:
            s, e, _, _ = items[i]
            out.extend(lines[s:e])
            out.append('')
        with open(path, 'a') as f:
            f.write('\n'.join(out) + '\n')
    keep = []
    dead = set()
    for i in take:
        s, e, _, _ = items[i]
        dead.update(range(s, e))
    keep = [l for j, l in enumerate(lines) if j not in dead]
    src = '\n'.join(keep)
    src = re.sub(r'\n{4,}', '\n\n\n', src)
    open(src_path, 'w').write(src)
    km = open(KM).read()
    anchor = re.search(r'^use "(?:rt|core)/runtime\.vani";[^\n]*\n', km, re.M)
    # board/driver/arch modules are pulled in by the config's
    # board/<BOARD>/modules.vani, never by kernel_main directly
    uses = ''.join(f'use "{t}";\n' for t in sorted(moved)
                   if f'use "{t}";' not in km and t.split('/')[0] not in ('board', 'drivers', 'arch'))
    km = km[:anchor.end()] + uses + km[anchor.end():]
    open(KM, 'w').write(km)
    return 0


if __name__ == '__main__':
    sys.exit(main())
