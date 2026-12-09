# Desk Runner

Draft meeting minutes inside a scoped directory: the model writes the draft, the program enforces the boundary, and files are written only after explicit user approval.

## What 0.3.2 does

- Creating a task stores only the task name, scoped subdirectory, Markdown filename, transcript and requirements. Status is `draft`; no file is written.
- `generate` asks the model for Markdown minutes. The program requires at least 80 characters and a `## ` section, then stores the draft with its SHA-256.
- `judge` classifies the draft as `usable / needs_work / blocked`; only `usable` can be approved.
- The user approves, then explicitly writes. The write is claimed by the store before any file mutation, uses a unique temporary file and a durable intent, restores exact previous bytes on replace failure, and recovers a failed DB commit on restart. A failed or conflicting restore preserves the scene as `recovery_required` instead of claiming a rollback. If recovery's own completion commit fails transiently, the record version and durable intent version move together in one transaction, so a later start can finish exactly once.
- `explain` explains the decision; `observe` may call `list_workspace / read_file / check_scope / finish` for at most 4 steps.
- Every model request stops at a preview page showing endpoint, model, prompts, output limit and timeout.
- A config or record change invalidates the pending request with HTTP 409; there is no silent retry or model fallback.
- BYOK keys are encrypted with AES-GCM and never rendered, exported or written to run output.
- Export derives facts fixed on each run: request attempt, sent/response, model-call success, product validation, requested and actual model, and endpoint source. Later settings changes never rewrite history; a loopback endpoint is not automatically synthetic, and unverifiable identity is `unknown`.

## Status flow

`draft → generated → reviewed → approved → writing → completed`

A failed restore enters `recovery_required` with the pending intent and scene preserved; a verified retry returns to `approved`. A `needs_work` or `blocked` verdict cannot be approved. `archived` is available only after generation.

## Run locally

```bash
python -m app.cli demo
python -m app.cli serve --port 8080
```

Defaults: `data/app.db` and `data/desk-root`; override with `APP_DB`, `DESK_ROOT` or `serve --db`. The key file is `.desk-runner-key` beside the database.

## Pages

- `/` landing page
- `/app` workbench
- `/app/tasks` task list
- `/app/tasks/new` create task
- `/app/tasks/{id}` task detail
- `/app/tasks/{id}/export` JSON export
- `/app/ai` model runs and pending confirmations
- `/app/ai/runs/{id}` run detail
- `/app/ai/pending/{id}` pre-send confirmation
- `/app/settings/ai` BYOK settings
- `/help` help
- `/api/health` version probe

## Tests and evidence

```bash
python -m unittest discover -s tests -v
python -m ruff check app tests scripts
python scripts/ui_evidence.py --out ui-evidence
```

UI evidence uses only a loopback synthetic model created by the script. It never uses a real key, model or customer data. `ui-evidence/manifest.json` records model calls, write receipt, scope rejection, config-drift 409, observe tool sequence, mobile overflow and file SHA-256 values.

## Boundaries

- The model never writes files directly. Writes happen only in program code after user approval.
- Only relative paths inside the scoped root are allowed; absolute paths and `../` are rejected. Filenames must end in `.md`.
- A draft cannot be approved without model generation and judgment; an unapproved draft cannot be written.
- A content hash mismatch against the generated draft blocks the write.
- Failures are not retried automatically and do not switch models silently.

Author: shiyi
