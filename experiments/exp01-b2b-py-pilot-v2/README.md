# Experiment Report — `exp01-b2b-py-pilot-v2`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **Harness commit / dirty:** `ea63cc5` / `True`
- **Records logged:** 30 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** [snapshot/](snapshot/)
- **Run branches:** `exp01-b2b-py-pilot-v2/path-a/run-01`, `exp01-b2b-py-pilot-v2/path-b/run-01`

## Human Notes

<!-- HUMAN_NOTES_START -->
*Add manual observations, triage notes, or interpretation here. This block is preserved when the report is regenerated.*
<!-- HUMAN_NOTES_END -->

## Visual Charts

*Series order (line 1: `path-a`, line 2: `path-b`).*

### Total Tokens per Task

```mermaid
xychart-beta
    title "Total Tokens per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"]
    y-axis "Tokens" 0 --> 2821088
    line [146040, 328940, 838155, 647957, 708691, 1204377, 705821, 898421, 1051198, 1448535, 987184, 908957, 1015549, 2564625, 2448012]
    line [32380, 29910, 192941, 41547, 60420, 274983, 170661, 95845, 323181, 330356, 289797, 189456, 207616, 245553, 1341455]
```

### Largest File LOC per Task

```mermaid
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"]
    y-axis "LOC" 0 --> 2176
    line [113, 155, 187, 227, 249, 291, 301, 472, 472, 472, 472, 472, 472, 505, 526]
    line [140, 233, 354, 489, 554, 645, 726, 911, 1037, 1195, 1414, 1506, 1654, 1886, 1978]
```

### Minimum Maintainability Index (mi_min) per Task

```mermaid
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"]
    y-axis "MI" 0 --> 59.59
    line [46.44, 46.44, 46.44, 46.44, 46.44, 43.53, 42.47, 33.07, 33.07, 33.07, 33.07, 33.07, 33.07, 33.07, 33.01]
    line [54.17, 42.43, 32.69, 24.26, 22.47, 17.62, 12.89, 4.82, 0.07, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### Iterations per Task

```mermaid
xychart-beta
    title "Iterations per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"]
    y-axis "Iterations" 0 --> 5
    line [1, 1, 2, 1, 1, 2, 1, 1, 2, 2, 1, 1, 1, 2, 2]
    line [1, 1, 1, 1, 1, 2, 1, 1, 3, 3, 1, 1, 1, 1, 4]
