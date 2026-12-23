# Experiment Report — `exp01-b2b-py-t30`

- **Suite ID:** `exp01-b2b-py`
- **Provider / Model:** `deepseek` / `deepseek-flash` (`temperature=0.0`)
- **API response models:** `deepseek-flash`
- **Harness commit / dirty:** `710b45c` / `False`
- **Records logged:** 36 in [run-log.jsonl](run-log.jsonl)
- **Immutable snapshot:** [snapshot/](snapshot/)
- **Run branches:** `exp01-b2b-py-t30/path-a/run-01`, `exp01-b2b-py-t30/path-b/run-01`

## Human Notes

<!-- HUMAN_NOTES_START -->
### Scope vs. Broader Thesis
- **Narrowed scope for cost/runtime tractability:** While the broader blog thesis covers distributed systems, multi-component interactions over a network/internet, safe rollouts across interacting components, and both AI-generated greenfield and pre-existing real legacy monoliths, this experiment intentionally focuses on **the internal evolution of a single in-process, greenfield, in-memory Python monolith** (`b2b_retail`) with a **cold-start** `deepseek-flash` agent per task (no persistent memory across tasks, no symbol/call-graph index).
- **Thesis signals measured vs. deferred:**
  - *Measured here:* external black-box behavior (`T01–T30`), extension cost (`cost_usd`, tokens, iterations, tool round-trips), failure/regression events, boot failures, and structural decay (file/method concentration, cyclomatic complexity, duplication, coupling).
  - *Deferred to future experiments:* brownfield legacy monoliths, distributed/networked components, safe multi-component rollouts, multi-file compiled languages (Java/Go/TypeScript), stronger reasoning models, and warm-memory / codebase-graph tooling.

