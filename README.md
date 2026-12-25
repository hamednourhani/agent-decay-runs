# Agent Decay Experiment — Runs & Outputs

> [!WARNING]
> **Deprecated and frozen.** This repository is the original output archive for `exp01-b2b-py` and is kept untouched so earlier links and numbers stay reproducible. For new work, use:
> - [`agenttrial-runs`](https://github.com/hamednourhani/agenttrial-runs) - published runs and outputs for new experiments
> - [`agenttrial`](https://github.com/hamednourhani/agenttrial) - the reusable experiment runner
> - [`agenttrial-suites`](https://github.com/hamednourhani/agenttrial-suites) - standalone benchmark suites

This repository publishes empirical outputs from the **Agent Decay Experiment**, motivated by [*The game didn't change, new players joined*](https://hamednourhani.de/daily/2026/12/20-the-game-didnt-change-new-players-joined/): measuring whether engineering guides and modular structure change long-run extension cost, failure/regression risk, and structural decay when AI coding agents evolve a system task by task.

All runs live on **`main` only** under `experiments/<experiment_id>/` — no run branches are kept. Every experiment bundles its final generated code, exact task prompts, frozen black-box acceptance scenarios, and raw telemetry so readers and external agents can inspect and reproduce results directly.

## How Experiments Are Run

Runs are executed by [`agent-decay-harness`](https://github.com/hamednourhani/agent-decay-harness):

- **Blind, sequential delivery:** One task prompt at a time (`task_01` → `task_N`), with no roadmap or future tasks mounted in the workspace.
- **Controlled tooling:** Path-jailed file tools only (no shell tool) plus an identical neutral `smoke_check` tool (compile + import + `create_system()`, zero scenarios or unit tests).
- **Black-box acceptance gate:** A cumulative JSON scenario suite (`scenarios/task_01.json..task_N.json`) is the sole pass/fail gate. Internal structure is measured separately as supporting evidence.
- **Immutable snapshots:** Exact configs, prompts, guides, fitness rules, and scenarios are saved alongside raw `run-log.jsonl` telemetry.

## Repository Layout (`main`-Only)

```text
experiments/<experiment_id>/
  README.md                 # Analytical report, Mermaid charts, totals, and artifact index
  run-log.jsonl             # Raw append-only per-task telemetry & structural metrics
  snapshot/                 # Frozen inputs needed to reproduce the run
    config.json             # Experiment-level model/harness config
    fitness.json            # Structural fitness thresholds
    standing_brief.md       # Shared baseline brief given to all paths
    guides/                 # Optional path-specific guide(s) (e.g., path_a_guide.md)
    tasks/                  # All blind task prompts (task_01.md..task_N.md)
    scenarios/              # All cumulative black-box scenario files (task_01.json..task_N.json)
    provenance.json         # Optional multi-stage provenance & deviation log
  code/<path_id>/<run_id>/  # Final generated code (clean tree, no .git/ or bytecode)
```

*(Local only: `.workspaces/` is gitignored and used purely by the harness for per-task git churn tracking before exporting the clean final code into `code/`.)*

## Published Experiments

| Experiment ID | Model & Scope | Headline Result (`A / B`) | Report & Raw Data | Snapshot | Final Code |
| --- | --- | --- | --- | --- | --- |
| [`exp01-b2b-py`](experiments/exp01-b2b-py/README.md) | `deepseek-flash`, Python B2B Retail, `T01–T37` (`68` active scenarios) | `path-a`: **`$3.37`** (`84.52M` tok) vs. `path-b`: **`$1.74`** (`40.42M` tok) — **`1.94×` USD** (`68/68` passing on both) | [`README.md`](experiments/exp01-b2b-py/README.md) · [`run-log.jsonl`](experiments/exp01-b2b-py/run-log.jsonl) · [`stalled-8m-t31.jsonl`](experiments/exp01-b2b-py/stalled-8m-t31.jsonl) | [`snapshot/`](experiments/exp01-b2b-py/snapshot/) | [`path-a/run-01`](experiments/exp01-b2b-py/code/path-a/run-01/) · [`path-b/run-01`](experiments/exp01-b2b-py/code/path-b/run-01/) |

## How to Reproduce

Clone [`agent-decay-harness`](https://github.com/hamednourhani/agent-decay-harness), install dependencies with `uv`, provide the target provider API key (see the harness README), and run the matching suite in `experiments/<experiment_id>/`. Every prompt, scenario, guide, and config parameter used here is archived inside [`experiments/<experiment_id>/snapshot/`](experiments/exp01-b2b-py/snapshot/).
