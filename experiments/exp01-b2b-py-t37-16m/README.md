# Experiment Report — `exp01-b2b-py-t37-16m`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **API response models:** `deepseek-flash`
- **Harness commit / dirty:** `e71db82` / `False`
- **Records logged:** 7 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** [snapshot/](snapshot/)
- **Run branches:** `exp01-b2b-py-t37-16m/path-a/run-01`

## Human Notes

<!-- HUMAN_NOTES_START -->
### Scope vs. Broader Thesis
- **Narrowed scope for cost/runtime tractability:** While the broader blog thesis covers distributed systems, multi-component interactions over a network/internet, safe rollouts across interacting components, and both AI-generated greenfield and pre-existing real legacy monoliths, this experiment intentionally isolates **the internal evolution of a single in-process, greenfield, in-memory Python monolith** (`b2b_retail`) with a **cold-start** `deepseek-flash` agent per task (no persistent memory across tasks, no symbol/call-graph index).
- **Thesis signals measured vs. deferred:**
  - *Measured here:* external black-box behavior (`T31–T37` under a `16M` per-task token cap so `path-a` could finish cleanly past `T31`), extension cost (`cost_usd`, tokens, iterations, tool calls), regressions, stalls, and internal structural decay.
  - *Deferred to future experiments:* brownfield legacy monoliths, distributed/networked components, safe multi-component rollouts, multi-file compiled languages (Java/Go/TypeScript), stronger reasoning models, and warm-memory / codebase-graph tooling.

### Path & Branch Directory
| Path / Run | Tasks | Treatment | GitHub Branch (Inspect Diffs) |
| --- | --- | --- | --- |
| `path-a` (`run-01`) | `T31–T37` | Pragmatic guide (`path_a_guide.md`), clean fork from `exp01-b2b-py-t30/path-a` with **`16M` token cap** — **`7/7` passed** | [exp01-b2b-py-t37-16m/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37-16m/path-a/run-01) |
| *(Comparison)* `exp01-b2b-py-t37` `path-b` | `T31–T37` | Natural default baseline (no guide), `8M` cap — **`7/7` passed** | [exp01-b2b-py-t37/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-b/run-01) |
| *(Prior stall)* `exp01-b2b-py-t37` `path-a` | `T31` (stalled) | Same `path-a` start under `8M` cap (preserved negative/stall record) | [exp01-b2b-py-t37/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-a/run-01) |
| *(Prior)* `exp01-b2b-py-t30` `path-b` | `T01–T30` | `path-b` full `T01–T30` baseline | [exp01-b2b-py-t30/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-b/run-01) |
| *(Prior)* `exp01-b2b-py-t30` `path-a` | `T25–T30` | `path-a` `T25–T30` checkpoint feeding this run | [exp01-b2b-py-t30/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-a/run-01) |
| *(Prior)* `exp01-b2b-py` `path-a` | `T01–T24` | Base `T01–T24` guided checkpoint | [exp01-b2b-py/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py/path-a/run-01) |

### Analytical Findings (`T31–T37` & Full Combined `T01–T37` Synthesis)
- **What changed when the cap rose from `8M` → `16M`:** `path-a` **passed `7/7`** (`4/7` first-try, `11` iterations / `4` failed, `0` boot failures, `4` `auto_smoke_retries`, `1` regression on `T31`, `24.33M` tokens, **`$0.9453`**, `15.40m`). On `T31`, iteration 1 consumed `8.58M` tokens (`54/60`, `6` split-PO regressions), just over the old `8M` cap; iteration 2 fixed all `6` in **`0.75M` tokens (`$0.0255`, `13.7s`, 2 edits)**.
- **Full `T01–T37` head-to-head (`deepseek-flash`):**
  | Block | `path-a` (Guided) | `path-b` (Monolith) | Ratio (`A / B`) |
  | --- | --- | --- | --- |
  | `T01–T24` | `$1.6751` (`41.23M` tok) | `$0.8403` (`19.04M` tok) | **`1.99×`** |
  | `T25–T30` | `$0.7486` (`18.96M` tok) | `$0.3820` (`9.04M` tok) | **`1.96×`** |
  | `T31–T37` | `$0.9453` (`24.33M` tok) | `$0.5147` (`12.34M` tok) | **`1.84×`** |
  | **Total `T01–T37`** | **`$3.3690` (`84.52M` tok, `37/37`)** | **`$1.7370` (`40.42M` tok, `37/37`)** | **`1.94×` USD / `2.09×` tok** |
