#!/usr/bin/env python3
"""Port a boot/*_state.S "state module" (zeroed .bss words + one-to-three
instruction get/set/address routines) to vani.

2026-12-01, part of the standing "all DhruvaOS code in vani" rule: now
that vani has `static NAME: [u8; N];`, these modules no longer need asm.
For each input .S file this tool

  1. lays out its .bss/.data storage (labels, .word/.space/.byte/...,
     alignment) -- refusing a file with non-zero initialisers or labels
     that any OTHER asm file / the linker script references;
  2. recognises every routine as one of
        load word   ldr rT, =L ; [add rT, rT, #k] ; ldr r0, [rT(, #k)] ; [mov r1, #0] ; bx lr
        load addr   ldr r0, =L ; [add r0, r0, #k] ; [mov r1, #0] ; bx lr
        store word  ldr rT, =L ; [add ..] ; str r0, [rT(, #k)] ; [mov r0, #0] ; [mov r1, #0] ; bx lr
     and refuses the file if any routine is something else;
  3. finds the routine's `extern "C" fn` declaration in kernel/**/*.vani
     (plus the attribute lines directly above it), takes the signature
     from it, and writes kernel/state/<module>.vani holding one `static`
     and a vani body per routine with that exact signature;
  4. deletes those extern declarations, adds `use "state/<module>.vani";`
     to kernel/kernel_main.vani, and drops the .S from build.sh.

A routine with no vani declaration (dead code) is dropped.

Usage: python3 tools/asm_state_to_vani.py [--dry-run] boot/foo_state.S ...
"""
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def strip(line):
    line = re.sub(r"/\*.*?\*/", "", line)
    line = re.sub(r"(//|@).*", "", line)
    return line.strip()


def parse(path):
    text = open(path).read()
    # remove block comments
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    section = None
    off = 0
    labels = {}          # storage label -> byte offset
    funcs = {}           # code label -> [instr]
    cur = None
    globals_ = set()
    errors = []
    consts = {}
    def ev(x):
        return int(eval(x, {"__builtins__": {}}, consts))
    for raw in text.split("\n"):
        t = strip(raw)
        if not t:
            continue
        m = re.match(r"^\.section\s+\"?([.\w]+)\"?", t)
        if m or t in (".bss", ".data", ".text"):
            section = m.group(1) if m else t
            cur = None
            continue
        m = re.match(r"^\.(equ|set)\s+(\w+)\s*,\s*(.+)$", t)
        if m:
            try:
                consts[m.group(2)] = ev(m.group(3))
            except Exception:
                errors.append(f"unparsed constant {t}")
            continue
        if t.startswith(".macro") or t.startswith(".endm") or t.startswith(".rept") or t.startswith(".irp"):
            errors.append(f"macro use {t}")
            continue
        if t.startswith(".global") or t.startswith(".globl"):
            globals_.add(t.split()[1])
            continue
        if t.startswith(".ltorg") or t.startswith(".pool") or t.startswith(".type") or t.startswith(".size") \
                or t.startswith(".arm") or t.startswith(".syntax") or t.startswith(".code") or t.startswith(".func") \
                or t.startswith(".endfunc"):
            continue
        storage = section in (".bss", ".data") or (section or "").startswith(".bss") or (section or "").startswith(".data")
        lm = re.match(r"^([A-Za-z_]\w*):\s*(.*)$", t)
        if lm:
            name, rest = lm.group(1), lm.group(2)
            if storage:
                labels[name] = off
            else:
                cur = name
                funcs[cur] = []
            t = rest.strip()
            if not t:
                continue
        if storage:
            m = re.match(r"^\.(balign|align|p2align)\s+(\d+)", t)
            if m:
                n = int(m.group(2))
                a = n if m.group(1) == "balign" else (1 << n)
                off = (off + a - 1) // a * a
                continue
            m = re.match(r"^\.(word|long|4byte|hword|short|2byte|byte)\s+(.*)$", t)
            if m:
                size = {"word": 4, "long": 4, "4byte": 4, "hword": 2, "short": 2, "2byte": 2, "byte": 1}[m.group(1)]
                vals = [v.strip() for v in m.group(2).split(",")]
                for v in vals:
                    try:
                        if int(v, 0) != 0:
                            errors.append(f"non-zero initialiser {t}")
                    except ValueError:
                        errors.append(f"symbolic initialiser {t}")
                off += size * len(vals)
                continue
            m = re.match(r"^\.(space|skip|zero)\s+([^,]+)(?:,\s*(.+))?$", t)
            if m:
                if m.group(3) and int(m.group(3), 0) != 0:
                    errors.append(f"non-zero fill {t}")
                off += ev(m.group(2))
                continue
            m = re.match(r"^\.fill\s+([^,]+)(?:,\s*([^,]+))?(?:,\s*(.+))?$", t)
            if m:
                cnt = ev(m.group(1))
                sz = ev(m.group(2)) if m.group(2) else 1
                if m.group(3) and int(m.group(3), 0) != 0:
                    errors.append(f"non-zero fill {t}")
                off += cnt * sz
                continue
            errors.append(f"unknown storage directive {t}")
            continue
        if cur is None:
            if t.startswith("."):
                m = re.match(r"^\.(balign|align|p2align)", t)
                if m:
                    continue
            errors.append(f"code outside a label: {t}")
            continue
        if t.startswith(".align") or t.startswith(".balign") or t.startswith(".p2align"):
            continue
        funcs[cur].append(re.sub(r"\s+", " ", t))
    return labels, off, funcs, globals_, errors