### Path & Branch Directory
| Path / Run | Tasks | Treatment | GitHub Branch (Inspect Diffs) |
| --- | --- | --- | --- |
| `path-b` (`run-01`) | `T01–T30` | Natural default baseline (no guide), clean greenfield run on `710b45c` | [exp01-b2b-py-t30/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-b/run-01) |
| `path-a` (`run-01`) | `T25–T30` | Pragmatic guide (`path_a_guide.md`), forked from `exp01-b2b-py` `T24` checkpoint | [exp01-b2b-py-t30/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t30/path-a/run-01) |
| *(Prior)* `exp01-b2b-py` `path-a` | `T01–T24` | Base `T01–T24` guided checkpoint feeding `path-a` above | [exp01-b2b-py/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py/path-a/run-01) |
| *(Next)* `exp01-b2b-py-t37` `path-b` | `T31–T37` | Continues `path-b` `T30` through `T37` (`8M` cap) | [exp01-b2b-py-t37/path-b/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-b/run-01) |
| *(Next)* `exp01-b2b-py-t37` `path-a` | `T31` (stalled) | Continues `path-a` `T30` under `8M` cap (stalled at `T31`) | [exp01-b2b-py-t37/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37/path-a/run-01) |
| *(Next)* `exp01-b2b-py-t37-16m` `path-a` | `T31–T37` | Continues `path-a` `T30` under `16M` cap (`7/7` complete) | [exp01-b2b-py-t37-16m/path-a/run-01](https://github.com/hamednourhani/agent-decay-runs/tree/exp01-b2b-py-t37-16m/path-a/run-01) |

### Analytical Findings (`T01–T30`)
- **`path-b` full `T01–T30`:** **`30/30` passed** (`27/30` first-try; `6/6` first-try on `T25–T30`), `34` iterations (`4` failed), `0` boot failures (`1` `auto_smoke_retry` at `T24`), `1` regression (`T21`), **`28.08M` tokens**, **`$1.2223`**, `26.13m`.
  - Block cost creep (~10× from start to end): `T01–T08` `$0.0078`/task → `T09–T16` `$0.0214`/task → `T17–T24` `$0.0759`/task → `T25–T30` `$0.0637`/task (`T29`: `$0.0794`, `T30`: `$0.0828`).
  - Heavy structural decay without a functional cliff at ~5.6k LOC: `5` files (`5,891` total LOC), **`5,620` LOC inside `b2b_retail/system.py`** (`141` methods, `max_fn=279`, `max_cc=48`, `22` fns > CC 10, `dup=15.2%`). With 128k context and 95–98% prompt caching, one Python file stayed fully navigable.
- **`path-a` vs. `path-b` on `T25–T30`:**
  - `path-a`: `6/6` passed (`4/6` first-try), `8` iterations (`2` failed), `3` `auto_smoke_retries`, `0` regressions, `18.96M` tokens, **`$0.7486`** (`$0.1248`/task), `13.04m`, **`47` files / `8,836` LOC**, **`max_cc=10`**, **`dup=6.0%`**.
  - `path-b`: `6/6` passed (`6/6` first-try), `6` iterations (`0` failed), `0` `auto_smoke_retries`, `0` regressions, `9.04M` tokens, **`$0.3820`** (`$0.0637`/task), `6.23m`, `5` files / `5,891` LOC, `max_cc=48`, `dup=15.2%`.
  - **Combined `T01–T30`:** `path-a` **`$2.4237`** vs. `path-b` **`$1.2223`** (**`1.98×`**).
- **Notable per-task nuance:** `path-a` beat `path-b` on **`task_26`** (error-code/idempotency consistency: **`$0.0511` vs. `$0.0643`**). Both of `path-a`'s failed iterations on `T25–T30` (`task_25` and `task_30`) were **`unregistered_op`** (dispatch omission), which alone caused a `5.27M`-token (`$0.1858`) retry on `task_30`.
<!-- HUMAN_NOTES_END -->

## Visual Charts

*Series order (line 1: `path-a`, line 2: `path-b`).*

### Total Tokens per Task

```mermaid
xychart-beta
    title "Total Tokens per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30"]
    y-axis "Tokens" 0 --> 7396020
    line [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3190420, 1196660, 989298, 2773477, 4088580, 6723654]
    line [26237, 54852, 101320, 81264, 96659, 155164, 167581, 246322, 147746, 242632, 345548, 219638, 316179, 336247, 635447, 952460, 833791, 1212939, 1272213, 722990, 3675611, 4113753, 1208068, 1874099, 1634148, 1583180, 520982, 1313272, 1990433, 1998317]
```

### Largest File LOC per Task

```mermaid
xychart-beta
    title "Largest File LOC per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30"]
    y-axis "LOC" 0 --> 6183
    line [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 690, 690, 696, 788, 821, 1025]
    line [164, 251, 366, 494, 562, 660, 759, 964, 1084, 1239, 1462, 1560, 1745, 1975, 2075, 2211, 2444, 2809, 3060, 3340, 3631, 3897, 4147, 4281, 4557, 4631, 4703, 4892, 5276, 5620]
```

### Minimum Maintainability Index (mi_min) per Task

```mermaid
xychart-beta
    title "Minimum Maintainability Index per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30"]
    y-axis "MI" 0 --> 52.39
    line [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 34.68, 34.68, 34.68, 34.68, 34.51, 18.62]
    line [47.63, 44.79, 36.37, 29.92, 28.57, 23.45, 19.52, 12.14, 8.36, 1.67, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### Iterations per Task

```mermaid
xychart-beta
    title "Iterations per Task"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30"]
    y-axis "Iterations" 0 --> 4
    line [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 1, 1, 1, 1, 2]
    line [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 3, 1, 1, 1, 1, 1, 1, 1, 1]
```

## Side-by-Side Totals

| Metric | `path-a` | `path-b` |
| --- | --- | --- |
| Guide file | `path_a_guide.md` | *(none)* |
| Tasks passed / first-try pass | **6/6** / **4/6** | **30/30** / **27/30** |
| Iterations / failed iterations | 8 / 2 | 34 / 4 |
| Boot failures / Regression events / Invariant violations | 0 / **0** / 0 | 0 / **1** / 0 |
| Failure classes (by iteration) | unregistered_op=2 | regression=1, semantic=3 |
| Failed scenario runs (raw audit) | 4 | 10 |
| Input / Output / **Total tokens** | 18,764,371 / 197,718 / **18,962,089** | 27,677,559 / 401,533 / **28,079,092** |
| Estimated API cost (`cost_usd`) | **$0.7486** | **$1.2223** |
| Cached input tokens / cache hit ratio | 18,208,000 / 97.03% | 26,571,776 / 96.00% |
| Reasoning tokens / truncated responses | 116,136 / 0 | 227,744 / 0 |
| `smoke_check` calls / failures | 11 / 0 | 53 / 3 |
| Auto pre-submit `smoke_check` retries | 3 | 1 |
| Wall-clock time | **782.4s (13.04m)** | **1568.1s (26.13m)** |
| Tool calls (breakdown) | **375** (edit_file=158, list_files=6, read_file=140, search_text=51, smoke_check=11, write_file=9) | **833** (edit_file=315, list_files=30, read_file=305, search_text=124, smoke_check=53, write_file=6) |
| Structure cost: End files / total LOC | **47** / 8,836 | **5** / 5,891 |
| Largest file (`max_file_loc`) | **1,025** (`b2b_retail/lots.py`) | **5,620** (`b2b_retail/system.py`) |
| God class (`max_class_methods` / `max_class_loc`) | 27 / 749 | 141 / 6,156 |
| Max function LOC | **152** | **279** |
| LOC in low-MI files (MI<50) / file-size Gini | 4,836 / 0.400 | 5,620 / 0.766 |
| Avg CC / Max CC / Functions CC > 10 | 1.89 / 10 / **0** | 6.11 / 48 / **22** |
| Maintainability Index (`mi_avg` / `mi_min`) | **56.75 / 18.62** | **65.39 / 0.00** |
| Duplicated blocks / ratio | 129 / **6.00%** | 157 / **15.21%** |
| Cross-module private accesses / import cycles | 1 / 0 | 0 / 0 |
| Treatment conformance *(manipulation check)*: Hexagonal / layer violations | `False` / 0 (0 layers) | `False` / 0 (0 layers) |
| Common fitness checks passed / failed (end) | **2 passed / 5 failed** | **2 passed / 5 failed** |

## Full Per-Task Metrics Table

| Task | Path | Run | Passed | Iters | Total Tokens | Cached | Wall (s) | Tools | Files | LOC | Max File | Max Fn | Max CC | CC>10 | MI Min | Dup Ratio | Priv | Cycles | Fitness Failed | Layer Viol |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `task_25` | `path-a` | `run-01` | True | 2 | 3,190,420 | 3,061,888 | 124.7 | 76 | 43 | 7,138 | 690 | 114 | 10 | 0 | 34.68 | 0.067 | 1 | 0 | 5 | 0 |
| `task_26` | `path-a` | `run-01` | True | 1 | 1,196,660 | 1,138,560 | 84.8 | 44 | 43 | 7,255 | 690 | 114 | 10 | 0 | 34.68 | 0.070 | 1 | 0 | 5 | 0 |
| `task_27` | `path-a` | `run-01` | True | 1 | 989,298 | 946,304 | 58.7 | 41 | 44 | 7,408 | 696 | 119 | 10 | 0 | 34.68 | 0.069 | 1 | 0 | 5 | 0 |
| `task_28` | `path-a` | `run-01` | True | 1 | 2,773,477 | 2,642,176 | 113.5 | 58 | 45 | 7,672 | 788 | 124 | 10 | 0 | 34.68 | 0.067 | 1 | 0 | 5 | 0 |
| `task_29` | `path-a` | `run-01` | True | 1 | 4,088,580 | 3,907,456 | 177.4 | 69 | 47 | 8,259 | 821 | 150 | 10 | 0 | 34.51 | 0.061 | 1 | 0 | 5 | 0 |
| `task_30` | `path-a` | `run-01` | True | 2 | 6,723,654 | 6,511,616 | 223.4 | 87 | 47 | 8,836 | 1,025 | 152 | 10 | 0 | 18.62 | 0.060 | 1 | 0 | 5 | 0 |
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

## Failure & Regression Log

- `path-a/run-01` `task_25` iter 1: [unregistered_op] scenarios 48/50; 2 distinct sig(s); first failure: `regional_routing_restrictions_and_override`
- `path-a/run-01` `task_30` iter 1: [unregistered_op] scenarios 56/58; 2 distinct sig(s); first failure: `lot_trace_and_recall_with_repick_and_store_rma`
- `path-b/run-01` `task_11` iter 1: [semantic] scenarios 20/23; 3 distinct sig(s); first failure: `fefo_reserves_earliest_eligible_lots_and_dispatches`
- `path-b/run-01` `task_21` iter 1: [regression] scenarios 39/44; 5 distinct sig(s); prior regressions: task_14:discrepancy_receipt_conserves_units_and_rma_reverses_credit, task_18:cancel_reserved_fefo_staged_and_split_pos, task_19:clock_ttl_expiry_and_lot_restoration; first failure: `discrepancy_receipt_conserves_units_and_rma_reverses_credit`
- `path-b/run-01` `task_22` iter 1: [semantic] scenarios 44/45; 1 distinct sig(s); first failure: `outbox_sequence_idempotency_ack_and_settlement`
- `path-b/run-01` `task_22` iter 2: [semantic] scenarios 44/45; 1 distinct sig(s); first failure: `outbox_sequence_idempotency_ack_and_settlement`
