# Experiment Report — `exp01-b2b-py`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **API response models:** `deepseek-flash`
- **Harness commit / dirty:** `3885e8f`, `676f1ac` / `False`
- **Records logged:** 24 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** [snapshot/](snapshot/)
- **Run branches:** `exp01-b2b-py/path-a/run-01`

## Human Notes

<!-- HUMAN_NOTES_START -->
### Scope vs. Broader Thesis
- **Narrowed scope for cost/runtime tractability:** While the broader blog thesis covers distributed systems, multi-component interactions over a network/internet, safe rollouts across interacting components, and both AI-generated greenfield and pre-existing real legacy monoliths, this experiment intentionally isolates **the internal evolution of a single in-process, greenfield, in-memory Python monolith** (`b2b_retail`) built by a **cold-start** `deepseek-flash` agent on each task (no shared memory across tasks, no symbol/call-graph index).
- **Thesis signals measured vs. deferred:**
  - *Measured here:* external black-box behavior (`T01–T24`), extension cost (`cost_usd`, tokens, iterations, tool round-trips), failure/regression events, boot failures, and internal structural decay (file/function size, cyclomatic complexity, duplication, coupling).
  - *Deferred to future experiments:* real legacy/brownfield codebases, distributed/networked components, safe multi-component rollouts, compiled multi-file languages (Java/Go/TypeScript), stronger reasoning models, and warm-memory / codebase-graph tooling.

### Path & Branch Directory
| Path / Run | Tasks | Treatment | GitHub Branch (Inspect Diffs) |
| --- | --- | --- | --- |
| `path-a` (`run-01`) | `T01–T24` | Pragmatic architecture-agnostic engineering guide (`path_a_guide.md`, living `ARCHITECTURE.md`); `T01–T09` on `676f1ac`, `T10–T24` on `3885e8f` (auto pre-submit `smoke_check`, zero hard numeric caps) | [exp01-b2b-py/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py/path-a/run-01) |
| *(Companion)* `exp01-b2b-py-t30` `path-b` | `T01–T30` | Natural default baseline (no guide), includes `T01–T24` comparison | [exp01-b2b-py-t30/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-b/run-01) |
| *(Companion)* `exp01-b2b-py-t30` `path-a` | `T25–T30` | Continues this `T24` checkpoint through `T30` | [exp01-b2b-py-t30/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-a/run-01) |
| *(Companion)* `exp01-b2b-py-t37` `path-b` | `T31–T37` | `path-b` full extension through `T37` (`8M` cap) | [exp01-b2b-py-t37/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-b/run-01) |
| *(Companion)* `exp01-b2b-py-t37` `path-a` | `T31` (stalled) | `path-a` `8M` cap stall on `T31` | [exp01-b2b-py-t37/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-a/run-01) |
| *(Companion)* `exp01-b2b-py-t37-16m` `path-a` | `T31–T37` | `path-a` full extension through `T37` (`16M` cap) | [exp01-b2b-py-t37-16m/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37-16m/path-a/run-01) |

### Analytical Findings (`T01–T24`)
- **What happened:** `path-a` passed **`24/24`** tasks (**`18/24` first-try**, `31` iterations / `7` failed, **`0` boot failures**, `3` regressions) for **`$1.6751`** (`41.23M` tokens, `36.24m`), ending at **`40` files / `6,739` LOC** (`max_file_loc=638`, `max_fn=107`, **`max_cc=10`**, `0` functions > CC 10, `dup=6.38%`).
- **Why it cost more than a monolith:** Comparing against the `T01–T24` slice of `exp01-b2b-py-t30/path-b` (`$0.8403`, `19.04M` tokens, `28` iterations, `0` boot failures, `1` regression), `path-a` cost **`1.99×` USD** largely due to the **tool-turn navigation multiplier**: reading and wiring changes across `40` files under cold start generates far more `read_file` / `edit_file` round-trips than editing a single Python file (`b2b_retail/system.py`).
- **What worked cleanly:** Adding automatic pre-submit `smoke_check` retries (`6` caught inside the same turn) completely eliminated boot failures, and removing rigid numeric caps kept the codebase cleaner and less fragmented while holding `max_cc=10` and `dup=6.38%`.
- **Main failure mode:** `3/7` failed iterations (`T17`, `T18`, `T23`) were **`unregistered_op`** — forgetting to wire a new operation into central dispatch (`operations.py`/`facade.py`).
<!-- HUMAN_NOTES_END -->