def classify(instrs, labels):
    """-> (kind, label, offset) or None. kind: load / load64 / addr / store / store64."""
    s = list(instrs)
    if not s or s[-1] != "bx lr":
        return None
    s = s[:-1]
    s = [x for x in s if x not in ("mov r1, #0",)]
    m = re.match(r"^ldr (r\d), =(\w+)$", s[0]) if s else None
    if not m or m.group(2) not in labels:
        return None
    reg, lab = m.group(1), m.group(2)
    k = 0
    s = s[1:]
    if s:
        am = re.match(rf"^add {reg}, {reg}, #(\d+)$", s[0])
        if am:
            k += int(am.group(1))
            s = s[1:]
    if not s:
        return ("addr", lab, k) if reg == "r0" else None
    def mem(x, op, dst):
        mm = re.match(rf"^{op} {dst}, \[{reg}(?:, #(\d+))?\]$", x)
        return None if not mm else int(mm.group(1) or 0)
    if len(s) == 1 and mem(s[0], "ldr", "r0") is not None:
        return ("load", lab, k + mem(s[0], "ldr", "r0"))
    if len(s) == 1 and mem(s[0], "ldrb", "r0") is not None:
        return ("load8", lab, k + mem(s[0], "ldrb", "r0"))
    if len(s) == 1 and mem(s[0], "ldrh", "r0") is not None:
        return ("load16", lab, k + mem(s[0], "ldrh", "r0"))
    rest = [x for x in s if x != "mov r0, #0"]
    if len(rest) == 1 and reg != "r0":
        for op, kind in (("str", "store"), ("strb", "store8"), ("strh", "store16")):
            o = mem(rest[0], op, "r0")
            if o is not None:
                return (kind, lab, k + o)
    # 64-bit pair: ldr r0, [rT] ; ldr r1, [rT, #4]   (rT != r0)
    if len(s) == 2 and reg not in ("r0", "r1"):
        a, b = mem(s[0], "ldr", "r0"), mem(s[1], "ldr", "r1")
        if a is not None and b == a + 4:
            return ("load64", lab, k + a)
    if len(rest) == 2 and reg not in ("r0", "r1"):
        a, b = mem(rest[0], "str", "r0"), mem(rest[1], "str", "r1")
        if a is not None and b == a + 4:
            return ("store64", lab, k + a)
    return None


DECL_RE = r'((?:[ \t]*#\[[^\]]*\][ \t]*\n)*)[ \t]*extern "C" fn {name}\s*\(([^)]*)\)\s*(?:->\s*([^;{{]+?))?\s*;[ \t]*\n'


def find_decls(name):
    hits = []
    for f in glob.glob(os.path.join(ROOT, "kernel", "**", "*.vani"), recursive=True):
        src = open(f).read()
        for m in re.finditer(DECL_RE.format(name=re.escape(name)), src):
            hits.append((f, m))
    return hits


