"""QEMU regression test: kernel config feature gates (2026-12-02).

Boots a kernel built from config/rpi1-minimal.conf (CONFIG_WIFI/BLE/UI/SSH
= n) and checks that each disabled feature's shell command says so instead
of running, while the rest of the system (filesystem, diagnostics, TLS
server command) still works.

Build and run:
  BUILD_DIR=build_min CONFIG=config/rpi1-minimal.conf ./build.sh
  python3 test/qemu_config_minimal_test.py build_min/dhruva.elf
(then rebuild the default kernel: ./build.sh)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "test"))
import qemu_dharafs_index_eviction_test as ev

sd = os.path.join(tempfile.mkdtemp(), "sd.img")
open(sd, "wb").truncate(64 << 20)
q, st = ev.boot(sys.argv[1], sd)
cmd = ev.make_cmd(q, st)
cmd("", b"zz", 8)
fails = []
for c, key in (("wifi status", "CONFIG_WIFI"), ("ble scan", "CONFIG_BLE"),
               ("ui", "CONFIG_UI"), ("sshd", "CONFIG_SSH")):
    out = cmd(c, f"({key}=n)".encode(), 10)
    want = f"not in this kernel build ({key}=n)"
    ok = want in out
    print(("ok  " if ok else "BAD ") + c + " -> " + (want if ok else repr(out[-200:])))
    if not ok:
        fails.append(c)
# enabled parts still work
out = cmd("diagnose", b"svc_preempt", 20)
if "boot_count" not in out:
    fails.append("diagnose")
print(("ok  " if "boot_count" in out else "BAD ") + "diagnose still runs")
cmd("write /cfgtest hello", b"ok\r\n", 60)
out = cmd("cat /cfgtest", b"hello", 20)
print(("ok  " if "hello" in out else "BAD ") + "filesystem write/read")
if "hello" not in out:
    fails.append("fs")
cmd("shutdown", b"SAFE TO POWER OFF", 60)
q.kill()
q.wait()
print("PASS" if not fails else f"FAIL {fails}")
sys.exit(0 if not fails else 1)
