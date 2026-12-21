#!/usr/bin/env python3
"""QEMU test: bounded streaming of large files through DharaFS
(fs/dstream.vani, docs/HARD_REALTIME_PLAN.md step 5).

  1. a 200 KB stream (50 segments, ten times DharaFS's 20 KB file limit)
     writes and reads back byte-exact
  2. replacing it with a smaller version reads back the new one; the old
     segment set is gone
  3. a QEMU kill in the middle of a third write: after the reboot the
     previous version reads back intact (the manifest is the commit point)
  4. the next write removes the orphaned segments of the killed one
  5. `stream rm` removes the stream and every segment; without a manifest
     it removes leftover segments (a failed first write's)
  6. the stream buffers are back in their pool, nothing refused

Usage: python3 test/qemu_dstream_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="dstream_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-8:]))
        ok &= bool(cond)

    def segments(cmd):
        out = cmd("ls", b"zz", 6)
        return sorted(set(re.findall(r"big~[AB][0-9A-F]{3}", out)))

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = cmd("stream write /big 204800 7", b"ok\r\n", 600)
        check("wrote 204800 bytes" in out, "200 KB stream written and committed", out)
        out = cmd("stream read /big 7", b"pattern ok", 300)
        check("204800 of 204800 bytes" in out and "pattern ok" in out, "200 KB stream reads back byte-exact", out)
        seg1 = segments(cmd)
        check(len(seg1) == 50 and all(s.startswith("big~A") for s in seg1), f"50 segments in set A ({len(seg1)})", seg1[:4])

        out = cmd("stream write /big 10000 9", b"ok\r\n", 300)
        check("wrote 10000 bytes" in out, "replaced by a 10000-byte version", out)
        out = cmd("stream read /big 9", b"pattern ok", 120)
        check("10000 of 10000 bytes" in out and "pattern ok" in out, "the new version reads back", out)
        seg2 = segments(cmd)
        check(seg2 == ["big~B000", "big~B001", "big~B002"], f"old set A deleted, new set B has 3 segments ({seg2})")

        # 3. kill in the middle of a write
        # 1 MB (about 245 segments): still running when killed
        q.stdin.write(b"stream write /big 1048576 11\r")
        q.stdin.flush()
        time.sleep(2.0)
    finally:
        q.kill()
        q.wait()

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = cmd("stream read /big 9", b"pattern ok", 120)
        check("10000 of 10000 bytes" in out and "pattern ok" in out, "after a kill mid-write the previous version is intact", out)
        orphans = [s for s in segments(cmd) if s.startswith("big~A")]
        check(len(orphans) > 0, f"the kill landed mid-write: orphaned set-A segments {len(orphans)}")
        out = cmd("stream write /big 5000 13", b"ok\r\n", 300)
        out2 = cmd("stream read /big 13", b"pattern ok", 120)
        check("5000 of 5000 bytes" in out2 and "pattern ok" in out2, "the next write commits and reads back", out + out2)
        seg3 = segments(cmd)
        check(seg3 == ["big~A000", "big~A001"], f"orphans of the killed write removed, set B deleted ({seg3})")

        out = cmd("stream rm /big", b"ok\r\n", 120)
        check("removed" in out, "stream rm", out)
        out = cmd("stream read /big", b"not a stream", 30)
        check("not a stream" in out, "removed stream is gone", out)
        check(segments(cmd) == [], "no segments left")

        # segments with no manifest (what a failed first write used to leave)
        for seg in ("orph~A000", "orph~A001", "orph~B000"):
            cmd(f"write /{seg} x", b"ok", 30)
        out = cmd("stream rm /orph", b"ok\r\n", 60)
        check("removed 3 leftover segment(s)" in out, "stream rm without a manifest removes leftover segments", out)
        out = cmd("ls", b"zz", 6)
        check("orph~" not in out, "no orph~ segments left")

        # 2026-12-21: an ordinary file at a stream's path (what `scp -f <file>`
        # tries first) must be refused without reading it into the 32-byte
        # manifest buffer (it used to overrun it -- the pool id next to it)
        cmd("write /plain " + "p" * 200, b"ok", 30)
        out = cmd("stream read /plain", b"not a stream", 30)
        check("not a stream" in out, "an ordinary 200-byte file is not taken for a stream", out)
        out = cmd("stream write /after 6000 21", b"ok\r\n", 120)
        out2 = cmd("stream read /after 21", b"pattern ok", 60)
        check("6000 of 6000 bytes" in out2 and "pattern ok" in out2, "streams still work after it (manifest neighbours intact)", out + out2)
        cmd("stream rm /after", b"ok\r\n", 60)

        out = cmd("heap", b"gets on an empty pool", 20)
        pools = re.findall(r"pool (\d+) \((\w+)\): (\d+) of (\d+) x (\d+) bytes in use", out)
        fs_pool = [p for p in pools if p[1] == "fs" and p[4] == "4096"]
        check(fs_pool and fs_pool[0][2] == "0", f"stream buffers returned to the FS pool ({fs_pool})", out)
        m = re.search(r"pool puts refused \(stray or double free\): (\d+)", out)
        check(m and m.group(1) == "0", "no refused pool puts", out)
        out = cmd("stream", b"commits ", 10) + cmd("", b"zz", 1)
        print("    " + out.strip().splitlines()[-1])
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