- **End structure at `T37`:**
  - `path-a`: `57` files, `11,268` LOC (`max_file_loc=1,058`, `max_class_methods=28`, **`max_cc=15`**, `1` fn > CC 10, **`dup=6.3%`**).
  - `path-b`: `5` files, `7,478` LOC (`7,188` in 1 file `b2b_retail/system.py`, `192` methods, **`max_cc=53`**, `27` fns > CC 10, **`dup=13.5%`**).
- **Honest interpretation (within this scope):** Even through `T37` and a 7.2k-LOC single-file Python monolith, `path-b` remained **~2× cheaper** overall than `path-a` (`$1.74` vs. `$3.37`). Two concrete mechanisms explain why: (1) **cold-start file-navigation tax** across `57` files vs. `1` file (with `96–98%` prompt caching making one large Python file cheap to re-read), and (2) **central dispatch omissions (`unregistered_op`)** on `path-a` (`T17`, `T18`, `T23`, `T25`, `T30`, `T33`, `T36`). Still, the ratio drifted modestly down across blocks (`1.99× → 1.96× → 1.84×`), and `path-a` won on **`task_26`** (`$0.0511` vs. `$0.0643`) and **`task_34`** (`$0.0712` vs. `$0.0781`).
- **Ready for deeper offline analysis:** Full per-iteration token, cache-hit, reasoning-token, and tool-call breakdowns (`read_file`, `edit_file`, `search_text`, `smoke_check`) are stored in [run-log.jsonl](run-log.jsonl) for follow-up analysis with zero re-runs needed.
<!-- HUMAN_NOTES_END -->

## Visual Charts

*Series order (line 1: `path-a`).*

### Total Tokens per Task

```mermaid
xychart-beta
    title "Total Tokens per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Tokens" 0 --> 10265696
    line [9332450, 2348137, 3970425, 1682489, 3118007, 2658648, 1216282]
```

### Largest File LOC per Task

```mermaid
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 1164
    line [1055, 1055, 1055, 1058, 1058, 1058, 1058]
```

### Minimum Maintainability Index (mi_min) per Task

```mermaid
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "MI" 0 --> 20.53
    line [18.66, 18.66, 18.66, 18.46, 18.46, 18.46, 18.46]
```

### Iterations per Task

```mermaid
xychart-beta
    title "Iterations per Task"
    x-axis ["T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Iterations" 0 --> 4
    line [2, 1, 3, 1, 1, 2, 1]
```

## Side-by-Side Totals

