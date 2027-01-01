#!/usr/bin/env python3
"""Run the QEMU regression suite in parallel.

Each test boots its own QEMU (single-threaded emulation, mostly waiting),
so running them one after another left most of the PC idle: ~45 minutes
for the full suite (2026-12-06). This runs N at a time, longest first, and
prints one line per test plus the failing checks.

Every test uses its own temp directory and its own fixed host ports
(sshd 22222/22224, heap soak 22223, congestion 22227, ACD segment 21534/21535, syslog 15514/15515, WireGuard 51830, tcpsink 5555, kernelupload 4433, stage0
OTA 4434, NTP 12301/12302/12311, MQTT 11893/18893 clientfuzz, 11897 Home
Assistant), so they can run side by side. A new test
with a fixed host port must not reuse one of these.

Usage:
  python3 test/run_qemu_suite.py                 # full suite, 3 at a time
  python3 test/run_qemu_suite.py --quick         # smoke tier (~5 min) while iterating
  python3 test/run_qemu_suite.py --changed       # tests covering files changed since HEAD (+ quick tier)
  python3 test/run_qemu_suite.py --changed origin/master --list   # what would run, and why
  python3 test/run_qemu_suite.py -j 2 --logs DIR qemu_sshd_test qemu_time_test
Exit status 0 only if every selected test passed. Run the FULL suite before
every push; --quick and --changed are for the edit-build loop
(test/suite_select.py maps files to tests; an unmapped file runs everything).
Tests start longest first, by the durations the last runs measured
(test/qemu_suite_times.json, updated after each run; the table's own
minutes are the fallback for a test with no measurement yet).
"""
import argparse
import concurrent.futures
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import json
import time

