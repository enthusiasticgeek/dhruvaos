#!/usr/bin/env python3
"""(Re)generate the `// contract:` list of a HAL contract file from what the
portable layers actually use of a driver directory. Refuses chip-named
entries (the generic name must exist first).

Usage: python3 tools/gen_hal_contract.py <hal file> <drivers subdir> <forbidden-prefix,...>
  e.g. tools/gen_hal_contract.py kernel/hal/usb.vani drivers/usb dwc2
       python3 tools/gen_hal_contract.py <hal file> --add name [name ...]
  (--add appends `// contract:` lines, with the real signature, for the
  named functions/consts that the file does not list yet)
The file's leading comment block (everything before the first
`// contract:` line) is kept.
"""
import glob, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layer_deps as L

R = L.K + '/'
files = [f for f in glob.glob(R + '**/*.vani', recursive=True) if 'rpi4' not in os.path.basename(f)]
defs, sig = {}, {}
for f in files:
    for m in re.finditer(r'^(?:pure )?(fn|const|static|extern "C" fn) ([A-Za-z_]\w*)([^\n{]*)', open(f).read(), re.M):
        kind = 'fn' if m.group(1).endswith('fn') else m.group(1)
        defs.setdefault(m.group(2), f)
        sig.setdefault(m.group(2), (kind, m.group(3).strip().rstrip(';').strip()))
if sys.argv[2] == '--add':
    hal = sys.argv[1]
    text = open(hal).read()
    have = set(re.findall(r'^//\s*contract:\s*([A-Za-z_]\w*)', text, re.M))
    add = []
    for n in sys.argv[3:]:
        if n in have:
            continue
        if n not in sig:
            sys.exit(f'{n}: not defined anywhere')
        k, rest = sig[n]
        add.append(f'// contract: {n}{rest if k == "fn" else " (const)"}')
    open(hal, 'w').write(text.rstrip('\n') + '\n' + '\n'.join(add) + ('\n' if add else ''))
    print(f'{hal}: +{len(add)}')
    sys.exit(0)
hal, sub, bad = sys.argv[1], sys.argv[2], sys.argv[3].split(',')
used = set()
for f in files:
    if L.layer_of(f) not in L.PORTABLE:
        continue
    for m in re.finditer(r'\b([A-Za-z_]\w*)\b', L.strip(open(f).read())):
        d = defs.get(m.group(1))
        if d and ('/' + sub + '/') in d:
            used.add(m.group(1))
chip = [n for n in used if any(n.lower().startswith(b.lower()) for b in bad)]
if chip:
    sys.exit('chip-named references remain in portable code: ' + ', '.join(sorted(chip)))
text = open(hal).read() if os.path.exists(hal) else ''
head = text.split('// contract:')[0].rstrip('\n').rstrip('/').rstrip()
out = [head, '//'] if head else []
for n in sorted(used):
    k, rest = sig[n]
    out.append(f'// contract: {n}{rest if k == "fn" else " (const)"}')
open(hal, 'w').write('\n'.join(out) + '\n')
print(f'{hal}: {len(used)} contract names')
