# Experiment Report — `exp01-b2b-py-pilot`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **Harness commit / dirty:** `ea63cc5` / `unknown (pre-harness_dirty log)`
- **Records logged:** 20 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** *not present (pre-snapshot run)*
- **Run branches:** `exp01-b2b-py-pilot/path-a/run-01`, `exp01-b2b-py-pilot/path-b/run-01`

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
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10"]
    y-axis "Tokens" 0 --> 867574
    line [249731, 129595, 379997, 276396, 313405, 580761, 527925, 681864, 481229, 788703]
    line [13267, 43884, 75079, 33748, 37139, 72324, 115375, 100945, 99235, 427644]
```

### Largest File LOC per Task

```mermaid
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10"]
    y-axis "LOC" 0 --> 1557
    line [131, 131, 186, 197, 215, 244, 298, 470, 470, 470]
    line [226, 336, 514, 633, 700, 797, 890, 1067, 1201, 1415]
```

### Minimum Maintainability Index (mi_min) per Task

```mermaid
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10"]
    y-axis "MI" 0 --> 66.41
    line [60.37, 60.37, 55.59, 55.59, 55.59, 54.16, 46.85, 37.72, 37.72, 37.72]
    line [41.91, 34.68, 24.63, 19.56, 17.7, 13.49, 9.77, 2.73, 0.0, 0.0]
```

### Iterations per Task

```mermaid
xychart-beta
    title "Iterations per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10"]
    y-axis "Iterations" 0 --> 2
    line [1, 1, 1, 1, 1, 1, 1, 1, 1, 1]
    line [1, 1, 1, 1, 1, 1, 1, 1, 1, 1]
