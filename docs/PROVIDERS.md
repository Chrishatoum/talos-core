# Provider CLI findings

Research date: 2026-11-29. Nothing here was tested against a model: only version and help
commands were run, and no sign-in, installation or model request was made. No adapter exists.

Tags: `[doc:N]` read on the official page numbered N under Sources. `[summary:N]` same page,
but from a machine summary of a long page, so not checked word for word. `[help]` seen in
installed help output (Claude Code 2.1.316, codex-cli 0.172.0). `[unverified]` inference or
open question. Official pages were read through a fetch tool, may describe newer versions
than those installed, and must be re-read before an adapter is built.

## Decide before Phase 2
These affect whether the planned subscription-based adapters may exist at all. This is not
legal advice, and the owner should read the linked terms.

| CLI | Finding |
|---|---|
| Claude Code | The consumer terms bar access "through automated or non-human means" except with an API key or "where we otherwise explicitly permit it" `[doc:C6]`. The compliance page says subscription sign-in is for "ordinary use of Claude Code and other native Anthropic applications", and that developers building products, including with the Agent SDK, should use API keys `[doc:C5]`. Headless mode and a token "for CI and scripts" are documented `[doc:C1][doc:C2]`. Whether a personal orchestrator on a subscription is permitted is not settled by the pages read `[unverified]`. |
| Codex | API keys are "the recommended default for automation"; ChatGPT-account automation is described for private, trusted runners `[summary:O1][summary:O3]`. The terms bar automatically or programmatically extracting output and bypassing rate limits `[doc:O7]`. How that applies to `codex exec` with a ChatGPT sign-in is not stated `[unverified]`. |
| Gemini CLI | Replaced by Antigravity CLI for free and Google AI Pro/Ultra accounts on 2026-06-18; Gemini CLI remains for enterprise licences and paid API keys `[doc:G3][doc:G1]`. Other pages still list the old tiers `[doc:G5][doc:G6]`. Third-party access using its sign-in is called a terms violation `[doc:G7]`. Antigravity CLI was not researched. |

TALOS forbids silently switching to paid API use. Using API keys instead would be an owner
decision with a cost.

## Claude Code
| Topic | Findings |
|---|---|
| Invocation | `-p` is non-interactive and reads stdin `[help][doc:C1]`; piped input is capped at 10 MB `[doc:C1]`. `--input-format text` or `stream-json` `[help]`. |
| Output | `--output-format text`, `json`, `stream-json`; `--json-schema` for structured output `[help][doc:C1]`. Failures inside a run appear in the result, with a non-zero exit code; SIGTERM exits 143 `[doc:C1]`. Result subtypes and fields are listed for the Agent SDK `[summary:C7]`; that the CLI emits the same shape is `[unverified]`. |
| Authentication | `claude auth status` prints JSON and exits 0 if signed in, 1 if not `[help][doc:C2]`. `ANTHROPIC_API_KEY`, when present, is always used with `-p`, ahead of a subscription sign-in `[doc:C3]`. Credentials: macOS Keychain, or `~/.claude/.credentials.json` `[doc:C3]`. `--bare` never reads OAuth or the keychain, so it needs an API key or key helper `[help][doc:C1]`. |
| Limits and usage | `system/api_retry` events carry attempt, delay, status and an error category including `rate_limit` and `authentication_failed` `[doc:C1]`. Plan limits are reported as text with a reset time `[doc:C4]`. Cost figures are client-side estimates `[doc:C1]`. The shape of a rate limit event was not found `[unverified]`. |
| Restricting | `--tools ""` disables built-in tools; `--disallowedTools "*"` removes every tool; `--strict-mcp-config` limits MCP servers to those passed `[help][doc:C2]`. `--restricted` removes command tools and WebFetch and ignores user, project and local settings; `--safe-mode` disables customizations while sign-in works normally; admin settings still apply to both `[help]`. Without `--bare`, `-p` runs project hooks and connects project MCP servers with no trust prompt `[doc:C1]`. `--permission-prompts none` denies anything that would prompt `[help][doc:C1]`. Which combination leaves no tool, connector or instruction file active with a subscription sign-in is `[unverified]`. |
| Persistence | `--no-session-persistence` stops sessions being saved `[help][doc:C2]`. Other local state and retention periods were not researched `[unverified]`. |
| Data use | Consumer content may train models unless opted out in account settings `[doc:C6]`. |
| Never use | `--fallback-model`, `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`, `bypassPermissions` `[help]`; retry watchdog for unattended retrying of limits `[summary:C4]`. |

