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
- **OS & Mount Isolation:** Guests execute under a separate Linux system user (`agy-guest`) wrapped by root-owned allowlisted `/usr/local/libexec/agy-guest-ctl` (wildcard-free `sudoers`) and per-guest Bubblewrap (`bwrap`) mount namespaces.
- **Secret Hygiene:** Bot tokens, OAuth codes, and invite tokens are redacted from structured logs; pasted OAuth callback URLs are immediately deleted from Telegram chat history.
