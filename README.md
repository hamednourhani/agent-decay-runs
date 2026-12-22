# Agent Decay Experiment — Runs & Outputs

This repository stores experiment outputs using a **consistent `experiment_id` namespace** and **branch-per-run** layout so multiple future experiments can coexist cleanly.

## Repository Layout

- **`main` branch:** aggregated metrics logs (`experiments/<experiment_id>/run-log.jsonl`), summary tables, and links to run branches.
- **Run branches (`<experiment_id>/<path_id>/<run_id>`):** each run's standalone git workspace, with one commit per completed task (`chore: seed`, `task: task_01`, ..., `task: task_N`).
- **Local only (`.workspaces/`):** gitignored working directory where the harness materializes isolated per-run git repos before pushing their branches.

## Experiments

| Experiment ID | Logs (`main`) | Run Branches | Notes |
| --- | --- | --- | --- |
| `exp01-b2b-py` *(ready)* | `experiments/exp01-b2b-py/run-log.jsonl` | `exp01-b2b-py/path-a/run-01`, `exp01-b2b-py/path-b/run-01` | Pre-freeze smoke/pilot outputs cleared for clean Flash `1×` validation run (`task_01..task_24`, `--require-clean`) |

## Pushing a Run Branch

```bash
git -C .workspaces/<experiment_id>/<path_id>/<run_id> push git@github.com:hamednourhani/agent-decay-runs.git <experiment_id>/<path_id>/<run_id>
```