## Visual Charts

*Series order (line 1: `path-a`).*

### Total Tokens per Task

```mermaid
xychart-beta
    title "Total Tokens per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24"]
    y-axis "Tokens" 0 --> 7463658
    line [179453, 232429, 375594, 561134, 249640, 665544, 471520, 847839, 743810, 647389, 928915, 813832, 902895, 898214, 1343879, 1886463, 2973932, 3452615, 3162300, 1330981, 6178721, 6785143, 2221459, 3375652]
```

### Largest File LOC per Task

```mermaid
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24"]
    y-axis "LOC" 0 --> 702
    line [92, 141, 154, 182, 196, 223, 235, 236, 264, 278, 348, 348, 348, 383, 406, 426, 448, 477, 517, 553, 586, 606, 617, 638]
```

### Minimum Maintainability Index (mi_min) per Task

```mermaid
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24"]
    y-axis "MI" 0 --> 47.21
    line [42.92, 41.69, 38.03, 37.7, 37.57, 36.55, 37.7, 37.7, 37.7, 32.3, 32.3, 32.3, 32.3, 32.3, 32.3, 37.7, 37.7, 36.63, 36.77, 36.77, 36.55, 36.31, 34.35, 34.31]
```

### Iterations per Task

```mermaid
xychart-beta
    title "Iterations per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24"]
    y-axis "Iterations" 0 --> 4
    line [1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 1, 1, 1, 1, 1, 2, 2, 1, 1, 3, 2, 2, 1]
```

## Side-by-Side Totals

| Metric | `path-a` |
| --- | --- |
| Guide file | `path_a_guide.md` |
| Tasks passed / first-try pass | **24/24** / **18/24** |
| Iterations / failed iterations | 31 / 7 |
| Boot failures / Regression events / Invariant violations | 0 / **3** / 0 |
| Failure classes (by iteration) | regression=3, semantic=1, unregistered_op=3 |
| Failed scenario runs (raw audit) | 31 |
| Input / Output / **Total tokens** | 40,696,815 / 532,538 / **41,229,353** |
| Estimated API cost (`cost_usd`) | **$1.6751** |
| Cached input tokens / cache hit ratio | 39,458,944 / 96.96% |
| Reasoning tokens / truncated responses | 274,013 / 0 |
| `smoke_check` calls / failures | 46 / 2 |
| Auto pre-submit `smoke_check` retries | 6 |
| Wall-clock time | **2174.5s (36.24m)** |
| Tool calls (breakdown) | **1241** (edit_file=554, list_files=24, read_file=493, search_text=76, smoke_check=46, write_file=48) |
| Structure cost: End files / total LOC | **40** / 6,739 |
| Largest file (`max_file_loc`) | **638** (`b2b_retail/operations.py`) |
| God class (`max_class_methods` / `max_class_loc`) | 19 / 330 |
| Max function LOC | **107** |
| LOC in low-MI files (MI<50) / file-size Gini | 3,472 / 0.350 |
| Avg CC / Max CC / Functions CC > 10 | 1.84 / 10 / **0** |
| Maintainability Index (`mi_avg` / `mi_min`) | **57.48 / 34.31** |
| Duplicated blocks / ratio | 108 / **6.38%** |
| Cross-module private accesses / import cycles | 1 / 0 |
| Treatment conformance *(manipulation check)*: Hexagonal / layer violations | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **2 passed / 5 failed** |

## Full Per-Task Metrics Table