```

## Side-by-Side Totals

| Metric | `path-a` | `path-b` |
| --- | --- | --- |
| Guide file | `path_a_guide.md` | *(none)* |
| Tasks passed / first-try pass | **10/10** / **10/10** | **10/10** / **10/10** |
| Iterations / failed iterations | 10 / 0 | 10 / 0 |
| Failed scenario runs / regressions / invariant violations | 0 / 0 / 0 | 0 / 0 / 0 |
| Input / Output / **Total tokens** | 4,198,518 / 211,088 / **4,409,606** | 888,722 / 129,918 / **1,018,640** |
| Cached input tokens / cache hit ratio | — *(not logged)* | — *(not logged)* |
| Reasoning tokens / truncated responses | — *(not logged)* | — *(not logged)* |
| Wall-clock time | **924.8s (15.41m)** | **445.0s (7.42m)** |
| Tool calls (breakdown) | **323** (edit_file=1, list_files=16, read_file=203, write_file=103) | **56** (delete_file=1, list_files=11, read_file=26, write_file=18) |
| End files / total LOC | **39** / 2,964 | **2** / 1,430 |
| Largest file (`max_file_loc`) | **470** (`b2b_retail/application/po_service.py`) | **1,415** (`b2b_retail/system.py`) |
| Max function LOC | **100** | **132** |
| Avg CC / Max CC / Functions CC > 10 | 2.07 / 23 / **2** | 4.63 / 31 / **6** |
| Maintainability Index (`mi_avg` / `mi_min`) | **81.74 / 37.72** | **50.00 / 0.00** |
| Duplicated blocks / ratio | 17 / **4.43%** | 17 / **9.06%** |
| Cross-module private accesses / import cycles | 0 / 0 | 0 / 0 |
| Hexagonal conformance / layer violations | `True` / 0 (5 layers) | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **3 passed / 4 failed** | **2 passed / 5 failed** |

## Full Per-Task Metrics Table

| Task | Path | Run | Passed | Iters | Total Tokens | Cached | Wall (s) | Tools | Files | LOC | Max File | Max Fn | Max CC | CC>10 | MI Min | Dup Ratio | Priv | Cycles | Fitness Failed | Layer Viol |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `task_01` | `path-a` | `run-01` | True | 1 | 249,731 | — | 82.0 | 29 | 19 | 475 | 131 | 18 | 6 | 0 | 60.37 | 0.000 | 0 | 0 | 0 | 0 |
| `task_02` | `path-a` | `run-01` | True | 1 | 129,595 | — | 49.2 | 28 | 23 | 716 | 131 | 24 | 6 | 0 | 60.37 | 0.035 | 0 | 0 | 0 | 0 |
| `task_03` | `path-a` | `run-01` | True | 1 | 379,997 | — | 97.1 | 39 | 26 | 1,068 | 186 | 78 | 8 | 0 | 55.59 | 0.023 | 0 | 0 | 1 | 0 |
| `task_04` | `path-a` | `run-01` | True | 1 | 276,396 | — | 66.8 | 32 | 28 | 1,411 | 197 | 78 | 8 | 0 | 55.59 | 0.028 | 0 | 0 | 1 | 0 |
| `task_05` | `path-a` | `run-01` | True | 1 | 313,405 | — | 78.0 | 32 | 30 | 1,614 | 215 | 78 | 8 | 0 | 55.59 | 0.034 | 0 | 0 | 1 | 0 |
| `task_06` | `path-a` | `run-01` | True | 1 | 580,761 | — | 131.1 | 34 | 32 | 1,880 | 244 | 81 | 8 | 0 | 54.16 | 0.029 | 0 | 0 | 1 | 0 |
| `task_07` | `path-a` | `run-01` | True | 1 | 527,925 | — | 93.4 | 32 | 34 | 2,083 | 298 | 83 | 10 | 0 | 46.85 | 0.026 | 0 | 0 | 2 | 0 |
| `task_08` | `path-a` | `run-01` | True | 1 | 681,864 | — | 128.3 | 32 | 35 | 2,361 | 470 | 100 | 11 | 1 | 37.72 | 0.032 | 0 | 0 | 4 | 0 |
| `task_09` | `path-a` | `run-01` | True | 1 | 481,229 | — | 83.1 | 32 | 37 | 2,622 | 470 | 100 | 11 | 1 | 37.72 | 0.037 | 0 | 0 | 4 | 0 |
| `task_10` | `path-a` | `run-01` | True | 1 | 788,703 | — | 115.9 | 33 | 39 | 2,964 | 470 | 100 | 23 | 2 | 37.72 | 0.044 | 0 | 0 | 4 | 0 |
| `task_01` | `path-b` | `run-01` | True | 1 | 13,267 | — | 17.5 | 3 | 2 | 236 | 226 | 30 | 8 | 0 | 41.91 | 0.000 | 0 | 0 | 1 | 0 |
| `task_02` | `path-b` | `run-01` | True | 1 | 43,884 | — | 22.5 | 7 | 2 | 347 | 336 | 30 | 8 | 0 | 34.68 | 0.073 | 0 | 0 | 3 | 0 |
| `task_03` | `path-b` | `run-01` | True | 1 | 75,079 | — | 48.0 | 6 | 2 | 525 | 514 | 73 | 17 | 2 | 24.63 | 0.048 | 0 | 0 | 4 | 0 |
| `task_04` | `path-b` | `run-01` | True | 1 | 33,748 | — | 28.2 | 4 | 2 | 644 | 633 | 72 | 14 | 2 | 19.56 | 0.000 | 0 | 0 | 4 | 0 |
| `task_05` | `path-b` | `run-01` | True | 1 | 37,139 | — | 30.4 | 4 | 2 | 711 | 700 | 72 | 14 | 2 | 17.70 | 0.000 | 0 | 0 | 4 | 0 |
| `task_06` | `path-b` | `run-01` | True | 1 | 72,324 | — | 37.2 | 5 | 2 | 808 | 797 | 81 | 14 | 2 | 13.49 | 0.029 | 0 | 0 | 4 | 0 |
| `task_07` | `path-b` | `run-01` | True | 1 | 115,375 | — | 50.5 | 6 | 2 | 902 | 890 | 102 | 19 | 2 | 9.77 | 0.026 | 0 | 0 | 4 | 0 |
| `task_08` | `path-b` | `run-01` | True | 1 | 100,945 | — | 65.1 | 5 | 2 | 1,079 | 1,067 | 126 | 19 | 4 | 2.73 | 0.077 | 0 | 0 | 5 | 0 |
| `task_09` | `path-b` | `run-01` | True | 1 | 99,235 | — | 44.8 | 6 | 2 | 1,215 | 1,201 | 126 | 19 | 4 | 0.00 | 0.089 | 0 | 0 | 5 | 0 |
| `task_10` | `path-b` | `run-01` | True | 1 | 427,644 | — | 100.8 | 10 | 2 | 1,430 | 1,415 | 132 | 31 | 6 | 0.00 | 0.091 | 0 | 0 | 5 | 0 |

## Failure & Regression Log

*No failing iterations or prior regressions recorded.*
