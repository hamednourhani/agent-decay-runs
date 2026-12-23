# Experiment Report — `exp01-b2b-py-t37`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **API response models:** `deepseek-flash`
- **Harness commit / dirty:** `e71db82` / `False`
- **Records logged:** 8 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** [snapshot/](snapshot/)
- **Run branches:** `exp01-b2b-py-t37/path-a/run-01`, `exp01-b2b-py-t37/path-b/run-01`

## Human Notes

<!-- HUMAN_NOTES_START -->
### Scope vs. Broader Thesis
- **Narrowed scope for cost/runtime tractability:** While the broader blog thesis covers distributed systems, multi-component interactions over a network/internet, safe rollouts across interacting components, and both AI-generated greenfield and pre-existing real legacy monoliths, this experiment intentionally isolates **the internal evolution of a single in-process, greenfield, in-memory Python monolith** (`b2b_retail`) with a **cold-start** `deepseek-flash` agent per task (no persistent memory across tasks, no symbol/call-graph index).
- **Thesis signals measured vs. deferred:**
  - *Measured here:* external black-box behavior (`T31–T37` on top of `T01–T30`), assumption-breaking & scale stress (`FX`, `bins`, `replenishment`, `queries`, `checkpoint/restore`, `1,000-movement` budget, `order-permutation` digest), extension cost (`cost_usd`, tokens, iterations, tool calls), regressions, stalls (`token_cap=8M`), and structural decay.
  - *Deferred to future experiments:* brownfield legacy monoliths, distributed/networked components, safe multi-component rollouts, multi-file compiled languages (Java/Go/TypeScript), stronger reasoning models, and warm-memory / codebase-graph tooling.

### Path & Branch Directory
| Path / Run | Tasks | Treatment | GitHub Branch (Inspect Diffs) |
| --- | --- | --- | --- |
| `path-b` (`run-01`) | `T31–T37` | Natural default baseline (no guide), forked from `exp01-b2b-py-t30/path-b` (`8M` cap) — **`7/7` passed** | [exp01-b2b-py-t37/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-b/run-01) |
| `path-a` (`run-01`) | `T31` (stalled) | Pragmatic guide (`path_a_guide.md`), forked from `exp01-b2b-py-t30/path-a` (`8M` cap) — **stalled at `T31` (`token_cap`)** | [exp01-b2b-py-t37/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-a/run-01) |
| *(Follow-up)* `exp01-b2b-py-t37-16m` `path-a` | `T31–T37` | Clean retry of `path-a` from `T30` with **`16M` cap** — **`7/7` passed** | [exp01-b2b-py-t37-16m/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37-16m/path-a/run-01) |
| *(Prior)* `exp01-b2b-py-t30` `path-b` | `T01–T30` | `path-b` checkpoint feeding this run | [exp01-b2b-py-t30/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-b/run-01) |
| *(Prior)* `exp01-b2b-py-t30` `path-a` | `T25–T30` | `path-a` checkpoint feeding this run | [exp01-b2b-py-t30/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-a/run-01) |
| *(Prior)* `exp01-b2b-py` `path-a` | `T01–T24` | Base `T01–T24` guided checkpoint | [exp01-b2b-py/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py/path-a/run-01) |

### Analytical Findings (`T31–T37`, `8M` Cap)
- **What happened (preserved honestly):**
  - **`path-b` passed `7/7`** (`5/7` first-try, `10` iterations / `3` failed, `0` boot failures, `1` regression on `T31`, `12.34M` tokens, **`$0.5147`**, `8.44m`). End monolith: `5` files, **`7,478` LOC** (`7,188` in `b2b_retail/system.py`, `192` methods, `max_fn=326`, **`max_cc=53`**, `27` fns > CC 10, `dup=13.5%`). Combined `T01–T37`: **`$1.7370` (`40.42M` tokens, `34.6m`)**.
  - **`path-a` stalled on `task_31` (`token_cap`)**: `2` failed iterations (`8.36M` tokens, **`$0.3054`**, `4.18m`, `52/60` scenarios passing). Combined `T01–T31` halted at **`$2.7291` (`68.55M` tokens, `30/37`)**.