import suite_select

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (test, extra args after the ELF, minutes measured 2026-12-06 with -j 3) --
# ordered longest first so the long ones do not end up running alone.
TESTS = [
    ("qemu_heap_soak_test", [], 10.0),   # 5 min alone; slowest under parallel load (SSH logins)
    ("qemu_dharafs_compact_crash_test", [], 6.4),
    ("phase4_milestone", [], 4.0),
    ("qemu_gpio_test", [], 3.9),
    ("qemu_time_test", [], 3.5),
    ("qemu_dharafs_index_eviction_test", [], 1.1),
    ("qemu_bootdebug_test", [], 4.0),   # boot debug on + reboot: ~90 early-boot self-tests, none may FAIL
    ("qemu_media_crypto_test", [], 2.6),
    ("qemu_ui_hid_test", [], 1.8),
    ("qemu_console_login_test", [], 1.8),
    ("qemu_security_test", [], 1.7),
    ("qemu_watchdog_health_test", [], 1.0),   # 2026-12-18: watchdog fed only while no task is hung; `fault deadlock` reported
    ("qemu_stage0_ota_test", ["build/stage0.img"], 1.5),
    ("qemu_kernel_upload_net_test", [], 1.4),
    ("qemu_update_pull_test", [], 2.0),    # 2026-12-25: `update pull`: HTTPS + signed SUIT manifest, IPv4 + IPv6, 12 refusals
    ("qemu_critconfig_cache_test", [], 1.4),
    ("qemu_critconfig_banks_test", [], 4.5),   # 2026-12-24: config store bank 1 (62 entries): fill, reboot, corrupt copies; run with --old-elf by hand for the rollback check
    ("qemu_boot_count_test", [], 1.3),
    ("qemu_protect_test", [], 1.3),
    ("qemu_devkey_test", [], 1.0),
    ("qemu_sd_multiblock_test", [], 1.0),
    ("qemu_sshd_test", [], 1.0),
    ("qemu_shell_input_queue_test", [], 0.9),
    ("qemu_tcpsink_test", [], 0.6),
    ("qemu_net_icmp_test", [], 1.0),   # ICMP port unreachable out (rate-limited), unreachable in ends a DNS wait
    ("qemu_stage0_fallback_test", [], 0.3),
    ("qemu_sched_test", [], 1.5),
    ("qemu_dharafs_sustained_write_test", [], 1.5),
    ("qemu_dstream_test", [], 2.0),
    ("qemu_flight_recorder_test", [], 1.5),
    ("qemu_bulk_test", [], 2.5),
    ("qemu_netfuzz_test", [], 2.5),        # 2026-12-21: seeded malformed SSH / TLS ClientHello input, no fault, servers still answer
    ("qemu_dharafs_tier1_test", [], 2.0),  # 2026-12-21: clean shutdown -> Tier 1 boot; power cut after it -> not Tier 1, nothing lost
    ("qemu_audio_test", [], 1.5),          # 2026-12-21: `audio` tone / WAV from /bulk (QEMU: clock-paced stand-in for the PWM)
    ("qemu_protodemo_test", [], 0.6),      # 2026-12-21: `protodemo` -- the custom TCP protocol template the tutorial walks through
    ("qemu_busdemo_test", [], 0.6),        # 2026-12-21: SPI / I2C by bit-banging (`busdemo`, float/low), the tutorial's shell + vani forms
    ("qemu_kernel_update_ssh_test", [], 8.0),   # 2026-12-22: update with no serial: SSH-started upload, window, trial boot confirm + revert
    ("qemu_mqtt_ha_test", [], 2.0),        # 2026-12-24: Home Assistant discovery from a background task (own stream context) beside sshd; IPv4+IPv6, login, retained, offline will
    ("qemu_mqtt_test", [], 2.0),           # 2026-12-22: MQTT to a real broker (Mosquitto on the PC): plain, TLS 1.3, mTLS; SKIP without mosquitto
    ("qemu_clientfuzz_test", [], 3.0),     # 2026-12-22: hostile MQTT broker + TLS server answer the board's `mqtt` client; no fault
    ("qemu_tlsc_deep_fuzz_test", [], 4.0), # 2026-12-23: TLS client vs a server holding a TRUSTED cert: post-signature stages fuzzed, each refused at its stage
    ("qemu_mqtt_qos_test", [], 1.5),       # 2026-12-22: QoS 0/1/2 against a scripted broker: retransmits, PUBREL repeats, lost acks, window
    ("qemu_shared_stress_test", [], 2.5),  # 2026-12-22: `app start bank`: 4 workers + auditor, nested ceiling sections, no lost update / deadlock; racy run caught
    ("qemu_many_tasks_test", [], 1.5),     # 2026-12-22: `app start swarm 48`: slots 16-63 all used, rate-monotonic bands, no misses, 49th refused
    ("qemu_ipv6_test", [], 1.5),           # 2026-12-23: IPv6: SLAAC/DAD/router, ping6, hostile frames, firewall decisions (selftest)
    ("qemu_wg_test", [], 3.0),             # 2026-12-25: WireGuard client vs an independent Python peer: handshake, ping + syslog through the tunnel, replay/forgery/cryptokey routing, reboot
    ("qemu_wg_multi_test", [], 3.0),       # 2026-12-25: WireGuard several peers, the board as responder, longest-prefix routing, replay, slots, reboot
    ("qemu_coap_test", [], 2.0),           # 2026-12-25: CoAP server (RFC 7252): discovery, resources, CON/NON, duplicates, error codes, ping/RST, IPv6, multicast, aiocoap if installed
    ("qemu_snmp_test", [], 3.0),           # 2026-12-26: SNMPv3 agent: USM authPriv (SHA-256 + AES), discovery, walk, GetBulk, refusals/reports, net-snmp + pysnmp, IPv6, reboot (engineBoots)
    ("qemu_wpa3_test", [], 3.0),           # 2026-12-26: WPA3-SAE + PMF on the AP: a whole simulated station (`wifi ap selftest`), J.10 vectors, security setting kept
    ("qemu_ethrx_test", [], 1.5),          # 2026-12-25: wired NIC interrupt-driven receive ring (DWC2 channel 4): ARP at once with sshd off
    ("qemu_syslog_test", [], 2.0),         # 2026-12-25: remote syslog: RFC 5424 over UDP to listeners on the PC, IPv4 + IPv6, kept across reboot
    ("qemu_acd_test", [], 1.5),            # 2026-12-25: RFC 5227 address conflict detection: probe, decline, announce, defend (raw segment beside slirp)
    ("qemu_dhcpdns_fuzz_test", [], 9.0),   # 2026-12-26: hostile DHCP OFFER/ACK and DNS (IPv4+IPv6) replies from a raw peer; DHCP restarts after a NAK
    ("qemu_overrun_test", [], 2.5),        # 2026-12-27: overrun supervisor: an evicted task runs again after one cooldown; voluntary sleeps left alone (`fault nap`)
    ("qemu_boot_cmds_test", [], 3.0),      # 2026-12-27: commands from the shell's first answer through the busy first minutes (scan, config, trial confirm)
    ("qemu_wakestorm_test", [], 1.5),      # 2026-12-27: event waits: 10k wakes in 20 s, none lost, no plain sleep cut short, health gate silent
    ("qemu_ssh_storm_test", [], 2.0),      # 2026-12-31: silent TCP probes storm sshd: every login gets in; a live session is never dropped
    ("qemu_mic_test", [], 1.5),            # 2026-12-31: microphone (audio_in_*): level meter, WAV recording, UDP stream v4/v6, CAP_MIC, DMA claims
    ("qemu_listen_test", [], 1.5),         # 2026-12-31: `audio listen`: a stream from the PC played on the jack; loss, reorder, v4/v6, `from`
    ("qemu_i2c_spi_test", [], 1.0),        # 2027-01-01: I2C (BSC1) + SPI0 controllers: EEPROM, RTC, SPI flash; pins held; CAP_GPIO; long lines refused
    ("qemu_wgpq_test", [], 3.0),           # 2027-01-01: post-quantum WireGuard PSKs (`wg pq`, ML-KEM-768) vs test/wgpq_peer.py; scp key exchange, rotation, reboot, IPv6
    ("qemu_vad_test", [], 1.5),            # 2027-01-01: voice activity detection: `audio vad`, speech-only stream v4/v6 (pre-roll, start/end flags)
    ("qemu_voice_loop_test", [], 1.5),     # 2027-01-01: the assistant loop end to end: mic -> VAD -> PC (echo) -> `audio listen`, half duplex
    ("qemu_tcp_cc_test", [], 3.0),         # 2026-12-24: TCP congestion control (NewReno, RFC 6298 timer): selftest vectors, scp under tx/rx loss
    ("qemu_mdns_test", [], 1.5),    # 2026-12-24: mDNS/DNS-SD + IGMP/MLD on a raw segment (dgram netdev hubbed with slirp)

    ("qemu_tasks_test", [], 3.0),          # 2026-12-22: message queues + event flags (ipc selftest), the tutorial's apps, /config/startup
    ("qemu_router_test", [], 0.6),         # 2026-12-22: internet through the board: forwarding + NAT (`router test`), UDP/TCP to the PC
    ("qemu_pagetables_test", [], 1.5),
    ("qemu_console_line_test", [], 0.8),
    ("qemu_kernel_upload_resumable_test", [], 1.0),
    ("qemu_ble_loop_test", [], 1.5),
    ("qemu_ble_bonds_test", [], 1.5),
    ("qemu_sbc_test", [], 2.0),
    ("qemu_bt_a2dp_test", [], 2.0),  # classic BT + A2DP loopback: SSP, L2CAP, SDP, AVDTP, 300 SBC media packets
    ("qemu_dharafs_gc_test", [], 4.0),
    ("qemu_dharafs_tombstone_test", [], 4.0),  # tombstones retired after a completed pass; crash cycles never resurrect  # compaction only when worth it; bounded writes; ring log rotation; delete reserve       # Bluetooth SBC/mSBC codec: digest = host build, SNR, bench
]
# tests that save the full guest console when asked (some only on failure):
# set for every test, so a failure in a parallel run can be diagnosed
GUESTLOG_VARS = ("SOAK_GUESTLOG", "UI_GUESTLOG", "SSHD_GUESTLOG", "PROTECT_GUESTLOG", "GUESTLOG_LIVE")
# fast, broad: boot + shell + SD/DharaFS + security + network/SSH
QUICK = {"phase4_milestone", "qemu_shell_input_queue_test", "qemu_boot_count_test",
         "qemu_security_test", "qemu_protect_test", "qemu_sshd_test", "qemu_tcpsink_test", "qemu_sched_test"}