| Metric | `path-a` |
| --- | --- |
| Guide file | `path_a_guide.md` |
| Tasks passed / first-try pass | **7/7** / **4/7** |
| Iterations / failed iterations | 11 / 4 |
| Boot failures / Regression events / Invariant violations | 0 / **1** / 0 |
| Failure classes (by iteration) | regression=1, semantic=1, unregistered_op=2 |
| Failed scenario runs (raw audit) | 9 |
| Input / Output / **Total tokens** | 24,110,456 / 215,982 / **24,326,438** |
| Estimated API cost (`cost_usd`) | **$0.9453** |
| Cached input tokens / cache hit ratio | 23,398,144 / 97.05% |
| Reasoning tokens / truncated responses | 120,859 / 0 |
| `smoke_check` calls / failures | 18 / 4 |
| Auto pre-submit `smoke_check` retries | 4 |
| Wall-clock time | **923.7s (15.40m)** |
| Tool calls (breakdown) | **471** (edit_file=182, list_files=7, read_file=179, search_text=75, smoke_check=18, write_file=10) |
| Structure cost: End files / total LOC | **57** / 11,268 |
| Largest file (`max_file_loc`) | **1,058** (`b2b_retail/lots.py`) |
| God class (`max_class_methods` / `max_class_loc`) | 28 / 777 |
| Max function LOC | **194** |
| LOC in low-MI files (MI<50) / file-size Gini | 6,061 / 0.403 |
| Avg CC / Max CC / Functions CC > 10 | 1.95 / 15 / **1** |
| Maintainability Index (`mi_avg` / `mi_min`) | **57.54 / 18.46** |
| Duplicated blocks / ratio | 161 / **6.35%** |
| Cross-module private accesses / import cycles | 1 / 0 |
| Treatment conformance *(manipulation check)*: Hexagonal / layer violations | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **1 passed / 6 failed** |

## Full Per-Task Metrics Table

| Task | Path | Run | Passed | Iters | Total Tokens | Cached | Wall (s) | Tools | Files | LOC | Max File | Max Fn | Max CC | CC>10 | MI Min | Dup Ratio | Priv | Cycles | Fitness Failed | Layer Viol |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `task_31` | `path-a` | `run-01` | True | 2 | 9,332,450 | 9,052,160 | 274.7 | 112 | 50 | 9,407 | 1,055 | 161 | 10 | 0 | 18.66 | 0.067 | 1 | 0 | 5 | 0 |
| `task_32` | `path-a` | `run-01` | True | 1 | 2,348,137 | 2,235,520 | 105.0 | 55 | 51 | 9,795 | 1,055 | 164 | 10 | 0 | 18.66 | 0.066 | 1 | 0 | 5 | 0 |
| `task_33` | `path-a` | `run-01` | True | 3 | 3,970,425 | 3,814,272 | 129.0 | 83 | 52 | 10,253 | 1,055 | 180 | 10 | 0 | 18.66 | 0.067 | 1 | 0 | 5 | 0 |
| `task_34` | `path-a` | `run-01` | True | 1 | 1,682,489 | 1,600,000 | 90.9 | 42 | 54 | 10,814 | 1,058 | 186 | 10 | 0 | 18.46 | 0.066 | 1 | 0 | 5 | 0 |
| `task_35` | `path-a` | `run-01` | True | 1 | 3,118,007 | 2,980,480 | 181.0 | 74 | 55 | 11,024 | 1,058 | 190 | 15 | 1 | 18.46 | 0.065 | 1 | 0 | 6 | 0 |
| `task_36` | `path-a` | `run-01` | True | 2 | 2,658,648 | 2,551,808 | 98.8 | 61 | 56 | 11,155 | 1,058 | 192 | 15 | 1 | 18.46 | 0.064 | 1 | 0 | 6 | 0 |
| `task_37` | `path-a` | `run-01` | True | 1 | 1,216,282 | 1,163,904 | 44.3 | 44 | 57 | 11,268 | 1,058 | 194 | 15 | 1 | 18.46 | 0.064 | 1 | 0 | 6 | 0 |

## Failure & Regression Log

- `path-a/run-01` `task_31` iter 1: [regression] scenarios 54/60; 6 distinct sig(s); 6 prior regressions (task_08:split_po_partial_full_and_zero_stock, task_15:vendor_specific_pack_with_allow_split_and_affinity, task_16:order_multiple_split_fair_share_fefo_and_moq, ...); first failure: `split_po_partial_full_and_zero_stock`
- `path-a/run-01` `task_33` iter 1: [unregistered_op] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
- `path-a/run-01` `task_33` iter 2: [semantic] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
- `path-a/run-01` `task_36` iter 1: [unregistered_op] scenarios 65/66; 1 distinct sig(s); first failure: `scale_1000_movements_and_paged_export_budget`
