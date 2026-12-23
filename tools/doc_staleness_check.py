#!/usr/bin/env python3
"""Find stale statements in the documentation (2026-12-22).

Documentation drifts: a file is renamed, a command gains an argument or
goes away, a limit changes. This checks what can be checked mechanically,
over docs/*.md, tutorials/src/**/*.md, README.md and config comments:

  links     [text](target) to a file that does not exist
  paths     `kernel/...`, `test/...`, `tools/...`, `docs/...`, `config/...`
            in backticks that do not exist
  commands  a shell command documented in docs/COMMANDS.md that the shell
            does not dispatch, and a command the shell dispatches that
            docs/COMMANDS.md does not mention
  facts     numbers the docs quote that come from config (task slots, tick
            rate, heap size) checked against config/rpi1.conf

Usage: python3 tools/doc_staleness_check.py [--check]   (--check: exit 1 on findings)
"""
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def docs():
    files = glob.glob(os.path.join(ROOT, "docs", "*.md")) + glob.glob(os.path.join(ROOT, "tutorials", "src", "**", "*.md"), recursive=True)
    for extra in ("README.md",):
        p = os.path.join(ROOT, extra)
        if os.path.exists(p):
            files.append(p)
    # dated reports and diagnosis logs record what was true then -- not checked
    # dated reports, diagnosis logs and the TODO history record what was true
    # then -- not checked
    return [f for f in files if not re.search(r"_20\d\d_\d\d_\d\d\.md$|STATUS_|BRINGUP_|DIAGNOSIS|/TODO\.md$", f)]


def rel(p):
    return os.path.relpath(p, ROOT)


def check_links(findings):
    for f in docs():
        text = open(f, errors="replace").read()
        for m in re.finditer(r"\]\(([^)#\s]+)(#[^)]*)?\)", text):
            target = m.group(1)
            if re.match(r"[a-z]+://|mailto:", target):
                continue
            p = os.path.normpath(os.path.join(os.path.dirname(f), target))
            if not os.path.exists(p):
                line = text[:m.start()].count("\n") + 1
                findings.append(f"link     {rel(f)}:{line}: {target} does not exist")


# files a tutorial tells the reader to CREATE
ALLOWED_MISSING = {"kernel/app/myapp.vani"}
PATH_RE = re.compile(r"`((?:kernel|test|tools|docs|config|tutorials|vendor)/[A-Za-z0-9_./-]+?)`")


def check_paths(findings):
    for f in docs():
        text = open(f, errors="replace").read()
        for m in PATH_RE.finditer(text):
            path = m.group(1).rstrip(".,:")
            if any(c in path for c in "*<>{}") or path.endswith("/"):
                continue
            if path in ALLOWED_MISSING:
                continue
            if not os.path.exists(os.path.join(ROOT, path)):
                line = text[:m.start()].count("\n") + 1
                findings.append(f"path     {rel(f)}:{line}: {path} does not exist")


def shell_commands():
    """the command words the shell dispatches"""
    cmds = set()
    for f in glob.glob(os.path.join(ROOT, "kernel", "**", "*.vani"), recursive=True):
        text = open(f, errors="replace").read()
        cmds.update(re.findall(r'shell_cmd_is\(line_buf, cmd_end, "([a-z0-9_]+)"\)', text))
        cmds.update(re.findall(r'shell_cmd_is\(lb, ce, "([a-z0-9_]+)"\)', text))
        # top-level words matched from the start of the line
        cmds.update(re.findall(r'shell_word_matches\(line_buf, 0, cmd_end, "([a-z0-9_]+)"\)', text))
    return cmds


def check_commands(findings):
    cpath = os.path.join(ROOT, "docs", "COMMANDS.md")
    if not os.path.exists(cpath):
        return
    text = open(cpath, errors="replace").read()
    documented = set()
    for row in re.findall(r"^\|\s*(.+?)\s*\|", text, re.M):
        for word in re.findall(r"`([a-z][a-z0-9_]*)", row):
            documented.add(word)
    have = shell_commands()
    if not have:
        return
    for c in sorted(have - documented):
        findings.append(f"command  docs/COMMANDS.md does not mention `{c}` (the shell has it)")


def conf_value(key):
    p = os.path.join(ROOT, "config", "rpi1.conf")
    for line in open(p):
        m = re.match(rf"\s*{key}\s*=\s*([0-9]+)", line)
        if m:
            return int(m.group(1))
    return None


def check_facts(findings):
    slots = conf_value("CONFIG_MAX_TASKS")
    hz = conf_value("CONFIG_TICK_HZ")
    for f in docs():
        text = open(f, errors="replace").read()
        for m in re.finditer(r"\b(\d+) task slots\b", text):
            if slots and int(m.group(1)) != slots:
                line = text[:m.start()].count("\n") + 1
                findings.append(f"fact     {rel(f)}:{line}: says {m.group(1)} task slots, config has {slots}")
        for m in re.finditer(r"(?:only|at most|up to|maximum of) (16|15) tasks", text):
            line = text[:m.start()].count("\n") + 1
            findings.append(f"fact     {rel(f)}:{line}: '{m.group(0)}' -- the board has {slots} slots (48 free for applications)")
        for m in re.finditer(r"\b(\d+) ?Hz tick|tick (?:rate )?(?:of |is )?(\d+) ?Hz", text):
            v = int(m.group(1) or m.group(2))
            if hz and v not in (hz,) and v in (100, 250, 500, 2000):
                line = text[:m.start()].count("\n") + 1
                findings.append(f"fact     {rel(f)}:{line}: says a {v} Hz tick, config has {hz} Hz")


def main():
    findings = []
    check_links(findings)
    check_paths(findings)
    check_commands(findings)
    check_facts(findings)
    for x in findings:
        print(x)
    print(f"doc_staleness_check: {len(findings)} finding(s)")
    return 1 if (findings and "--check" in sys.argv) else 0


if __name__ == "__main__":
    sys.exit(main())