# per-test time limits beyond --timeout (minutes)
LONG_TIMEOUT = {"qemu_heap_soak_test": 40, "qemu_kernel_update_ssh_test": 30, "qemu_clientfuzz_test": 30, "qemu_tlsc_deep_fuzz_test": 30}


RUNNING = set()   # process-group ids of tests in flight
TIMES = os.path.join(ROOT, "test", "qemu_suite_times.json")


def load_times():
    try:
        return json.load(open(TIMES))
    except (OSError, ValueError):
        return {}


def save_times(measured):
    # passed tests only (a failure or timeout says nothing about the normal
    # duration); kept per test, the newest measurement wins
    t = load_times()
    t.update({k: round(v, 2) for k, v in measured.items()})
    with open(TIMES + ".tmp", "w") as f:
        json.dump(dict(sorted(t.items())), f, indent=1)
        f.write("\n")
    os.replace(TIMES + ".tmp", TIMES)


def _stop_all(signum, frame):
    # the runner itself stopped (Ctrl-C, timeout, kill): take the tests and
    # their QEMUs down too -- each runs in its own session, so nothing else
    # would, and an orphaned QEMU keeps its host port
    for pg in list(RUNNING):
        try:
            os.killpg(pg, signal.SIGKILL)
        except ProcessLookupError:
            pass
    os._exit(130)