- **Why `T31` (multi-currency FX) hit `path-a` harder under `8M`:** Breaking the single-currency assumption forced `path-a` to touch **`18` separate modules** (`56` edits, `32` reads, `101` tool calls) across `48` files (`9,301` LOC). Changing `supplier_costs()`'s signature broke `38` prior scenarios across module boundaries on iteration 1; iteration 2 repaired `30` of them (`52/60`) before hitting the `8M` token cap. By contrast, `path-b` kept all callers in one file (`system.py`), broke only `1` prior scenario (`task_29`), and fixed it in iteration 2 (`$0.1863`).
- **Per-iteration data is preserved in [run-log.jsonl](run-log.jsonl):** Full token, cache-hit, reasoning-token, and tool-call breakdowns (`read_file`, `edit_file`, `search_text`, `smoke_check`) are logged for every iteration so deeper post-hoc analysis requires zero re-runs.
<!-- HUMAN_NOTES_END -->

## Visual Charts

*Series order (line 1: `path-a`, line 2: `path-b`).*

### Total Tokens per Task

```mermaid
xychart-beta
    title "Total Tokens per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Tokens" 0 --> 9196119
    line [8360108, 0, 0, 0, 0, 0, 0]
    line [5123843, 1602825, 1670572, 1718098, 483305, 1326558, 411857]
```

### Largest File LOC per Task

```mermaid
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 7907
    line [1039, 0, 0, 0, 0, 0, 0]
    line [6115, 6368, 6577, 6964, 7036, 7145, 7188]
```

### Minimum Maintainability Index (mi_min) per Task

```mermaid
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "MI" 0 --> 20.62
    line [18.75, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    line [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### Iterations per Task

```mermaid
xychart-beta
    title "Iterations per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Iterations" 0 --> 4
    line [2, 0, 0, 0, 0, 0, 0]
    line [2, 1, 3, 1, 1, 1, 1]
