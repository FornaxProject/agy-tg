# Security Policy

## Supported Versions

Security fixes are released on the latest `main` branch and latest tagged release of `FornaxProject/agy-tg`.

## Reporting a Vulnerability

Please **do not** open a public GitHub Issue for security vulnerabilities (privilege escalation in `agy-guest-ctl`, sandbox bypass in `GuestPermissionGuard` / Bubblewrap, token leakage, or IDOR).

Report vulnerabilities privately via **GitHub Security Advisories** (`Security → Advisories → Report a vulnerability` on `https://github.com/FornaxProject/agy-tg/security/advisories/new`).

Please include:
- A clear description of the vulnerability and impact.
- Reproduction steps or a minimal proof-of-concept.
- Affected version/commit and host environment (`agy` version, Linux kernel, `bwrap` version).

We aim to acknowledge reports within **48 hours** and coordinate disclosure once a fix is verified.

## Security Model Summary

- **Fail-Closed RBAC:** Unrecognized users cannot interact with ACP sessions; guests are restricted to private DM.
- **OS & Mount Isolation:** Guests execute under a separate Linux system user (`agy-guest`) wrapped by root-owned allowlisted `/usr/local/libexec/agy-guest-ctl` (wildcard-free `sudoers`), private binary `/usr/local/libexec/agy-guest/agy` (`0750 root:agy-guest`), read-only `settings.json` (`0440 root:agy-guest`), and fail-closed per-guest Bubblewrap (`bwrap`) mount/PID/IPC namespaces.
- **Symlink & Path Hardening:** Artifact discovery and delivery reject symlinks, validate `session_id` and allowed roots, and open files with `O_NOFOLLOW` and strict size caps. `GuestPermissionGuard` validates public HTTP(S) URLs for `fetch` to block loopback/RFC1918/link-local SSRF.
- **Secret Hygiene:** Bot tokens, OAuth codes, and invite tokens are redacted from structured logs (after `format_exc_info`); raw exceptions and file-download URLs are never sent to guests; pasted OAuth callback URLs are immediately deleted from Telegram chat history.

## Threat Model Note: `sandbox_shell`

`AGY_TG_GUEST_ALLOW_SANDBOX_SHELL` is **disabled (`false`) by default**. Because `agy acp` itself reads/refreshes the shared guest OAuth token inside `/var/lib/agy-guest` and executes shell commands under the same `agy-guest` UID, regex command filtering in `GuestPermissionGuard` is defense-in-depth rather than a hard kernel boundary. Only enable `sandbox_shell` for trusted guests running against a dedicated guest Google account (and consider host-level `nftables` egress rules blocking loopback/RFC1918 for UID `agy-guest`).
