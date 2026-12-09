#!/usr/bin/env bash
# Idempotent provisioner for the isolated agy-guest Linux execution contour.
# Usage: sudo bash deploy/guest/install-guest.sh [BOT_USER]
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "error: run as root (e.g. sudo bash $0)" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOT_USER="${1:-${SUDO_USER:-}}"
if [[ -z "$BOT_USER" || "$BOT_USER" == "root" ]]; then
    echo "usage: sudo bash $0 <BOT_USER>" >&2
    exit 64
fi
if ! id "$BOT_USER" >/dev/null 2>&1; then
    echo "error: Linux user '${BOT_USER}' does not exist" >&2
    exit 1
fi

readonly GUEST_USER="agy-guest"
readonly GUEST_HOME="/var/lib/agy-guest"
readonly CTL_DEST="/usr/local/libexec/agy-guest-ctl"
readonly SUDOERS_DEST="/etc/sudoers.d/agy-guest"

echo "[1/6] Ensuring system user '${GUEST_USER}' and home '${GUEST_HOME}'..."
if ! id "$GUEST_USER" >/dev/null 2>&1; then
    useradd --system --create-home --home-dir "$GUEST_HOME" \
        --shell /usr/sbin/nologin --comment "Antigravity Telegram Guest Sandbox" "$GUEST_USER"
fi

install -d -m 0750 -o "$GUEST_USER" -g "$GUEST_USER" "$GUEST_HOME"
install -d -m 0770 -o "$GUEST_USER" -g "$GUEST_USER" "${GUEST_HOME}/users"
install -d -m 0700 -o "$GUEST_USER" -g "$GUEST_USER" \
    "${GUEST_HOME}/.gemini" \
    "${GUEST_HOME}/.gemini/antigravity-cli" \
    "${GUEST_HOME}/.gemini/antigravity-cli/brain"

echo "[2/6] Installing hardened read-only Antigravity guest settings.json..."
install -m 0440 -o root -g "$GUEST_USER" \
    "${SCRIPT_DIR}/settings.json" \
    "${GUEST_HOME}/.gemini/antigravity-cli/settings.json"

echo "[3/6] Applying least-privilege POSIX ACLs for '${BOT_USER}'..."
if ! command -v setfacl >/dev/null 2>&1; then
    echo "error: setfacl not found; install package 'acl' (sudo apt-get install -y acl)" >&2
    exit 1
fi
setfacl -m "u:${BOT_USER}:--x" "$GUEST_HOME"
setfacl -m "u:${BOT_USER}:rwx" -d -m "u:${BOT_USER}:rwx" "${GUEST_HOME}/users"
setfacl -R -m "u:${BOT_USER}:rwx" "${GUEST_HOME}/users"
setfacl -m "u:${BOT_USER}:--x" "${GUEST_HOME}/.gemini" "${GUEST_HOME}/.gemini/antigravity-cli"
setfacl -m "u:${BOT_USER}:rX" -d -m "u:${BOT_USER}:rX" "${GUEST_HOME}/.gemini/antigravity-cli/brain"
setfacl -R -m "u:${BOT_USER}:rX" "${GUEST_HOME}/.gemini/antigravity-cli/brain"

echo "[4/6] Installing root-owned allowlisted wrapper '${CTL_DEST}'..."
tmp_ctl="$(mktemp)"
trap 'rm -f -- "$tmp_ctl" "${tmp_sudoers:-}"' EXIT
sed "s|^readonly OWNER_USER=.*|readonly OWNER_USER=\"${BOT_USER}\"|" \
    "${SCRIPT_DIR}/agy-guest-ctl" > "$tmp_ctl"
bash -n "$tmp_ctl"
install -m 0755 -o root -g root "$tmp_ctl" "$CTL_DEST"

echo "[5/6] Validating and installing sudoers rule '${SUDOERS_DEST}'..."
tmp_sudoers="$(mktemp)"
sed "s|<BOT_USER>|${BOT_USER}|g" "${SCRIPT_DIR}/sudoers.agy-guest" > "$tmp_sudoers"
visudo -cf "$tmp_sudoers"
install -m 0440 -o root -g root "$tmp_sudoers" "$SUDOERS_DEST"

echo "[6/6] Syncing /usr/local/libexec/agy-guest/agy and verifying Bubblewrap..."
if "$CTL_DEST" sync-bin; then
    echo "  /usr/local/libexec/agy-guest/agy ready."
else
    echo "  warning: sync-bin failed (install agy CLI for '${BOT_USER}' first, then run sudo ${CTL_DEST} sync-bin)" >&2
fi

if command -v bwrap >/dev/null 2>&1; then
    if sudo -u "$GUEST_USER" -H /usr/bin/bwrap --unshare-pid --unshare-ipc --new-session --ro-bind / / --dev /dev --proc /proc /bin/true 2>/dev/null; then
        echo "  bwrap mount/pid/ipc namespace isolation: OK"
    else
        echo "  warning: bwrap found but failed self-test; check userns sysctl/AppArmor" >&2
    fi
else
    echo "  error: bubblewrap is required for fail-closed guest isolation (install 'bubblewrap')" >&2
    exit 1
fi

echo "Done. Set AGY_TG_GUEST_ENABLED=true in ~${BOT_USER}/.config/agy-tg/env and restart agy-tg.service."
