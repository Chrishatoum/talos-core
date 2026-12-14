# Phase 7 Telegram Interface Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** approved by the owner on 2026-12-13 with decisions D1 to D3 and refinements R1 to
R5, folded in below.

**Goal:** `talos serve` runs the scheduler and a Telegram interface in one process; from a private allowlisted chat the owner submits work, follows it, pauses dispatch and approves drafts already presented locally, with simulated workers and the simulated transport only.

**Architecture:**
- **One process** (`talos serve`): scheduler, poller, outbox sender and notifier as asyncio tasks over the one state database.
- **`talos/service.py`** is the Telegram-independent application service; `command/` turns messages into service calls and service results into fixed text.
- **Every update is one transaction:** receipt, effect, queued reply, stored offset.
- **Simulated runtime:** built-in simulated destinations and in-process simulated workers; any other runtime refuses to start.

**Tech Stack:** Python 3.12+, asyncio, Pydantic, pytest. `python-telegram-bot` 22.8 (already locked) as the Bot API HTTP client only, disabled by default.

**Spec:** [phase-7-telegram.md](phase-7-telegram.md). SAFETY.md is normative.

## Global Constraints
- **No contact with Telegram, no token, no real provider, no personal data.** The Bot API transport is tested only against an injected fake HTTP layer.
- **Runtime:** `runtime.mode = "simulated"` only. Destinations `sim-local` (local, vendor `sim-a`), `sim-cloud-1` (cloud, `sim-b`), `sim-cloud-2` (cloud, `sim-c`).
- **Allowlist:** numeric `allowed_user_ids` and `allowed_chat_ids`; private chats only; anything else is ignored silently and stored as `ignored` with the update id only.
- **Submission label:** `[telegram.submission]` classification INTERNAL or CONFIDENTIAL, registered domain and category, 1 to 8 criteria, review level (default `independent_and_owner`). `confidential:` may raise; `restricted:`/`secret:` refused and not stored.
- **Approvals from Telegram:** only `a:`/`r:` on an open, unexpired review request for the current version whose local presentation completed (`presented_locally_at` set after the output was written and flushed, R4); never an override; never a disclosure.
- **Runtime files (R1):** `<state>/runtime/` (0700): `serve-health.json`, `control.sock`. Nothing new under `<state>/runs/`.
- **Outbox (R3):** structured rows (template kind from a closed set, validated JSON parameters of ids, enums, counts, times); text rendered at delivery; incoming text never stored.
- **Credentials (R2):** token only through `talos telegram setup` (hidden prompt), stored `<config root>/telegram-token` 0600; never an argument, environment variable, log, exception or health field. Live needs `transport = "bot-api"` and `serve --live-telegram`; not used in Phase 7.
- **Messages:** plain text, at most 4,096 characters, closed templates over ids, enums, counts and times. Never content, goal text, corrections, criteria text, paths or grant ids.
- **Limits:** callback data at most 64 bytes; at most one message per second to the chat; 30 messages per hour, then hourly summaries.
- **Retention:** receipts and finished outbox rows 7 days.
- **Rows:** ids, closed values, counts and times only. Fixed error messages. Only `memory/database.py` imports `sqlite3`. Only `command/botapi.py` imports `telegram`. `sentinel`, `forge`, `council` import nothing from `command` or `service`.
- **Commands:** `uv run --offline --locked`; each task ends with pytest, `ruff check .`, `ruff format --check .`, `mypy` passing.
- **Commits:** local on `phase-7`, no assistant attribution, no push or merge; `docs/design/web-dashboard.md` never staged.

## Review Focus
- **Crash after the effect committed but before the reply was sent:** the reply is sent on restart from the outbox; the redelivered update is a duplicate and repeats nothing (Task 5).
- **A callback for a request presented, then superseded by a new version or expired:** refused, nothing changes (Task 6).
- **Telegram returns 429 or the network drops mid-poll:** waits `retry_after` or backs off; the offset never advances past an unprocessed update (Tasks 7, 10).
- **The owner pauses while attempts run:** in-flight attempts finish; nothing new launches; pause survives restart (Tasks 4, 9).
- **A burst of 50 task events:** grouped and throttled to the limits above; approvals and failures still arrive within one window (Task 8).

---

