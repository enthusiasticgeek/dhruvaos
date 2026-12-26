"""Which QEMU tests cover a set of changed files (run_qemu_suite.py --changed).

For the edit-build loop only: the full suite still runs before every push.
Rules are path prefixes, first match wins per file. A changed file that no
rule covers -- or one under a FULL prefix (arch, board, HAL, the boot
sequence, build tools) -- selects the whole suite, so a gap in this table
costs time, never coverage. Docs select nothing. The quick tier is added
to any code change. Not visible here: a rebuilt compiler (vanic) -- run the full suite
after one.
"""
import os
import re
import subprocess

FULL = "FULL"

NET = ["qemu_mdns_test", "qemu_acd_test", "qemu_syslog_test", "qemu_wg_test", "qemu_wg_multi_test", "qemu_coap_test", "qemu_snmp_test", "qemu_ethrx_test", "qemu_tcp_cc_test", "qemu_sshd_test", "qemu_tcpsink_test", "qemu_net_icmp_test", "qemu_netfuzz_test", "qemu_dhcpdns_fuzz_test", "qemu_ipv6_test",
       "qemu_router_test", "qemu_protodemo_test", "qemu_kernel_upload_net_test", "qemu_time_test"]
TLS = ["qemu_mqtt_test", "qemu_mqtt_ha_test", "qemu_mqtt_qos_test", "qemu_clientfuzz_test", "qemu_tlsc_deep_fuzz_test"]
SSH = ["qemu_sshd_test", "qemu_console_login_test", "qemu_kernel_update_ssh_test", "qemu_heap_soak_test"]
FS = ["phase4_milestone", "qemu_dharafs_compact_crash_test", "qemu_dharafs_index_eviction_test",
      "qemu_dharafs_sustained_write_test", "qemu_dharafs_tier1_test", "qemu_dharafs_gc_test",
      "qemu_dharafs_tombstone_test", "qemu_bulk_test", "qemu_dstream_test", "qemu_sd_multiblock_test",
      "qemu_critconfig_cache_test", "qemu_critconfig_banks_test", "qemu_boot_count_test", "qemu_flight_recorder_test", "qemu_time_test"]
CONSOLE = ["qemu_console_line_test", "qemu_console_login_test", "qemu_shell_input_queue_test", "qemu_tasks_test",
           "qemu_sched_test", "qemu_flight_recorder_test"]
SCHED = ["qemu_sched_test", "qemu_tasks_test", "qemu_many_tasks_test", "qemu_shared_stress_test",
         "qemu_watchdog_health_test", "qemu_pagetables_test", "qemu_heap_soak_test", "qemu_console_line_test"]
UPDATE = ["qemu_update_pull_test", "qemu_kernel_upload_net_test", "qemu_kernel_upload_resumable_test", "qemu_kernel_update_ssh_test",
          "qemu_stage0_ota_test", "qemu_stage0_fallback_test", "qemu_devkey_test"]
BT = ["qemu_ble_loop_test", "qemu_ble_bonds_test", "qemu_bt_a2dp_test", "qemu_sbc_test"]
SECURITY = ["qemu_security_test", "qemu_protect_test", "qemu_console_login_test", "qemu_devkey_test",
            "qemu_critconfig_cache_test", "qemu_critconfig_banks_test"]

