#!/usr/bin/env python3
"""Worst-case cycle costs for the kernel's assembly primitives (2026-12-23).

vanic's WCET estimator costs vani code itself. An `extern "C" fn` (an
assembly primitive) has no body it can see: it used to cost 0 cycles plus
the call, so 14 kernel budgets (irq_dispatch, timer_tick_dispatch, both
scheduler pickers, hrtimer_irq, ...) were "proven" with free primitives.
Now an extern without a declared cost makes a budget UNBOUNDED, and this
tool declares the costs: `#[wcet(cycles=N)]` on each extern, computed
from the assembly that implements it.

The cost of a label is the LONGEST path from it to its return:
  ALU 1, multiply 3, load/store 5, push/pop/ldm/stm 5 + 2 per register,
  mrs/msr/cps 4, cp15 mcr/mrc 20 (barriers / cache maintenance 100),
  wfi 10 (the WAIT is blocking time, excluded from WCET like a sleep),
  conditional branches take the worse side, `bl X` adds X (an assembly
  label, or a vani function costed by vanic's own estimator), `swi #0`
  adds the real dispatch: swi_entry up to the r7 compare chain, the
  compares up to that syscall number, its swi_do_* handler and the return.
A backward branch is a loop: its cost depends on the input, so there is
NO bound -- the extern stays undeclared, and any budget that calls it is
UNBOUNDED (the truth). Indirect branches, likewise.

Context switches and time spent blocked (a held mutex, sleep, wfi) are not
execution time of the caller: the priority-ceiling analysis and the
scheduler's own budgets cover them.

  python3 tools/asm_wcet.py          # report
  python3 tools/asm_wcet.py --write  # (re)write the #[wcet] lines
  python3 tools/asm_wcet.py --check  # build gate: declared == computed
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASM = ["kernel/arch/armv6/context_switch.S", "kernel/arch/armv6/fiq_entry.S", "kernel/arch/armv6/irq_entry.S",
       "kernel/arch/armv6/mmu_init.S", "kernel/arch/armv6/rt_prim.S", "kernel/arch/armv6/swi_entry.S",
       "kernel/board/rpi1/boot.S", "kernel/board/rpi1/vectors.S", "kernel/drivers/sd/bcm2835_sdhost_fifo.S"]
DECL = ["kernel/arch/armv6/kernel_asm.vani", "kernel/hal/sched_prims.vani", "kernel/board/rpi1/board.vani",
        "kernel/drivers/uart/uart_txq.vani", "kernel/drivers/sd/bcm2835_sdhost.vani"]
TAG = "// asm_wcet:"
# Paths that never run in the analysed (production, post-boot) mode, each
# with its reason -- costed 0. Keep this list short and every entry true.
EXCLUDED = {
    "sched_diag_puts": "prints only on a corrupted resume frame (resume_mode_bad), then halts the task",
    "sched_diag_putc": "only via sched_diag_puts",
    "sched_diag_put_hex32": "only in the same corrupted-resume-frame report as sched_diag_puts",
    "sched_sleep_diag": "DEBUG log category only, at most 8 times per boot",
    "sdhost_diag_putc": "SD bring-up diagnostics only (test_dump16)",
}
# Branch targets that are infeasible in a correct kernel: the handlers of
# corrupted state (they report and halt the task). A branch to one is not
# a path the WCET covers; each with its reason.
INFEASIBLE = {
    "resume_mode_bad": "a task frame about to resume in a privileged mode outside swi_entry.S (corruption report)",
    "swi_return_bad_mode": "a SWI about to return a task into a privileged mode (corruption report)",
    "swi_from_privileged": "a SWI issued from a privileged mode after multitasking started (bug report, halts)",
    "resume_pc_sentinel_bad": "a task about to resume at a pc outside the kernel image (corruption report, SD crash record)",
}
# Declared by measurement, not by this tool's static path (the static
# analysis cannot bound them yet -- see docs/HARD_REALTIME_PLAN.md
# "console in polled mode"): {extern: (cycles, reason)}. 700 cycles/us.
MEASURED = {
    "uart_txq_swi_push": (2100, "interrupt-mode console: one byte into the TX queue; measured masked "
                          "worst 0.33 us/byte (`latency show`: 32 us / 97 bytes), x3 margin + SWI round trip"),
    "uart_txq_swi_puts": (60000, "interrupt-mode console, at most 256 bytes per call (uart_txq_puts_impl's "
                          "bound): 256 x 0.33 us measured masked worst = 85 us = 59.1k cycles"),
}
ALU = {"mov", "mvn", "add", "adc", "sub", "sbc", "rsb", "rsc", "and", "orr", "eor", "bic", "cmp", "cmn", "tst", "teq",
       "lsl", "lsr", "asr", "ror", "clz", "uxtb", "uxth", "sxtb", "sxth", "rev", "nop", "adr", "uxtab", "uxtah", "rbit"}
MUL = {"mul", "mla", "umull", "smull", "umlal", "smlal", "mls"}
MEM = {"ldr", "str", "ldrb", "strb", "ldrh", "strh", "ldrd", "strd", "ldrsb", "ldrsh", "ldrex", "strex", "ldrexb", "strexb"}
CONDS = ("eq", "ne", "cs", "hs", "cc", "lo", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le", "al")


def base_op(op):
    """mnemonic without condition code / 's' / width suffix: ('ldr', cond?)"""
    op = op.lower().split(".")[0]
    for b in sorted(ALU | MUL | MEM | {"b", "bl", "bx", "blx", "push", "pop", "ldm", "stm", "ldmia", "stmia", "ldmfd",
                                       "stmfd", "ldmdb", "stmdb", "ldmib", "stmib", "ldmda", "stmda",
                                       "mrs", "msr", "cps", "cpsid", "cpsie", "mcr", "mrc", "wfi", "wfe", "swi", "svc",
                                       "dmb", "dsb", "isb"}, key=len, reverse=True):
        if op == b:
            return b, False
        if op.startswith(b):
            rest = op[len(b):]
            if rest in ("s",) or rest in CONDS or (rest.endswith("s") and rest[:-1] in CONDS) or \
               (rest[:2] in CONDS and rest[2:] in ("", "s", "b", "h")):
                return b, rest[:2] in CONDS and rest[:2] != "al"
    return op, False


def parse(path):
    """[(kind, text)] with kind 'label' or 'insn', comments stripped"""
    src = open(os.path.join(ROOT, path)).read()
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    out = []
    for line in src.splitlines():
        line = re.sub(r"[@;].*$", "", line).strip()
        while True:
            m = re.match(r"^([A-Za-z_.$][\w.$]*|\d+):\s*(.*)$", line)
            if not m:
                break
            out.append(("label", m.group(1)))
            line = m.group(2).strip()
        if line and not line.startswith("."):
            out.append(("insn", line))
    return out


class Model:
    def __init__(self, vani_costs):
        self.files = {p: parse(p) for p in ASM}
        self.where = {}
        for p, items in self.files.items():
            for i, (k, t) in enumerate(items):
                if k == "label":
                    self.where.setdefault(t, (p, i))
        self.vani = vani_costs
        self.memo = {}
        self.why = {}
        self.swi_num = []

    def label_cost(self, name, stack=()):
        if name in EXCLUDED:
            return 0
        if name in MEASURED:
            return MEASURED[name][0]
        if name in self.memo:
            return self.memo[name]
        if name not in self.where:
            if name in self.vani:
                return self.vani[name]
            self.why.setdefault(name, f"calls {name}: no assembly label and no vani estimate")
            return None
        if name in stack:
            self.why[name] = "recursive"
            return None
        p, i = self.where[name]
        memo_idx = {}
        c = self.path(p, i, stack + (name,), memo_idx, set())
        self.memo[name] = c
        return c

    def swi_cost(self, num, stack):
        """swi #0 with r7 = num: exception entry + swi_entry's path, where the
        dispatcher's `cmp r7, #K` / `beq` pairs resolve for this number only
        (only that handler counts), down to the exception return"""
        key = f"swi{num}"
        if key in self.memo:
            return self.memo[key]
        p, i = self.where["swi_entry"]
        self.swi_num.append(num)
        c = self.path(p, i, stack + (key,), {}, set())
        self.swi_num.pop()
        if c is None:
            self.why.setdefault(key, self.why.get(key, "no bound"))
        self.memo[key] = None if c is None else 30 + c     # 30: exception entry (vector, mode switch)
        return self.memo[key]

    def insn_cost(self, t, p, j, stack):
        parts = t.replace(",", " , ").split()
        op, _ = base_op(parts[0])
        rest = t[len(parts[0]):]
        if op in ALU:
            return 1
        if op in MUL:
            return 3
        if op in MEM:
            return 5
        if op in ("push", "pop") or op.startswith("ldm") or op.startswith("stm"):
            regs = re.search(r"\{([^}]*)\}", t)
            nregs = 0
            if regs:
                for r in regs.group(1).split(","):
                    r = r.strip()
                    m = re.match(r"r(\d+)\s*-\s*r(\d+)", r)
                    nregs += (int(m.group(2)) - int(m.group(1)) + 1) if m else 1
            return 5 + 2 * nregs
        if op in ("mrs", "msr", "cps", "cpsid", "cpsie"):
            return 4
        if op in ("mcr", "mrc"):
            # c7: cache maintenance / barriers (drains); c8 TLB; others 20
            return 100 if re.search(r"\bc7\b|\bc8\b", rest) else 20
        if op in ("dmb", "dsb", "isb"):
            return 100
        if op in ("wfi", "wfe"):
            return 10
        return None

    def resolve(self, p, j, tgt):
        """index of branch target tgt from item j in file p: local numeric
        labels (1f / 1b), or a label in this file; None if elsewhere"""
        items = self.files[p]
        m = re.match(r"^(\d+)([fb])$", tgt)
        if m:
            rng = range(j + 1, len(items)) if m.group(2) == "f" else range(j - 1, -1, -1)
            for k in rng:
                if items[k] == ("label", m.group(1)):
                    return k
            return None
        if tgt in self.where and self.where[tgt][0] == p:
            return self.where[tgt][1]
        return None

    def path(self, p, i, stack, memo, onpath):
        """longest path cost from item index i (exclusive of a label at i) to a return"""
        if i in memo:
            return memo[i]
        if i in onpath:
            return None
        onpath.add(i)
        items = self.files[p]
        total = 0
        j = i
        result = None
        while j < len(items):
            k, t = items[j]
            if k == "label":
                j += 1
                continue
            parts = t.replace(",", " , ").split()
            op, cond = base_op(parts[0])
            ops = t[len(parts[0]):].strip()
            # the syscall dispatcher, while costing one syscall number
            mk = re.match(r"cmp\s+r7\s*,\s*#(\d+)", t)
            if mk and self.swi_num and j + 1 < len(items) and items[j + 1][0] == "insn" and items[j + 1][1].startswith("beq"):
                total += 2
                if int(mk.group(1)) == self.swi_num[-1]:
                    tgt = items[j + 1][1].split()[1]
                    ti = self.resolve(p, j + 1, tgt)
                    c = self.path(p, ti, stack, {}, set()) if ti is not None else self.label_cost(tgt, stack)
                    if c is not None:
                        result = total + c
                    else:
                        self.why.setdefault(stack[-1], f"handler {tgt}: " + self.why.get(tgt, "no bound"))
                    break
                j += 2
                continue
            # returns
            if (op == "bx" and ops.startswith("lr")) or (op in ("pop",) and "pc" in ops) or \
               (op.startswith("ldm") and "pc" in ops) or re.match(r"(movs|subs)\s+pc\s*,", t) or \
               (op == "mov" and re.match(r"pc\s*,\s*lr", ops)):
                c = 3 if op == "bx" else self.insn_cost(t, p, j, stack) or 3
                if not cond:
                    result = total + c
                    break
                total += c          # conditional return: the fall-through can only be longer
                j += 1
                continue
            if op == "b":
                tgt = ops.split()[0]
                if tgt == ".":
                    self.why[stack[-1]] = "halts forever (b .)"
                    break
                if tgt in INFEASIBLE:
                    if not cond:
                        result = total + 1
                        break
                    total += 1          # never taken in a correct kernel: fall through
                    j += 1
                    continue
                ti = self.resolve(p, j, tgt)
                if ti is None:
                    # a tail call into another file or into vani: its cost, then its return
                    c = self.label_cost(tgt, stack)
                    if c is None:
                        self.why.setdefault(stack[-1], f"tail call {tgt}: {self.why.get(tgt, 'no bound')}")
                        break
                    if not cond:
                        result = total + 1 + c
                        break
                    rest_c = self.path(p, j + 1, stack, memo, onpath)
                    if rest_c is None:
                        break
                    result = total + 1 + max(c, rest_c)
                    break
                if ti <= j:
                    self.why[stack[-1]] = f"loop (backward branch to {tgt})"
                    break
                taken = self.path(p, ti, stack, memo, onpath)
                if taken is None:
                    break
                if not cond:
                    result = total + 1 + taken
                    break
                rest_c = self.path(p, j + 1, stack, memo, onpath)
                if rest_c is None:
                    break
                result = total + 1 + max(taken, rest_c)
                break
            if op == "bl":
                tgt = ops.split()[0]
                li = self.resolve(p, j, tgt) if re.match(r"^\d+[fb]$", tgt) else None
                if li is not None:
                    c = self.path(p, li, stack, memo, onpath)
                    if c is None:
                        break
                    total += 5 + c
                    j += 1
                    continue
                c = self.label_cost(tgt, stack)
                if c is None:
                    self.why.setdefault(stack[-1], f"calls {tgt}: {self.why.get(tgt, 'no bound')}")
                    break
                total += 5 + c
                j += 1
                continue
            mb = re.match(r"(r\d+)$", ops) if op == "bx" else None
            if mb and any(items[k] == ("insn", f"mov {mb.group(1)}, lr") for k in range(i, j)):
                result = total + 3          # return through the saved lr
                break
            if op in ("bx", "blx") or (op == "mov" and ops.startswith("pc")) or (op == "ldr" and ops.startswith("pc")):
                self.why[stack[-1]] = f"indirect branch ({t})"
                break
            if op in ("swi", "svc"):
                num = None
                for back in range(j - 1, max(i - 1, j - 8), -1):
                    if items[back][0] == "insn":
                        m = re.match(r"mov\s+r7\s*,\s*#(\d+)", items[back][1])
                        if m:
                            num = int(m.group(1))
                            break
                c = self.swi_cost(num, stack) if num is not None else None
                if c is None:
                    self.why.setdefault(stack[-1], f"swi #{num}: " + self.why.get(f"swi{num}", "unknown syscall"))
                    break
                total += c
                j += 1
                continue
            c = self.insn_cost(t, p, j, stack)
            if c is None:
                self.why[stack[-1]] = f"unknown instruction '{t}'"
                break
            total += c
            j += 1
        onpath.discard(i)
        memo[i] = result
        return result


def externs():
    """{name: (file, line index)} of asm-only extern declarations"""
    defs = set()
    for dp, _, fs in os.walk(os.path.join(ROOT, "kernel")):
        for f in fs:
            if f.endswith(".vani"):
                for m in re.finditer(r"^(?:pub )?fn ([a-z_0-9]+)\(", open(os.path.join(dp, f)).read(), re.M):
                    defs.add(m.group(1))
    out = {}
    for d in DECL:
        for i, l in enumerate(open(os.path.join(ROOT, d)).read().splitlines()):
            m = re.match(r'\s*extern "C" fn ([a-z_0-9]+)\(', l)
            if m and m.group(1) not in defs:
                out[m.group(1)] = (d, i)
    return out


def vani_costs():
    env = dict(os.environ, VANIC_WCET_DUMP="1")
    r = subprocess.run(["vanic", "check", os.path.join(ROOT, "kernel/kernel_main.vani")], capture_output=True, text=True, env=env)
    out = {}
    for l in (r.stdout + r.stderr).splitlines():
        m = re.match(r"^wcet (\S+) (\d+)$", l)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def compute():
    ex = externs()
    costs = {}
    for _ in range(6):                      # vani handlers depend on asm costs: iterate to a fixed point
        m = Model(vani_costs())
        new = {}
        for n in ex:
            c = m.label_cost(n)
            new[n] = (c, m.why.get(n, ""))
        if new == costs:
            break
        costs = new
        write(ex, costs, quiet=True)        # so the next vanic estimate sees them
    return ex, costs


def write(ex, costs, quiet=False):
    byfile = {}
    for n, (f, i) in ex.items():
        byfile.setdefault(f, []).append(n)
    for f, names in byfile.items():
        path = os.path.join(ROOT, f)
        lines = open(path).read().splitlines()
        # drop our previous annotations
        keep = []
        k = 0
        while k < len(lines):
            if lines[k].strip().startswith(TAG) and k + 1 < len(lines) and lines[k + 1].strip().startswith("#[wcet("):
                k += 2
                continue
            keep.append(lines[k])
            k += 1
        out = []
        for l in keep:
            m = re.match(r'(\s*)extern "C" fn ([a-z_0-9]+)\(', l)
            if m and m.group(2) in costs and costs[m.group(2)][0] is not None:
                # a hand-written #[wcet] directly above (not ours) wins: leave it
                if out and out[-1].strip().startswith("#[wcet(") and not (len(out) > 1 and out[-2].strip().startswith(TAG)):
                    out.append(l)
                    continue
                c = costs[m.group(2)][0]
                if m.group(2) in MEASURED:
                    out.append(f"{m.group(1)}{TAG} {c} cycles, MEASURED: {MEASURED[m.group(2)][1]}")
                else:
                    out.append(f"{m.group(1)}{TAG} {c} cycles, longest path of the assembly (tools/asm_wcet.py)")
                out.append(f"{m.group(1)}#[wcet(cycles={c})]")
            out.append(l)
        open(path, "w").write("\n".join(out) + "\n")


def declared():
    out = {}
    for d in DECL:
        lines = open(os.path.join(ROOT, d)).read().splitlines()
        for i, l in enumerate(lines):
            m = re.match(r'\s*extern "C" fn ([a-z_0-9]+)\(', l)
            if m and i >= 1:
                w = re.match(r"\s*#\[wcet\(cycles=(\d+)\)\]", lines[i - 1])
                if w:
                    out[m.group(1)] = int(w.group(1))
    return out


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "--check":
        ex = externs()
        m = Model(vani_costs())
        dec = declared()
        bad = []
        for n in ex:
            c = m.label_cost(n)
            if c is not None and n in dec and dec[n] < c:
                bad.append(f"  {n}: declared {dec[n]}, the assembly's longest path is now {c}")
        if bad:
            print("asm_wcet: declared costs below the assembly's real cost (run tools/asm_wcet.py --write):")
            print("\n".join(bad))
            return 1
        print(f"asm_wcet: {len(dec)} declared extern costs cover their assembly (PASS)")
        return 0
    ex, costs = compute()
    if mode != "--write":
        pass
    ok = sorted((n, c) for n, (c, _) in costs.items() if c is not None)
    no = sorted((n, w) for n, (c, w) in costs.items() if c is None)
    print(f"asm_wcet: {len(ok)} assembly primitives costed ({len([n for n, _ in ok if n in MEASURED])} by measurement), {len(no)} without a static bound")
    print("  excluded paths: " + "; ".join(f"{k} ({v})" for k, v in EXCLUDED.items()))
    print("  infeasible branch targets: " + "; ".join(f"{k} ({v})" for k, v in INFEASIBLE.items()))
    for n, c in ok:
        print(f"  {c:6d}  {n}")
    for n, w in no:
        print(f"  ------  {n}: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
