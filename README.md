# Agent Decay Experiment — Runs & Outputs

This repository stores experiment outputs using a **consistent `experiment_id` namespace** and **branch-per-run** layout so multiple future experiments can coexist cleanly.

## Repository Layout

- **`main` branch:** aggregated metrics logs (`experiments/<experiment_id>/run-log.jsonl`), summary tables, and links to run branches.
- **Run branches (`<experiment_id>/<path_id>/<run_id>`):** each run's standalone git workspace, with one commit per completed task (`chore: seed`, `task: task_01`, ..., `task: task_N`).
- **Local only (`.workspaces/`):** gitignored working directory where the harness materializes isolated per-run git repos before pushing their branches.

## Experiments

| Experiment ID | Logs (`main`) | Run Branches | Notes |
| --- | --- | --- | --- |
| `exp01-b2b-py-smoke` *(MVP smoke)* | `experiments/exp01-b2b-py-smoke/run-log.jsonl` | `exp01-b2b-py-smoke/path-b/run-01`, `exp01-b2b-py-smoke/path-b/run-03` | `run-01`: OpenRouter `google/gemini-3.8-flash` (pre-rename); `run-03`: DeepSeek `deepseek-flash` (`run-02` cancelled before writing code) |
| `exp01-b2b-py` *(planned)* | `experiments/exp01-b2b-py/run-log.jsonl` | `exp01-b2b-py/path-a/run-01`, `exp01-b2b-py/path-b/run-01` | Counted runs start after Stage 2 freeze |

## Pushing a Run Branch

```bash
git -C .workspaces/<experiment_id>/<path_id>/<run_id> push git@github.com:hamednourhani/agent-decay-runs.git <experiment_id>/<path_id>/<run_id>
```
