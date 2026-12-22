# ADR-0001: Multi-User Isolation, Admin-Enforced Models, and Quota-Share Limits

- **Status:** Accepted
- **Date:** 2026-12-08
- **Target:** `agy-tg` `v0.3.0` (OSS-ready)

## Context

`agy-tg` `v0.2.x` operates as a single-owner bridge (`AGY_TG_OWNER_ID`) backed by a single `agy acp --dangerously-skip-permissions --process-per-session` subprocess running as the host bot user.

Adding guest users inside the same ACP process is unsafe because `agy` settings (`settings.json`) are global per `HOME` / `--app-data-dir`, there is no per-session `disallowedTools`, and all workers share the same Linux UID with read/write access to `~/projects`, `~/.ssh`, and `~/.gemini`.

Live probes on Linux (`agy v1.5.26`, 2026-12-08) confirmed:
1. `agy acp --sandbox --include-default-customizations=false` with isolated `HOME` and `settings.json` (`allowNonWorkspaceAccess: false`, `toolPermission: "ask"`) emits JSON-RPC server-to-client `session/request_permission` requests (`allow_once` / `reject_once`) for shell execution and blocks out-of-workspace reads.
2. `agy usage --json` returns instant (`0s`) float64 `remaining_fraction` and ISO `reset_time` per bucket (`gemini-5h`, `gemini-weekly`, `3p-5h`, `3p-weekly`).
3. `agy acp --login` runs an interactive PKCE flow (`redirect_uri=https://antigravity.google/oauth-callback`) printing the Google OAuth URL to `stdout` and reading the authorization code or redirect URL from `stdin`.

## Decision

1. **Two-Process OS Isolation (Variant B):**
   - `admin_acp`: runs as the host bot user, full workspace access, `--dangerously-skip-permissions --process-per-session`.
   - `guest_acp` (lazy, on-demand): runs as unprivileged Linux user (`agy-guest`) via a root-owned allowlisted wrapper `/usr/local/libexec/agy-guest-ctl` (`acp`, `login`, `logout`, `status`), launched with `agy acp --sandbox --process-per-session --include-default-customizations=false`, separate OAuth token (`0600`), strict `settings.json`, and a bidirectional `session/request_permission` guard denying shell/write/out-of-workspace paths.
   - Guests shut down to `0 MB` RAM after `guest_idle_shutdown_sec`.

2. **Slot Budget (`SlotScheduler`, `max_total_workers = 2`):**
   - `owner` is always guaranteed 1 slot and may use the 2nd slot when guests are idle.
   - All `guest` users share at most 1 slot serialized via FIFO queue (`asyncio.Lock`), with an idle owner 2nd slot preemptible if needed. Guest turns are capped by `guest_turn_timeout_sec` (default `240s`).

3. **DM-Only Guests & Data Scoping:**
   - Guests may only interact in private DM (`chat_type == "private"`, `chat_id == user_id`, `thread_id == 0`). Supergroups/topics are restricted to `owner`.
   - `sessions` and `session_history` carry `user_id`; all lookups (`list_recent`, `get_by_session_id`, artifacts, original image batches, attachment roots) enforce strict `user_id` ownership (anti-IDOR).

4. **Admin-Enforced Model & Quota-Share Limits:**
   - Guests cannot pick or switch models/effort (`🧠 Модель`, `/model`, `/effort` removed for guests).
   - Admin sets per-user `assigned_model` and `assigned_effort` (falling back to global guest defaults), enforced server-side on every session open, resume, and prompt.
   - Per-user limits are enforced as shares of the account's 5-hour and weekly buckets (default `10%` 5h and `10%` weekly, `0%` = unlimited; access has no expiry date). Because guest turns run serially on a dedicated OAuth account, `agy usage --json` float64 deltas (`before - after`) are attributed per `(user_id, bucket_id)` and auto-reset whenever Google's `reset_time` advances.

5. **In-Bot Access & OAuth Management (OSS-Ready):**
   - Zero-config first-run `claim_<token>` bootstrap when `AGY_TG_OWNER_ID` is unset and no owner exists in SQLite; one-time SHA-256 hashed `inv_<token>` invites (with bulk revocation and fail-closed `guest_enabled` guard); strict silent drop for unsolicited DMs (amended 2026-12-22: Knock Flow removed to eliminate spam/oracle vectors and DB pollution; public `default` slash commands cleared in favor of per-chat owner/guest scopes); instant ban with active-turn cancellation.
   - In-bot `agy acp --login` for Admin and Guest profiles with immediate `deleteMessage` of the pasted code/URL and log secret redaction.

## Consequences

- **Positive:** Kernel-enforced boundary protects host owner data; exact quota-share accounting avoids brittle token heuristics; zero-SSH onboarding enables public OSS deployment.
- **Trade-offs:** Delivered in 3 vertical stages (`v0.3.0-a` RBAC/model/quotas → `v0.3.0-b` OS sandbox/scheduler → `v0.3.0` In-Bot OAuth/hardening) to keep each change small, auditable, and strictly tested.
- **Constraint:** Shared `agy-guest` UID relies on `allowNonWorkspaceAccess: false` + `request_permission` guard for guest-to-guest isolation; Stage 2 must include an explicit live security test verifying cross-user and OAuth-token read denial.