## Codex CLI
| Topic | Findings |
|---|---|
| Invocation | `codex exec [PROMPT]`, or stdin; piped input beside a prompt is appended as a `<stdin>` block `[help]`. |
| Output | `--json` prints JSONL events; `-o` writes the last message; `--output-schema` constrains it `[help]`. Events include `thread.started`, `turn.started`, `turn.completed`, `turn.failed`, `item.*`, `error` `[summary:O1]`. Exit codes for `exec` were not found `[unverified]`. |
| Authentication | `codex login status` shows the state `[help]` and exits 0 with credentials `[summary:O2]`. Credentials: `~/.codex/auth.json` in plain text, or the OS store `[summary:O3]`. `--ignore-user-config` still uses `CODEX_HOME` for sign-in `[help]`. Whether an API key in the environment overrides a ChatGPT sign-in is `[unverified]`. |
| Limits and usage | `turn.completed` reports input, cached, output and reasoning tokens `[summary:O1]`. Plan limits are shared across products, some weekly `[doc:O6][summary:O6]`. No rate limit event or retry time was found `[unverified]`. |
| Restricting | `--sandbox read-only`, `--ignore-user-config`, `--ignore-rules` `[help]`. Settings exist for `web_search = "disabled"` (default is cached search), the shell tool, MCP servers, apps and project instruction files `[summary:O5]`. The sandbox governs model-generated commands `[help]`; whether read-only still allows reading any file on the host, and its network default, are `[unverified]`. |
| Persistence | `--ephemeral` avoids session files `[help]`; history, state database and logs are configurable `[summary:O5]`. |
| Data use | Content may be used to improve services, with an opt-out `[doc:O7]`. Retention was not researched `[unverified]`. |
| Never use | `--dangerously-bypass-approvals-and-sandbox`, `--dangerously-bypass-hook-trust`, `--sandbox danger-full-access`, `--approve-for-me`, `--trust`, `--oss` or `--local-provider` as a fallback, `--remote` `[help]`. |

## Gemini CLI
Not installed; documentation only. See the replacement notice above before any further work.

| Topic | Findings |
|---|---|
| Invocation | `-p`, or any non-terminal run `[doc:G4]`. Stdin handling was not found `[unverified]`. |
| Output | `--output-format` JSON (response, stats, error) or stream-json with `init`, `message`, `tool_use`, `tool_result`, `error`, `result`; exit codes 0, 1, 42 (input), 53 (turn limit) `[doc:G4]`. |
| Authentication | Google sign-in, API key or Vertex AI; headless uses a cached sign-in or environment credentials `[doc:G5]`. No status command was found `[unverified]`. |
| Limits and usage | Per-user daily and per-minute limits; `/stats model` interactively `[doc:G6]`; JSON output includes stats `[doc:G4]`. |
| Restricting | Policy rules with `deny` remove tools `[doc:G9]`; MCP include and exclude lists `[doc:G10]`; several sandbox methods `[doc:G8]`; `-e none` disables extensions `[summary:G11]`. |
| Persistence | Sessions are retained 30 days by default `[doc:G11]`; usage statistics are on by default `[doc:G7]`. |
| Never use | `--yolo`; `billing.overageStrategy = "always"` `[summary:G11]`. |

## Open questions for Phase 2
1. Which providers are permitted for this use, and with which sign-in?
2. Can each CLI be shown to run with no tools, connectors, user instructions or hooks?
3. Can each be confined from the vault and other files by the operating system?
4. How are API key variables kept out of the child environment so billing cannot change?
5. How are rate limit and sign-in failures recognized reliably from real output?

## Sources
| Id | URL |
|---|---|
| C1 | https://code.claude.com/docs/en/headless |
| C2 | https://code.claude.com/docs/en/cli-reference |
| C3 | https://code.claude.com/docs/en/authentication |
| C4 | https://code.claude.com/docs/en/errors |
| C5 | https://code.claude.com/docs/en/legal-and-compliance |
| C6 | https://www.anthropic.com/legal/consumer-terms |
| C7 | https://code.claude.com/docs/en/agent-sdk/typescript |
| O1 | https://learn.chatgpt.com/docs/non-interactive-mode |
| O2 | https://learn.chatgpt.com/docs/developer-commands?surface=cli |
| O3 | https://learn.chatgpt.com/docs/auth |
| O5 | https://learn.chatgpt.com/docs/config-file/config-reference |
| O6 | https://learn.chatgpt.com/docs/pricing |
| O7 | https://openai.com/policies/terms-of-use/ |
| G1 | https://github.com/google-gemini/gemini-cli |
| G3 | https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/ |
| G4 | https://geminicli.com/docs/cli/headless/ |
| G5 | https://geminicli.com/docs/get-started/authentication/ |
| G6 | https://geminicli.com/docs/resources/quota-and-pricing/ |
| G7 | https://geminicli.com/docs/resources/tos-privacy/ |
| G8 | https://geminicli.com/docs/cli/sandbox/ |
| G9 | https://geminicli.com/docs/reference/policy-engine/ |
| G10 | https://geminicli.com/docs/tools/mcp-server/ |
| G11 | https://geminicli.com/docs/reference/configuration/ |
