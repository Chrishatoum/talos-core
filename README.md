# TALOS — Personal multi-agent orchestrator

**Many minds. One guardian.**

A single-user, self-hosted assistant for study, personal knowledge, scheduling, writing and ordinary software development. Submit goals via Telegram; execute bounded tasks through interchangeable official AI CLIs; independently verify outputs; require human review for consequential decisions and authorization for external actions.

## Start here
1. Read CLAUDE.md and docs/ARCHITECTURE.md.
2. Implement Phase 0 in docs/PHASES.md, then proceed sequentially.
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

## Repository strategy
Create a single private GitHub repository named `talos-core`. All branded subsystems are modules in that repository. See docs/ARCHITECTURE.md for their names and boundaries. The private vault is a separate local directory, not a remote repository. The future dashboard remains inside talos-core.