| Task | Path | Run | Passed | Iters | Total Tokens | Cached | Wall (s) | Tools | Files | LOC | Max File | Max Fn | Max CC | CC>10 | MI Min | Dup Ratio | Priv | Cycles | Fitness Failed | Layer Viol |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `task_01` | `path-a` | `run-01` | True | 1 | 179,453 | 163,584 | 33.5 | 23 | 7 | 289 | 92 | 15 | 6 | 0 | 42.92 | 0.000 | 0 | 0 | 1 | 0 |
| `task_02` | `path-a` | `run-01` | True | 1 | 232,429 | 214,912 | 31.7 | 25 | 8 | 434 | 141 | 15 | 6 | 0 | 41.69 | 0.028 | 0 | 0 | 1 | 0 |
| `task_03` | `path-a` | `run-01` | True | 1 | 375,594 | 348,800 | 53.3 | 34 | 10 | 646 | 154 | 27 | 6 | 0 | 38.03 | 0.019 | 0 | 0 | 1 | 0 |
| `task_04` | `path-a` | `run-01` | True | 1 | 561,134 | 533,248 | 48.4 | 38 | 11 | 890 | 182 | 30 | 6 | 0 | 37.70 | 0.013 | 0 | 0 | 1 | 0 |
| `task_05` | `path-a` | `run-01` | True | 1 | 249,640 | 228,608 | 30.0 | 25 | 12 | 1,022 | 196 | 30 | 6 | 0 | 37.57 | 0.012 | 0 | 0 | 1 | 0 |
| `task_06` | `path-a` | `run-01` | True | 1 | 665,544 | 628,352 | 55.3 | 35 | 13 | 1,222 | 223 | 30 | 6 | 0 | 36.55 | 0.010 | 0 | 0 | 1 | 0 |
| `task_07` | `path-a` | `run-01` | True | 1 | 471,520 | 441,344 | 47.4 | 29 | 14 | 1,345 | 235 | 35 | 6 | 0 | 37.70 | 0.009 | 0 | 0 | 1 | 0 |
| `task_08` | `path-a` | `run-01` | True | 1 | 847,839 | 799,744 | 97.0 | 35 | 18 | 1,621 | 236 | 40 | 6 | 0 | 37.70 | 0.024 | 0 | 0 | 1 | 0 |
| `task_09` | `path-a` | `run-01` | True | 1 | 743,810 | 705,280 | 58.5 | 40 | 21 | 1,898 | 264 | 40 | 6 | 0 | 37.70 | 0.106 | 0 | 0 | 2 | 0 |
| `task_10` | `path-a` | `run-01` | True | 2 | 647,389 | 581,632 | 64.5 | 35 | 22 | 2,128 | 278 | 40 | 8 | 0 | 32.30 | 0.095 | 0 | 0 | 2 | 0 |
| `task_11` | `path-a` | `run-01` | True | 1 | 928,915 | 882,560 | 74.7 | 40 | 23 | 2,567 | 348 | 54 | 8 | 0 | 32.30 | 0.079 | 0 | 0 | 3 | 0 |
| `task_12` | `path-a` | `run-01` | True | 1 | 813,832 | 772,096 | 54.7 | 43 | 24 | 2,755 | 348 | 54 | 8 | 0 | 32.30 | 0.073 | 0 | 0 | 3 | 0 |
| `task_13` | `path-a` | `run-01` | True | 1 | 902,895 | 861,568 | 69.1 | 40 | 26 | 2,989 | 348 | 54 | 8 | 0 | 32.30 | 0.075 | 0 | 0 | 3 | 0 |
| `task_14` | `path-a` | `run-01` | True | 1 | 898,214 | 854,784 | 68.3 | 38 | 28 | 3,370 | 383 | 54 | 8 | 0 | 32.30 | 0.077 | 0 | 0 | 3 | 0 |
| `task_15` | `path-a` | `run-01` | True | 1 | 1,343,879 | 1,267,712 | 79.6 | 49 | 29 | 3,537 | 406 | 55 | 8 | 0 | 32.30 | 0.074 | 0 | 0 | 3 | 0 |
| `task_16` | `path-a` | `run-01` | True | 1 | 1,886,463 | 1,787,904 | 104.5 | 56 | 30 | 3,787 | 426 | 59 | 8 | 0 | 37.70 | 0.072 | 0 | 0 | 3 | 0 |
| `task_17` | `path-a` | `run-01` | True | 2 | 2,973,932 | 2,848,256 | 133.3 | 82 | 31 | 4,207 | 448 | 66 | 8 | 0 | 37.70 | 0.071 | 0 | 0 | 4 | 0 |
| `task_18` | `path-a` | `run-01` | True | 2 | 3,452,615 | 3,307,392 | 186.4 | 76 | 33 | 4,714 | 477 | 66 | 8 | 0 | 36.63 | 0.063 | 0 | 0 | 4 | 0 |
| `task_19` | `path-a` | `run-01` | True | 1 | 3,162,300 | 3,031,808 | 145.1 | 76 | 35 | 5,053 | 517 | 75 | 10 | 0 | 36.77 | 0.062 | 0 | 0 | 4 | 0 |
| `task_20` | `path-a` | `run-01` | True | 1 | 1,330,981 | 1,264,768 | 93.0 | 40 | 37 | 5,562 | 553 | 82 | 10 | 0 | 36.77 | 0.061 | 0 | 0 | 4 | 0 |
| `task_21` | `path-a` | `run-01` | True | 3 | 6,178,721 | 5,990,016 | 207.9 | 106 | 37 | 5,769 | 586 | 83 | 10 | 0 | 36.55 | 0.066 | 0 | 0 | 4 | 0 |
| `task_22` | `path-a` | `run-01` | True | 2 | 6,785,143 | 6,600,320 | 191.4 | 127 | 38 | 6,155 | 606 | 101 | 10 | 0 | 36.31 | 0.065 | 0 | 0 | 4 | 0 |
| `task_23` | `path-a` | `run-01` | True | 2 | 2,221,459 | 2,106,496 | 95.8 | 56 | 39 | 6,515 | 617 | 105 | 10 | 0 | 34.35 | 0.063 | 1 | 0 | 5 | 0 |
| `task_24` | `path-a` | `run-01` | True | 1 | 3,375,652 | 3,237,760 | 151.2 | 93 | 40 | 6,739 | 638 | 107 | 10 | 0 | 34.31 | 0.064 | 1 | 0 | 5 | 0 |