```

## Side-by-Side Totals

| Metric | `path-a` | `path-b` |
| --- | --- | --- |
| Guide file | `path_a_guide.md` | *(none)* |
| Tasks passed / first-try pass | **0/1** / **0/1** | **7/7** / **5/7** |
| Iterations / failed iterations | 2 / 2 | 10 / 3 |
| Boot failures / Regression events / Invariant violations | 0 / **2** / 0 | 0 / **1** / 0 |
| Failure classes (by iteration) | regression=2 | regression=1, semantic=1, unregistered_op=1 |
| Failed scenario runs (raw audit) | 48 | 4 |
| Input / Output / **Total tokens** | 8,293,961 / 66,147 / **8,360,108** | 12,205,647 / 131,411 / **12,337,058** |
| Estimated API cost (`cost_usd`) | **$0.3054** | **$0.5147** |
| Cached input tokens / cache hit ratio | 8,113,792 / 97.83% | 11,738,496 / 96.17% |
| Reasoning tokens / truncated responses | 34,901 / 0 | 86,523 / 0 |
| `smoke_check` calls / failures | 2 / 0 | 14 / 0 |
| Auto pre-submit `smoke_check` retries | 1 | 0 |
| Wall-clock time | **250.8s (4.18m)** | **506.2s (8.44m)** |
| Tool calls (breakdown) | **101** (edit_file=56, list_files=1, read_file=32, search_text=9, smoke_check=2, write_file=1) | **234** (edit_file=70, list_files=7, read_file=89, search_text=54, smoke_check=14) |
| Structure cost: End files / total LOC | **48** / 9,301 | **5** / 7,478 |
| Largest file (`max_file_loc`) | **1,039** (`b2b_retail/lots.py`) | **7,188** (`b2b_retail/system.py`) |
| God class (`max_class_methods` / `max_class_loc`) | 27 / 763 | 192 / 7,852 |
| Max function LOC | **157** | **326** |
| LOC in low-MI files (MI<50) / file-size Gini | 4,926 / 0.397 | 7,188 / 0.772 |
| Avg CC / Max CC / Functions CC > 10 | 1.89 / 10 / **0** | 6.06 / 53 / **27** |
| Maintainability Index (`mi_avg` / `mi_min`) | **56.57 / 18.75** | **65.12 / 0.00** |
| Duplicated blocks / ratio | 134 / **6.08%** | 176 / **13.51%** |
| Cross-module private accesses / import cycles | 1 / 0 | 0 / 0 |
| Treatment conformance *(manipulation check)*: Hexagonal / layer violations | `False` / 0 (0 layers) | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **2 passed / 5 failed** | **2 passed / 5 failed** |

## Full Per-Task Metrics Table

| Task | Path | Run | Passed | Iters | Total Tokens | Cached | Wall (s) | Tools | Files | LOC | Max File | Max Fn | Max CC | CC>10 | MI Min | Dup Ratio | Priv | Cycles | Fitness Failed | Layer Viol |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `task_31` | `path-a` | `run-01` | False | 2 | 8,360,108 | 8,113,792 | 250.8 | 101 | 48 | 9,301 | 1,039 | 157 | 10 | 0 | 18.75 | 0.061 | 1 | 0 | 5 | 0 |
| `task_31` | `path-b` | `run-01` | True | 2 | 5,123,843 | 4,979,072 | 172.5 | 62 | 5 | 6,390 | 6,115 | 326 | 53 | 23 | 0.00 | 0.149 | 0 | 0 | 5 | 0 |
| `task_32` | `path-b` | `run-01` | True | 1 | 1,602,825 | 1,507,584 | 67.5 | 28 | 5 | 6,647 | 6,368 | 326 | 53 | 23 | 0.00 | 0.146 | 0 | 0 | 5 | 0 |
| `task_33` | `path-b` | `run-01` | True | 3 | 1,670,572 | 1,569,792 | 62.6 | 26 | 5 | 6,859 | 6,577 | 326 | 53 | 25 | 0.00 | 0.147 | 0 | 0 | 5 | 0 |
| `task_34` | `path-b` | `run-01` | True | 1 | 1,718,098 | 1,612,672 | 80.0 | 24 | 5 | 7,249 | 6,964 | 326 | 53 | 27 | 0.00 | 0.139 | 0 | 0 | 5 | 0 |
| `task_35` | `path-b` | `run-01` | True | 1 | 483,305 | 451,328 | 42.9 | 37 | 5 | 7,323 | 7,036 | 326 | 53 | 27 | 0.00 | 0.138 | 0 | 0 | 5 | 0 |
| `task_36` | `path-b` | `run-01` | True | 1 | 1,326,558 | 1,231,616 | 51.5 | 21 | 5 | 7,434 | 7,145 | 326 | 53 | 27 | 0.00 | 0.136 | 0 | 0 | 5 | 0 |
| `task_37` | `path-b` | `run-01` | True | 1 | 411,857 | 386,432 | 29.2 | 36 | 5 | 7,478 | 7,188 | 326 | 53 | 27 | 0.00 | 0.135 | 0 | 0 | 5 | 0 |

## Failure & Regression Log

- `path-a/run-01` `task_31` iter 1: [regression] scenarios 20/60; 40 distinct sig(s); 38 prior regressions (task_03:po_reserves_stock_and_consumes_credit, task_06:detect_drift_freeze_reject_po_and_rebuild, task_07:affinity_routes_to_fallback_and_skips_frozen, ...); first failure: `po_reserves_stock_and_consumes_credit`
- `path-a/run-01` `task_31` iter 2: [regression] scenarios 52/60; 8 distinct sig(s); 7 prior regressions (task_08:split_po_partial_full_and_zero_stock, task_15:vendor_specific_pack_with_allow_split_and_affinity, task_16:order_multiple_split_fair_share_fefo_and_moq, ...); first failure: `split_po_partial_full_and_zero_stock`
- `path-b/run-01` `task_31` iter 1: [regression] scenarios 58/60; 2 distinct sig(s); prior regressions: task_29:substitution_fill_pricing_and_atp; first failure: `substitution_fill_pricing_and_atp`
- `path-b/run-01` `task_33` iter 1: [unregistered_op] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
- `path-b/run-01` `task_33` iter 2: [semantic] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
