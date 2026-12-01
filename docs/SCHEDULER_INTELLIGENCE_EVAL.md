# Can the scheduler be made "intelligent" without losing speed or safety? (2026-12-01)

Evaluated after the 2026-12-01 scheduler work, with real Pi 1B
measurements from the latency probe (`latency`, kernel/rtprobe.vani),
`diagnose`, and test/realhw_load_bench.py.

## Where the scheduler stands now (real hardware)

| Scenario | Wake lateness avg | max | Deadline misses | Worst waits H/M/L |
|---|---|---|---|---|
| Before (old print path, print load) | 3300 us | 327 ms | yes | 946 / 1583 / 1535 ms |
| Now, idle | 30 us | 0.52 ms | 0 | 0 / 1 / 1 ms |
| Now, print flood | 30 us | 0.54 ms | 0 | 0 / 1 / 1 ms |
| Now, full WiFi/TLS/SD kernel upload (CPU 95%) | 37 us | 0.52 ms | 0 | 0 / 1 / 1 ms |

Idle CPU 1-2 %, 67 % of ticks skipped while idle (tickless + WFI).

What got it there was not cleverness but removing deterministic
blockers: a 50 ms ceiling-0 busy-wait in a demo task, printing under the
top priority ceiling, aging that let a priority-2 task reach priority 0,
per-interrupt verification work, and tick-quantized sleeps.

## Safety envelope any "intelligence" must respect

1. The hard-RT band (priorities 0-2) stays strictly fixed-priority and
   analyzable (test/schedulability_analysis.py). No learned input may
   change its order, deadlines or budgets.
2. Adaptive policies may only touch the best-effort band (priority 3:
   shell, GC/net, WiFi RX, UI, FS queue) and idle/power decisions, with
   hard clamps.
3. Inference has a fixed, WCET-gated cost and never runs in an ISR or
   the FIQ tick.
4. Every adaptive decision is observable (counters) and switchable off.

## Candidates, judged against the data

| Idea | Expected gain here | Risk | Verdict |
|---|---|---|---|
| ML idle-length prediction (Linux menu/teo style) | ~none: the ARM1176 has one idle state (WFI); tickless already sleeps until the next event; 85 % of skips end early because WiFi interrupts arrive anyway | low | **Skip** -- no deep C-states to choose between |
| Learned priorities / RL scheduler | negative for RT: breaks analyzability | high | **Reject** for the RT band |
| EWMA burst-length estimate per best-effort task -> adaptive RR quantum (short for interactive, longer for bulk) | small: best-effort contention is low (shell responds within one 10 ms quantum per runnable peer) | low | Worth it only once a measurement shows best-effort contention -- add a "shell response under load" probe first |
| Feedback-controlled aging rate (target max wait per best-effort task) | small today (starvation fixed); useful once more best-effort tasks exist (BLE host, desktop) | low | Good first adaptive feature when BLE lands |
| Tiny offline-trained decision tree to classify best-effort tasks (interactive vs bulk) from counters | marginal vs a hand-written rule on the same counters | medium (opaque) | **Prefer the explicit rule** |
| Admission control / online schedulability check when tasks are created (RTA from measured WCETs) | real: catches an overloaded RT band before deadlines are missed | low | **Recommended** non-ML "intelligence" |

## Recommendation

No ML in the scheduler on this hardware: there is nothing for it to
learn that the deterministic mechanisms do not already handle, and it
would cost analyzability -- the property that makes the numbers above
trustworthy. The worthwhile "smart" features are non-ML and measurable:

1. Online admission control: run the response-time analysis (the same
   math as test/schedulability_analysis.py) in the kernel when a task is
   created or its budget changes, using the measured per-task WCETs, and
   refuse (or flag) a set that is not schedulable.
2. When the BLE host and desktop add best-effort load: per-task burst
   EWMA driving an adaptive quantum and a feedback-controlled aging rate,
   clamped, best-effort band only, behind a switch -- with a new
   "interactive response under load" probe to prove it helps.

Remaining deterministic latency source to fix before any of this: SD
reads drain the controller FIFO inside an IRQ+FIQ-masked SWI, observed as
2.6-3.1 ms FIQ gaps (sdhost_drain_fifo_to_buffer). Not touched yet: it is
DharaFS's I/O path, it needs a long real-hardware stress run.
