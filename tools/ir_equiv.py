#!/usr/bin/env python3
"""Behaviour-preservation check for mechanical refactors (moving vani code
between files): compare two LLVM IR modules function by function,
order-insensitively.

Every `define` body must be identical (same set of function names, same
bodies), and the set of global definitions must match. String constants
are numbered by emission order (`@.print_str.123`), so each reference is
replaced by the constant's own contents before comparing -- moving a
function then changes nothing.

Usage: python3 tools/ir_equiv.py before.ll after.ll
Exit 0 = equivalent; 1 = differences (listed).
"""
import re
import sys

GLOBAL_DEF = re.compile(r'^(@[\w.$]+) = (.*)$')


def load(path):
    text = open(path).read()
    lines = text.split('\n')
    consts = {}      # numbered string constant name -> its definition text
    globals_ = {}    # other global name -> definition
    funcs = {}
    i = 0
    while i < len(lines):
        l = lines[i]
        m = GLOBAL_DEF.match(l)
        if m:
            name, rhs = m.group(1), m.group(2)
            if re.search(r'\.\d+$', name) or re.match(r'@\.(print_str|str)', name):
                consts[name] = rhs
            else:
                globals_[name] = rhs
            i += 1
            continue
        if l.startswith('define '):
            fm = re.search(r'@([\w.$]+)\(', l)
            body = [l]
            i += 1
            while i < len(lines) and lines[i] != '}':
                body.append(lines[i])
                i += 1
            funcs[fm.group(1)] = body
        i += 1
    return consts, globals_, funcs


GEN = re.compile(r'(__intent_[A-Za-z_]+?)_(\d+)')


def normalise(body, consts):
    """String constants -> their contents; compiler-generated names that
    carry a module-global counter (`__intent_ret_176317`) -> renumbered by
    first appearance within the function, so emission order is irrelevant
    but any real difference still shows."""
    pat = re.compile(r'@[\w.$]+')
    seen = {}

    def sub(m):
        n = m.group(0)
        return '@<' + consts[n] + '>' if n in consts else n

    def gen(m):
        key = m.group(0)
        if key not in seen:
            seen[key] = f'{m.group(1)}_#{len(seen)}'
        return seen[key]
    mseen = {}

    def meta(m):
        # metadata node ids (`!llvm.loop !819`) are numbered module-wide too
        key = m.group(0)
        if key not in mseen:
            mseen[key] = f'!#{len(mseen)}'
        return mseen[key]
    meta_ref = re.compile(r'!\d+')
    return [meta_ref.sub(meta, GEN.sub(gen, pat.sub(sub, l))) for l in body]


def main():
    a_c, a_g, a_f = load(sys.argv[1])
    b_c, b_g, b_f = load(sys.argv[2])
    bad = 0
    for n in sorted(set(a_f) | set(b_f)):
        if n not in b_f:
            print('only in before:', n); bad += 1
        elif n not in a_f:
            print('only in after:', n); bad += 1
        elif normalise(a_f[n], a_c) != normalise(b_f[n], b_c):
            print('body differs:', n); bad += 1
    for n in sorted(set(a_g) | set(b_g)):
        if a_g.get(n) != b_g.get(n):
            print('global differs:', n); bad += 1
    ac = sorted(normalise(['x' + v for v in a_c.values()], {}))
    bc = sorted(normalise(['x' + v for v in b_c.values()], {}))
    if ac != bc:
        print('string-constant set differs'); bad += 1
    print(f'{len(a_f)} functions compared: ' + ('EQUIVALENT' if bad == 0 else f'{bad} difference(s)'))
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
