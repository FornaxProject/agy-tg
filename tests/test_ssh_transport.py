"""Hermetic tests for SshTransport hardening, remote FS helper security, and remote IO."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from agy_tg.acp_client import AcpClient
from agy_tg.acp_types import AcpSessionInfo, ModelChoice
from agy_tg.artifacts import CB_ART, ArtifactInfo, handle_artifact_callback
from agy_tg.config import Settings
from agy_tg.handlers import BridgeController
from agy_tg.host_registry import HostBackend, HostRegistry
from agy_tg.host_types import LOCAL_HOST_ID, HostConfig, HostHealth, RemoteFileStat
from agy_tg.local_transport import LocalTransport
from agy_tg.project_blank import ProjectDraft
from agy_tg.quota import QuotaRow
from agy_tg.remote_fs_script import REMOTE_FS_SCRIPT
from agy_tg.ssh_transport import SshTransport
from agy_tg.store import SessionRecord, SessionStore
from agy_tg.tg_kit.access import AccessPolicy
from agy_tg.tg_kit.client import TelegramClient
from agy_tg.turn_delivery import deliver_turn_files
from agy_tg.worker_pool import WorkerPool


class _FakeTg(TelegramClient):
    def __init__(self) -> None:
        super().__init__(SecretStr("123456:TESTTOKEN"))
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_method(
        self, method: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((method, dict(payload or {})))
        return {"message_id": len(self.calls)}

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> None:
        self.calls.append(("editMessageText", {"chat_id": chat_id, "text": text}))

    async def answer_callback_query(
        self, callback_query_id: str, *, text: str | None = None, show_alert: bool = False
    ) -> Any:
        self.calls.append(("answerCallbackQuery", {"text": text, "show_alert": show_alert}))
        return {"ok": True}

    async def upload_file(
        self,
        method: str,
        data: dict[str, str],
        files: dict[str, tuple[str, bytes, str]],
        *,
        timeout: float = 60.0,
    ) -> Any:
        self.calls.append((method, dict(data)))
        return {"message_id": 999}


class _StubAcp(AcpClient):
    def __init__(self) -> None:
        super().__init__("agy", check_binary_stale=False)
        self.process_epoch = 1

    async def new_session(
        self,
        *,
        cwd: str,
        extra_dirs: tuple[str, ...] = (),
        model: str | None = None,
        effort: str | None = None,
        mode: str = "project",
        locale: str = "en",
    ) -> AcpSessionInfo:
        return AcpSessionInfo("s1", model or "m", effort or "high", [], [])


class _BaseRemoteTransport:
    def __init__(self, cfg: HostConfig) -> None:
        self._cfg = cfg

    @property
    def host_id(self) -> str:
        return self._cfg.host_id

    @property
    def is_local(self) -> bool:
        return False

    @property
    def projects_root(self) -> str:
        return self._cfg.projects_root or "/remote/projects"

    @property
    def brain_root(self) -> str:
        return self._cfg.brain_root or "/remote/brain"

    @property
    def scratch_dir(self) -> str:
        return self._cfg.scratch_dir or "/remote/scratch"

    def acp_command(self) -> tuple[str, ...]:
        return ("ssh", "-T", self._cfg.ssh_target, "agy", "acp")

    async def list_projects(self) -> list[str]:
        return []

    async def resolve_dir(self, raw: str, *, create_if_new: bool = False) -> str:
        return raw if raw.startswith("/") else f"{self.projects_root}/{raw}"

    async def ensure_scratch_dir(self) -> str:
        return self.scratch_dir

    async def dir_exists_nonempty(self, group: str, slug: str) -> bool:
        return False

    async def scaffold_project(self, draft: ProjectDraft) -> str:
        return f"{self.projects_root}/{draft.group}/{draft.slug}"

    async def upload_file(self, session_id: str, filename: str, data: bytes) -> str:
        return f"{self.brain_root}/{session_id}/.user_uploaded/{filename}"

    async def list_artifacts(self, session_id: str) -> list[ArtifactInfo]:
        return []

    async def filter_safe_files(
        self, candidates: list[str], allowed_roots: tuple[str, ...]
    ) -> list[RemoteFileStat]:
        return []

    async def read_file(
        self, path: str, *, allowed_roots: tuple[str, ...], max_bytes: int
    ) -> bytes:
        return b""

    async def check_health(self) -> HostHealth:
        return HostHealth(online=True)

    async def fetch_quota(self) -> list[QuotaRow]:
        return []

    async def list_cli_models(self) -> list[ModelChoice]:
        return []


def _run_remote_helper(req: dict[str, Any]) -> dict[str, Any]:
    cp = subprocess.run(
        [sys.executable, "-c", REMOTE_FS_SCRIPT],
        input=json.dumps(req),
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    out = json.loads(cp.stdout)
    assert isinstance(out, dict)
    return out


def test_ssh_transport_argv_is_hardened_and_never_disables_host_key_check() -> None:
    cfg = HostConfig(
        host_id="laptop-wsl",
        kind="ssh",
        ssh_target="laptop-wsl",
        identity_file="/home/u/.ssh/id_ed25519",
        known_hosts="/home/u/.ssh/known_hosts",
        agy_bin="~/.local/bin/agy",
        connect_timeout_sec=7,
    )
    tr = SshTransport(cfg)
    base = tr.ssh_base_argv()
    assert base[0] == "ssh"
    assert "-T" in base
    assert "BatchMode=yes" in base
    assert "StrictHostKeyChecking=yes" in base
    assert "StrictHostKeyChecking=no" not in base
    assert "ConnectTimeout=7" in base
    assert "IdentitiesOnly=yes" in base
    assert base[-2:] == ("--", "laptop-wsl")

    acp_cmd = tr.acp_command()
    assert acp_cmd[:-1] == base
    assert (
        '"$HOME"/.local/bin/agy acp --dangerously-skip-permissions --process-per-session'
        in acp_cmd[-1]
    )


def test_remote_fs_helper_projects_upload_artifacts_and_zero_trust_blocks(tmp_path: Path) -> None:
    proj_root = tmp_path / "projects"
    (proj_root / "oss" / "agy-tg").mkdir(parents=True)
    (proj_root / "flat-repo" / ".git").mkdir(parents=True)
    brain_root = tmp_path / "brain"

    # list_projects
    resp = _run_remote_helper({"op": "list_projects", "projects_root": str(proj_root)})
    assert resp["ok"] is True
    assert resp["projects"] == ["flat-repo", "oss/agy-tg"]

    # upload_file & path traversal guard
    bad = _run_remote_helper(
        {
            "op": "upload_file",
            "brain_root": str(brain_root),
            "session_id": "../escape",
            "filename": "a.txt",
            "data_b64": base64.b64encode(b"hi").decode(),
        }
    )
    assert bad["ok"] is False

    up = _run_remote_helper(
        {
            "op": "upload_file",
            "brain_root": str(brain_root),
            "session_id": "sess-1",
            "filename": "../../spec.txt",
            "data_b64": base64.b64encode(b"hello world").decode(),
        }
    )
    assert up["ok"] is True
    assert Path(up["path"]).read_bytes() == b"hello world"
    assert Path(up["path"]).parent == brain_root / "sess-1" / ".user_uploaded"

    # list_artifacts + metadata + symlink block + .env block
    sdir = brain_root / "sess-1"
    plan = sdir / "plan.md"
    plan.write_text("# Plan", encoding="utf-8")
    (sdir / "plan.md.metadata.json").write_text(
        json.dumps({"Summary": "Step plan", "UserFacing": True, "RequestFeedback": True}),
        encoding="utf-8",
    )
    (sdir / ".env").write_text("SECRET=1", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("TOPSECRET", encoding="utf-8")
    (sdir / "leak.md").symlink_to(outside)

    arts = _run_remote_helper(
        {"op": "list_artifacts", "brain_root": str(brain_root), "session_id": "sess-1"}
    )
    assert arts["ok"] is True
    assert [it["name"] for it in arts["items"]] == ["plan.md"]
    assert arts["items"][0]["request_feedback"] is True

    # read_file enforces allowed_roots, symlink nofollow, .env block, max_bytes
    ok_read = _run_remote_helper(
        {
            "op": "read_file",
            "path": str(plan),
            "allowed_roots": [str(sdir)],
            "max_bytes": 1024,
        }
    )
    assert ok_read["ok"] is True
    assert base64.b64decode(ok_read["data_b64"]) == b"# Plan"

    for blocked in (str(sdir / ".env"), str(sdir / "leak.md"), str(outside)):
        res = _run_remote_helper(
            {"op": "read_file", "path": blocked, "allowed_roots": [str(sdir)], "max_bytes": 1024}
        )
        assert res["ok"] is False

    too_big = _run_remote_helper(
        {"op": "read_file", "path": str(plan), "allowed_roots": [str(sdir)], "max_bytes": 2}
    )
    assert too_big["ok"] is False

    # scaffold_project initializes git repo
    sc = _run_remote_helper(
        {
            "op": "scaffold_project",
            "projects_root": str(proj_root),
            "group": "work",
            "slug": "my-service",
        }
    )
    assert sc["ok"] is True
    assert (Path(sc["path"]) / ".git").is_dir()


class _MemoryRemoteTransport(_BaseRemoteTransport):
    def __init__(self, cfg: HostConfig, files: dict[str, bytes]) -> None:
        super().__init__(cfg)
        self._files = files

    async def list_artifacts(self, session_id: str) -> list[ArtifactInfo]:
        prefix = f"{self.brain_root}/{session_id}/"
        out: list[ArtifactInfo] = []
        for path, raw in self._files.items():
            if path.startswith(prefix):
                name = Path(path).name
                out.append(
                    ArtifactInfo(path=Path(path), name=name, size=len(raw), summary="Remote")
                )
        return out

    async def filter_safe_files(
        self, candidates: list[str], allowed_roots: tuple[str, ...]
    ) -> list[RemoteFileStat]:
        return [
            RemoteFileStat(path=p, name=Path(p).name, size=len(self._files[p]))
            for p in candidates
            if p in self._files
        ]

    async def read_file(
        self, path: str, *, allowed_roots: tuple[str, ...], max_bytes: int
    ) -> bytes:
        if path not in self._files:
            raise FileNotFoundError(path)
        data = self._files[path]
        if len(data) > max_bytes:
            raise ValueError("too big")
        return data


async def test_remote_delivery_and_artifact_callbacks_use_transport(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        bot_token=SecretStr("123456:TESTTOKEN"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        hosts_file=tmp_path / "hosts.toml",
    )
    rcfg = HostConfig(
        host_id="laptop-wsl",
        kind="ssh",
        label="Laptop WSL",
        ssh_target="laptop-wsl",
        projects_root="/remote/projects",
        brain_root="/remote/brain",
        scratch_dir="/remote/scratch",
        agy_bin="~/.local/bin/agy",
    )
    img_path = "/remote/brain/rs-1/chart.png"
    md_path = "/remote/brain/rs-1/plan.md"
    src_tsx = "/remote/projects/work/app/src/App.tsx"
    state_md = "/remote/projects/work/app/docs/session_state.md"
    tr = _MemoryRemoteTransport(
        rcfg,
        {
            img_path: b"\x89PNG\r\n\x1a\nDATA",
            md_path: b"# Remote Plan\n\nAll good.",
            src_tsx: b"export const App = () => null;",
            state_md: b"# Session State",
        },
    )
    tg = _FakeTg()
    rec = SessionRecord(
        chat_id=100,
        thread_id=0,
        session_id="rs-1",
        cwd="/remote/projects/work/app",
        extra_dirs=(),
        model="gemini-4-neon",
        effort="high",
        title="work/app",
        updated_at="2026-12-11T00:00:00Z",
        mode="project",
        user_id=100,
        host_id="laptop-wsl",
    )
    orig_keys: list[list[Path]] = []

    def _reg_orig(ps: list[Path]) -> str:
        orig_keys.append(ps)
        return CB_ART.encode("orig", "1")

    imgs, docs, arts = await deliver_turn_files(
        tg=tg,
        settings=cfg,
        chat_id=100,
        thread_id=0,
        rec=rec,
        final_text=(
            f"Editing [App.tsx](file://{src_tsx}) and [session_state.md](file://{state_md}). "
            f"See `{img_path}` and [plan](file://{md_path})"
        ),
        created_artifacts={Path(md_path): (True, True, "Remote plan")},
        on_register_originals=_reg_orig,
        transport=tr,
    )
    assert (imgs, docs, arts) == (1, 0, 1)
    assert any(m == "sendPhoto" for m, _ in tg.calls)
    assert not any(m == "sendDocument" for m, _ in tg.calls)

    # Now test artifact callback download & view via remote transport
    store = SessionStore(cfg.db_path)
    try:
        store.upsert(
            chat_id=100,
            thread_id=0,
            session_id="rs-1",
            cwd=rec.cwd,
            extra_dirs=(),
            model=rec.model,
            effort=rec.effort,
            title=rec.title,
            mode="project",
            user_id=100,
            host_id="laptop-wsl",
        )
        lcfg = HostConfig(
            host_id=LOCAL_HOST_ID,
            kind="local",
            projects_root=str(cfg.projects_root),
            brain_root=str(cfg.brain_root),
            scratch_dir=str(cfg.scratch_dir),
            agy_bin=cfg.agy_bin,
        )
        lacp, racp = _StubAcp(), _StubAcp()
        reg = HostRegistry(
            [
                HostBackend(lcfg, LocalTransport(lcfg), lacp, WorkerPool(lacp)),
                HostBackend(rcfg, tr, racp, WorkerPool(racp)),
            ]
        )
        ctrl = BridgeController(
            settings=cfg,
            client=tg,
            acp=lacp,
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
            hosts=reg,
        )
        await handle_artifact_callback(ctrl, "cb1", 100, 0, 10, ("dl", "1"), actor_uid=100)
        assert any(m == "sendDocument" for m, _ in tg.calls)
        await handle_artifact_callback(ctrl, "cb2", 100, 0, 10, ("view", "1"), actor_uid=100)
        assert any(
            "Remote Plan" in str(p.get("text", "")) for m, p in tg.calls if m == "sendMessage"
        )
    finally:
        store.close()


async def test_remote_offline_isolation_does_not_impact_local(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        bot_token=SecretStr("123456:TESTTOKEN"),
        owner_id=100,
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "state.db",
        scratch_dir=tmp_path / "scratch",
        brain_root=tmp_path / "brain",
        hosts_file=tmp_path / "hosts.toml",
    )
    (cfg.projects_root / "oss" / "app").mkdir(parents=True)

    class _FailingTransport(_BaseRemoteTransport):
        async def list_projects(self) -> list[str]:
            raise RuntimeError("SSH host 'laptop-wsl' timed out after 5s")

        async def check_health(self) -> HostHealth:
            return HostHealth(online=False, error="timed out")

    lcfg = HostConfig(
        host_id=LOCAL_HOST_ID,
        kind="local",
        projects_root=str(cfg.projects_root),
        brain_root=str(cfg.brain_root),
        scratch_dir=str(cfg.scratch_dir),
        agy_bin=cfg.agy_bin,
    )
    rcfg = HostConfig(
        host_id="laptop-wsl",
        kind="ssh",
        ssh_target="laptop-wsl",
        projects_root="/remote/projects",
        brain_root="/remote/brain",
        scratch_dir="/remote/scratch",
        agy_bin="~/.local/bin/agy",
    )
    store = SessionStore(cfg.db_path)
    try:
        lacp, racp = _StubAcp(), _StubAcp()
        reg = HostRegistry(
            [
                HostBackend(lcfg, LocalTransport(lcfg), lacp, WorkerPool(lacp)),
                HostBackend(
                    rcfg,
                    _FailingTransport(rcfg),
                    racp,
                    WorkerPool(racp),
                    project_cache=["cached/proj"],
                ),
            ]
        )
        ctrl = BridgeController(
            settings=cfg,
            client=_FakeTg(),
            acp=lacp,
            store=store,
            policy=AccessPolicy(allowed_user_ids=frozenset({100}), admin_user_ids=frozenset({100})),
            hosts=reg,
        )
        projs_remote, online = await ctrl.refresh_projects_for_host("laptop-wsl")
        assert online is False
        assert projs_remote == ["cached/proj"]
        assert reg.require("laptop-wsl").health.online is False

        # Local host remains completely unaffected
        projs_local, local_online = await ctrl.refresh_projects_for_host(LOCAL_HOST_ID)
        assert local_online is True
        assert projs_local == ["oss/app"]
        assert reg.local.health.online is True
    finally:
        store.close()