### Task 1: Migration 0007 and configuration
**Files:** create `memory/migrations/0007_telegram.sql`, `tests/unit/test_migration_0007.py`; modify `config.py`, `config.example.toml`.
**Produces:** tables `telegram_updates` (rebuilt: update id, kind `message|callback|ignored`, outcome, reply id, received at), `telegram_state` (one row: offset, paused, paused at/by), `telegram_outbox` (template kind, params JSON, no text), `telegram_notified`; column `review_requests.presented_locally_at`. `TelegramConfig(transport: Literal["simulated","bot-api"]="simulated", allowed_user_ids, allowed_chat_ids, token_file: Path|None, submission: SubmissionConfig|None)`; `RuntimeConfig(mode: Literal["simulated"])`.
- [ ] Tests: `test_0007_keeps_existing_receipts_as_ids_only`; `test_outbox_has_no_text_column`; `test_submission_label_must_be_internal_or_stricter` (PUBLIC refused; RESTRICTED refused for Telegram); `test_token_file_must_be_outside_repository_and_state`; `test_bot_api_needs_a_token_file`; `test_telegram_ids_are_integers_not_booleans`.
- [ ] Commit `feat: migration 0007 and Telegram configuration`.

### Task 2: Trusted submission template
**Files:** create `atlas/intake.py`, `tests/unit/test_intake.py`.
**Produces:** `parse_submission(text: str, config: SubmissionConfig) -> Submission` (`raise_to: Classification|None`, body bytes); `submission_plan(submission, config, owner_id, registry) -> Plan` validated by `validate_plan`.
- [ ] Tests: `test_label_is_the_configured_default`; `test_confidential_prefix_raises`; `test_restricted_and_secret_prefixes_are_refused`; `test_lowering_is_impossible`; `test_empty_and_oversized_text_refused`; `test_plan_has_one_writer_task_at_the_configured_level`.
- [ ] Commit `feat: trusted template for Telegram submissions`.

### Task 3: Simulated runtime
**Files:** create `forge/simulated.py`, `tests/unit/test_simulated_runtime.py`.
**Produces:** `SIMULATED_REGISTRY(config) -> PolicyRegistry`, `SimulatedWorker` (deterministic: drafts a fixed synthetic text per task; as reviewer answers a valid all-pass verdict for the criterion ids it is sent), `simulated_routing() -> RoutingTable`.
- [ ] Tests: `test_registry_has_three_vendors_and_no_real_destination`; `test_simulated_worker_never_echoes_input`; `test_review_runs_on_a_different_vendor`.
- [ ] Commit `feat: simulated workers and destinations for talos serve`.

### Task 4: Application service
**Files:** rewrite `service.py`; create `tests/unit/test_application_service.py`; modify `nexus/scheduler.py` (pause flag read before launching).
**Produces:** the API in the design (`submit`, `overview`, `tasks`, `workers`, `limits`, `approvals`, `cancel`, `pause`, `resume`, `history`, `approve_presented`, `reject_presented`) returning typed results; `resolve_task(prefix) -> str`.
- [ ] Tests: `test_submit_creates_goal_and_task_in_the_callers_transaction`; `test_pause_stops_new_launches_and_survives_restart`; `test_limits_shows_unknown_without_a_trusted_report`; `test_limits_shows_a_trusted_report_with_its_age`; `test_approve_presented_needs_a_completed_local_presentation` (opened but not confirmed, interrupted output, failed presentation, expired, changed version: all refused); `test_override_and_disclosure_are_not_offered`; `test_prefix_must_be_unique_and_eight_characters`.
- [ ] Commit `feat: Telegram-independent application service`.

### Task 5: Atomic update processing
**Files:** rewrite `command/telegram.py`; create `command/messages.py`, `tests/unit/test_telegram_processing.py`.
**Produces:** `TelegramInterface.process(update) -> None`: allowlist and chat type, then one outermost transaction (receipt, effect, outbox reply, offset). `render(result) -> str` templates.
- [ ] Tests: `test_strangers_and_groups_are_ignored_silently`; `test_receipt_effect_reply_and_offset_commit_together` (crash injected after the effect: nothing persisted; redelivery creates exactly one goal); `test_duplicate_repeats_no_effect`; `test_every_command_replies_within_4096_characters`; `test_lists_are_capped_with_and_n_more`.
- [ ] Commit `feat: atomic Telegram update processing`.

### Task 6: Commands and callbacks
**Files:** `command/messages.py`, `command/telegram.py`; `tests/unit/test_telegram_commands.py`.
- [ ] Tests: one per command (`/start` … `/history`); `test_callback_approves_only_a_locally_presented_request`; `test_callback_on_superseded_or_expired_request_changes_nothing`; `test_override_needed_is_refused_in_telegram`; `test_disclosure_callback_is_refused_and_issues_no_grant`; `test_callback_data_fits_64_bytes`; `test_every_callback_is_answered`.
- [ ] Commit `feat: Telegram commands and bound callbacks`.

### Task 7: Outbox sender
**Files:** create `command/outbox.py`, `tests/unit/test_outbox.py`.
**Produces:** `OutboxSender(database, transport, clock, sleep)` with `run()`; per-chat one message per second; `RetryAfter` honoured; exponential backoff 1–60 s on network errors; permanent errors marked failed.
- [ ] Tests: `test_sends_in_order_and_marks_sent`; `test_retry_after_is_waited`; `test_network_errors_back_off`; `test_unsent_messages_survive_restart`; `test_permanent_failure_is_recorded_not_retried`.
- [ ] Commit `feat: durable Telegram outbox with rate limits`.

