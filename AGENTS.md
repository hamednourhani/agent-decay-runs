# Agent Instructions — `agent-decay-runs`

Repository storing experiment outputs using a consistent `<experiment_id>` namespace and **branch-per-run** layout.

## 1. Branch & Folder Rules (Do Not Regress)
- **`main` branch:** Stores only `README.md`, `.gitignore`, `AGENTS.md` (`CLAUDE.md` symlink), `experiments/<experiment_id>/run-log.jsonl`, and compiled summary tables/charts.
- **`.workspaces/` (gitignored, local only):** Working directory where the harness materializes standalone per-run git repos. Never commit nested `.git/` folders onto `main` (they appear as broken submodules on GitHub).
- **Run branches (`<experiment_id>/<path_id>/<run_id>`):** Every run pushes its standalone git repo (commits `chore: seed`, `task: task_01`, ..., `task: task_N`) to its own namespaced branch.
- **No flat exported snapshot folders replacing branches:** Keep branch-per-run as the canonical history for comparing runs across experiments.

## 2. Data Integrity Rule
- **Append-only logs:** Never retroactively edit, rewrite, or delete raw lines in `experiments/<experiment_id>/run-log.jsonl` (including failed, stalled, or pre-rename runs). Document any context or schema notes in `agent-decay-notes`.
- All raw planning notes, journals, and analysis drafts live in `agent-decay-notes`, not here.

## 3. Mandatory Pre-Push Security & Confidentiality Check
Before **every** `git push` (on `main` or any `<experiment_id>/<path_id>/<run_id>` branch), scan staged/tracked files and **block the push** if any match is found:
- API keys, tokens, credentials, or `.env` files (`sk-`, `AIza`, `ghp_`, `gho_`, `PRIVATE KEY`, `Bearer `, hardcoded `*_API_KEY=`).
- Employer, proprietary, or confidential names / internal URLs.
- Personal local paths (`/home/<user>`, `/Users/<user>`) or committed binary bytecode (`.pyc`, `__pycache__/`).
- Private journals, plans, or future-task roadmaps (those belong only in `agent-decay-notes`).
