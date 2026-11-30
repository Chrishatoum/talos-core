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

## Releasing a held run
TALOS holds a destination when it cannot prove that a run's processes are gone: it then
refuses work for it as `busy`, also after a restart. Nothing releases it automatically, and
no release path signals a process. Phase 2 runs only fake programs.

1. Stop TALOS. The commands refuse to run while it holds the run records.
2. `uv run python -m talos runs list --config <config>` shows each held run and whether its
   process groups are `present`, `gone` or `unknown`.
3. If a group is present, look at it yourself (`ps -o pid,pgid,command -g <id>`). An id may
   have been reused by an unrelated program. End a process only if you know what it is.
4. `uv run python -m talos runs release <run id> --config <config>` succeeds only when every
   recorded group is gone. There is no override. In `released.log` beside the records,
   `cleanup_verified` means the groups were gone and the working directory removed;
   `released` means the run's record was removed too. A `cleanup_verified` entry without a
   `released` entry is not a completed release: check with `runs list`. If the command says
   the run was released but its completion could not be logged, the run is no longer held.
5. A record marked `released` without a recorded program group cannot be released by the
   command. The same applies to unreadable records. Both need manual inspection of the
   `runs` directory under the state root.

A check that a group is gone says nothing about a process that left the group.

If a release fails because the working directory cannot be removed (for example a file locked
with `chflags uchg`), the run stays held and nothing is logged. With TALOS stopped, inspect
`work/<run id>` under the state root, make it removable, and run the release again.
