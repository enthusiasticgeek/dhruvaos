#!/bin/sh
# 2026-12-27: qemu-system-arm with instruction counting: guest time advances
# 2^ICOUNT_SHIFT ns per instruction, so timer interrupts land at different
# points in the code for each N -- a different set of interleavings per N
# (not an exact replay: test input still arrives at host times; that would
# need QEMU record/replay).
# sleep=on: an idle guest's clock still follows the host's (timeouts work).
# Used through DHRUVA_QEMU_BIN (test/phase4_milestone.py).
exec qemu-system-arm -icount "shift=${ICOUNT_SHIFT:-1},sleep=on" "$@"