### Task 8: Notifications
**Files:** create `command/notify.py`, `tests/unit/test_notifications.py`; modify `nexus/scheduler.py` (a notifier hook after each cycle, in its transaction).
- [ ] Tests: `test_each_event_kind_is_notified_once`; `test_verification_and_revision_progress_are_shown`; `test_events_group_per_goal_within_ten_seconds`; `test_hourly_cap_becomes_a_summary`; `test_presented_request_gets_approve_and_reject_buttons`; `test_notifications_hold_no_content` (scan against every stored content file).
- [ ] Commit `feat: grouped, throttled Telegram notifications`.

### Task 9: `talos serve`, health, shutdown and setup
**Files:** create `serve.py`, `command/setup.py`, `tests/unit/test_serve.py`, `tests/unit/test_telegram_setup.py`, `tests/privacy/test_serve_restart.py`; modify `__main__.py` (`serve`, `health`, `telegram setup`).
- [ ] Tests: `test_serve_refuses_any_mode_but_simulated`; `test_runtime_files_live_outside_runs` and `test_service_restart_preserves_execution_capacity` (R1); `test_setup_hides_the_token_and_writes_a_private_file`, `test_setup_refuses_an_existing_file_without_replace`, `test_setup_never_contacts_telegram`, `test_token_absent_from_output_errors_and_config` (R2); `test_live_telegram_needs_both_switches`; `test_health_file_is_private_and_holds_no_content`; `test_sigterm_finishes_in_flight_then_stops`; `test_second_signal_cancels_at_once`; `test_restart_repeats_nothing` (crash during an attempt, during a reply, during a poll); `test_one_instance_per_state_root`.
- [ ] Commit `feat: talos serve with health and graceful shutdown`.

### Task 10: Bot API transport (disabled by default)
**Files:** create `command/botapi.py`, `tests/unit/test_botapi_transport.py`; modify `tests/privacy/test_boundaries.py` (only `botapi.py` imports `telegram`).
**Produces:** `BotApiTransport(token_file, request=None)` over `telegram.Bot`: `get_updates(offset, timeout=50, allowed_updates=["message","callback_query"])`, `send`, `answer_callback`; refuses to start if `getWebhookInfo` shows a webhook.
- [ ] Tests (fake HTTP layer injected into `Bot`): `test_long_poll_passes_the_stored_offset`; `test_retry_after_and_network_errors_map_to_transport_errors`; `test_webhook_set_refuses_to_start`; `test_token_never_appears_in_repr_errors_or_logs`; `test_no_test_contacts_telegram` (network sockets refused during the module).
- [ ] Commit `feat: Bot API transport behind an explicit switch`.

### Task 11: Local control socket (approved, D1)
**Files:** create `command/control.py`, `tests/unit/test_control_socket.py`; modify `__main__.py` (owner commands use the socket when the service runs).
- [ ] Tests: `test_socket_is_private_and_checks_peer_uid`; `test_draft_show_through_the_running_service_confirms_presentation_only_after_the_write`; `test_broken_pipe_leaves_presentation_unconfirmed`; `test_no_network_listener`; `test_unknown_request_types_are_refused`; `test_commands_fall_back_to_the_database_when_stopped`.
- [ ] Commit `feat: private control socket for owner commands`.

### Task 12: End-to-end, privacy, records
**Files:** create `tests/privacy/test_telegram_e2e.py`, `tests/privacy/test_telegram_leakage.py`; modify `memory/retention.py` (messaging retention), `docs/PROGRESS.md`, `docs/DECISIONS.md`, `docs/ARCHITECTURE.md`, `docs/GETTING_STARTED.md`, `docs/design/phase-7-deployment-contract.md`.
- [ ] Tests: `test_full_conversation_task_to_approval` (simulated transport and workers: `/task`, start and review notifications, "waiting for your approval", local `draft show`, approve button, dependents released); `test_unauthorized_conversation_has_no_effect`; `test_restart_mid_conversation`; `test_no_content_goal_text_or_token_leaves_the_process`; `test_messaging_retention`.
- [ ] Breakage checks (each must fail a named test): commit the receipt before the effect; allow a disclosure callback; accept a request whose presentation was not confirmed; put the health file in `runs/`; store reply text in the outbox; drop the length cap; record a stranger's user id.
- [ ] Fresh-clone run on Python 3.12 and 3.14; restart tests 20 times; one fresh independent reviewer on the whole branch; fix blocking findings test-first.
- [ ] Commit `docs: Phase 7 records and deployment contract`.
