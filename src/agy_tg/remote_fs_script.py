"""Self-contained Zero-Trust Python helper executed over `ssh -T` stdin/stdout JSON."""

from __future__ import annotations

REMOTE_FS_SCRIPT = r"""
import base64, json, os, re, shutil, stat, subprocess, sys
from pathlib import Path

BLOCKED_NAMES = {
    ".env", "env", "id_ed25519", "id_rsa", "authorized_keys",
    "antigravity-oauth-token", "settings.json", "state.db",
}
BLOCKED_PARTS = {".ssh", ".gnupg", ".config", ".aws", ".git"}
SID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]")
GROUP_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,48}$")


def valid_sid(sid):
    return bool(sid) and ".." not in sid and bool(SID_RE.fullmatch(sid))


def exp(raw):
    return Path(os.path.expanduser(str(raw)))


def resolve_roots(raw_roots):
    out = []
    for r in raw_roots or []:
        p = exp(r)
        try:
            if p.exists():
                out.append(p.resolve())
        except OSError:
            pass
    return tuple(out)


def safe_path(path, roots):
    try:
        if path.is_symlink():
            return None
        res = path.resolve(strict=True)
    except OSError:
        return None
    if not res.is_file():
        return None
    low = res.name.lower()
    if low in BLOCKED_NAMES or low.startswith(".env") or low.endswith(".metadata.json"):
        return None
    if any(part in BLOCKED_PARTS for part in res.parts):
        return None
    if not any(res.is_relative_to(root) for root in roots):
        return None
    return res


def read_nofollow(path, max_bytes):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("Refusing non-regular file")
        if st.st_size > max_bytes:
            raise ValueError("File exceeds size limit")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        raise ValueError("File exceeds size limit")
    return data


def handle(req):
    op = req.get("op")
    if op == "health":
        raw_agy = str(req.get("agy_bin") or "~/.local/bin/agy")
        cand = exp(raw_agy)
        agy = str(cand) if cand.is_file() else (shutil.which("agy") or str(cand))
        ver = ""
        try:
            cp = subprocess.run([agy, "--version"], capture_output=True, text=True, timeout=5)
            if cp.returncode == 0 and cp.stdout.strip():
                ver = cp.stdout.strip().splitlines()[0][:64]
        except Exception:
            pass
        return {
            "ok": True,
            "projects_root": str(exp(req.get("projects_root") or "~/projects")),
            "brain_root": str(exp(req.get("brain_root") or "~/.gemini/antigravity-cli/brain")),
            "scratch_dir": str(exp(req.get("scratch_dir") or "~/.local/share/agy-tg/scratch-chat")),
            "agy_bin": agy,
            "agy_version": ver,
        }
    if op == "oauth_status":
        broot = exp(req.get("brain_root") or "~/.gemini/antigravity-cli/brain")
        tok = broot.parent / "antigravity-oauth-token"
        authed = tok.is_file() and not tok.is_symlink() and tok.stat().st_size > 0
        return {"ok": True, "authenticated": authed}
    if op == "oauth_logout":
        broot = exp(req.get("brain_root") or "~/.gemini/antigravity-cli/brain")
        tok = broot.parent / "antigravity-oauth-token"
        if tok.is_file() and not tok.is_symlink():
            tok.unlink(missing_ok=True)
        return {"ok": True}
    if op == "list_projects":
        root = exp(req.get("projects_root") or "~/projects")
        items = []
        if root.is_dir():
            for child in sorted(root.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                if (child / ".git").exists():
                    items.append(child.name)
                    continue
                subs = [
                    s
                    for s in sorted(child.iterdir())
                    if s.is_dir() and not s.name.startswith(".")
                ]
                if subs:
                    items.extend(f"{child.name}/{s.name}" for s in subs)
                else:
                    items.append(child.name)
        return {"ok": True, "projects": items, "projects_root": str(root)}
    if op == "resolve_dir":
        root = exp(req.get("projects_root") or "~/projects")
        cand = exp(req.get("raw") or "")
        if not cand.is_absolute():
            cand = root / cand
        if req.get("create_if_new") and not cand.exists():
            cand.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(cand)}
    if op == "ensure_dir":
        p = exp(req.get("path") or "")
        p.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(p)}
    if op == "dir_exists_nonempty":
        group, slug = str(req.get("group") or ""), str(req.get("slug") or "")
        if (group and not GROUP_RE.fullmatch(group)) or not SLUG_RE.fullmatch(slug):
            return {"ok": False, "error": "Invalid group or slug"}
        base = exp(req.get("projects_root") or "~/projects")
        t = (base / group / slug) if group else (base / slug)
        exists = t.exists() and (not t.is_dir() or any(t.iterdir()))
        return {"ok": True, "exists": exists}
    if op == "scaffold_project":
        group, slug = str(req.get("group") or ""), str(req.get("slug") or "")
        if (group and not GROUP_RE.fullmatch(group)) or not SLUG_RE.fullmatch(slug):
            return {"ok": False, "error": "Invalid group or slug"}
        base = exp(req.get("projects_root") or "~/projects")
        dest = (base / group / slug) if group else (base / slug)
        rel = f"{group}/{slug}" if group else slug
        if dest.exists() and any(dest.iterdir()):
            return {
                "ok": False,
                "error": f"Directory {rel} already exists and is not empty.",
            }
        dest.mkdir(parents=True, exist_ok=True)
        if not (dest / ".git").exists():
            cp = subprocess.run(
                ["git", "init", "-b", "main"],
                cwd=str(dest),
                capture_output=True,
                text=True,
                timeout=20,
            )
            if cp.returncode != 0:
                return {"ok": False, "error": (cp.stderr or "git init failed")[:250]}
        return {"ok": True, "path": str(dest)}
    if op == "upload_file":
        sid = str(req.get("session_id") or "")
        if not valid_sid(sid):
            return {"ok": False, "error": "Invalid session_id"}
        raw_name = Path(str(req.get("filename") or "upload.bin")).name
        sname = SAFE_NAME_RE.sub("_", raw_name) or "upload.bin"
        data = base64.b64decode(str(req.get("data_b64") or ""))
        broot = exp(req.get("brain_root") or "~/.gemini/antigravity-cli/brain")
        dest_dir = broot / sid / ".user_uploaded"
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / sname
        if target.exists():
            stem, suf, idx = target.stem, target.suffix, 1
            while (c := dest_dir / f"{stem}_{idx}{suf}").exists():
                idx += 1
            target = c
        target.write_bytes(data)
        return {"ok": True, "path": str(target)}
    if op == "list_artifacts":
        sid = str(req.get("session_id") or "")
        if not valid_sid(sid):
            return {"ok": True, "items": []}
        sdir = exp(req.get("brain_root") or "~/.gemini/antigravity-cli/brain") / sid
        if sdir.is_symlink() or not sdir.is_dir():
            return {"ok": True, "items": []}
        try:
            sdir_res = sdir.resolve(strict=True)
            entries = list(sdir_res.iterdir())
        except OSError:
            return {"ok": True, "items": []}
        items = []
        for entry in entries:
            if entry.name.startswith(".") or entry.name.endswith(".metadata.json"):
                continue
            sp = safe_path(entry, (sdir_res,))
            if sp is None:
                continue
            summary, uf, rf = "", True, False
            mp = sdir_res / f"{sp.name}.metadata.json"
            if not mp.is_symlink() and mp.is_file():
                try:
                    if mp.resolve(strict=True).is_relative_to(sdir_res):
                        meta = json.loads(read_nofollow(mp, 65536).decode("utf-8"))
                        summary = str(meta.get("summary") or meta.get("Summary") or "").strip()
                        uf = bool(meta.get("userFacing", meta.get("UserFacing", True)))
                        rf = bool(meta.get("requestFeedback", meta.get("RequestFeedback", False)))
                except Exception:
                    pass
            try:
                st = sp.stat()
            except OSError:
                continue
            items.append({
                "path": str(sp), "name": sp.name, "size": st.st_size,
                "summary": summary, "user_facing": uf, "request_feedback": rf,
                "updated_ts": st.st_mtime,
            })
        items.sort(key=lambda x: x["updated_ts"], reverse=True)
        return {"ok": True, "items": items}
    if op == "filter_safe_files":
        roots = resolve_roots(req.get("allowed_roots"))
        out, seen = [], set()
        for raw in req.get("candidates") or []:
            sp = safe_path(Path(str(raw)), roots)
            if sp is None or sp in seen:
                continue
            try:
                sz = sp.stat().st_size
            except OSError:
                continue
            seen.add(sp)
            out.append({"path": str(sp), "name": sp.name, "size": sz})
        return {"ok": True, "items": out}
    if op == "read_file":
        roots = resolve_roots(req.get("allowed_roots"))
        max_b = int(req.get("max_bytes") or 0)
        sp = safe_path(Path(str(req.get("path") or "")), roots)
        if sp is None:
            return {"ok": False, "error": "Blocked or missing path"}
        data = read_nofollow(sp, max_b)
        return {"ok": True, "data_b64": base64.b64encode(data).decode("ascii")}
    return {"ok": False, "error": f"Unknown op: {op}"}


try:
    req = json.loads(sys.stdin.read() or "{}")
    resp = handle(req)
except Exception as exc:
    resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
sys.stdout.write(json.dumps(resp, ensure_ascii=False))
""".strip()
