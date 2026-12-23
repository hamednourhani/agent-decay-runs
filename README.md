# Agent Decay Experiment — Runs & Outputs

This repository stores experiment outputs on **`main` only** using a consistent `experiment_id` namespace so readers can inspect the final generated code, exact prompts, frozen black-box scenarios, and metrics in one place — without chasing run branches.

## Repository Layout

- **`experiments/<experiment_id>/README.md`:** experiment report with analytical summary, Mermaid charts, and totals.
- **`experiments/<experiment_id>/run-log.jsonl`:** raw per-task telemetry and structural metrics.
- **`experiments/<experiment_id>/snapshot/`:** frozen `config.json`, `fitness.json`, `standing_brief.md`, optional `guides/`, all `tasks/*.md`, and all `scenarios/*.json` needed to reproduce the run.
- **`experiments/<experiment_id>/code/<path_id>/<run_id>/`:** final generated code for each path (exported cleanly with zero `.git/` or bytecode artifacts).
- **Local only (`.workspaces/`):** gitignored working directory where the harness tracks local per-task git churn before mirroring the clean final tree into `code/`.

## Experiments

| Experiment ID | Report & Logs | Final Generated Code | Notes |
| --- | --- | --- | --- |
| `exp01-b2b-py` | [`experiments/exp01-b2b-py/README.md`](experiments/exp01-b2b-py/README.md) · [`run-log.jsonl`](experiments/exp01-b2b-py/run-log.jsonl) | [`path-a/run-01`](experiments/exp01-b2b-py/code/path-a/run-01/) · [`path-b/run-01`](experiments/exp01-b2b-py/code/path-b/run-01/) | Consolidated `T01–T37` on `deepseek-flash` (`68/68` active scenarios passing on both paths; `path-a` `8M` `T31` stall preserved in [`stalled-8m-t31.jsonl`](experiments/exp01-b2b-py/stalled-8m-t31.jsonl)) |
