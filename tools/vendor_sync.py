#!/usr/bin/env python3
"""Keep vendor/<name>/ identical to the published kosh package it came from.

Each vendored package is a copy of ~/source/vani-<name> (the repo the
registry publishes from): its src/*.vani and top-level files (vani.toml,
README, LICENSE, NOTICE, generators). The ONE mechanical difference: a
package's own nested dependency copies (`use "../vendor/<dep>/src/...`)
point at DhruvaOS's sibling vendor/<dep>/ instead (`use "../../<dep>/src/...`),
so each dependency exists once here. Fixes go into the package repo first
(test, publish), then this tool copies them back -- never edit vendor/
directly.

  python3 tools/vendor_sync.py --check     # report drift, exit 1 if any
  python3 tools/vendor_sync.py             # rewrite vendor/ from the repos
  python3 tools/vendor_sync.py ssh tls13   # only these packages
Env VANI_PKG_ROOT overrides ~/source.
"""
import os
import re
import shutil
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(REPO, "vendor")
PKG_ROOT = os.environ.get("VANI_PKG_ROOT", os.path.expanduser("~/source"))
SKIP = {".git", ".github", "test", "tests", "vendor", "target", "docs", "tutorials", ".gitignore"}
USE_RE = re.compile(r'(^\s*use\s+")\.\./vendor/([a-z0-9_]+)/src/', re.M)


def repo_of(name):
    return os.path.join(PKG_ROOT, "vani-" + name.replace("_", "-"))


def wanted(name):
    """{relative path: bytes} the vendored copy must contain."""
    root = repo_of(name)
    out = {}
    for entry in sorted(os.listdir(root)):
        if entry in SKIP or entry.startswith("."):
            continue
        p = os.path.join(root, entry)
        if os.path.isfile(p):
            out[entry] = open(p, "rb").read()
    src = os.path.join(root, "src")
    for f in sorted(os.listdir(src)):
        if f.endswith(".vani"):
            text = open(os.path.join(src, f)).read()
            out["src/" + f] = USE_RE.sub(r'\1../../\2/src/', text).encode()
    return out


def present(name):
    root = os.path.join(VENDOR, name)
    out = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != "__pycache__"]
        for f in fns:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, root)] = open(p, "rb").read()
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    check = "--check" in sys.argv
    names = args or sorted(d for d in os.listdir(VENDOR) if os.path.isdir(os.path.join(VENDOR, d)))
    drift = 0
    for name in names:
        if not os.path.isdir(repo_of(name)):
            print(f"{name}: no package repo at {repo_of(name)}")
            drift += 1
            continue
        want, have = wanted(name), present(name)
        diffs = sorted(k for k in set(want) | set(have) if want.get(k) != have.get(k))
        if not diffs:
            print(f"{name}: in sync")
            continue
        drift += 1
        print(f"{name}: {len(diffs)} file(s) differ: {', '.join(diffs)}")
        if check:
            continue
        root = os.path.join(VENDOR, name)
        for k in diffs:
            p = os.path.join(root, k)
            if k in want:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(want[k])
            else:
                os.remove(p)
        for dp, dns, fns in os.walk(root, topdown=False):   # drop emptied dirs
            if dp != root and not os.listdir(dp):
                os.rmdir(dp)
        print(f"{name}: synced")
    if check and drift:
        print(f"{drift} package(s) out of sync with their repos")
    return 1 if (check and drift) else 0


if __name__ == "__main__":
    sys.exit(main())
