# Owner checklist: first milestone

1. Create a new private repository named talos-core. Extract the blueprint into its root; commit only the specification files.
2. Use your existing development machine first. You do not need a dedicated Linux server, Telegram bot token, cloud credentials, real documents or paid APIs for Phase 0.
3. Install Git, Python 3.12+, uv and Claude Code via official instructions if not already available. Authenticate Claude Code interactively only if needed for development. Do not place credentials in project files.
4. Open Claude Code at the repository root and paste the prompt below.
5. Review tests and changes before passing Phase 0. Do not onboard your personal vault or turn on background services yet.
6. Later, provision a dedicated Linux host and privately install the other provider CLIs, Telegram bot and local-only data storage as their phases become relevant. Verify provider eligibility and privacy controls before connecting actual data.

## First prompt for Claude Code

Read README.md, CLAUDE.md and every file in docs/. Implement Phase 0 only. Security and privacy take priority over functionality. Use synthetic fixtures, fake provider adapters, no live credentials and no personal data. Enforce separate storage roots and default-deny privacy classification checks. Show your plan, implement, run tests, report limitations and update docs/PROGRESS.md. Do not advance until I review the milestone.

## Owner review checklist
- Does the application repository contain only code, configuration templates, docs and synthetic fixtures?
- Are vault/state/secrets paths outside the checkout?
- Are unknown and restricted data denied for cloud processing?
- Are tests reproducible without real credentials?
- Has Claude accurately reported what is implemented vs merely planned?

Only one GitHub repository is needed: talos-core. Do not create a remote talos-vault or separate dashboard repository.
