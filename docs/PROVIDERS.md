# Provider CLI findings

Research date: 2026-11-29; Codex sign-in paths extended 2026-11-30. Nothing here was tested against a model: only version and help
commands were run, and no sign-in, installation or model request was made. No adapter exists.

Tags: `[doc:N]` read on the official page numbered N under Sources. `[summary:N]` same page,
but from a machine summary of a long page, so not checked word for word. `[help]` seen in
installed help output (Claude Code 2.1.316, codex-cli 0.172.0). `[unverified]` inference or
open question. Official pages were read through a fetch tool, may describe newer versions
than those installed, and must be re-read before an adapter is built.

## Decide before real adapters
These affect whether the planned subscription-based adapters may exist at all. This is not
legal advice, and the owner should read the linked terms.

| CLI | Finding |
|---|---|
| Claude Code | The consumer terms bar access "through automated or non-human means" except with an API key or "where we otherwise explicitly permit it" `[doc:C6]`. The compliance page says subscription sign-in is for "ordinary use of Claude Code and other native Anthropic applications", and that developers building products, including with the Agent SDK, should use API keys `[doc:C5]`. Headless mode and a token "for CI and scripts" are documented `[doc:C1][doc:C2]`. Whether a personal orchestrator on a subscription is permitted is not settled by the pages read `[unverified]`. |
| Codex | Scripted `codex exec` and a ChatGPT plan integration for local personal projects are both documented, under different rules; see "Codex sign-in paths". Neither is cleared for TALOS yet `[unverified]`. |
| Gemini CLI | Replaced by Antigravity CLI for free and Google AI Pro/Ultra accounts on 2026-06-18; Gemini CLI remains for enterprise licences and paid API keys `[doc:G3][doc:G1]`. Other pages still list the old tiers `[doc:G5][doc:G6]`. Third-party access using its sign-in is called a terms violation `[doc:G7]`. Antigravity CLI was not researched. |

TALOS forbids silently switching to paid API use. Using API keys instead would be an owner
decision with a cost.

## Codex sign-in paths
Which rules apply depends on how Codex is signed in. No path has been chosen or tried.

| Path | Documented | Rules and gaps |
|---|---|---|
| `codex exec` with the saved ChatGPT sign-in | Scripted use is documented `[doc:O1]` and reuses saved sign-in by default `[summary:O1]`. | API keys are recommended for automation; account sign-in in CI is for cases that specifically need it, on trusted private runners, one `auth.json` per machine or job stream `[summary:O8]`. No page read says whether unattended personal runs are permitted `[unverified]`. |
| Sign in with ChatGPT plan usage, driving `codex app-server` | Offered to open-source projects and personal projects that run locally `[doc:O9]`. The app registers itself in the sign-in flow, obtains and stores the tokens, and passes the access token to an app-server child process `[doc:O11][doc:O12]`. No page covers `codex exec` with such a token `[unverified]`. | Preview with request limits; hosted tools unavailable, while Codex can still run local shell and MCP tools `[doc:O13]`. Governed by the SIWC terms `[doc:O14][doc:O15]`. |
| API key | Recommended default for automation `[summary:O1][summary:O8]`. | Billed as API use; pricing not researched. Needs an owner decision. |

SIWC terms (effective 2026-11-04) `[doc:O15]`: tokens only through the supported flow, stored
locally under the user's control and never shared; requests must come from the user's
activity or expressly authorized automations, from a runtime the user controls, with express
consent before background use; plan usage only for the connected application, with no general
purpose access for other tools; no bypassing usage limits. They incorporate the Terms of Use,
with an exception tied to their Section 3.2, which was not examined, and the Usage Policies
`[doc:O16]`. How the clause on programmatic extraction `[doc:O7]` applies to this path is not
stated `[unverified]`. The terms page served was the Europe version, for the EEA, Switzerland
and the UK.

Open points `[unverified]`: pages disagree on eligible plans (Plus and Pro `[doc:O9]`, or also
Go and Business `[doc:O10]`); one page says Sign in with ChatGPT is limited to selected
commercial partners while others offer plan usage to local projects; whether it is a beta
service under the Service Terms.

Design effect if chosen: TALOS would hold OAuth tokens, which it does not do today, and would
drive app-server instead of one `codex exec` call. Both need review against SAFETY.md.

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

## Open questions before real adapters
1. Which providers are permitted for this use, and with which sign-in? For Codex, verify
   the rules of the chosen path before enabling it. Antigravity CLI needs its own review.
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
| O8 | https://learn.chatgpt.com/docs/auth/ci-cd-auth |
| O9 | https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt |
| O10 | https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites |
| O11 | https://developers.openai.com/siwc/token-sharing-open-source/sign-in |
| O12 | https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server |
| O13 | https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations |
| O14 | https://openai.com/policies/service-terms/ |
| O15 | https://openai.com/policies/sign-in-with-chatgpt-terms/ |
| O16 | https://openai.com/policies/usage-policies/ |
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
