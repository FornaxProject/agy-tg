"""Cross-platform service managers (Linux/WSL systemd, macOS launchd) and tunnel templates."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from pathlib import Path
from typing import Literal
from xml.sax.saxutils import escape as xml_escape

from agy_tg.host_types import LOCAL_HOST_ID, is_valid_host_id, is_valid_ssh_target
from agy_tg.version import detect_install_kind

HostPlatform = Literal["linux", "wsl", "macos", "other"]
TunnelPlatform = Literal["linux", "macos", "wsl"]

LAUNCHD_LABEL = "io.fornaxproject.agy-tg"

_SYSTEMD_UNIT_TEMPLATE = """[Unit]
Description=Antigravity Telegram Bridge (agy acp)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={work_dir}
EnvironmentFile=%h/.config/agy-tg/env
Environment=PATH={env_path}
ExecStartPre=-/usr/bin/sudo -n /usr/local/libexec/agy-guest-ctl sync-bin
ExecStart={exec_start}
ExecReload=/bin/kill -HUP $MAINPID
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


def detect_platform() -> HostPlatform:
    """Detect whether agy-tg is running on macOS, WSL2, standard Linux, or other OS."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        proc_ver = Path("/proc/version")
        with contextlib.suppress(OSError):
            if proc_ver.is_file() and "microsoft" in proc_ver.read_text(encoding="utf-8").lower():
                return "wsl"
        return "linux"
    return "other"


def is_running_under_service_manager() -> bool:
    """Return True when running inside systemd (`INVOCATION_ID`) or macOS launchd."""
    if os.environ.get("INVOCATION_ID"):
        return True
    xpc = os.environ.get("XPC_SERVICE_NAME", "")
    return bool(xpc and xpc != "0" and LAUNCHD_LABEL in xpc)


def service_restart_argv(unit: str) -> list[str]:
    """Build non-blocking restart argv for the active OS service manager."""
    if sys.platform == "darwin":
        uid = os.getuid() if hasattr(os, "getuid") else 501
        return ["launchctl", "kickstart", "-k", f"gui/{uid}/{LAUNCHD_LABEL}"]
    return ["systemctl", "--user", "restart", "--no-block", unit]


def _use_package_mode(work_dir: Path, package_mode: bool | None) -> bool:
    if package_mode is not None:
        return package_mode
    if (work_dir / "pyproject.toml").is_file():
        return False
    return detect_install_kind() == "package"


def _resolve_agy_tg_bin(explicit: str | None, *, fallback: str) -> str:
    if explicit:
        return explicit
    sibling = Path(sys.executable).parent / "agy-tg"
    which_bin = shutil.which("agy-tg")
    if sibling.is_file():
        if which_bin:
            with contextlib.suppress(OSError):
                if Path(which_bin).resolve() == sibling.resolve():
                    return which_bin
        return str(sibling)
    return which_bin or fallback


def _prepend_bin_dir(path_parts: list[str], binary: str | None) -> None:
    if binary and Path(binary).is_absolute():
        bin_dir = str(Path(binary).parent)
        if bin_dir not in path_parts:
            path_parts.insert(0, bin_dir)


def _resolve_service_argv(
    resolved_path: Path,
    *,
    uv_bin: str | None,
    uv_fallback: str,
    package_mode: bool | None,
    agy_tg_bin: str | None,
    pkg_fallback: str,
) -> tuple[list[str], str | None]:
    if _use_package_mode(resolved_path, package_mode):
        bin_exec = _resolve_agy_tg_bin(agy_tg_bin, fallback=pkg_fallback)
        return ([bin_exec, "run"], bin_exec)
    found_uv = uv_bin if uv_bin is not None else shutil.which("uv")
    uv_exec = found_uv if found_uv else uv_fallback
    return ([uv_exec, "run", "--directory", str(resolved_path), "agy-tg"], found_uv)


def render_systemd_unit(
    work_dir: Path,
    *,
    uv_bin: str | None = None,
    package_mode: bool | None = None,
    agy_tg_bin: str | None = None,
) -> str:
    """Render a portable `systemd --user` unit for git checkouts or PyPI/uv-tool installs."""
    resolved_path = work_dir.expanduser().resolve()
    path_parts = [
        "%h/.local/bin",
        "%h/.local/share/mise/shims",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    argv, tracked = _resolve_service_argv(
        resolved_path,
        uv_bin=uv_bin,
        uv_fallback="/usr/bin/env uv",
        package_mode=package_mode,
        agy_tg_bin=agy_tg_bin,
        pkg_fallback="/usr/bin/env agy-tg",
    )
    _prepend_bin_dir(path_parts, tracked)
    return _SYSTEMD_UNIT_TEMPLATE.format(
        work_dir=str(resolved_path),
        env_path=":".join(path_parts),
        exec_start=" ".join(argv),
    )


def render_launchd_plist(
    work_dir: Path,
    *,
    uv_bin: str | None = None,
    package_mode: bool | None = None,
    agy_tg_bin: str | None = None,
) -> str:
    """Render a macOS LaunchAgent plist (`~/Library/LaunchAgents/io.fornaxproject.agy-tg.plist`)."""
    resolved_path = work_dir.expanduser().resolve()
    home = str(Path.home())
    path_parts = [
        f"{home}/.local/bin",
        f"{home}/.local/share/mise/shims",
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    prog_args, tracked = _resolve_service_argv(
        resolved_path,
        uv_bin=uv_bin,
        uv_fallback="/opt/homebrew/bin/uv",
        package_mode=package_mode,
        agy_tg_bin=agy_tg_bin,
        pkg_fallback=f"{home}/.local/bin/agy-tg",
    )
    _prepend_bin_dir(path_parts, tracked)
    log_dir = f"{home}/Library/Logs"
    args_xml = "\n".join(f"    <string>{xml_escape(arg)}</string>" for arg in prog_args)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LAUNCHD_LABEL}</string>
  <key>WorkingDirectory</key>
  <string>{xml_escape(str(resolved_path))}</string>
  <key>ProgramArguments</key>
  <array>
{args_xml}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{xml_escape(":".join(path_parts))}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{xml_escape(log_dir)}/agy-tg.out.log</string>
  <key>StandardErrorPath</key>
  <string>{xml_escape(log_dir)}/agy-tg.err.log</string>
</dict>
</plist>
"""


