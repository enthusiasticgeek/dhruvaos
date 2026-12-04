#!/usr/bin/env python3
"""Build gate: a dhruva_scratch_slot(id, n) id belongs to ONE source file.

dhruva_scratch_slot hands every caller of the same id the same persistent
buffer, zeroed on each call -- two unrelated users of one id silently wipe
each other's data (2026-12-04: the anti-rollback minimum briefly shared id
64 with wifi/link.vani). Ids deliberately shared by one flow across files
are listed in SHARED with the reason.

Usage: python3 tools/scratch_slot_check.py   (exit 1 on a new cross-file share)
"""
import collections
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED = {
    13: "BLE response (bt/gatt.vani + bt/l2cap.vani, one request at a time)",
    43: "device-key derivation (services/update.vani devkey_ensure + app/shell.vani devkey)",
    44: "device-key derivation", 45: "device-key derivation", 46: "device-key derivation",
    47: "device-key derivation", 48: "device-key fingerprint", 49: "device-key OTP read",
}
users = collections.defaultdict(set)
for f in glob.glob(os.path.join(ROOT, 'kernel', '**', '*.vani'), recursive=True):
    if 'rpi4' in os.path.basename(f):
        continue
    for m in re.finditer(r'dhruva_scratch_slot\((\d+)\s*,', re.sub(r'//[^\n]*', '', open(f).read())):
        users[int(m.group(1))].add(os.path.relpath(f, ROOT))
bad = {k: v for k, v in users.items() if len(v) > 1 and k not in SHARED}
for k, v in sorted(bad.items()):
    print(f"scratch_slot_check: id {k} used by {len(v)} files: {', '.join(sorted(v))} -- pick a free id")
over = [k for k in users if k >= 96]
for k in over:
    print(f"scratch_slot_check: id {k} >= RT_SCRATCH_SLOTS (96)")
free = [i for i in range(1, 96) if i not in users]
print(f"scratch_slot_check: {len(users)} ids in use, {len(bad)} new cross-file shares, free: {free[:12]}")
sys.exit(1 if bad or over else 0)