# (path prefix, tests or FULL); first match wins
RULES = [
    ("docs/", []), ("tutorials/", []), ("README", []), ("CHANGELOG", []), ("LICENSE", []),
    ("test/suite_select.py", []), ("test/run_qemu_suite.py", []), ("test/qemu_suite_times.json", []),
    ("test/realhw_", []), ("test/capture_", []), ("test/ap_client", []),
    # whole-system code: everything runs on it
    ("kernel/arch/", FULL), ("kernel/board/", FULL), ("kernel/hal/", FULL), ("kernel/config/", FULL),
    ("kernel/kernel_main.vani", FULL), ("kernel/core/runtime", FULL), ("kernel/core/state/", FULL),
    ("kernel/core/util", FULL), ("boot/", FULL), ("build.sh", FULL), ("tools/", FULL), ("linker", FULL),
    ("kernel/kernel_main_rpi4.vani", []), ("kernel/core/runtime_rpi4.vani", []),
    # networking (QEMU's network is CDC-ECM over USB)
    ("kernel/net/mcast", NET), ("kernel/net/mdns", NET),
    ("kernel/net/ipv6", NET), ("kernel/net/router", NET), ("kernel/net/uplink", NET),
    ("kernel/net/dns", NET), ("kernel/net/ntp", ["qemu_time_test", "qemu_ipv6_test"]),
    ("kernel/net/tls", NET + TLS), ("kernel/net/pki", NET + TLS), ("kernel/net/mqtt", NET + TLS),
    ("kernel/net/ssh", NET + SSH), ("kernel/net/scp", NET + SSH),
    ("kernel/net/", NET + ["qemu_mqtt_test", "qemu_mqtt_ha_test", "qemu_clientfuzz_test"]),
    ("kernel/drivers/net/", NET), ("kernel/drivers/usb/", NET + BT + ["qemu_ui_hid_test"]),
    ("kernel/wifi/", ["qemu_router_test", "qemu_sshd_test", "qemu_wpa3_test"]),
    ("kernel/crypto/", ["qemu_media_crypto_test", "qemu_devkey_test"] + SSH + TLS),
    ("kernel/services/mqtt_ha", NET + TLS),
    ("kernel/bt/", BT), ("kernel/services/audio", BT + ["qemu_audio_test"]), ("kernel/drivers/audio", ["qemu_audio_test"]),
    # storage
    ("kernel/fs/", FS), ("kernel/drivers/sd/", FS + ["qemu_stage0_fallback_test"]), ("kernel/core/dharafs_buf", FS),
    # console, scheduler, memory
    ("kernel/drivers/uart/", CONSOLE), ("kernel/core/console", CONSOLE), ("kernel/core/irqnote", CONSOLE),
    ("kernel/app/shell", CONSOLE + ["phase4_milestone", "qemu_security_test"]),
    ("kernel/core/sched", SCHED), ("kernel/core/hrtimer", SCHED + ["qemu_time_test"]), ("kernel/core/tlock", SCHED),
    ("kernel/core/health", SCHED), ("kernel/core/clock", SCHED + ["qemu_time_test"]),
    ("kernel/core/arena", SCHED), ("kernel/core/pmem", SCHED), ("kernel/core/msgq", SCHED),
    ("kernel/core/cred", SECURITY), ("kernel/core/hid_input", ["qemu_ui_hid_test"]), ("kernel/app/ui", ["qemu_ui_hid_test"]),
    # services
    ("kernel/services/update", UPDATE), ("kernel/services/gpio", ["qemu_gpio_test", "qemu_busdemo_test"]),
    ("kernel/drivers/gpio", ["qemu_gpio_test", "qemu_busdemo_test"]),
    ("kernel/services/critconfig", SECURITY), ("kernel/services/authstore", SECURITY),
    ("kernel/services/integrity", SECURITY), ("kernel/services/dhdl", ["phase4_milestone", "qemu_gpio_test"]),
    ("kernel/services/kernlog", CONSOLE + ["qemu_security_test"]), ("kernel/services/seclog", SECURITY + ["qemu_time_test"]),
    ("kernel/services/crashlog", ["qemu_flight_recorder_test", "qemu_protect_test"]),
    ("kernel/services/profile", SCHED), ("kernel/app/protodemo", ["qemu_protodemo_test"]),
    ("kernel/app/busdemo", ["qemu_busdemo_test"]), ("kernel/app/selftest", ["phase4_milestone", "qemu_bootdebug_test"]),
    # vendored kosh packages (vendor/README.md); unlisted ones select the full suite
    ("vendor/ber/", ["qemu_snmp_test"]), ("vendor/cbor/", ["qemu_coap_test", "qemu_update_pull_test"]), ("vendor/cose/", ["qemu_update_pull_test"]), ("vendor/suit/", ["qemu_update_pull_test"]), ("vendor/ssh/", SSH), ("vendor/tls13/", TLS), ("vendor/mqtt/", TLS), ("vendor/netstack/", NET),
    ("vendor/curve25519/", SSH + TLS), ("vendor/p256/", TLS + BT + ["qemu_wpa3_test"]), ("vendor/pki/", TLS + UPDATE),
    ("vendor/slhdsa/", UPDATE + TLS), ("vendor/crypto_hash/", UPDATE + SSH + TLS + ["qemu_wpa3_test", "qemu_snmp_test"]),
    ("vendor/chacha20_poly1305/", SSH), ("vendor/aes/", ["qemu_media_crypto_test"] + SSH + TLS + BT + ["qemu_wpa3_test", "qemu_snmp_test"]),
    ("vendor/galois/", FS), ("vendor/crc/", FS + NET), ("vendor/sbc/", BT), ("vendor/gpio/", ["qemu_gpio_test", "qemu_busdemo_test"]),
    ("kernel/app/ui_config", ["qemu_ui_hid_test"] + CONSOLE), ("kernel/app/audio_bench", ["qemu_audio_test"]),
]


def changed_files(ref):
    """Files differing from `ref` in the working tree, plus untracked ones."""
    out = subprocess.run(["git", "diff", "--name-only", ref], capture_output=True, text=True, check=True).stdout
    unt = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], capture_output=True, text=True, check=True).stdout
    return sorted(set(l for l in (out + unt).splitlines() if l.strip()))


def tests_for(files, all_tests, quick, test_dir="test"):
    """(selected test names, [(file, reason)]) -- selected is None for the full suite."""
    sel = set()
    why = []
    for f in files:
        if f in ("1", "nohup.out"):
            continue
        if f.startswith("test/") and f.endswith(".py"):
            name = os.path.basename(f)[:-3]
            hits = [name] if name in all_tests else []
            # a helper module: every test that imports it
            for t in all_tests:
                p = os.path.join(test_dir, t + ".py")
                if t != name and os.path.exists(p) and re.search(r"^\s*(import|from)\s+" + re.escape(name) + r"\b", open(p).read(), re.M):
                    hits.append(t)
            if hits or name.startswith(("qemu_", "phase4")):
                sel.update(hits)
                why.append((f, ", ".join(hits) or "no suite test"))
                continue
        rule = next((r for r in RULES if f.startswith(r[0])), None)
        if rule is None:
            why.append((f, "no rule -> full suite"))
            return None, why
        if rule[1] == FULL:
            why.append((f, "whole-system code -> full suite"))
            return None, why
        sel.update(rule[1])
        why.append((f, f"{len(rule[1])} tests" if rule[1] else "nothing"))
    if sel:
        sel.update(quick)   # any code change: the smoke tier too (docs alone run nothing)
    unknown = sel - set(all_tests)
    if unknown:
        raise SystemExit("suite_select: unknown test(s) in RULES: " + ", ".join(sorted(unknown)))
    return sel, why