FAULT_MARKERS = ("FATAL:", "Data Abort", "Prefetch Abort", "Undefined Instruction", "SENTINEL",
                 "contained:", "alignment fault", "panic caller", "index out of bounds", "integer overflow")
# tests that fault on purpose (memory protection / page-table / security probes)
EXPECTS_FAULTS = {"qemu_protect_test", "qemu_pagetables_test", "qemu_security_test"}


def run_one(name, extra, elf, logdir, timeout_s):
    timeout_s = max(timeout_s, LONG_TIMEOUT.get(name, 0) * 60)
    if name in ("qemu_stage0_fallback_test", "qemu_kernel_update_ssh_test"):
        argv = ["build/stage0.elf", os.path.join(logdir, "dhruva_real_hw.img")]
    else:
        argv = [elf] + extra
    log = os.path.join(logdir, name + ".log")
    # 2026-12-24: everything the test creates with tempfile (SD images,
    # 11-64 MB each) goes into one directory, removed after a pass (kept
    # after a failure, for debugging). Before, every run left them in /tmp
    # -- a RAM-backed tmpfs here -- until it filled up.
    ttmp = tempfile.mkdtemp(prefix=name + "_")
    t0 = time.time()
    with open(log, "wb") as f:
        # own process group: on a timeout the test's QEMU dies with it (an
        # orphaned QEMU kept its host port and broke the next run's test)
        p = subprocess.Popen([sys.executable, os.path.join("test", name + ".py")] + argv, cwd=ROOT,
                             stdout=f, stderr=subprocess.STDOUT, start_new_session=True,
                             env=dict(os.environ, DHRUVA_TEST_TMP=ttmp, TMPDIR=ttmp,
                                      **{k: os.path.join(logdir, name + ".guest.log") for k in GUESTLOG_VARS}))
        RUNNING.add(p.pid)
        try:
            rc = p.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            rc = 124
        try:
            os.killpg(p.pid, signal.SIGKILL)   # leftovers, also after a normal exit
        except ProcessLookupError:
            pass
        p.wait()
        RUNNING.discard(p.pid)
    took = time.time() - t0
    text = open(log, errors="replace").read()
    fails = [l for l in text.splitlines() if l.startswith("[FAIL]")]
    # 2026-12-22: a test whose own checks pass can still have crashed a task
    # or tripped a kernel guard on the way (the user-mode CP15 read that
    # stopped the shell; the early-boot SENTINEL). Any fault marker in the
    # test's log or the guest log fails it, except in the tests that cause
    # faults on purpose.
    glog = os.path.join(logdir, name + ".guest.log")
    gtext = open(glog, errors="replace").read() if os.path.exists(glog) else ""
    if name not in EXPECTS_FAULTS:
        for marker in FAULT_MARKERS:
            hit = next((l for l in (text + "\n" + gtext).splitlines() if marker in l), None)
            if hit is not None:
                fails.append(f"[FAIL] unexpected fault in the guest log: {hit.strip()[:160]}")
                if rc == 0:
                    rc = 98
                break
    if rc == 0:
        shutil.rmtree(ttmp, ignore_errors=True)
    else:
        fails.append(f"[INFO] the test's temporary files are kept in {ttmp}")
    return name, rc, took, fails, log


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tests", nargs="*", help="test names (default: all, or the --quick tier)")
    ap.add_argument("-j", "--jobs", type=int, default=3, help="tests at a time (default 3: leaves a core for the host side)")
    ap.add_argument("--quick", action="store_true", help="smoke tier only")
    ap.add_argument("--changed", nargs="?", const="HEAD", default=None, metavar="REF",
                    help="tests covering the files changed since REF (default HEAD, uncommitted + untracked included), plus the quick tier")
    ap.add_argument("--list", action="store_true", help="print the selection (and with --changed, why) without running")
    ap.add_argument("--elf", default="build/dhruva.elf")
    ap.add_argument("--logs", default=None, help="directory for per-test logs (default: a new temp dir)")
    ap.add_argument("--timeout", type=int, default=1200, help="seconds per test (default 1200)")
    a = ap.parse_args()

    sel = [t for t in TESTS if (not a.tests or t[0] in a.tests or t[0] + ".py" in a.tests) and (not a.quick or t[0] in QUICK)]
    if a.changed is not None:
        files = suite_select.changed_files(a.changed)
        pick, why = suite_select.tests_for(files, [t[0] for t in TESTS], QUICK, os.path.join(ROOT, "test"))
        for f, r in why:
            print(f"  {f}: {r}")
        if pick is not None:
            sel = [t for t in sel if t[0] in pick]
        print(f"--changed {a.changed}: {len(files)} file(s) -> " + ("the full suite" if pick is None else f"{len(sel)} tests"))
    times = load_times()
    sel.sort(key=lambda t: -times.get(t[0], t[2]))   # longest first: no long test left running alone at the end
    if a.list:
        est = sum(times.get(n, m) for n, _, m in sel)
        for n, _, m in sel:
            print(f"  {times.get(n, m):5.1f} min  {n}")
        print(f"{len(sel)} tests, ~{est:.0f} test-minutes, ~{est / a.jobs:.0f} min at -j {a.jobs}")
        return 0
    unknown = set(x.removesuffix(".py") for x in a.tests) - set(t[0] for t in TESTS)
    if unknown:
        print("unknown test(s): " + ", ".join(sorted(unknown)))
        return 2
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _stop_all)
    logdir = os.path.abspath(a.logs or tempfile.mkdtemp(prefix="qemu_suite_"))
    os.makedirs(logdir, exist_ok=True)
    # the stage0 fallback and SSH update tests boot the raw image of the ELF
    # under test. 2026-12-24: made in the log directory -- it used to
    # overwrite build/dhruva_real_hw.img, the image the board deploy sends,
    # so `--elf <another build>` silently swapped the deploy image.
    subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", a.elf, os.path.join(logdir, "dhruva_real_hw.img")],
                   cwd=ROOT, check=True)
    print(f"{len(sel)} tests, {a.jobs} at a time, logs in {logdir}", flush=True)
    t0 = time.time()
    results = []
    measured = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = [ex.submit(run_one, n, e, a.elf, logdir, a.timeout) for n, e, _ in sel]
        for fu in concurrent.futures.as_completed(futs):
            name, rc, took, fails, log = fu.result()
            results.append((name, rc))
            if rc == 0:
                measured[name] = took / 60
            print(f"{'PASS' if rc == 0 else 'FAIL'} {name} rc={rc} {took / 60:.1f} min", flush=True)
            for l in fails[:6]:
                print("     " + l, flush=True)
    bad = [n for n, rc in results if rc != 0]
    if measured:
        save_times(measured)
    print(f"{len(results) - len(bad)}/{len(results)} passed in {(time.time() - t0) / 60:.1f} min" + (": FAILED " + " ".join(bad) if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
