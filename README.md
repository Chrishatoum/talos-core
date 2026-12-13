# TALOS — Personal multi-agent orchestrator

**Many minds. One guardian.**

A single-user, self-hosted assistant for study, personal knowledge, scheduling, writing and ordinary software development. Submit goals via Telegram; execute bounded tasks through interchangeable official AI CLIs; independently verify outputs; require human review for consequential decisions and authorization for external actions.

## Development setup
Phases 0 to 4 provide privacy foundations, a provider contract, an execution engine that
runs a fake program under supervision, durable memory (a SQLite database of goals, tasks,
attempts, decisions and disclosure grants), and a scheduler that runs validated plans with
fake workers: ready tasks run in parallel within capacity, each routed by fixed rules, with a
recorded reason whenever one waits (macOS tested; Ubuntu unverified). There are no real
provider adapters, operating system isolation, model-based planning or Telegram, and no
command starts the scheduler. See
[docs/PROVIDERS.md](docs/PROVIDERS.md) for CLI findings, including open terms questions.

Requires Git, Python 3.12+ and [uv](https://docs.astral.sh/uv/). The first sync downloads dependencies.

```sh
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

Tests use temporary directories and synthetic fixtures. They need a Git checkout and no credentials.

### Check a configuration
Create the four directories, keeping each outside the others (adjust `code` to your checkout):

```sh
mkdir -p ~/talos-vault ~/.local/share/talos ~/.config/talos
chmod 700 ~/talos-vault ~/.local/share/talos ~/.config/talos
cp config.example.toml ~/.config/talos/talos.toml
chmod 600 ~/.config/talos/talos.toml
# edit [storage] code = "/path/to/talos-core"
uv run python -m talos check-config ~/.config/talos/talos.toml
```

Paths must not pass through symlinks. This checks the layout only; it does not isolate any process. Do not put real documents in the vault yet.

## Start here
1. Read CLAUDE.md and docs/ARCHITECTURE.md.
2. Check docs/PROGRESS.md for the current phase; follow docs/PHASES.md sequentially.
3. Use docs/WORKFLOW.md as the behavioral contract and docs/SAFETY.md as the permissions contract.
4. Do not advance a phase until its acceptance criteria pass and the user has reviewed the milestone.

## Technology choices
Ubuntu 24.04 LTS; Python 3.12+, uv, asyncio subprocesses, SQLite with WAL, Pydantic, pytest, python-telegram-bot. Git for versioned artifacts. FastAPI and React/TypeScript/Vite later. Official Claude Code, Codex and Gemini CLI adapters, subject to supported authentication, usage policies and availability. Local fake providers for tests. No automatic paid API fallback.

## PoC scope
Telegram long polling, single authorized user, bounded goal planning, DAG scheduling, dynamic provider choice, independent tests/review, explicit approval, durable task history and local draft artifacts. No external write connectors, arbitrary shell commands, offensive security workflows or automatic execution of consequential actions.

## Future direction
Private personal vault with university, career, coding, schedule, finance, people and projects directories. Local web UI over Tailscale, read-only integrations, supervised draft workflows, optional WhatsApp after official eligibility review, local model fallback and adaptive routing. Keep code and personal vault in separate repositories.

## Privacy-first setup
Start with synthetic data and no live credentials. Create only the application repository initially. Keep the real vault, runtime state and credentials outside it, following docs/SAFETY.md. See docs/GETTING_STARTED.md for the owner checklist and Claude's first assignment.

## Offline deployment rehearsal

Phase 8 adds bounded authenticated backups, sealed restore quarantine and an offline
service lifecycle harness. These use synthetic state only and do not activate restored
work. See [the runbook](docs/DEPLOYMENT.md) for commands, key custody, maintenance
locking and the Phase 6/7 and Ubuntu requirements. No live deployment is included.

## Repository strategy
Create a single private GitHub repository named `talos-core`. All branded subsystems are modules in that repository. See docs/ARCHITECTURE.md for their names and boundaries. The private vault is a separate local directory, not a remote repository. The future dashboard remains inside talos-core.
