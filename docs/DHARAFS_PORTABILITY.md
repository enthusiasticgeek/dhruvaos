# DharaFS portability: extracting it for use by other kernels

> 2026-12-01: `test/host_harness/` (a C test driver around a September
> snapshot of the kernel) was removed when DhruvaOS and DharaFS moved to
> vani end to end. Host-side coverage of the filesystem now comes from the
> standalone DharaFS repo's own vani host suites (round trip, hardening,
> fsqueue, tier 2, tier 3). References to the harness below are historical.


Scoped out on request (2026-09-05); **Tiers 1, 2, and 3 are now all built,
standalone, and verified**, in their own repository: `~/source/dharafs`
(Apache 2.0, kosh package `dharafs`). This document is the feasibility/effort analysis that
extraction was based on — every number below comes from grepping
`kernel/kernel_main.vani` directly, not estimated — updated in place where
the real extraction found the original analysis imprecise (see "Tier 1,
corrected" below). DhruvaOS's own `kernel/kernel_main.vani` has NOT been
migrated to consume the new package — that's a deliberate, separate,
not-yet-requested next step; this codebase's own DharaFS code is untouched.

## Bottom line

**Yes, and the hard part is already done by accident.** `test/host_harness`
already compiles DharaFS as plain, portable C (via `vanic emit
--backend=c`) with every hardware/OS-specific dependency swapped for a
small C stub file, and runs it clean under ASAN/UBSAN. That proves the
actual filesystem logic — record format, checksums, journaling,
permissions, verified I/O, media encryption — has no inherent
dependency on ARM, QEMU, or DhruvaOS's own scheduler. What's missing is
packaging: turning "code that happens to be portable" into "a real,
consumable library another project can depend on."

## The real dependency surface (measured, not guessed)

`kernel_main.vani` is 27,841 lines total. 104 `dharafs_*` functions
span 3,655 of them (~13%). Scanning every one of those 104 function
bodies for calls to anything outside DharaFS itself finds exactly 135
distinct external identifiers, which fall into six groups:

| Group | Count | Real dependency? |
|---|---|---|
| Block-device read/write | 9 | **Yes — the one real seam.** `dharafs_state_get_block_dev`/`_set` plus 3 backend implementations (SDHOST/USB-MSD/host-virtual-disk) and one address helper. A consumer needs exactly a `read_block(n) -> status` / `write_block(n, buf) -> status` pair; DhruvaOS's own 3-way backend dispatch is convenience, not a requirement. |
| DharaFS's own scratch/state accessors | 39 | **Mechanical, not risky.** All are `get`/`set` one-liners backing scratch buffers — a workaround for vani not having persistent top-level state holding buffer pointers. Trivially reimplementable as one-line C statics (this is exactly what the former C host harness's `host_stubs.c` did for all of them, before it was removed on 2026-12-01). |
| dirindex/fsqueue/snapshot state | 53 | **Corrected during extraction — only fsqueue is actually cuttable.** A precise brace-matching dependency pass (the original scan's "next top-level `fn`" boundary heuristic over-attributed trailing comment blocks to the wrong function) found dirindex and snapshot are woven directly into core functions (`dharafs_append_raw`, `dharafs_delete_raw`, `dharafs_find_latest_block_raw`, `dharafs_init`) — but with a provably-safe fallback (a dirindex miss just means the same linear log scan the code always did), making them **safer to include than to surgically remove**. Only the 7 `dharafs_queue_*` functions have a genuine hard dependency (scheduler primitives) and are cleanly separable. The extracted package therefore ships dirindex + snapshot and omits only fsqueue. |
| Allocator/string/buffer utilities | 12 | **One real dependency (`dhruva_alloc_bytes`), the rest is pure logic.** `buf_read/write_byte`, `str_len_bytes`, `wrapping_mul`, etc. have zero OS coupling and can be copied verbatim. Only the allocator itself needs a real shim — see "Correctness and performance" below for why DhruvaOS's own allocator specifically must **not** be copied along with it. |
| Crypto primitives | 8 | **Pure algorithms, already independently verified.** ChaCha20-Poly1305, SHA-256, PBKDF2 — the exact same functions this project's own TLS 1.3 stack uses, checked byte-exact against real reference implementations before ever being trusted here. Only needed if the media-encryption/verified-I/O features come along. |
| Scheduler/task primitives | 2 | **Optional — only the FS queue uses them.** `current_eff_prio`/`current_task_get`. Disappears entirely if the priority-queue feature is cut. |
| UART/logging | 3 | **Real but trivial.** `uart_puts`/`uart_putc`/`uart_put_hex32` — three functions, needs a log-sink shim (or a real no-op for a build that wants silence). |

## Extraction mechanism: this is what kosh packages are for

vani-compiler already has a shipped (2026-07-21, all 6 phases, 12
published packages) namespaced package system (`kosh`): a `vani.toml`
manifest, `[deps]` entries each wrapped in their own module namespace,
transitive resolution, cycle detection, a real lockfile. This is
*exactly* the mechanism for "reusable vani code another project
depends on" — extracting DharaFS means packaging it as a kosh package,
not inventing a new file-splitting scheme.

The interface a consuming project (another kernel, or a from-scratch
one) would implement is unchanged from what DhruvaOS itself already
does: a set of `extern "C" fn` declarations that get satisfied by
whatever the final native-toolchain link step provides — hand-written
assembly on bare metal, a thin C shim on a hosted kernel, or (as
`host_harness` already proves) plain host-process C stubs for testing.
Nothing about this crosses a language boundary DharaFS doesn't already
cross today.

## Correctness and performance: what does and doesn't need care

**Low risk, unchanged:** the on-disk record format, checksums,
journaling/transaction logic, and permission checks don't move at all
in this plan — they're the same vani source, compiled the same way,
already regression-tested by this project's own battery
(`phase4_milestone.py`, `power_yank.py`'s 70/70 torn-write sweep,
`host_harness`'s ASAN/UBSAN-clean run). Extraction is a packaging
change, not a rewrite of filesystem logic.

**One real design decision, not a risk:** `dhruva_alloc_bytes` is a
deliberate *never-free* bump allocator — correct for DhruvaOS's own
"boot once, run forever, nothing meaningfully returns memory" model,
and actively wrong to copy verbatim into a general-purpose kernel that
expects to reclaim memory. The shim a consumer provides for this one
function is the actual interesting engineering work here, not a
mechanical stub — it needs to match the *signature* DharaFS expects
(a flat `size -> pointer` allocator with no free/realloc calls from
DharaFS's own side, confirmed by grep: DharaFS never calls anything
resembling `free`), while the target kernel is free to back that with
a real slab/heap allocator underneath.

**Performance:** nothing in the extraction touches the hot path (block
read/write, checksum, record parse) — those stay exactly as fast as
they are today, since the code doesn't change, only what's linked
around it does. The one place performance could regress is if a
target kernel's own block-device shim adds overhead DhruvaOS's direct
SDHOST/USB-MSD calls don't have (e.g., going through a generic VFS/
block-layer indirection) — that cost belongs to the target kernel's
own integration, not to anything in DharaFS itself.

## Phased scope

- **Tier 0 (already done, zero new work):** `test/host_harness` *is*
  a working proof that DharaFS's core logic compiles and runs
  correctly as portable C, decoupled from ARM/QEMU/the scheduler.
  Nothing to build here, just worth knowing it already exists.
- **Tier 1 — DONE, `~/source/dharafs`, corrected scope:** 90 core
  `dharafs_*` functions — `dharafs_init`/`_append`/`_read`/`_delete`/
  `_rename`/`_stat`/permissions/attributes/append-only-log, **plus**
  the hashed directory index and snapshots (see corrected dependency
  table above — these turned out safer to keep than to cut). Cuts
  fsqueue (7 functions, genuine scheduler dependency) and the
  SHA-256-verified-companion-file / AEAD-metadata crypto-tier
  functions (6 functions with zero remaining callers once cut, plus
  their 2 thin public wrappers). Shim surface: 9 real externs — block
  I/O (2), allocator (1), logging (3), an optional stubbable
  media-encryption hook (3) — plus ~80 mechanical scratch/dirindex/
  snapshot accessors, all provided by a bundled portable C runtime
  (`runtime/dharafs_runtime.c`) so most consumers never reimplement
  them. Verified via a real standalone round trip (init/append/read/
  overwrite/rename/delete against an in-memory disk), clean under
  ASAN/UBSAN. No crypto, no scheduler dependency at all.
- **Tier 2 — DONE, `~/source/dharafs`:** real ChaCha20-Poly1305 AEAD
  media encryption (`src/media_crypto.vani`, ported from this
  project's own round 69) and SHA-256-verified companion-file I/O
  (`src/verified_io.vani`, ported from round 48), plus the SHA-256/
  HMAC-SHA256/PBKDF2-HMAC-SHA256/ChaCha20/Poly1305 primitives they
  need (`src/crypto.vani`, ported from rounds 41/67). Architected as
  composable add-ons rather than a monolithic addition to Tier 1's own
  `src/lib.vani`: `src/core.vani` (the actual FS logic, factored out of
  Tier 1's file unchanged) never declares the media-encryption hook
  itself, so four entry points build from the same shared core —
  `lib.vani` (Tier 1, hook stays a consumer-provided extern),
  `lib_encrypted.vani` (+ real encryption only), `lib_verified.vani`
  (+ verified I/O only), `lib_tier2.vani` (both). Key management is
  loosely coupled too: unlike this project's own hardcoded passphrase
  (an honest, still-true limitation — no hardware key store here
  either), the package's own `dharafs_crypto_key_init` takes
  passphrase/salt/iterations as real parameters, and fails closed
  (rather than using an all-zero key) if a consumer enables encryption
  without ever calling it. Verified via known-answer tests against
  Python's `hashlib`/`hmac` (SHA-256/HMAC/PBKDF2) and the real
  `cryptography` library (ChaCha20-Poly1305 AEAD, including tag- and
  ciphertext-tamper rejection), a full media-encryption round trip
  (two-time-pad fix + tamper detection) at both the raw-block and
  whole-file API levels, a verified-I/O round trip with tamper
  detection, and a combined encryption+verified-I/O composition test —
  all four entry points ASAN/UBSAN-clean, with Tier 1's own test
  re-verified unaffected by the core.vani/lib.vani split this required.
  Still zero scheduler dependency.
- **Tier 3 — DONE, `~/source/dharafs`:** the priority-aware FS request
  queue (8 `dharafs_queue_*` functions, `src/fsqueue.vani`, ported from
  this project's own `kernel_main.vani`/`kernel/fs/state/fsqueue_state.vani`). Of
  those 8, only `dharafs_queue_submit` (the `Str` convenience wrapper)
  has an actual scheduler dependency — `current_eff_prio`/
  `current_task_get`, tagging each request with the calling task's
  real priority; every other function takes priority/task_id as
  explicit parameters and has zero scheduler dependency, confirmed by
  a dedicated test exercising all of them (priority ordering with FIFO
  tie-breaking checked against the live filesystem, full-queue and
  oversized-request rejection, delete-via-queue) without needing a
  real scheduler for almost any of it. `fsqueue.vani` `use`s
  `core.vani` directly (not `lib.vani`), the same composable-entry-
  point pattern Tier 2 established — two new entry points,
  `lib_queued.vani` (queue only) and `lib_tier3.vani` (queue +
  encryption + verified I/O, the full matrix), each with its own
  matching runtime file. A composition test confirms all three
  additions link and run together with zero conflict, including one
  real cross-feature check: a write dispatched through the queue is
  transparently encrypted at rest, exactly like a direct
  `dharafs_append` call. All entry points and tests re-verified
  passing, including under ASAN/UBSAN. This closes the DharaFS
  extraction's own scoped roadmap — Tiers 1 through 3 are all done.

## What this plan deliberately does not do

No attempt to make the extraction "generic for any hypothetical future
kernel" — that's speculative design against requirements that don't
exist yet, the same discipline this project applies everywhere else.
If a real second consumer shows up, build exactly the shim it needs;
until then this document is the answer to "is it feasible," not a
commitment to build Tier 1-3 speculatively.

## Open question — checked

Whether vani has grown genuine persistent top-level state (removing
the need for the scratch-accessor `.S`/C one-liners entirely) was
checked directly (`static counter: i64 = 0;` at top level) against the
current vani-compiler before starting Tier 1: still a hard parse error
("expected 'use', 'intent', 'struct', or 'fn'"). The scratch-accessor
pattern remains a real, permanent necessity, not a stale workaround —
it's exactly what `runtime/dharafs_runtime.c` implements for the new
package.

## See also

- `docs/DHARAFS_MANUAL.md` — how DharaFS works as used by DhruvaOS today.
- `docs/PORTING.md` — the other portability axis (DhruvaOS itself to
  different *hardware*, not a subsystem to a different *kernel*).
- `test/host_harness/` — the existing proof-of-portability this whole
  analysis leans on.