def body_for(kind, addr, params, ret):
    ret = (ret or "i64").strip()
    pnames = [p.split(":")[0].strip() for p in params.split(",") if p.strip()]
    ptypes = [p.split(":", 1)[1].strip() for p in params.split(",") if p.strip()]
    def ret_of(expr_u32):
        if ret == "u32":
            return expr_u32
        if ret in ("i64", "i32", "u64", "u16", "u8", "i16", "i8"):
            return f"({expr_u32}) as {ret}"
        if ret == "bool":
            return f"({expr_u32}) != (0 as u32)"
        if ret == "mut ref i64":
            return f"addr_ref(({expr_u32}) as i64)"
        raise ValueError(f"return type {ret}")
    def done():
        if ret == "u32":
            return "0 as u32"
        if ret in ("i64", "i32"):
            return f"0 as {ret}" if ret != "i64" else "0"
        if ret == "bool":
            return "false"
        raise ValueError(f"setter return type {ret}")
    if kind in ("load", "load8", "load16"):
        if pnames:
            raise ValueError("getter with parameters")
        rd = {"load": "mmio_read_u32", "load8": "mmio_read_u8", "load16": "mmio_read_u16"}[kind]
        e = f"{rd}({addr})" + ("" if kind == "load" else " as u32")
        return f"return {ret_of(e)};"
    if kind == "load64":
        if ret not in ("i64", "u64"):
            raise ValueError(f"64-bit getter returns {ret}")
        return (f"return ((mmio_read_u32({addr}) as {ret}) | ((mmio_read_u32({addr} + 4) as {ret}) << 32));")
    if kind == "addr":
        if pnames:
            raise ValueError("address getter with parameters")
        if ret == "mut ref i64":
            return f"return addr_ref({addr});"
        if ret in ("u32", "i64"):
            return f"return ({addr}) as {ret};" if ret != "i64" else f"return {addr};"
        m = re.match(r"^mut ref \[u8; (\d+)\]$", ret)
        if m:
            return f"return addr_bytes({addr}, {m.group(1)});"
        raise ValueError(f"address getter returns {ret}")
    if kind in ("store", "store8", "store16", "store64"):
        if len(pnames) != 1:
            raise ValueError("setter without exactly one parameter")
        p, t = pnames[0], ptypes[0]
        if t == "mut ref i64" or t == "ref i64":
            v32 = f"ref_addr({p}) as u32"
        elif t == "u32":
            v32 = p
        elif t == "bool":
            v32 = f"(if {p} {{ 1 as u32 }} else {{ 0 as u32 }})"
        elif t in ("i64", "i32", "u64", "u16", "u8", "i16", "i8"):
            v32 = f"{p} as u32"
        else:
            raise ValueError(f"setter param type {t}")
        if kind == "store64":
            if t not in ("i64", "u64"):
                raise ValueError("64-bit setter param")
            w = (f"let _ = mmio_write_u32({addr}, {p} as u32);\n  "
                 f"let _ = mmio_write_u32({addr} + 4, ({p} >> 32) as u32);")
        elif kind == "store8":
            w = f"let _ = mmio_write_u8({addr}, ({v32}) as u8);"
        elif kind == "store16":
            w = f"let _ = mmio_write_u16({addr}, ({v32}) as u16);"
        else:
            w = f"let _ = mmio_write_u32({addr}, {v32});"
        return f"{w}\n  return {done()};"
    raise ValueError(kind)


def other_asm_refs(path, names):
    refs = set()
    # the Pi 1 build only: boot/rpi4 is a separate build with its own copies
    others = [f for f in glob.glob(os.path.join(ROOT, "boot", "*.S")) + glob.glob(os.path.join(ROOT, "boot", "rpi1", "*.S"))
              if os.path.abspath(f) != os.path.abspath(path)]
    others += glob.glob(os.path.join(ROOT, "boot", "rpi1", "*.ld"))
    for f in others:
        src = re.sub(r"/\*.*?\*/", "", open(f).read(), flags=re.S)
        src = re.sub(r"(//|@)[^\n]*", "", src)
        for n in names:
            if re.search(rf"\b{re.escape(n)}\b", src):
                refs.add((n, os.path.relpath(f, ROOT)))
    return refs


