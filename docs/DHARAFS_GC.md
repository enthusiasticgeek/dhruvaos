# DharaFS compaction policy (RTOS) — 2026-12-13

## What went wrong

DharaFS is a log: every write appends a record, the newest record of a path
wins, and compaction copies each path's newest record to the front of the log
so the rest can be erased. A pass therefore costs O(live data).

Passes used to start on **occupancy**, not on garbage:

- writer assist: past half full, every append owed 8 compaction steps per
  block written (up to 256 steps, ~1 s, with the FS lock held);
- background (task_e): a pass whenever anything was written since the last
  one (bursts of 30 ms every 10 s, 200 ms every 500 ms past 3/4 full);
- ENOSPC: the failing writer ran a whole pass (up to 1000 steps) itself.

On the board (2026-12-13) live data sat at ~50% of the log. The periodic log
writers (profile, security log, kernel log; each line rewrites a 4 KB log
file) kept crossing the half-full line, and every few lines started a full
pass that rewrote ~3700 live blocks to free ~12. That ran for hours: the
shell's `ls` stalled for minutes, the kernel upload over Wi-Fi died, and the
SD card took ~3700 block writes per pass.

## Policy now

1. **Exact garbage accounting.** The directory index keeps each record's
   span (blocks). A new record (write, delete tombstone, or one replayed by
   the recovery / forward scan) that supersedes an indexed one adds the old
   span to a dead-block counter; compaction moving a record does not. When a
   pass completes, everything that was dead when it started is gone.
   Spans are unknown for entries loaded from the index snapshot or after an
   index overflow (LRU eviction); the count is then marked unknown until a
   completed pass re-establishes it.
2. **Gate on every fresh pass** (`dharafs_compact_worth_it`, used by the
   background, writer assist and ENOSPC paths alike): start only when at
   least 32 blocks are dead and either dead >= used/8 (write amplification
   at most ~9x) or free space < 1/8 of the log. Unknown count: once after an
   ENOSPC, or after max(64, used/8) blocks were written since the last pass.
3. **Bounded foreground work.** The writer assist is limited to 20 ms per
   append; the ENOSPC path to 50 ms, after which the write fails and the
   background finishes the pass.
4. **Delete reserve.** The last 16 log blocks take only tombstones, so a
   full log can always record a delete.
5. **Log rotation is a ring.** `dharafs_log_append_raw` reuses the names
   `<name>-0001 .. -000R` (R = retention) instead of a new name per
   rollover plus a delete. That removes one permanent tombstone per
   rollover and the old 9999-rollover limit.
6. `fsstat` prints used / dead / free blocks and the pass counters; the
   `diagnose` line shows outcome 6 = "not worth it".

## Known limits (next)

- **Tombstones are kept forever.** A tombstone is the newest record of its
  path, so compaction carries it like any live record. Dropping it is safe
  only once no older copy of the path can exist on the card, which needs a
  persistent proof that the pass that dropped those copies completed (the
  checkpoint generation also advances on recovery, so it is not that
  proof). Needs its own crash tests.
- **Log appends rewrite the whole generation file** (up to 4 KB = 9 blocks
  per line). Appending small records would cut log write traffic ~9x.
- **Cleaning cost ~ live data.** Segmenting the log and cleaning the
  segments with most dead space first would make the cost follow the dead
  data.
- **FS calls from real-time tasks.** Hard-RT tasks should hand FS work to a
  service task through a bounded queue rather than take the FS lock.

Test: `test/qemu_dharafs_gc_test.py`.
