"""Git and terminal helpers for the project Control room.

Standard library only. Every call works on one project folder (the project's
``root_path``). Errors that should reach the user as a JSON error raise
``ToolError`` with an HTTP-like ``status``.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent
MAX_TERMINAL_OUTPUT = 64 * 1024
TERMINAL_TIMEOUT_DEFAULT = 120.0
TERMINAL_TIMEOUT_MAX = 300.0
MAX_DIFF_OUTPUT = 200 * 1024
MAX_SHOW_OUTPUT = 200 * 1024
MAX_COMMIT_OUTPUT = 40 * 1024

_GIT_CONFLICT_HINTS = (
    "not possible to fast-forward",
    "non-fast-forward",
    "fetch first",
    "rejected",
    "diverging branches",
    "have diverged",
)
_GIT_PULL_STRATEGY_HINTS = (
    "need to specify how to reconcile divergent branches",
    "divergent branches",
    "no rebase",
)
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,120}$")
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_USER_RE = re.compile(r"(?:account|as)\s+([A-Za-z0-9_-]+)", re.IGNORECASE)


class ToolError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def project_cwd(proj: dict) -> Path:
    raw = (proj.get("root_path") or "").strip()
    cwd = Path(raw).expanduser() if raw else HERE
    if not cwd.is_absolute():
        cwd = HERE / cwd
    try:
        cwd = cwd.resolve()
    except OSError as exc:
        raise ToolError(f"invalid project folder: {exc}") from None
    if not cwd.exists():
        raise ToolError(f"project folder does not exist: {cwd}")
    if not cwd.is_dir():
        raise ToolError(f"project folder is not a directory: {cwd}")
    return cwd


# --------------------------------------------------------------------------- git helpers


def _git(cwd: Path, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    if shutil.which("git") is None:
        raise ToolError("git is not installed on this machine")
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_EDITOR": "true"},
        )
    except FileNotFoundError:
        raise ToolError("git is not installed on this machine") from None
    except subprocess.TimeoutExpired:
        raise ToolError(f"git {args[0] if args else ''} timed out".strip()) from None


def _out(proc: subprocess.CompletedProcess[str]) -> str:
    return (proc.stderr or proc.stdout or "").strip()


def _lines(proc: subprocess.CompletedProcess[str], limit: int = 40) -> list[str]:
    text = _out(proc)
    lines = text.splitlines() if text else []
    if len(lines) > limit:
        lines = lines[:limit] + ["[output truncated]"]
    return lines


def is_repo(cwd: Path) -> bool:
    proc = _git(cwd, "rev-parse", "--is-inside-work-tree", timeout=20.0)
    return proc.returncode == 0 and (proc.stdout or "").strip() == "true"


def _user_identity(cwd: Path) -> dict:
    name = ""
    email = ""
    if shutil.which("git") is not None:
        name_proc = _git(cwd, "config", "user.name", timeout=10.0)
        if name_proc.returncode == 0:
            name = (name_proc.stdout or "").strip()
        email_proc = _git(cwd, "config", "user.email", timeout=10.0)
        if email_proc.returncode == 0:
            email = (email_proc.stdout or "").strip()
    return {"name": name, "email": email, "configured": bool(name and email)}


def _current_branch(cwd: Path) -> tuple[str, bool]:
    proc = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD", timeout=20.0)
    if proc.returncode != 0:
        # A repo with no commits has no HEAD yet; read the symbolic ref.
        ref = _git(cwd, "symbolic-ref", "--short", "HEAD", timeout=20.0)
        name = (ref.stdout or "").strip() if ref.returncode == 0 else ""
        return name or "main", False
    name = (proc.stdout or "").strip()
    if name == "HEAD":
        return "HEAD", True
    return name or "main", False


def _upstream(cwd: Path) -> str | None:
    proc = _git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", timeout=20.0)
    if proc.returncode != 0:
        return None
    name = (proc.stdout or "").strip()
    return name or None


def _ahead_behind(cwd: Path, upstream: str | None) -> tuple[int, int]:
    if not upstream:
        return 0, 0
    proc = _git(cwd, "rev-list", "--left-right", "--count", f"HEAD...{upstream}", timeout=30.0)
    if proc.returncode != 0:
        return 0, 0
    parts = (proc.stdout or "").split()
    if len(parts) != 2:
        return 0, 0
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return 0, 0


def _parse_status_files(text: str) -> list[dict]:
    files: list[dict] = []
    for line in (text or "").splitlines():
        if len(line) < 3:
            continue
        code = line[:2]
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip()
        if not path:
            continue
        x, y = code[0], code[1]
        untracked = code == "??"
        staged = (not untracked) and x not in (" ", "?", "!")
        unstaged = (not untracked) and y not in (" ", "?", "!")
        label = code.strip() or "??"
        files.append(
            {
                "path": path,
                "status": label,
                "staged": staged,
                "unstaged": unstaged,
                "untracked": untracked,
            }
        )
    return files


def _parse_numstat(text: str) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        adds_raw, dels_raw, path = parts[0], parts[1], parts[2]
        path = path.strip()
        if not path:
            continue
        binary = adds_raw == "-" or dels_raw == "-"
        try:
            adds = 0 if binary else int(adds_raw)
            dels = 0 if binary else int(dels_raw)
        except ValueError:
            continue
        stats[path] = {"additions": adds, "deletions": dels, "binary": binary}
    return stats


def _numstat(cwd: Path, cached: bool = False) -> dict[str, dict]:
    args = ["diff", "--numstat", "--no-renames", "--no-color"]
    if cached:
        args.append("--cached")
    proc = _git(cwd, *args, timeout=30.0)
    if proc.returncode not in (0, 1):
        return {}
    return _parse_numstat(proc.stdout or "")


_MAX_COUNT_BYTES = 2 * 1024 * 1024


def _untracked_stat(cwd: Path, rel: str) -> dict:
    full = cwd / rel
    empty = {"additions": 0, "deletions": 0, "binary": False}
    try:
        if not full.is_file() or full.stat().st_size > _MAX_COUNT_BYTES:
            return {**empty, "binary": True}
        data = full.read_bytes()
    except OSError:
        return {**empty, "binary": True}
    if b"\x00" in data[:8000]:
        return {**empty, "binary": True}
    if not data:
        return empty
    lines = data.count(b"\n") + (0 if data.endswith(b"\n") else 1)
    return {"additions": lines, "deletions": 0, "binary": False}


def _file_stats(cwd: Path, files: list[dict]) -> None:
    if not files:
        return
    worked = _numstat(cwd)
    staged_map = _numstat(cwd, cached=True)
    zero = {"additions": 0, "deletions": 0, "binary": False}
    for entry in files:
        if entry["untracked"]:
            change = _untracked_stat(cwd, entry["path"])
        else:
            change = worked.get(entry["path"]) or zero
        entry["additions"] = change["additions"]
        entry["deletions"] = change["deletions"]
        entry["binary"] = change["binary"]
        stage = staged_map.get(entry["path"]) or zero
        entry["staged_additions"] = stage["additions"]
        entry["staged_deletions"] = stage["deletions"]
        entry["staged_binary"] = stage["binary"]


_SCP_REMOTE_RE = re.compile(r"^(?:[^@/]+@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+):(?!//)(.+)$")
_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$|^[0-9A-Fa-f:.]+$")


def remote_web_url(raw: str) -> str:
    """Turn a git remote URL into a browser link without credentials.

    Returns "" when the remote has no web address, such as a local path.
    """
    url = (raw or "").strip()
    if not url or any(ch.isspace() for ch in url):
        return ""
    scheme = "https"
    port: int | None = None
    if "://" in url:
        try:
            parts = urlsplit(url)
            kind = parts.scheme.lower()
            host = parts.hostname or ""
            given_port = parts.port
        except ValueError:
            return ""
        path = parts.path
        if kind in ("http", "https"):
            scheme = kind
            port = given_port
        elif kind not in ("ssh", "git", "git+ssh", "ssh+git"):
            return ""
    else:
        match = _SCP_REMOTE_RE.match(url)
        if not match:
            return ""
        host, path = match.group(1), match.group(2)
        host = host.strip("[]")
        # A single letter before the colon is a Windows drive.
        if len(host) < 2:
            return ""
        path = path.split("?", 1)[0].split("#", 1)[0]
    host = host.lower()
    if not host or not _HOST_RE.match(host):
        return ""
    segments = [unquote(seg) for seg in path.split("/") if seg]
    if not segments or any(seg in (".", "..") for seg in segments):
        return ""
    if segments[-1].lower().endswith(".git"):
        segments[-1] = segments[-1][:-4]
    if not segments[-1]:
        return ""
    if host == "ssh.dev.azure.com" and len(segments) == 4 and segments[0] == "v3":
        host = "dev.azure.com"
        segments = [segments[1], segments[2], "_git", segments[3]]
    elif host == "ssh.github.com":
        host = "github.com"
    elif host == "altssh.gitlab.com":
        host = "gitlab.com"
    elif host == "altssh.bitbucket.org":
        host = "bitbucket.org"
    netloc = f"[{host}]" if ":" in host else host
    if port and port != (443 if scheme == "https" else 80):
        netloc += f":{port}"
    return f"{scheme}://{netloc}/" + "/".join(quote(seg, safe="~") for seg in segments)


def _remote_info(cwd: Path, upstream: str | None) -> dict | None:
    proc = _git(cwd, "remote", timeout=20.0)
    names = (proc.stdout or "").split() if proc.returncode == 0 else []
    if not names:
        return None
    name = "origin" if "origin" in names else names[0]
    if upstream:
        tracked = [item for item in names if upstream.startswith(item + "/")]
        if tracked:
            name = max(tracked, key=len)
    got = _git(cwd, "remote", "get-url", name, timeout=20.0)
    raw = (got.stdout or "").strip() if got.returncode == 0 else ""
    return {"name": name, "url": remote_web_url(raw)}


def status(cwd: Path) -> dict:
    user = _user_identity(cwd)
    repo = is_repo(cwd)
    if not repo:
        return {"ok": True, "repo": False, "root": str(cwd), "branch": None, "upstream": None, "ahead": 0, "behind": 0, "detached": False, "files": [], "user": user}
    branch, detached = _current_branch(cwd)
    upstream = _upstream(cwd)
    ahead, behind = _ahead_behind(cwd, upstream)
    proc = _git(cwd, "status", "--porcelain=v1", "--untracked-files=all", timeout=30.0)
    files = _parse_status_files(proc.stdout or "") if proc.returncode == 0 else []
    _file_stats(cwd, files)
    return {
        "ok": True,
        "repo": True,
        "root": str(cwd),
        "branch": branch,
        "upstream": upstream,
        "remote": _remote_info(cwd, upstream),
        "ahead": ahead,
        "behind": behind,
        "detached": detached,
        "files": files,
        "user": user,
    }


def branches(cwd: Path) -> dict:
    repo = is_repo(cwd)
    if not repo:
        return {"ok": True, "repo": False, "current": None, "branches": []}
    current, _detached = _current_branch(cwd)
    proc = _git(
        cwd,
        "for-each-ref",
        "--format=%(refname:short)%00%(upstream:short)%00%(objectname:short)%00%(subject)%00%(committerdate:iso-strict)",
        "refs/heads",
        timeout=30.0,
    )
    out = []
    if proc.returncode == 0:
        for line in (proc.stdout or "").splitlines():
            fields = line.split("\x00")
            if len(fields) < 5:
                continue
            name, upstream, short_hash, subject, at = fields[:5]
            upstream = upstream or None
            ahead, behind = _ahead_behind(cwd, upstream)
            out.append(
                {
                    "name": name,
                    "current": name == current,
                    "upstream": upstream,
                    "ahead": ahead,
                    "behind": behind,
                    "hash": short_hash,
                    "subject": subject,
                    "at": at,
                }
            )
    out.sort(key=lambda item: (not item["current"], item["name"]))
    return {"ok": True, "repo": True, "current": current, "branches": out}


def _check_path(path: object) -> str:
    text = str(path or "").strip()
    if not text:
        raise ToolError("path is required")
    if len(text) > 1000 or "\x00" in text:
        raise ToolError("invalid path")
    return text


def diff(cwd: Path, path: str = "", staged: bool = False) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    args = ["diff", "--no-color"]
    if staged:
        args.append("--cached")
    target = str(path or "").strip()
    if target:
        args.extend(["--", target])
    proc = _git(cwd, *args, timeout=60.0)
    if proc.returncode not in (0, 1):
        raise ToolError(_out(proc) or "git diff failed")
    body = proc.stdout or ""
    truncated = len(body) > MAX_DIFF_OUTPUT
    if truncated:
        body = body[:MAX_DIFF_OUTPUT] + "\n[diff truncated]"
    return {"ok": True, "path": target, "staged": staged, "diff": body, "truncated": truncated}


def _paths(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        raise ToolError("paths must be a non-empty list")
    out = []
    for item in value:
        path = _check_path(item)
        if path not in out:
            out.append(path)
    return out


def stage(cwd: Path, paths: object) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    picked = _paths(paths)
    proc = _git(cwd, "add", "--", *picked, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or "git add failed")
    return {"ok": True, "staged": picked, "status": status(cwd)}


def _has_head(cwd: Path) -> bool:
    return _git(cwd, "rev-parse", "--verify", "HEAD", timeout=20.0).returncode == 0


def unstage(cwd: Path, paths: object) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    picked = _paths(paths)
    if _has_head(cwd):
        proc = _git(cwd, "reset", "-q", "HEAD", "--", *picked, timeout=60.0)
    else:
        proc = _git(cwd, "rm", "-r", "--cached", "-q", "--", *picked, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or "git unstage failed")
    return {"ok": True, "unstaged": picked, "status": status(cwd)}


def discard(cwd: Path, path: object) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    target = _check_path(path)
    current = status(cwd)
    entry = next((item for item in current["files"] if item["path"] == target), None)
    if entry is None:
        raise ToolError(f"{target} has no local changes")
    if entry["untracked"]:
        full = (cwd / target).resolve()
        try:
            full.relative_to(cwd)
        except ValueError:
            raise ToolError("path is outside the project folder") from None
        if full.is_dir():
            shutil.rmtree(full)
        elif full.exists():
            full.unlink()
        return {"ok": True, "discarded": target, "status": status(cwd)}
    proc = _git(cwd, "checkout", "--", target, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or "git discard failed")
    return {"ok": True, "discarded": target, "status": status(cwd)}


def commit(cwd: Path, message: object, push: bool = False) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    text = str(message or "").strip()
    if not text:
        raise ToolError("commit message is required")
    user = _user_identity(cwd)
    if not user["configured"]:
        raise ToolError(
            "git user.name and user.email are not set. Run: git config --global user.name \"Your Name\" "
            "and git config --global user.email \"you@example.com\""
        )
    staged = _git(cwd, "diff", "--cached", "--quiet", timeout=30.0)
    if staged.returncode == 0:
        raise ToolError("no staged changes to commit; stage files first")
    proc = _git(cwd, "commit", "-m", text, timeout=120.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or "git commit failed")
    full_hash = _git(cwd, "rev-parse", "HEAD", timeout=20.0)
    short_hash = _git(cwd, "rev-parse", "--short", "HEAD", timeout=20.0)
    result = {
        "ok": True,
        "success": True,
        "hash": (full_hash.stdout or "").strip(),
        "short_hash": (short_hash.stdout or "").strip(),
        "message": text,
        "output": _out(proc)[:MAX_COMMIT_OUTPUT],
        "status": status(cwd),
    }
    if push:
        pushed = push_branch(cwd)
        result["pushed"] = pushed["success"]
        result["push_output"] = pushed["output"]
        result["status"] = pushed["status"]
    return result


def _push_upstream(cwd: Path) -> tuple[bool, list[str]]:
    pushed = _git(cwd, "push", timeout=120.0)
    err = _out(pushed)
    if pushed.returncode != 0:
        low = err.lower()
        if "has no upstream" in low or "set the remote as upstream" in low or "no upstream" in low:
            pushed = _git(cwd, "push", "-u", "origin", "HEAD", timeout=120.0)
            err = _out(pushed)
    if pushed.returncode != 0:
        lines = (err or "git push failed").splitlines()[:40]
        if any(hint in err.lower() for hint in _GIT_CONFLICT_HINTS):
            lines.append("push rejected — pull first, then push again")
        return False, lines
    lines = err.splitlines()[-5:] if err else []
    lines.append("pushed")
    return True, lines


def push_branch(cwd: Path) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    ok, lines = _push_upstream(cwd)
    return {"ok": True, "success": ok, "output": "\n".join(line for line in lines if line), "status": status(cwd)}


def pull_branch(cwd: Path) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    pulled = _git(cwd, "pull", timeout=120.0)
    if pulled.returncode == 0:
        out = _out(pulled)
        lines = out.splitlines()[:40] if out else []
        lines.append("pulled")
        return {"ok": True, "success": True, "output": "\n".join(lines), "status": status(cwd)}
    err = _out(pulled)
    low = err.lower()
    if any(hint in low for hint in _GIT_PULL_STRATEGY_HINTS):
        merged = _git(cwd, "pull", "--no-rebase", "--no-edit", timeout=120.0)
        if merged.returncode == 0:
            out = _out(merged)
            lines = out.splitlines()[:40] if out else []
            lines.append("pulled (merged)")
            return {"ok": True, "success": True, "output": "\n".join(lines), "status": status(cwd)}
        err = _out(merged) or err
    lines = (err or "git pull failed").splitlines()[:40]
    if any(hint in err.lower() for hint in _GIT_CONFLICT_HINTS + ("conflict",)):
        lines.append("merge conflict — resolve it in the project folder, then commit")
    return {"ok": True, "success": False, "output": "\n".join(lines), "status": status(cwd)}


def _check_branch(name: object, cwd: Path, must_exist: bool = False) -> str:
    text = str(name or "").strip()
    if not text or text.startswith("-") or not _BRANCH_RE.match(text):
        raise ToolError("invalid branch name")
    if must_exist:
        proc = _git(cwd, "show-ref", "--verify", "--quiet", f"refs/heads/{text}", timeout=20.0)
        if proc.returncode != 0:
            raise ToolError(f"branch {text} does not exist")
    return text


def checkout(cwd: Path, branch: object) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    name = _check_branch(branch, cwd, must_exist=True)
    proc = _git(cwd, "checkout", name, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or f"could not switch to {name}")
    return {"ok": True, "success": True, "branch": name, "output": _out(proc)[:MAX_COMMIT_OUTPUT], "status": status(cwd)}


def branch_create(cwd: Path, name: object, checkout_after: bool = True) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    branch = _check_branch(name, cwd, must_exist=False)
    existing = _git(cwd, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", timeout=20.0)
    if existing.returncode == 0:
        raise ToolError(f"branch {branch} already exists")
    args = ["checkout", "-b", branch] if checkout_after else ["branch", branch]
    proc = _git(cwd, *args, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or f"could not create branch {branch}")
    return {"ok": True, "success": True, "branch": branch, "output": _out(proc)[:MAX_COMMIT_OUTPUT], "status": status(cwd)}


def branch_delete(cwd: Path, name: object, force: bool = False) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    branch = _check_branch(name, cwd, must_exist=True)
    current, _detached = _current_branch(cwd)
    if branch == current:
        raise ToolError(f"cannot delete the current branch {branch}; switch to another branch first")
    proc = _git(cwd, "branch", "-D" if force else "-d", branch, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or f"could not delete branch {branch}; use force to delete an unmerged branch")
    return {"ok": True, "success": True, "branch": branch, "output": _out(proc)[:MAX_COMMIT_OUTPUT], "status": status(cwd)}


def log(cwd: Path, limit: int = 30) -> dict:
    if not is_repo(cwd):
        return {"ok": True, "repo": False, "commits": []}
    try:
        count = max(1, min(int(limit or 30), 200))
    except (TypeError, ValueError):
        count = 30
    proc = _git(
        cwd,
        "log",
        f"-n{count}",
        "--format=%H%x00%h%x00%an%x00%ad%x00%s",
        "--date=iso-strict",
        timeout=30.0,
    )
    if proc.returncode != 0:
        # A repo with no commits has no log yet.
        return {"ok": True, "repo": True, "commits": []}
    commits = []
    for line in (proc.stdout or "").splitlines():
        fields = line.split("\x00")
        if len(fields) < 5:
            continue
        commits.append(
            {
                "hash": fields[0],
                "short": fields[1],
                "author": fields[2],
                "at": fields[3],
                "subject": fields[4],
            }
        )
    return {"ok": True, "repo": True, "commits": commits}


def graph(cwd: Path, limit: int = 150) -> dict:
    """Commit graph for the Git manager: nodes with parents and branch refs."""
    if not is_repo(cwd):
        return {
            "ok": True,
            "repo": False,
            "current": None,
            "detached": False,
            "head": None,
            "nodes": [],
            "branches": [],
            "has_more": False,
            "limit": 150,
        }
    try:
        count = max(1, min(int(limit or 150), 500))
    except (TypeError, ValueError):
        count = 150
    current, detached = _current_branch(cwd)
    refs_by_hash: dict[str, list[dict]] = {}
    local_branches: list[dict] = []
    refs_proc = _git(
        cwd,
        "for-each-ref",
        "--format=%(objectname)%00%(refname)%00%(refname:short)%00%(objecttype)",
        "refs/heads",
        "refs/remotes",
        timeout=30.0,
    )
    if refs_proc.returncode == 0:
        for line in (refs_proc.stdout or "").splitlines():
            fields = line.split("\x00")
            if len(fields) < 4:
                continue
            full_hash, refname, short, objtype = fields[:4]
            if objtype != "commit":
                continue
            if refname.startswith("refs/remotes/"):
                if refname.endswith("/HEAD"):
                    continue
                kind = "remote"
            elif refname.startswith("refs/heads/"):
                kind = "local"
            else:
                continue
            is_current = kind == "local" and not detached and short == current
            entry = {"name": short, "kind": kind, "current": is_current}
            refs_by_hash.setdefault(full_hash, []).append(entry)
            if kind == "local":
                local_branches.append(
                    {"name": short, "current": is_current, "hash": full_hash}
                )
    head_proc = _git(cwd, "rev-parse", "HEAD", timeout=20.0)
    head_hash = (head_proc.stdout or "").strip() if head_proc.returncode == 0 else None
    if not _has_head(cwd):
        return {
            "ok": True,
            "repo": True,
            "current": current,
            "detached": detached,
            "head": None,
            "nodes": [],
            "branches": sorted(local_branches, key=lambda item: (not item["current"], item["name"])),
            "has_more": False,
            "limit": count,
        }
    proc = _git(
        cwd,
        "log",
        "--all",
        "--topo-order",
        "--date-order",
        f"-n{count + 1}",
        "--parents",
        "--format=%H%x00%h%x00%P%x00%an%x00%ae%x00%ad%x00%s",
        "--date=iso-strict",
        timeout=60.0,
    )
    if proc.returncode != 0:
        raise ToolError(_out(proc) or "could not read git history")
    raw_nodes: list[dict] = []
    for line in (proc.stdout or "").splitlines():
        fields = line.split("\x00")
        if len(fields) < 7:
            continue
        full_hash, short, parents_raw, author, email, at, subject = fields[:7]
        raw_nodes.append(
            {
                "hash": full_hash,
                "short": short,
                "parents": [part for part in parents_raw.split(" ") if part],
                "author": author,
                "email": email,
                "at": at,
                "subject": subject,
                "refs": refs_by_hash.get(full_hash, []),
                "head": full_hash == head_hash,
            }
        )
    has_more = len(raw_nodes) > count
    nodes = raw_nodes[:count]
    return {
        "ok": True,
        "repo": True,
        "current": current,
        "detached": detached,
        "head": head_hash,
        "nodes": nodes,
        "branches": sorted(local_branches, key=lambda item: (not item["current"], item["name"])),
        "has_more": has_more,
        "limit": count,
    }


def log_show(cwd: Path, ref: object) -> dict:
    if not is_repo(cwd):
        raise ToolError("project folder is not a git repository")
    text = str(ref or "").strip()
    if not text or text.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/~^-]{1,200}", text):
        raise ToolError("invalid commit reference")
    proc = _git(cwd, "show", "--no-color", "--stat", "--patch", text, timeout=60.0)
    if proc.returncode != 0:
        raise ToolError(_out(proc) or f"could not read commit {text}")
    body = proc.stdout or ""
    truncated = len(body) > MAX_SHOW_OUTPUT
    if truncated:
        body = body[:MAX_SHOW_OUTPUT] + "\n[show truncated]"
    return {"ok": True, "ref": text, "output": body, "truncated": truncated}


# --------------------------------------------------------------------------- auth / init


def _gh_status() -> dict:
    gh_path = shutil.which("gh")
    if not gh_path:
        return {"installed": False, "authed": False, "account": None}
    try:
        proc = subprocess.run(
            ["gh", "auth", "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"installed": True, "authed": False, "account": None}
    text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    authed = proc.returncode == 0
    match = _USER_RE.search(text)
    account = match.group(1) if (authed and match) else None
    return {"installed": True, "authed": authed, "account": account}


def auth_info() -> dict:
    git_info = _user_identity(HERE)
    gh = _gh_status()
    help_steps: list[str] = []
    if shutil.which("git") is None:
        help_steps.append("Install git, then reopen the Control room.")
    elif not git_info["configured"]:
        help_steps.append('Set your git identity: git config --global user.name "Your Name"')
        help_steps.append('Then: git config --global user.email "you@example.com"')
    if not gh["installed"]:
        help_steps.append("Install the GitHub CLI (gh) from https://cli.github.com/ to create a GitHub repo from here.")
        help_steps.append("Or create the repo on github.com, then add it with: git remote add origin <url>")
    elif not gh["authed"]:
        help_steps.append("Sign in to GitHub: gh auth login")
        help_steps.append("After sign-in, reload the Control room and try again.")
    return {"ok": True, "git": git_info, "gh": gh, "help": help_steps}


def _remote_url(cwd: Path) -> str:
    proc = _git(cwd, "remote", "get-url", "origin", timeout=20.0)
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def init_repo(
    cwd: Path,
    visibility: object = "private",
    create_remote: bool = False,
    repo_name: object = "",
) -> dict:
    if shutil.which("git") is None:
        raise ToolError("git is not installed on this machine")
    vis = str(visibility or "private").strip().lower()
    if vis not in ("private", "public"):
        raise ToolError('visibility must be "private" or "public"')
    name = str(repo_name or "").strip() or cwd.name
    if not _REPO_NAME_RE.match(name):
        raise ToolError("invalid repository name")
    output: list[str] = []
    created = False
    if not is_repo(cwd):
        proc = _git(cwd, "init", "-b", "main", timeout=60.0)
        if proc.returncode != 0:
            proc = _git(cwd, "init", timeout=60.0)
            if proc.returncode == 0:
                _git(cwd, "symbolic-ref", "HEAD", "refs/heads/main", timeout=20.0)
        if proc.returncode != 0:
            raise ToolError(_out(proc) or "git init failed")
        created = True
        output.append("initialized git repository")
    auth = auth_info()
    git_info = auth["git"]
    if not git_info["configured"]:
        return {
            "ok": True,
            "repo": True,
            "created": created,
            "remote": _remote_url(cwd),
            "success": False,
            "output": "\n".join(output),
            "auth_needed": True,
            "help": auth["help"],
            "auth": auth,
            "status": status(cwd),
        }
    # First commit when the new repo has files and no commits yet.
    if not _has_head(cwd):
        has_files = _git(cwd, "ls-files", "--others", "--exclude-standard", timeout=30.0)
        any_files = bool((has_files.stdout or "").strip())
        if any_files:
            added = _git(cwd, "add", "-A", timeout=60.0)
            if added.returncode != 0:
                raise ToolError(_out(added) or "git add failed")
            committed = _git(cwd, "commit", "-m", "Initial commit", timeout=120.0)
            if committed.returncode != 0:
                message = _out(committed) or "git commit failed"
                if "user.name" in message.lower() or "user.email" in message.lower() or "identity" in message.lower():
                    return {
                        "ok": True,
                        "repo": True,
                        "created": created,
                        "remote": _remote_url(cwd),
                        "success": False,
                        "output": "\n".join(output + [message]),
                        "auth_needed": True,
                        "help": auth["help"],
                        "auth": auth,
                        "status": status(cwd),
                    }
                raise ToolError(message)
            output.append("initial commit created")
    remote = _remote_url(cwd)
    if not create_remote:
        if remote:
            output.append(f"remote origin: {remote}")
        return {
            "ok": True,
            "repo": True,
            "created": created,
            "remote": remote,
            "success": True,
            "output": "\n".join(output),
            "auth_needed": False,
            "help": [],
            "auth": auth,
            "status": status(cwd),
        }
    if not auth["gh"]["installed"] or not auth["gh"]["authed"]:
        output.append("GitHub CLI is not installed or not signed in; repo stays local")
        return {
            "ok": True,
            "repo": True,
            "created": created,
            "remote": remote,
            "success": False,
            "output": "\n".join(output),
            "auth_needed": True,
            "help": auth["help"],
            "auth": auth,
            "status": status(cwd),
        }
    if not remote:
        try:
            proc = subprocess.run(
                [
                    "gh",
                    "repo",
                    "create",
                    name,
                    "--source=.",
                    "--remote=origin",
                    "--private" if vis == "private" else "--public",
                    "--push",
                ],
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=180.0,
                env={**os.environ, "GIT_EDITOR": "true"},
            )
        except subprocess.TimeoutExpired:
            raise ToolError("gh repo create timed out") from None
        text = _out(proc)
        if proc.returncode != 0:
            output.append(text or "gh repo create failed")
            return {
                "ok": True,
                "repo": True,
                "created": created,
                "remote": _remote_url(cwd),
                "success": False,
                "output": "\n".join(output),
                "auth_needed": False,
                "help": [
                    "Check that the repository name is free and that gh has repo permission.",
                    "You can also create it at https://github.com/new and run: git remote add origin <url> && git push -u origin HEAD",
                ],
                "auth": auth,
                "status": status(cwd),
            }
        output.append(text or "created GitHub repository and pushed")
        remote = _remote_url(cwd)
    else:
        output.append(f"remote origin already set: {remote}")
    return {
        "ok": True,
        "repo": True,
        "created": created,
        "remote": remote,
        "success": True,
        "output": "\n".join(output),
        "auth_needed": False,
        "help": [],
        "auth": auth,
        "status": status(cwd),
    }


# --------------------------------------------------------------------------- terminal runner


def _truncate_output(text: str, limit: int = MAX_TERMINAL_OUTPUT) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = text[: limit // 4]
    tail = text[-(limit - len(head) - 40):]
    return f"{head}\n…[output truncated]…\n{tail}", True


def run_terminal_command(cwd: Path, command: object, timeout: object = TERMINAL_TIMEOUT_DEFAULT) -> dict:
    if not isinstance(command, str) or not command.strip():
        raise ToolError("command is required")
    try:
        seconds = float(timeout if timeout is not None else TERMINAL_TIMEOUT_DEFAULT)
    except (TypeError, ValueError):
        raise ToolError("timeout must be a number") from None
    if not (seconds > 0):
        raise ToolError("timeout must be greater than 0")
    seconds = min(seconds, TERMINAL_TIMEOUT_MAX)
    started = time.monotonic()
    popen_kwargs: dict = {
        "cwd": str(cwd),
        "shell": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "errors": "replace",
        "env": dict(os.environ),
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(command, **popen_kwargs)
    except OSError as exc:
        raise ToolError(f"could not run the command: {exc}") from None
    timed_out = False
    try:
        output, _ = proc.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except (OSError, ProcessLookupError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            output, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            output = ""
    duration_ms = int((time.monotonic() - started) * 1000)
    text, truncated = _truncate_output(output or "")
    if timed_out:
        note = f"[timed out after {seconds:g}s]"
        text = f"{text}\n{note}".strip() if text else note
    code = proc.returncode if proc.returncode is not None else -1
    return {
        "ok": True,
        "exit_code": code,
        "output": text,
        "duration_ms": duration_ms,
        "timed_out": timed_out,
        "truncated": truncated,
        "cwd": str(cwd),
    }