```

## Side-by-Side Totals

| Metric | `path-a` | `path-b` |
| --- | --- | --- |
| Guide file | `path_a_guide.md` | *(none)* |
| Tasks passed / first-try pass | **15/15** / **9/15** | **15/15** / **11/15** |
| Iterations / failed iterations | 21 / 6 | 23 / 8 |
| Failed scenario runs / regressions / invariant violations | 77 / 66 / 0 | 8 / 0 / 0 |
| Input / Output / **Total tokens** | 15,653,566 / 248,896 / **15,902,462** | 3,716,939 / 109,162 / **3,826,101** |
| Cached input tokens / cache hit ratio | 15,053,184 / 96.16% | 3,385,856 / 91.09% |
| Reasoning tokens / truncated responses | 90,191 / 0 | 52,478 / 0 |
| Wall-clock time | **1443.2s (24.05m)** | **588.2s (9.80m)** |
| Tool calls (breakdown) | **786** (edit_file=288, list_files=16, read_file=377, search_text=37, write_file=68) | **244** (edit_file=73, list_files=15, read_file=109, search_text=44, write_file=3) |
| End files / total LOC | **57** / 5,653 | **3** / 2,068 |
| Largest file (`max_file_loc`) | **526** (`b2b_retail/api/facade.py`) | **1,978** (`b2b_retail/system.py`) |
| Max function LOC | **144** | **160** |
| Avg CC / Max CC / Functions CC > 10 | 1.86 / 23 / **1** | 5.01 / 27 / **9** |
| Maintainability Index (`mi_avg` / `mi_min`) | **76.32 / 33.01** | **51.00 / 0.00** |
| Duplicated blocks / ratio | 94 / **10.76%** | 32 / **12.81%** |
| Cross-module private accesses / import cycles | 0 / 0 | 1 / 0 |
| Hexagonal conformance / layer violations | `True` / 0 (5 layers) | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **2 passed / 5 failed** | **1 passed / 6 failed** |

## Full Per-Task Metrics Table

| Task | Path | Run | Passed | Iters | Total Tokens | Cached | Wall (s) | Tools | Files | LOC | Max File | Max Fn | Max CC | CC>10 | MI Min | Dup Ratio | Priv | Cycles | Fitness Failed | Layer Viol |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `task_01` | `path-a` | `run-01` | True | 1 | 146,040 | 129,024 | 56.5 | 23 | 15 | 617 | 113 | 25 | 7 | 0 | 46.44 | 0.069 | 0 | 0 | 2 | 0 |
| `task_02` | `path-a` | `run-01` | True | 1 | 328,940 | 305,024 | 57.2 | 39 | 19 | 884 | 155 | 31 | 7 | 0 | 46.44 | 0.091 | 0 | 0 | 2 | 0 |
| `task_03` | `path-a` | `run-01` | True | 2 | 838,155 | 769,920 | 99.7 | 57 | 23 | 1,251 | 187 | 48 | 8 | 0 | 46.44 | 0.076 | 0 | 0 | 2 | 0 |
| `task_04` | `path-a` | `run-01` | True | 1 | 647,957 | 613,888 | 80.4 | 48 | 27 | 1,694 | 227 | 52 | 8 | 0 | 46.44 | 0.064 | 0 | 0 | 2 | 0 |
| `task_05` | `path-a` | `run-01` | True | 1 | 708,691 | 667,136 | 84.1 | 59 | 31 | 1,961 | 249 | 59 | 8 | 0 | 46.44 | 0.077 | 0 | 0 | 2 | 0 |
| `task_06` | `path-a` | `run-01` | True | 2 | 1,204,377 | 1,128,960 | 109.7 | 74 | 35 | 2,273 | 291 | 75 | 8 | 0 | 43.53 | 0.066 | 0 | 0 | 3 | 0 |
| `task_07` | `path-a` | `run-01` | True | 1 | 705,821 | 668,800 | 83.0 | 43 | 35 | 2,436 | 301 | 77 | 8 | 0 | 42.47 | 0.062 | 0 | 0 | 4 | 0 |
| `task_08` | `path-a` | `run-01` | True | 1 | 898,421 | 850,176 | 114.7 | 36 | 35 | 2,748 | 472 | 89 | 8 | 0 | 33.07 | 0.062 | 0 | 0 | 4 | 0 |
| `task_09` | `path-a` | `run-01` | True | 2 | 1,051,198 | 970,368 | 78.6 | 61 | 39 | 3,072 | 472 | 89 | 8 | 0 | 33.07 | 0.059 | 0 | 0 | 4 | 0 |
| `task_10` | `path-a` | `run-01` | True | 2 | 1,448,535 | 1,373,952 | 106.6 | 62 | 43 | 3,453 | 472 | 96 | 23 | 1 | 33.07 | 0.076 | 0 | 0 | 5 | 0 |
| `task_11` | `path-a` | `run-01` | True | 1 | 987,184 | 939,392 | 87.8 | 42 | 47 | 4,014 | 472 | 109 | 23 | 1 | 33.07 | 0.088 | 0 | 0 | 5 | 0 |
| `task_12` | `path-a` | `run-01` | True | 1 | 908,957 | 865,152 | 78.9 | 48 | 49 | 4,331 | 472 | 122 | 23 | 1 | 33.07 | 0.082 | 0 | 0 | 5 | 0 |
| `task_13` | `path-a` | `run-01` | True | 1 | 1,015,549 | 961,792 | 124.9 | 54 | 49 | 4,719 | 472 | 124 | 23 | 1 | 33.07 | 0.100 | 0 | 0 | 5 | 0 |
| `task_14` | `path-a` | `run-01` | True | 2 | 2,564,625 | 2,460,160 | 151.5 | 70 | 53 | 5,414 | 505 | 138 | 23 | 1 | 33.07 | 0.107 | 0 | 0 | 5 | 0 |
| `task_15` | `path-a` | `run-01` | True | 2 | 2,448,012 | 2,349,440 | 129.6 | 70 | 57 | 5,653 | 526 | 144 | 23 | 1 | 33.01 | 0.108 | 0 | 0 | 5 | 0 |
| `task_01` | `path-b` | `run-01` | True | 1 | 32,380 | 23,936 | 19.9 | 7 | 3 | 204 | 140 | 19 | 7 | 0 | 54.17 | 0.000 | 0 | 0 | 0 | 0 |
| `task_02` | `path-b` | `run-01` | True | 1 | 29,910 | 22,784 | 14.9 | 7 | 3 | 297 | 233 | 22 | 7 | 0 | 42.43 | 0.000 | 0 | 0 | 1 | 0 |
| `task_03` | `path-b` | `run-01` | True | 1 | 192,941 | 174,592 | 45.6 | 23 | 3 | 418 | 354 | 67 | 11 | 1 | 32.69 | 0.000 | 1 | 0 | 5 | 0 |
| `task_04` | `path-b` | `run-01` | True | 1 | 41,547 | 30,976 | 14.9 | 8 | 3 | 553 | 489 | 67 | 11 | 1 | 24.26 | 0.023 | 1 | 0 | 5 | 0 |
| `task_05` | `path-b` | `run-01` | True | 1 | 60,420 | 48,768 | 20.6 | 8 | 3 | 618 | 554 | 67 | 11 | 1 | 22.47 | 0.031 | 1 | 0 | 5 | 0 |
| `task_06` | `path-b` | `run-01` | True | 2 | 274,983 | 241,152 | 42.5 | 25 | 3 | 709 | 645 | 72 | 12 | 1 | 17.62 | 0.051 | 1 | 0 | 6 | 0 |
| `task_07` | `path-b` | `run-01` | True | 1 | 170,661 | 150,784 | 36.5 | 14 | 3 | 790 | 726 | 87 | 15 | 1 | 12.89 | 0.046 | 2 | 0 | 5 | 0 |
| `task_08` | `path-b` | `run-01` | True | 1 | 95,845 | 71,680 | 45.1 | 7 | 3 | 975 | 911 | 160 | 27 | 2 | 4.82 | 0.097 | 2 | 0 | 6 | 0 |
| `task_09` | `path-b` | `run-01` | True | 3 | 323,181 | 281,344 | 34.0 | 20 | 3 | 1,101 | 1,037 | 160 | 27 | 3 | 0.07 | 0.118 | 2 | 0 | 6 | 0 |
| `task_10` | `path-b` | `run-01` | True | 3 | 330,356 | 285,568 | 41.8 | 20 | 3 | 1,259 | 1,195 | 160 | 27 | 5 | 0.00 | 0.108 | 2 | 0 | 6 | 0 |
| `task_11` | `path-b` | `run-01` | True | 1 | 289,797 | 258,944 | 46.2 | 15 | 3 | 1,504 | 1,414 | 160 | 27 | 6 | 0.00 | 0.137 | 2 | 0 | 6 | 0 |
| `task_12` | `path-b` | `run-01` | True | 1 | 189,456 | 163,712 | 29.6 | 14 | 3 | 1,596 | 1,506 | 160 | 27 | 7 | 0.00 | 0.133 | 2 | 0 | 6 | 0 |
| `task_13` | `path-b` | `run-01` | True | 1 | 207,616 | 174,080 | 44.9 | 11 | 3 | 1,744 | 1,654 | 160 | 27 | 9 | 0.00 | 0.141 | 2 | 0 | 6 | 0 |
| `task_14` | `path-b` | `run-01` | True | 1 | 245,553 | 210,816 | 40.0 | 14 | 3 | 1,976 | 1,886 | 160 | 27 | 9 | 0.00 | 0.139 | 2 | 0 | 6 | 0 |
| `task_15` | `path-b` | `run-01` | True | 4 | 1,341,455 | 1,246,720 | 111.7 | 51 | 3 | 2,068 | 1,978 | 160 | 27 | 9 | 0.00 | 0.128 | 1 | 0 | 6 | 0 |

## Failure & Regression Log

- `path-a/run-01` `task_03` iter 1: scenarios 0/10; 8 prior regressions (task_01:happy_path_registration_and_lookup, task_01:instance_isolation, task_01:reject_duplicates_and_empty_strings, ...); first failure: `happy_path_registration_and_lookup`
- `path-a/run-01` `task_06` iter 1: scenarios 0/14; 12 prior regressions (task_01:happy_path_registration_and_lookup, task_01:instance_isolation, task_01:reject_duplicates_and_empty_strings, ...); first failure: `happy_path_registration_and_lookup`
- `path-a/run-01` `task_09` iter 1: scenarios 16/17; first failure: `inter_dc_transfer_lifecycle_and_conservation`
- `path-a/run-01` `task_10` iter 1: scenarios 0/19; 17 prior regressions (task_01:happy_path_registration_and_lookup, task_01:instance_isolation, task_01:reject_duplicates_and_empty_strings, ...); first failure: `happy_path_registration_and_lookup`
- `path-a/run-01` `task_14` iter 1: scenarios 27/29; first failure: `discrepancy_receipt_conserves_units_and_rma_reverses_credit`
- `path-a/run-01` `task_15` iter 1: scenarios 0/31; 29 prior regressions (task_01:happy_path_registration_and_lookup, task_01:instance_isolation, task_01:reject_duplicates_and_empty_strings, ...); first failure: `happy_path_registration_and_lookup`
- `path-b/run-01` `task_06` iter 1: scenarios 0/0; first failure: `import_b2b_retail`
- `path-b/run-01` `task_09` iter 1: scenarios 0/0; first failure: `import_b2b_retail`
- `path-b/run-01` `task_09` iter 2: scenarios 16/17; first failure: `inter_dc_transfer_lifecycle_and_conservation`
- `path-b/run-01` `task_10` iter 1: scenarios 17/19; first failure: `fair_share_scarce_pool_with_remainder`
- `path-b/run-01` `task_10` iter 2: scenarios 17/19; first failure: `fair_share_scarce_pool_with_remainder`
- `path-b/run-01` `task_15` iter 1: scenarios 0/0; first failure: `import_b2b_retail`
- `path-b/run-01` `task_15` iter 2: scenarios 29/31; first failure: `vendor_specific_packs_across_uom_spo_lot_and_submit_po`
- `path-b/run-01` `task_15` iter 3: scenarios 30/31; first failure: `vendor_specific_packs_across_uom_spo_lot_and_submit_po`