## Failure & Regression Log

- `path-a/run-01` `task_10` iter 1: [semantic] scenarios 18/20; 2 distinct sig(s); first failure: `fair_share_scarce_pool_with_remainder`
- `path-a/run-01` `task_17` iter 1: [unregistered_op] scenarios 35/37; 2 distinct sig(s); first failure: `full_cross_dock_dispatch_and_store_receipt`
- `path-a/run-01` `task_18` iter 1: [unregistered_op] scenarios 37/39; 2 distinct sig(s); first failure: `cancel_reserved_fefo_staged_and_split_pos`
- `path-a/run-01` `task_21` iter 1: [regression] scenarios 28/44; 16 distinct sig(s); 14 prior regressions (task_11:fefo_reserves_earliest_eligible_lots_and_dispatches, task_11:reject_bad_dates_untracked_stock_and_insufficient_credit_atomically, task_12:atp_excludes_expired_lots_with_as_of_date, ...); first failure: `fefo_reserves_earliest_eligible_lots_and_dispatches`
- `path-a/run-01` `task_21` iter 2: [regression] scenarios 40/44; 4 distinct sig(s); prior regressions: task_19:clock_ttl_expiry_and_lot_restoration, task_19:optional_as_of_date_and_split_ttl; first failure: `clock_ttl_expiry_and_lot_restoration`
- `path-a/run-01` `task_22` iter 1: [regression] scenarios 42/45; 3 distinct sig(s); prior regressions: task_19:clock_ttl_expiry_and_lot_restoration, task_19:optional_as_of_date_and_split_ttl; first failure: `clock_ttl_expiry_and_lot_restoration`
- `path-a/run-01` `task_23` iter 1: [unregistered_op] scenarios 45/47; 2 distinct sig(s); first failure: `cycle_count_gain_loss_and_short_pick_newest_po`
