#!/usr/bin/env python3
"""QEMU test: DharaFS compaction runs only when it reclaims something, and
never stalls other filesystem users (2026-12-13).

On the board, live data at half the log made every few log-line appends start
a full compaction pass (writer assist past half full): each pass rewrote
~3700 live blocks to free ~12, for hours, holding the FS lock -- a shell `ls`
stalled for minutes and a kernel upload died.

1. fill the log past half with one-block files (live data)
2. overwrite one file N_OVERWRITE times (one dead block each):
   - at most one compaction pass may start (old code: one per few writes)
   - the slowest overwrite must answer within MAX_CMD_S
3. `fsstat`: the dead-block count is known and >= N_OVERWRITE
4. delete N_DELETE files: enough is dead now, a background pass must start
   and complete, and `fsstat` must show the used blocks dropped
5. fill until a write is refused: the refusal answers within MAX_CMD_S, and
   a delete still succeeds afterwards (the delete reserve)

Usage: python3 test/qemu_dharafs_gc_test.py build/dhruva.elf
"""
import os
import re
import select
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402

N_FILL = int(os.environ.get("GC_N_FILL", "3900"))
N_OVERWRITE = 200
N_DELETE = 1200
MAX_CMD_S = 5.0
PAD = "x" * 150


# 2027-01-01: the console refuses a line over 127 characters (it used to run
# it cut short -- which is what this test's padded lines always got). Cut
# them here instead, to exactly the bytes the test has always written.
def fit(line):
    return line[:127]


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="dfsgc_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    def passes():
        return st["buf"].count(b"DharaFS compact: scan done")

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)

    def timed(line, until=None, sec=120):
        """send a line; wait for `until`, or (None) for the shell's
        `ok` / `error...` / `permission denied` answer"""
        if until is not None:
            t = time.time()
            out = cmd(line, until, sec)
            return out, time.time() - t
        mark = len(st["buf"])
        t = time.time()
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = t + sec
        while time.time() < end:
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    break
                st["buf"] += ch
                tail = st["buf"][mark:]
                if re.search(rb"\nok\r?\n|\nerror[^\n]*\n|denied\r?\n", tail):
                    break
        return st["buf"][mark:].decode(errors="replace"), time.time() - t

    def fsstat():
        out = cmd("fsstat", b"writes refused for space", 60)
        m = re.search(r"(\d+) of (\d+) blocks used.*?dead (unknown \()?(\d+)", out, re.S)
        return out, (int(m.group(1)), int(m.group(2)), m.group(3) is None, int(m.group(4))) if m else None

    try:
        # log rotation is a ring of 5 names (no new name, no tombstone, per rollover)
        for i in range(170):
            out, _ = timed(fit(f"log gt L{i:04d}{PAD}"), None, 60)
            if "ok" not in out:
                print(f"  log line {i}: {out.strip()[-60:]!r}")
                break
        out = cmd("ls /logs", b"$ ", 30) + cmd("", b"zz", 1)
        names = sorted(set(re.findall(r"gt-(\d{4})\.log", out)))
        print("log generations:", names)
        check(names and max(int(n) for n in names) <= 5 and len(names) == 5, f"rotation stays in a ring of 5 names: {names}")
        out = cmd("cat /logs/gt.hdr", b"\n", 10)
        hits = []
        for n in names:
            o = cmd(f"cat /logs/gt-{n}.log", b"L0169", 5)
            if "L0169" in o:
                hits.append(n)
        check(len(hits) == 1, f"newest line is in exactly one generation: {hits}")
        t0 = time.time()
        for i in range(N_FILL):
            out = cmd(fit(f"write /g{i} {i}{PAD}"), b"ok", 120)
            if "ok" not in out:
                print(f"  fill write {i} failed: {out.strip()[-80:]!r}")
                break
        out, s = fsstat()
        print(f"filled {N_FILL} files in {time.time() - t0:.0f} s: {out.strip()}")
        check(s and s[0] * 2 > s[1], "log more than half full of live data")

        p0 = passes()
        worst = 0.0
        for i in range(N_OVERWRITE):
            out, dt = timed(fit(f"write /tick {i}{PAD}"), b"ok")
            worst = max(worst, dt)
        started = passes() - p0
        out, s = fsstat()
        print(out.strip())
        check(started <= 1, f"{N_OVERWRITE} overwrites past half full: {started} compaction pass(es) (storm: one per few writes)")
        check(worst < MAX_CMD_S, f"slowest overwrite answered in {worst:.2f} s (< {MAX_CMD_S} s)")
        check(s and s[2] and s[3] >= N_OVERWRITE - 1, f"dead blocks known and counted: {s}")

        used_before = s[0] if s else 0
        p1 = passes()
        worst = 0.0
        for i in range(N_DELETE):
            out, dt = timed(f"rm /g{i}", None, 60)
            worst = max(worst, dt)
            if "ok" not in out:
                print(f"  rm /g{i}: {out.strip()[-60:]!r}")
        check(worst < MAX_CMD_S, f"slowest of {N_DELETE} deletes answered in {worst:.2f} s")
        # background pass (task_e) -- poll fsstat until used drops
        end = time.time() + 900
        s = None
        while time.time() < end:
            out, s = fsstat()
            if s and s[3] * 8 < s[0] and passes() > p1 and "a pass is running" not in out:
                break
            time.sleep(10)
        print(out.strip())
        check(passes() > p1, "deleting made a pass worth it: background compaction ran")
        # each delete leaves a 1-block tombstone (kept: see DHARAFS_GC.md); the
        # 200 overwritten copies of /tick are what the pass can free besides
        # what is still dead is below the gate (dead*8 < used): it waits for more
        check(s and s[0] < used_before and s[3] * 8 < s[0], f"dead space reclaimed down to the gate: used {used_before} -> {s[0] if s else '?'}, dead now {s[3] if s else '?'}")

        # fill to the limit
        refused_dt = None
        for i in range(N_FILL, N_FILL + 8000):
            out, dt = timed(fit(f"write /h{i} {i}{PAD}"), None, 120)
            if "ok" not in out:
                refused_dt = dt
                print(f"write refused at /h{i}: {out.strip()[-60:]!r}")
                break
        check(refused_dt is not None and refused_dt < MAX_CMD_S, f"full log: write refused in {refused_dt} s")
        out, dt = timed(f"rm /g{N_DELETE + 1}", None, 60)
        out2 = cmd(f"cat /g{N_DELETE + 1}", b"\n", 30)
        check(dt < MAX_CMD_S and f"{N_DELETE + 1}x" not in out2, f"delete still works on a full log ({dt:.2f} s)")
        # a stream write that runs out of space leaves no segments behind
        out, dt = timed("stream write /sfail 200000", b"stream: ", 300)
        out += cmd("", b"zz", 3)
        lsout = cmd("ls", b"zz", 20)
        print("   ", out.strip()[-80:])
        check("write failed" in out and "sfail~" not in lsout, "failed stream write removed its segments")

        out, s = fsstat()
        print(out.strip())

        # unclean reboot on this card (deletes, tombstones, a full log): the
        # recovery scan replays every record into the accounting
        q.kill()
        q.wait()
        q, st = ev.boot(elf, sd)
        cmd = ev.make_cmd(q, st)
        boot = st["buf"].decode(errors="replace")
        check("panic" not in boot and "FATAL" not in boot, "unclean reboot: no panic/fatal during boot and recovery")
        out, s2 = fsstat()
        print(out.strip())
        check(s2 is not None and s2[0] > 0, f"fsstat after the unclean reboot: {s2}")
        out, dt = timed(f"rm /g{N_DELETE + 2}", None, 60)
        check("ok" in out, "delete after the unclean reboot")
        # 2026-12-25 (real board): a full card right after a boot, the dead
        # count unknown, many files deleted -- a pass must start BY ITSELF
        # (the gate used to wait for "enough written since boot" and the
        # board sat at 0 free with 890+ dead blocks until a manual catchup)
        # 2026-12-27: count passes STARTED (fsstat), not completed: under
        # load (3 QEMUs) a pass started but had not finished within 120 s;
        # the phase below waits for the room it makes
        def started_count():
            m = re.search(r"passes started (\d+)", fsstat()[0])
            return int(m.group(1)) if m else -1
        p0, d0 = started_count(), passes()
        ok1 = 0
        for i in range(N_DELETE + 3, N_DELETE + 303):
            out, _ = timed(f"rm /g{i}", None, 60)
            ok1 += "ok" in out
        started = False
        for _ in range(30):
            if started_count() > p0 >= 0 or passes() > d0:
                started = True
                break
            time.sleep(4)
        out, s3 = fsstat()
        check(started, f"after the reboot, deletes on a full log start a pass by themselves (deletes accepted {ok1} of 300; {s3})")
        # the pass made room: deletes work again (each one-block file's
        # tombstone takes the block it frees, so `used` does not drop yet)
        # the first pass carries the new tombstones; when it completes they
        # count as dead and a second pass retires them -- then deletes fit
        ok2 = 0
        i = N_DELETE + 303
        t_end = time.time() + 240
        while time.time() < t_end and ok2 == 0:
            out, _ = timed(f"rm /g{i}", None, 60)
            if "ok" in out:
                ok2 += 1
                i += 1
            else:
                time.sleep(10)
        for j in range(i, i + 39):
            out, _ = timed(f"rm /g{j}", None, 60)
            ok2 += "ok" in out
        check(ok2 > 1, f"... and the passes that follow make room: deletes accepted again ({ok2} of 40; passes {passes() - p0})")
        time.sleep(15)
        tail = st["buf"].decode(errors="replace")
        check("panic" not in tail and "FATAL" not in tail, "no panic/fatal after the reboot")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
