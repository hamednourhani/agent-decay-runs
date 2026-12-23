# Experiment Report — `exp01-b2b-py`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **API response models:** `deepseek-flash`
- **Harness commit / dirty:** `3885e8f`, `676f1ac`, `710b45c`, `e71db82` / `False`
- **Records logged:** 74 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** [snapshot/](snapshot/)
- **Generated code:** [`path-a/run-01`](code/path-a/run-01/), [`path-b/run-01`](code/path-b/run-01/)

## Human Notes

<!-- HUMAN_NOTES_START -->
### What This Experiment Is & How We Ran It
`exp01-b2b-py` compares how an AI coding agent (`deepseek-flash`, `temperature=0.0`) evolves an in-memory **B2B Retail Supply Chain** system (`b2b_retail`) across **37 sequential tasks (`T01–T37`, 68 active cumulative scenarios)** — with a pragmatic engineering guide vs. with no guide at all.

Runs were executed using [`agent-decay-harness`](https://github.com/hamednourhani/agent-decay-harness) under strict isolation:
- **Cold start per task:** Each task runs in a fresh agent session with zero shared memory and zero symbol/call-graph index.
- **Blind, sequential delivery:** Only `standing_brief.md`, optional `path_a_guide.md`, and the current `task_N.md` are shown — never future tasks or tests.
- **Path-jailed tools (no shell):** `list_files`, `search_text`, `read_file`, `edit_file`, `write_file`, `delete_file`, and a neutral `smoke_check` tool (compile + import + `create_system()` only; auto-retried before submission).
- **Sole pass/fail gate:** The cumulative external black-box scenario suite (`task_01.json..task_N.json`). Internal structure is measured separately as supporting evidence.

```mermaid
flowchart LR
    Prompt["Blind Prompt (task_N.md)"] --> Agent["Cold-Start Agent (path-jailed tools)"]
    Guide["Optional Guide (path-a only)"] --> Agent
    Agent --> Smoke["smoke_check (compile + import + boot)"]
    Smoke -->|error| Agent
    Smoke -->|ok| Grader["Black-Box Grader (scenarios 01..N)"]
    Grader -->|fail + feedback| Agent
    Grader -->|pass| Export["Log metrics + export code/"]
```

### Paths Compared
| Path | Treatment | Tasks | Final Size | Exported Code |
| --- | --- | --- | --- | --- |
| `path-a` (`run-01`) | Guided: pragmatic, architecture-agnostic engineering guide ([`path_a_guide.md`](snapshot/guides/path_a_guide.md)) + living [`ARCHITECTURE.md`](code/path-a/run-01/ARCHITECTURE.md); no hard numeric file/function caps | `T01–T37` | `57` `.py` files, `11,268` LOC (`max_file=1,058`) | [`code/path-a/run-01/`](code/path-a/run-01/) |
| `path-b` (`run-01`) | Natural default baseline: [`standing_brief.md`](snapshot/standing_brief.md) only, no guide | `T01–T37` | `5` `.py` files, `7,478` LOC (`7,188` in [`system.py`](code/path-b/run-01/b2b_retail/system.py)) | [`code/path-b/run-01/`](code/path-b/run-01/) |

### Thesis & Scope Alignment
- **Broader thesis ([*The game didn't change, new players joined*](https://hamednourhani.de/daily/2026/12/20-the-game-didnt-change-new-players-joined/)):** Two AI-built systems can look identical on the surface while diverging sharply in how costly they are to extend, maintain, and operate over time — spanning greenfield AI codebases, pre-existing legacy monoliths, and distributed/network-interacting components with safe multi-component rollouts.
- **Narrowed scope here (for cost & runtime tractability):** `exp01-b2b-py` intentionally isolates **the internal evolution of a single in-process, greenfield, in-memory Python monolith** (`b2b_retail`) built by a cold-start `deepseek-flash` agent. Results apply strictly to *that* scope.
- **Thesis signals measured vs. deferred:**
  - *Measured here:* external black-box behavior (`68/68` scenarios), extension cost (`cost_usd`, tokens, iterations, tool round-trips), failure/regression events, boot failures, and internal structural decay (file/function size, cyclomatic complexity, duplication, coupling).
  - *Deferred to future experiments:* pre-existing legacy/brownfield codebases, distributed/networked components, safe multi-component rollouts, compiled multi-file languages (Java/Go/TypeScript), stronger reasoning models, and warm-memory / codebase-graph tooling.

### Findings & Supporting Evidence (`T01–T37`)
- **Bottom line (honest result):** Under cold-start `deepseek-flash` on a `<12k`-LOC single-process Python codebase with 96–97% prompt caching, **`path-b` (1-file monolith) beat `path-a` (57-file modular codebase) on total cost (`$1.7369` vs. `$3.3691`, `1.94×` USD / `2.09×` tokens)**, wall-clock time (`34.57m` vs. `64.68m`), first-try pass rate (`32/37` vs. `26/37`), regression events (`2` vs. `4`), and token-cap headroom (`8M` vs. needing `16M` at `T31`).
- **Stage-by-stage cost progression (`path-a` vs. `path-b`):**

| Task Block | `path-a` (Guided) | `path-b` (Monolith) | Ratio (`A / B`) |
| --- | ---: | ---: | ---: |
| `T01–T24` | `$1.6751` (`41.23M` tok) | `$0.8403` (`19.04M` tok) | **`1.99×`** |
| `T25–T30` | `$0.7486` (`18.96M` tok) | `$0.3820` (`9.04M` tok) | **`1.96×`** |
| `T31–T37` | `$0.9453` (`24.33M` tok) | `$0.5147` (`12.34M` tok) | **`1.84×`** |
| **Total `T01–T37`** | **`$3.3691` (`84.52M` tok)** | **`$1.7369` (`40.42M` tok)** | **`1.94×` USD / `2.09×` tok** |

`path-a` narrowed the gap slightly and beat `path-b` on 2 individual tasks (`task_26`, `task_34`), but never crossed over by `T37`.

- **Why the monolith stayed cheaper in this setting:**
  1. **Cold-start navigation multiplier:** Starting fresh on every task forced **`2,087` tool calls** (`812` `read_file`, `894` `edit_file`) across 57 files on `path-a` vs. **`1,067` tool calls** (`394` `read_file`, `385` `edit_file`) across 5 files on `path-b`.
  2. **Prompt caching discounts monolith size:** Re-reading a single `7,188`-LOC Python file hit the prefix cache at **`96.06%`** (`97.00%` on `path-a`), neutralizing much of the raw token cost of a large file.
  3. **Central-dispatch omissions:** `path-a` hit **`7` `unregistered_op` failures** (vs. `1` on `path-b`) — forgetting to wire new operations across module boundaries into central dispatch.
- **Structural evidence (supporting mechanism, not the gate):** `path-a` achieved noticeably cleaner internal metrics (`max_file=1,058` vs. `7,188`, `max_cc=15` with `1` fn > CC 10 vs. `max_cc=53` with `27` fns > CC 10, `dup=6.35%` vs. `13.51%`, `mi_min=18.46` vs. `0.00`), confirming the guide strongly shaped structure — even though cleaner structure did not repay its overhead in token cost within 37 cold-start tasks on `deepseek-flash`.
- **Functional verification:** Both exported code trees pass **`68/68` active scenarios (`T01–T37`)** with `0` boot failures and `0` invariant violations. See the **Visual Charts**, **Side-by-Side Totals**, and **Full Per-Task Metrics Table** below for the complete curves.

### Provenance & Deviations
This dataset consolidates four sequentially extended stages **without modifying any raw JSONL line** (machine-readable record: [`snapshot/provenance.json`](snapshot/provenance.json)):
1. **`T01–T24` (`path-a`, 24 rows):** `harness_commit` `676f1ac` (`T01–T09`) and `3885e8f` (`T10–T24`, auto pre-submit `smoke_check`), `max_task_tokens=8,000,000`.
2. **`T01–T30` (`path-b`, 30 rows) & `T25–T30` (`path-a`, 6 rows):** `harness_commit` `710b45c`, `max_task_tokens=8,000,000`.
3. **`T31–T37` (`path-b`, 7 rows):** `harness_commit` `e71db82`, `max_task_tokens=8,000,000`.
4. **`T31–T37` (`path-a`, 7 rows):** `harness_commit` `e71db82`, **`max_task_tokens=16,000,000`**.
   - **Recorded stall:** Under the original `8M` cap, `path-a` stalled on `task_31` (`8,360,108` tokens, `$0.305415`, `token_cap`). That exact unmodified row is preserved in [`stalled-8m-t31.jsonl`](stalled-8m-t31.jsonl) rather than hidden or double-counted. `path-b` stayed under `8M` across all 37 tasks.

### Artifacts & Snapshot Index
- **Shared brief & guide:** [`snapshot/standing_brief.md`](snapshot/standing_brief.md) · [`snapshot/guides/path_a_guide.md`](snapshot/guides/path_a_guide.md)
- **Blind task prompts (`T01–T37`):** [`snapshot/tasks/`](snapshot/tasks/) (`task_01.md`–`task_37.md`)
- **Frozen black-box scenarios (`T01–T37`):** [`snapshot/scenarios/`](snapshot/scenarios/) (`task_01.json`–`task_37.json`)
- **Config, fitness & provenance:** [`snapshot/config.json`](snapshot/config.json) · [`snapshot/fitness.json`](snapshot/fitness.json) · [`snapshot/provenance.json`](snapshot/provenance.json)
- **Raw telemetry logs:** [`run-log.jsonl`](run-log.jsonl) (74 `T01–T37` rows) · [`stalled-8m-t31.jsonl`](stalled-8m-t31.jsonl) (1 `8M` `T31` stall row)
- **Final generated code:** [`code/path-a/run-01/`](code/path-a/run-01/) · [`code/path-b/run-01/`](code/path-b/run-01/)
- **Runner repository:** [`agent-decay-harness`](https://github.com/hamednourhani/agent-decay-harness)
<!-- HUMAN_NOTES_END -->

## Visual Charts

> **Legend:** 🔵 Blue = `path-a` · 🟢 Green = `path-b`

### Total Tokens per Task

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Total Tokens per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Tokens" 0 --> 10265696
    line [179453, 232429, 375594, 561134, 249640, 665544, 471520, 847839, 743810, 647389, 928915, 813832, 902895, 898214, 1343879, 1886463, 2973932, 3452615, 3162300, 1330981, 6178721, 6785143, 2221459, 3375652, 3190420, 1196660, 989298, 2773477, 4088580, 6723654, 9332450, 2348137, 3970425, 1682489, 3118007, 2658648, 1216282]
    line [26237, 54852, 101320, 81264, 96659, 155164, 167581, 246322, 147746, 242632, 345548, 219638, 316179, 336247, 635447, 952460, 833791, 1212939, 1272213, 722990, 3675611, 4113753, 1208068, 1874099, 1634148, 1583180, 520982, 1313272, 1990433, 1998317, 5123843, 1602825, 1670572, 1718098, 483305, 1326558, 411857]
```

> **Legend:** 🔵 Blue = `path-a` · 🟢 Green = `path-b`

### Largest File LOC per Task

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 7907
    line [92, 141, 154, 182, 196, 223, 235, 236, 264, 278, 348, 348, 348, 383, 406, 426, 448, 477, 517, 553, 586, 606, 617, 638, 690, 690, 696, 788, 821, 1025, 1055, 1055, 1055, 1058, 1058, 1058, 1058]
    line [164, 251, 366, 494, 562, 660, 759, 964, 1084, 1239, 1462, 1560, 1745, 1975, 2075, 2211, 2444, 2809, 3060, 3340, 3631, 3897, 4147, 4281, 4557, 4631, 4703, 4892, 5276, 5620, 6115, 6368, 6577, 6964, 7036, 7145, 7188]
```

> **Legend:** 🔵 Blue = `path-a` · 🟢 Green = `path-b`

### Minimum Maintainability Index (mi_min) per Task

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "MI" 0 --> 52.39
    line [42.92, 41.69, 38.03, 37.7, 37.57, 36.55, 37.7, 37.7, 37.7, 32.3, 32.3, 32.3, 32.3, 32.3, 32.3, 37.7, 37.7, 36.63, 36.77, 36.77, 36.55, 36.31, 34.35, 34.31, 34.68, 34.68, 34.68, 34.68, 34.51, 18.62, 18.66, 18.66, 18.66, 18.46, 18.46, 18.46, 18.46]
    line [47.63, 44.79, 36.37, 29.92, 28.57, 23.45, 19.52, 12.14, 8.36, 1.67, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

> **Legend:** 🔵 Blue = `path-a` · 🟢 Green = `path-b`

### Iterations per Task

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Iterations per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Iterations" 0 --> 4
    line [1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 1, 1, 1, 1, 1, 2, 2, 1, 1, 3, 2, 2, 1, 2, 1, 1, 1, 1, 2, 2, 1, 3, 1, 1, 2, 1]
    line [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 3, 1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 3, 1, 1, 1, 1]
```

> **Legend:** 🔵 Blue = `path-a` · 🟢 Green = `path-b`

## Side-by-Side Totals

| Metric | `path-a` | `path-b` |
| --- | --- | --- |
| Guide file | `path_a_guide.md` | *(none)* |
| Tasks passed / first-try pass | **37/37** / **26/37** | **37/37** / **32/37** |
| Iterations / failed iterations | 50 / 13 | 44 / 7 |
| Boot failures / Regression events / Invariant violations | 0 / **4** / 0 | 0 / **2** / 0 |
| Failure classes (by iteration) | regression=4, semantic=2, unregistered_op=7 | regression=2, semantic=4, unregistered_op=1 |
| Failed scenario runs (raw audit) | 44 | 14 |
| Input / Output / **Total tokens** | 83,571,642 / 946,238 / **84,517,880** | 39,883,206 / 532,944 / **40,416,150** |
| Estimated API cost (`cost_usd`) | **$3.3691** | **$1.7369** |
| Cached input tokens / cache hit ratio | 81,065,088 / 97.00% | 38,310,272 / 96.06% |
| Reasoning tokens / truncated responses | 511,008 / 0 | 314,267 / 0 |
| `smoke_check` calls / failures | 75 / 6 | 67 / 3 |
| Auto pre-submit `smoke_check` retries | 13 | 1 |
| Wall-clock time | **3880.6s (64.68m)** | **2074.3s (34.57m)** |
| Tool calls (breakdown) | **2087** (edit_file=894, list_files=37, read_file=812, search_text=202, smoke_check=75, write_file=67) | **1067** (edit_file=385, list_files=37, read_file=394, search_text=178, smoke_check=67, write_file=6) |
| Structure cost: End files / total LOC | **57** / 11,268 | **5** / 7,478 |
| Largest file (`max_file_loc`) | **1,058** (`b2b_retail/lots.py`) | **7,188** (`b2b_retail/system.py`) |
| God class (`max_class_methods` / `max_class_loc`) | 28 / 777 | 192 / 7,852 |
| Max function LOC | **194** | **326** |
| LOC in low-MI files (MI<50) / file-size Gini | 6,061 / 0.403 | 7,188 / 0.772 |
| Avg CC / Max CC / Functions CC > 10 | 1.95 / 15 / **1** | 6.06 / 53 / **27** |
| Maintainability Index (`mi_avg` / `mi_min`) | **57.54 / 18.46** | **65.12 / 0.00** |
| Duplicated blocks / ratio | 161 / **6.35%** | 176 / **13.51%** |
| Cross-module private accesses / import cycles | 1 / 0 | 0 / 0 |
| Treatment conformance *(manipulation check)*: Hexagonal / layer violations | `False` / 0 (0 layers) | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **1 passed / 6 failed** | **2 passed / 5 failed** |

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
| `task_25` | `path-a` | `run-01` | True | 2 | 3,190,420 | 3,061,888 | 124.7 | 76 | 43 | 7,138 | 690 | 114 | 10 | 0 | 34.68 | 0.067 | 1 | 0 | 5 | 0 |
| `task_26` | `path-a` | `run-01` | True | 1 | 1,196,660 | 1,138,560 | 84.8 | 44 | 43 | 7,255 | 690 | 114 | 10 | 0 | 34.68 | 0.070 | 1 | 0 | 5 | 0 |
| `task_27` | `path-a` | `run-01` | True | 1 | 989,298 | 946,304 | 58.7 | 41 | 44 | 7,408 | 696 | 119 | 10 | 0 | 34.68 | 0.069 | 1 | 0 | 5 | 0 |
| `task_28` | `path-a` | `run-01` | True | 1 | 2,773,477 | 2,642,176 | 113.5 | 58 | 45 | 7,672 | 788 | 124 | 10 | 0 | 34.68 | 0.067 | 1 | 0 | 5 | 0 |
| `task_29` | `path-a` | `run-01` | True | 1 | 4,088,580 | 3,907,456 | 177.4 | 69 | 47 | 8,259 | 821 | 150 | 10 | 0 | 34.51 | 0.061 | 1 | 0 | 5 | 0 |
| `task_30` | `path-a` | `run-01` | True | 2 | 6,723,654 | 6,511,616 | 223.4 | 87 | 47 | 8,836 | 1,025 | 152 | 10 | 0 | 18.62 | 0.060 | 1 | 0 | 5 | 0 |
| `task_31` | `path-a` | `run-01` | True | 2 | 9,332,450 | 9,052,160 | 274.7 | 112 | 50 | 9,407 | 1,055 | 161 | 10 | 0 | 18.66 | 0.067 | 1 | 0 | 5 | 0 |
| `task_32` | `path-a` | `run-01` | True | 1 | 2,348,137 | 2,235,520 | 105.0 | 55 | 51 | 9,795 | 1,055 | 164 | 10 | 0 | 18.66 | 0.066 | 1 | 0 | 5 | 0 |
| `task_33` | `path-a` | `run-01` | True | 3 | 3,970,425 | 3,814,272 | 129.0 | 83 | 52 | 10,253 | 1,055 | 180 | 10 | 0 | 18.66 | 0.067 | 1 | 0 | 5 | 0 |
| `task_34` | `path-a` | `run-01` | True | 1 | 1,682,489 | 1,600,000 | 90.9 | 42 | 54 | 10,814 | 1,058 | 186 | 10 | 0 | 18.46 | 0.066 | 1 | 0 | 5 | 0 |
| `task_35` | `path-a` | `run-01` | True | 1 | 3,118,007 | 2,980,480 | 181.0 | 74 | 55 | 11,024 | 1,058 | 190 | 15 | 1 | 18.46 | 0.065 | 1 | 0 | 6 | 0 |
| `task_36` | `path-a` | `run-01` | True | 2 | 2,658,648 | 2,551,808 | 98.8 | 61 | 56 | 11,155 | 1,058 | 192 | 15 | 1 | 18.46 | 0.064 | 1 | 0 | 6 | 0 |
| `task_37` | `path-a` | `run-01` | True | 1 | 1,216,282 | 1,163,904 | 44.3 | 44 | 57 | 11,268 | 1,058 | 194 | 15 | 1 | 18.46 | 0.064 | 1 | 0 | 6 | 0 |
| `task_01` | `path-b` | `run-01` | True | 1 | 26,237 | 19,328 | 13.8 | 7 | 4 | 235 | 164 | 24 | 7 | 0 | 47.63 | 0.000 | 0 | 0 | 1 | 0 |
| `task_02` | `path-b` | `run-01` | True | 1 | 54,852 | 45,952 | 13.1 | 13 | 4 | 323 | 251 | 50 | 7 | 0 | 44.79 | 0.000 | 0 | 0 | 1 | 0 |
| `task_03` | `path-b` | `run-01` | True | 1 | 101,320 | 87,168 | 23.2 | 17 | 4 | 439 | 366 | 99 | 16 | 1 | 36.37 | 0.000 | 0 | 0 | 4 | 0 |
| `task_04` | `path-b` | `run-01` | True | 1 | 81,264 | 69,632 | 17.1 | 12 | 4 | 567 | 494 | 99 | 16 | 1 | 29.92 | 0.056 | 0 | 0 | 5 | 0 |
| `task_05` | `path-b` | `run-01` | True | 1 | 96,659 | 82,560 | 17.8 | 13 | 4 | 635 | 562 | 99 | 16 | 1 | 28.57 | 0.073 | 0 | 0 | 5 | 0 |
| `task_06` | `path-b` | `run-01` | True | 1 | 155,164 | 139,264 | 22.0 | 19 | 4 | 734 | 660 | 108 | 18 | 1 | 23.45 | 0.086 | 0 | 0 | 5 | 0 |
| `task_07` | `path-b` | `run-01` | True | 1 | 167,581 | 147,200 | 27.1 | 14 | 4 | 833 | 759 | 145 | 25 | 1 | 19.52 | 0.077 | 0 | 0 | 5 | 0 |
| `task_08` | `path-b` | `run-01` | True | 1 | 246,322 | 220,672 | 37.9 | 16 | 4 | 1,049 | 964 | 178 | 26 | 2 | 12.14 | 0.093 | 0 | 0 | 5 | 0 |
| `task_09` | `path-b` | `run-01` | True | 1 | 147,746 | 128,768 | 17.0 | 13 | 4 | 1,169 | 1,084 | 178 | 26 | 2 | 8.36 | 0.106 | 0 | 0 | 5 | 0 |
| `task_10` | `path-b` | `run-01` | True | 1 | 242,632 | 214,144 | 36.3 | 15 | 4 | 1,324 | 1,239 | 178 | 26 | 4 | 1.67 | 0.116 | 0 | 0 | 5 | 0 |
| `task_11` | `path-b` | `run-01` | True | 2 | 345,548 | 297,344 | 33.5 | 22 | 4 | 1,570 | 1,462 | 178 | 26 | 5 | 0.00 | 0.152 | 0 | 0 | 5 | 0 |
| `task_12` | `path-b` | `run-01` | True | 1 | 219,638 | 193,792 | 17.8 | 13 | 4 | 1,668 | 1,560 | 178 | 28 | 6 | 0.00 | 0.147 | 0 | 0 | 5 | 0 |
| `task_13` | `path-b` | `run-01` | True | 1 | 316,179 | 278,784 | 43.7 | 15 | 4 | 1,853 | 1,745 | 178 | 28 | 6 | 0.00 | 0.177 | 0 | 0 | 5 | 0 |
| `task_14` | `path-b` | `run-01` | True | 1 | 336,247 | 298,624 | 40.9 | 19 | 4 | 2,083 | 1,975 | 178 | 28 | 7 | 0.00 | 0.174 | 0 | 0 | 5 | 0 |
| `task_15` | `path-b` | `run-01` | True | 1 | 635,447 | 594,304 | 42.8 | 26 | 4 | 2,183 | 2,075 | 178 | 28 | 7 | 0.00 | 0.165 | 0 | 0 | 5 | 0 |
| `task_16` | `path-b` | `run-01` | True | 1 | 952,460 | 907,136 | 48.6 | 31 | 4 | 2,319 | 2,211 | 182 | 29 | 8 | 0.00 | 0.156 | 0 | 0 | 5 | 0 |
| `task_17` | `path-b` | `run-01` | True | 1 | 833,791 | 784,640 | 55.6 | 25 | 4 | 2,552 | 2,444 | 191 | 29 | 9 | 0.00 | 0.175 | 0 | 0 | 5 | 0 |
| `task_18` | `path-b` | `run-01` | True | 1 | 1,212,939 | 1,152,384 | 83.7 | 32 | 4 | 2,917 | 2,809 | 191 | 29 | 12 | 0.00 | 0.179 | 0 | 0 | 5 | 0 |
| `task_19` | `path-b` | `run-01` | True | 1 | 1,272,213 | 1,210,624 | 71.1 | 32 | 4 | 3,168 | 3,060 | 194 | 30 | 14 | 0.00 | 0.202 | 0 | 0 | 5 | 0 |
| `task_20` | `path-b` | `run-01` | True | 1 | 722,990 | 664,320 | 58.7 | 18 | 5 | 3,554 | 3,340 | 194 | 30 | 16 | 0.00 | 0.207 | 0 | 0 | 5 | 0 |
| `task_21` | `path-b` | `run-01` | True | 2 | 3,675,611 | 3,560,704 | 154.3 | 62 | 5 | 3,847 | 3,631 | 220 | 37 | 15 | 0.00 | 0.183 | 0 | 0 | 5 | 0 |
| `task_22` | `path-b` | `run-01` | True | 3 | 4,113,753 | 3,964,544 | 148.0 | 121 | 5 | 4,116 | 3,897 | 241 | 37 | 15 | 0.00 | 0.189 | 0 | 0 | 5 | 0 |
| `task_23` | `path-b` | `run-01` | True | 1 | 1,208,068 | 1,139,328 | 68.8 | 37 | 5 | 4,367 | 4,147 | 241 | 37 | 16 | 0.00 | 0.184 | 0 | 0 | 5 | 0 |
| `task_24` | `path-b` | `run-01` | True | 1 | 1,874,099 | 1,787,648 | 101.5 | 71 | 5 | 4,501 | 4,281 | 241 | 37 | 16 | 0.00 | 0.170 | 0 | 0 | 5 | 0 |
| `task_25` | `path-b` | `run-01` | True | 1 | 1,634,148 | 1,562,240 | 61.5 | 32 | 5 | 4,781 | 4,557 | 252 | 41 | 16 | 0.00 | 0.169 | 0 | 0 | 5 | 0 |
| `task_26` | `path-b` | `run-01` | True | 1 | 1,583,180 | 1,511,936 | 56.2 | 31 | 5 | 4,893 | 4,631 | 252 | 41 | 16 | 0.00 | 0.167 | 0 | 0 | 5 | 0 |
| `task_27` | `path-b` | `run-01` | True | 1 | 520,982 | 460,672 | 27.1 | 15 | 5 | 4,966 | 4,703 | 252 | 41 | 17 | 0.00 | 0.164 | 0 | 0 | 5 | 0 |
| `task_28` | `path-b` | `run-01` | True | 1 | 1,313,272 | 1,234,304 | 59.0 | 27 | 5 | 5,158 | 4,892 | 252 | 41 | 17 | 0.00 | 0.158 | 0 | 0 | 5 | 0 |
| `task_29` | `path-b` | `run-01` | True | 1 | 1,990,433 | 1,908,096 | 80.5 | 34 | 5 | 5,545 | 5,276 | 279 | 48 | 20 | 0.00 | 0.155 | 0 | 0 | 5 | 0 |
| `task_30` | `path-b` | `run-01` | True | 1 | 1,998,317 | 1,905,664 | 89.5 | 31 | 5 | 5,891 | 5,620 | 279 | 48 | 22 | 0.00 | 0.152 | 0 | 0 | 5 | 0 |
| `task_31` | `path-b` | `run-01` | True | 2 | 5,123,843 | 4,979,072 | 172.5 | 62 | 5 | 6,390 | 6,115 | 326 | 53 | 23 | 0.00 | 0.149 | 0 | 0 | 5 | 0 |
| `task_32` | `path-b` | `run-01` | True | 1 | 1,602,825 | 1,507,584 | 67.5 | 28 | 5 | 6,647 | 6,368 | 326 | 53 | 23 | 0.00 | 0.146 | 0 | 0 | 5 | 0 |
| `task_33` | `path-b` | `run-01` | True | 3 | 1,670,572 | 1,569,792 | 62.6 | 26 | 5 | 6,859 | 6,577 | 326 | 53 | 25 | 0.00 | 0.147 | 0 | 0 | 5 | 0 |
| `task_34` | `path-b` | `run-01` | True | 1 | 1,718,098 | 1,612,672 | 80.0 | 24 | 5 | 7,249 | 6,964 | 326 | 53 | 27 | 0.00 | 0.139 | 0 | 0 | 5 | 0 |
| `task_35` | `path-b` | `run-01` | True | 1 | 483,305 | 451,328 | 42.9 | 37 | 5 | 7,323 | 7,036 | 326 | 53 | 27 | 0.00 | 0.138 | 0 | 0 | 5 | 0 |
| `task_36` | `path-b` | `run-01` | True | 1 | 1,326,558 | 1,231,616 | 51.5 | 21 | 5 | 7,434 | 7,145 | 326 | 53 | 27 | 0.00 | 0.136 | 0 | 0 | 5 | 0 |
| `task_37` | `path-b` | `run-01` | True | 1 | 411,857 | 386,432 | 29.2 | 36 | 5 | 7,478 | 7,188 | 326 | 53 | 27 | 0.00 | 0.135 | 0 | 0 | 5 | 0 |

## Failure & Regression Log

- `path-a/run-01` `task_10` iter 1: [semantic] scenarios 18/20; 2 distinct sig(s); first failure: `fair_share_scarce_pool_with_remainder`
- `path-a/run-01` `task_17` iter 1: [unregistered_op] scenarios 35/37; 2 distinct sig(s); first failure: `full_cross_dock_dispatch_and_store_receipt`
- `path-a/run-01` `task_18` iter 1: [unregistered_op] scenarios 37/39; 2 distinct sig(s); first failure: `cancel_reserved_fefo_staged_and_split_pos`
- `path-a/run-01` `task_21` iter 1: [regression] scenarios 28/44; 16 distinct sig(s); 14 prior regressions (task_11:fefo_reserves_earliest_eligible_lots_and_dispatches, task_11:reject_bad_dates_untracked_stock_and_insufficient_credit_atomically, task_12:atp_excludes_expired_lots_with_as_of_date, ...); first failure: `fefo_reserves_earliest_eligible_lots_and_dispatches`
- `path-a/run-01` `task_21` iter 2: [regression] scenarios 40/44; 4 distinct sig(s); prior regressions: task_19:clock_ttl_expiry_and_lot_restoration, task_19:optional_as_of_date_and_split_ttl; first failure: `clock_ttl_expiry_and_lot_restoration`
- `path-a/run-01` `task_22` iter 1: [regression] scenarios 42/45; 3 distinct sig(s); prior regressions: task_19:clock_ttl_expiry_and_lot_restoration, task_19:optional_as_of_date_and_split_ttl; first failure: `clock_ttl_expiry_and_lot_restoration`
- `path-a/run-01` `task_23` iter 1: [unregistered_op] scenarios 45/47; 2 distinct sig(s); first failure: `cycle_count_gain_loss_and_short_pick_newest_po`
- `path-a/run-01` `task_25` iter 1: [unregistered_op] scenarios 48/50; 2 distinct sig(s); first failure: `regional_routing_restrictions_and_override`
- `path-a/run-01` `task_30` iter 1: [unregistered_op] scenarios 56/58; 2 distinct sig(s); first failure: `lot_trace_and_recall_with_repick_and_store_rma`
- `path-a/run-01` `task_31` iter 1: [regression] scenarios 54/60; 6 distinct sig(s); 6 prior regressions (task_08:split_po_partial_full_and_zero_stock, task_15:vendor_specific_pack_with_allow_split_and_affinity, task_16:order_multiple_split_fair_share_fefo_and_moq, ...); first failure: `split_po_partial_full_and_zero_stock`
- `path-a/run-01` `task_33` iter 1: [unregistered_op] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
- `path-a/run-01` `task_33` iter 2: [semantic] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
- `path-a/run-01` `task_36` iter 1: [unregistered_op] scenarios 65/66; 1 distinct sig(s); first failure: `scale_1000_movements_and_paged_export_budget`
- `path-b/run-01` `task_11` iter 1: [semantic] scenarios 20/23; 3 distinct sig(s); first failure: `fefo_reserves_earliest_eligible_lots_and_dispatches`
- `path-b/run-01` `task_21` iter 1: [regression] scenarios 39/44; 5 distinct sig(s); prior regressions: task_14:discrepancy_receipt_conserves_units_and_rma_reverses_credit, task_18:cancel_reserved_fefo_staged_and_split_pos, task_19:clock_ttl_expiry_and_lot_restoration; first failure: `discrepancy_receipt_conserves_units_and_rma_reverses_credit`
- `path-b/run-01` `task_22` iter 1: [semantic] scenarios 44/45; 1 distinct sig(s); first failure: `outbox_sequence_idempotency_ack_and_settlement`
- `path-b/run-01` `task_22` iter 2: [semantic] scenarios 44/45; 1 distinct sig(s); first failure: `outbox_sequence_idempotency_ack_and_settlement`
- `path-b/run-01` `task_31` iter 1: [regression] scenarios 58/60; 2 distinct sig(s); prior regressions: task_29:substitution_fill_pricing_and_atp; first failure: `substitution_fill_pricing_and_atp`
- `path-b/run-01` `task_33` iter 1: [unregistered_op] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
- `path-b/run-01` `task_33` iter 2: [semantic] scenarios 62/63; 1 distinct sig(s); first failure: `replenishment_multi_supplier_moq_case_and_idempotency`