def port(path, dry):
    mod = os.path.splitext(os.path.basename(path))[0]
    labels, size, funcs, globals_, errors = parse(path)
    if errors:
        return f"SKIP {mod}: " + "; ".join(errors[:3])
    refs = other_asm_refs(path, list(labels) + list(funcs))
    if refs:
        return f"SKIP {mod}: referenced from other asm: " + ", ".join(f"{n}@{f}" for n, f in sorted(refs)[:4])
    static = "S_" + mod.upper()
    out_fns, removals, notes = [], [], []
    for name, instrs in funcs.items():
        c = classify(instrs, labels)
        if c is None:
            return f"SKIP {mod}: routine {name} is not a plain accessor: {' ; '.join(instrs)}"
        kind, lab, k = c
        decls = find_decls(name)
        if not decls:
            notes.append(f"{name} (no vani declaration: dropped)")
            continue
        sigs = {(re.sub(r"\s+", " ", m.group(2).strip()), (m.group(3) or "").strip()) for _, m in decls}
        if len(sigs) != 1:
            return f"SKIP {mod}: {name} declared with differing signatures {sigs}"
        params, ret = sigs.pop()
        o = labels[lab] + k
        addr = f"{static}" + (f" + {o}" if o else "")
        try:
            body = body_for(kind, addr, params, ret)
        except ValueError as e:
            return f"SKIP {mod}: {name}: {e}"
        sig = f"fn {name}({params})" + (f" -> {ret}" if ret else "")
        out_fns.append(f"{sig} {{\n  {body}\n}}")
        removals += decls
    size = max(16, (size + 15) // 16 * 16)
    hdr = (f"// kernel/state/{mod}.vani -- generated 2026-12-01 by tools/asm_state_to_vani.py\n"
           f"// from boot/{mod}.S (the asm state module it replaces; see git history\n"
           f"// for that file's design notes). Zeroed at boot with the rest of .bss.\n"
           f"// Each accessor is one volatile 32-bit load/store, as the asm was.\n\n")
    layout = "\n".join(f"//   +{o:<5d} {n}" for n, o in sorted(labels.items(), key=lambda x: x[1]))
    text = hdr + f"// storage layout ({size} bytes):\n{layout}\nstatic {static}: [u8; {size}];\n\n" + "\n".join(out_fns) + "\n"
    if dry:
        return f"OK   {mod}: {len(out_fns)} accessors, {size} bytes" + (f" | {'; '.join(notes)}" if notes else "")
    os.makedirs(os.path.join(ROOT, "kernel", "state"), exist_ok=True)
    open(os.path.join(ROOT, "kernel", "state", f"{mod}.vani"), "w").write(text)
    # delete extern declarations (process each file once, all matches)
    byfile = {}
    for f, m in removals:
        byfile.setdefault(f, set()).add(m.group(0))
    for f, decls in byfile.items():
        src = open(f).read()
        for d in decls:
            src = src.replace(d, "", 1)
        open(f, "w").write(src)
    km = os.path.join(ROOT, "kernel", "kernel_main.vani")
    src = open(km).read()
    use = f'use "state/{mod}.vani";\n'
    if use not in src:
        anchor = 'use "rt/runtime.vani";\n'
        assert anchor in src, "kernel_main.vani has no rt/runtime use line"
        src = src.replace(anchor, anchor + use, 1)
        open(km, "w").write(src)
    b = os.path.join(ROOT, "build.sh")
    bs = open(b).read()
    pat = re.compile(rf'^[^\n]*\n[^\n]*"\$\{{ROOT\}}/boot/{re.escape(mod)}\.S" -o "\$\{{BUILD_DIR\}}/{re.escape(mod)}\.o"\n', re.M)
    m = pat.search(bs)
    if not m:
        return f"WARN {mod}: ported, but build.sh assemble line not found -- fix by hand"
    bs = bs[:m.start()] + bs[m.end():]
    bs = bs.replace(f' "${{BUILD_DIR}}/{mod}.o"', "").replace(f'"${{BUILD_DIR}}/{mod}.o" ', "")
    open(b, "w").write(bs)
    os.remove(path)
    return f"DONE {mod}: {len(out_fns)} accessors, {size} bytes" + (f" | {'; '.join(notes)}" if notes else "")


if __name__ == "__main__":
    args = sys.argv[1:]
    dry = "--dry-run" in args
    for p in [a for a in args if a != "--dry-run"]:
        try:
            print(port(p, dry))
        except Exception as e:  # report and carry on with the next module
            print(f"SKIP {os.path.basename(p)}: tool error {e!r}")