def render_tunnel_config(
    host_id: str, *, primary_ssh: str, port: int = 2222, platform: TunnelPlatform = "linux"
) -> str:
    """Render reverse SSH tunnel service config + primary `~/.ssh/config` snippet."""
    if not is_valid_host_id(host_id) or host_id == LOCAL_HOST_ID:
        raise ValueError(f"Invalid host_id: {host_id!r}")
    if not is_valid_ssh_target(primary_ssh):
        raise ValueError(f"Invalid primary SSH target: {primary_ssh!r}")
    if not (1024 <= port <= 65535):
        raise ValueError("Tunnel port must be in 1024..65535")

    ssh_snippet = (
        f"# === Add to ~/.ssh/config on your PRIMARY agy-tg server ===\n"
        f"Host {host_id}\n"
        f"    HostName 127.0.0.1\n"
        f"    Port {port}\n"
        f"    HostKeyAlias {host_id}\n"
        f"    IdentitiesOnly yes\n"
        f"# Pin key: ssh-keyscan -p {port} -H 127.0.0.1"
        f" | sed 's/^127.0.0.1/{host_id}/' >> ~/.ssh/known_hosts\n"
        f"# Register: uv run agy-tg host add {host_id} --ssh {host_id} --reload\n"
    )
    if platform == "macos":
        plist_label = f"io.fornaxproject.agy-tg-tunnel.{host_id}"
        body = f"""# === Save on macOS as ~/Library/LaunchAgents/{plist_label}.plist ===
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{plist_label}</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/ssh</string><string>-NT</string>
    <string>-o</string><string>BatchMode=yes</string>
    <string>-o</string><string>ExitOnForwardFailure=yes</string>
    <string>-o</string><string>ServerAliveInterval=15</string>
    <string>-o</string><string>ServerAliveCountMax=3</string>
    <string>-R</string><string>127.0.0.1:{port}:127.0.0.1:22</string>
    <string>{primary_ssh}</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
# Load: launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{plist_label}.plist
"""
        return body + "\n" + ssh_snippet

    kind_lbl = "WSL2" if platform == "wsl" else "Linux"
    exec_cmd = (
        "/usr/bin/ssh -NT -o BatchMode=yes -o ExitOnForwardFailure=yes "
        "-o ServerAliveInterval=15 -o ServerAliveCountMax=3 "
        f"-R 127.0.0.1:{port}:127.0.0.1:22 {primary_ssh}"
    )
    unit_name = f"agy-tg-tunnel-{host_id}.service"
    unit = (
        f"# === Save on remote {kind_lbl} host as ~/.config/systemd/user/{unit_name} ===\n"
        "[Unit]\n"
        f"Description=Reverse SSH tunnel ({host_id} -> {primary_ssh})\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={exec_cmd}\n"
        "Restart=always\n"
        "RestartSec=10\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
        f"# Enable: systemctl --user daemon-reload && systemctl --user enable --now {unit_name}\n"
        '# Linger: loginctl enable-linger "$USER"\n'
    )
    if platform == "wsl":
        unit += (
            "\n# === Windows Keep-Alive (run in PowerShell once so WSL2 stays running) ===\n"
            '# schtasks /Create /TN "WSL-agy-tg-keepalive" /SC ONLOGON /RL LIMITED '
            '/TR "wsl.exe -d Ubuntu --exec sleep infinity"\n'
        )
    return unit + "\n" + ssh_snippet
