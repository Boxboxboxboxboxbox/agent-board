#!/usr/bin/env python3
"""Handoffs for a project's master agent: replace workers, spawn workers and
restart the board with resume.

The master agent's MCP server forwards these calls to the standalone Web UI
with an in-memory admin key. Every request is stored in the ``handoffs`` table
before it runs, and each finished step is recorded in the same transaction as
its effect, so a crash neither loses nor repeats a step.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent

PENDING = ("awaiting_restart", "queued", "running", "scheduled", "restarting", "resuming")
FINAL = ("done", "failed", "cancelled")
MAX_PENDING = 20
MAX_ATTEMPTS = 3
MAX_BRIEF = 28 * 1024
MAX_TEXT = 8 * 1024
WAIT_S = 40.0
START_TIMEOUT_S = 60.0
ACTIVITY_KEEP = 8
ADMIN_KEY_ENV = "AGENT_BOARD_ADMIN_KEY"
ADMIN_URL_ENV = "AGENT_BOARD_ADMIN_URL"
ADMIN_HEADER = "X-Agent-Board-Admin-Key"
ADMIN_PATH = "/api/handoff/admin"
SHARED_MCP_PROVIDERS = frozenset({"opencode"})
TOOLS = ("board_replace_agent", "board_spawn_agent", "board_schedule_restart", "board_handoffs")


class _Later(Exception):
    """The step cannot run yet; try again on the next tick."""


def _clip(text: Any, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def _clip_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[: limit - 4].decode("utf-8", "ignore").rstrip() + "…"


def _with_closing(body: str, closing: str) -> str:
    """Join body and closing, shortening only the body to fit MAX_BRIEF."""
    room = MAX_BRIEF - len(closing.encode("utf-8")) - 2
    return f"{_clip_bytes(body, room)}\n\n{closing}"


def _load(value: Any, default: Any) -> Any:
    try:
        loaded = json.loads(value) if value else default
    except (TypeError, ValueError):
        return default
    return loaded if isinstance(loaded, type(default)) else default


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class HandoffManager:
    def __init__(self, service: Any, ms: Any):
        self.service = service
        self.ms = ms
        self.board = service.board
        self.instance = uuid.uuid4().hex
        self._keys: dict[str, tuple[str, str]] = {}
        self._admin_url = ""
        self._host = ""
        self._port = 0
        self._tick_lock = threading.Lock()
        self._stop = threading.Event()
        self._kick = threading.Event()
        self._thread: threading.Thread | None = None
        self._waiters: set[int] = set()
        self._changed = threading.Condition()
        self._restart_proc: subprocess.Popen | None = None
        self.restart_launcher: Callable[[], None] = self._launch_restart
        self.preflight: Callable[[], None] = self._preflight
        self._recover()
        self._refresh_holds()

    # -- errors and small helpers ---------------------------------------

    def _error(self, message: str, status: int = 400) -> Exception:
        return self.ms.MasterServiceError(message, status)

    def _now(self) -> str:
        return self.board._now_iso()

    def _norm(self, fn: Callable[[Any], str], value: Any) -> str:
        return self.service._norm(fn, value)

    def _text(self, args: dict, name: str, limit: int = MAX_TEXT) -> str:
        value = args.get(name)
        if value is None:
            return ""
        if not isinstance(value, str):
            raise self._error(f"{name} must be text")
        value = value.strip()
        if len(value.encode("utf-8")) > limit:
            raise self._error(f"{name} is too large ({limit // 1024} KB max)")
        return value

    def _flag(self, args: dict, name: str, default: bool = False) -> bool:
        if args.get(name) is None:
            return default
        return bool(self.board._bool_arg(args, name))

    # -- admin keys ------------------------------------------------------

    def enable_admin(self, host: str, port: int) -> None:
        """Allow master agents to reach this service at host:port."""
        self._host = host
        self._port = int(port)
        target = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
        if ":" in target and not target.startswith("["):
            target = f"[{target}]"
        self._admin_url = f"http://{target}:{self._port}{ADMIN_PATH}"

    def admin_env(self, handle: str, project: str) -> dict[str, str]:
        if not self._admin_url:
            return {}
        entry = self._keys.get(handle)
        if entry is None or entry[1] != project:
            entry = (secrets.token_urlsafe(32), project)
            self._keys[handle] = entry
        return {ADMIN_KEY_ENV: entry[0], ADMIN_URL_ENV: self._admin_url}

    def forget_key(self, handle: str) -> None:
        self._keys.pop(handle, None)

    def _master_for_key(self, key: str) -> dict[str, Any]:
        offered = str(key or "").encode("utf-8")
        found = None
        for handle, (stored, project) in list(self._keys.items()):
            if offered and hmac.compare_digest(offered, stored.encode("utf-8")):
                found = (handle, project)
        if found is None:
            raise self._error("handoff tools need the project master agent's admin key", 403)
        handle, project = found
        row = self._agent(handle)
        if row is None or row["role"] != "master" or row["state"] == "retired" or row["project"] != project:
            raise self._error(f"{handle} is no longer the master agent of project {project}", 403)
        if row["provider"] in SHARED_MCP_PROVIDERS:
            self._check_shared_mcp(row)
        return row

    def _check_shared_mcp(self, master: dict[str, Any]) -> None:
        """A provider that shares one MCP server per folder cannot tell callers apart."""
        if not self._busy(master):
            raise self._error(f"handoff tools only work during {master['handle']}'s own turn", 403)

        def peers(con):
            def folder(project):
                found = con.execute("SELECT root_path FROM projects WHERE id = ?", (project,)).fetchone()
                return os.path.abspath((found["root_path"] if found else None) or str(HERE))
            mine = folder(master["project"])
            return [dict(r) for r in con.execute(
                "SELECT * FROM owned_agents WHERE provider = ? AND handle != ? AND state != 'retired'",
                (master["provider"], master["handle"])) if folder(r["project"]) == mine]

        busy = [peer["handle"] for peer in self.board._read(peers) if self._busy(peer)]
        if busy:
            raise self._error(
                f"{master['provider']} shares one agent-board connection per folder, so handoff tools "
                f"are refused while {', '.join(busy)} is also running there. Retry when it is idle.", 409)

    def admin_call(self, key: str, tool: str, args: Any) -> tuple[str, dict[str, Any]]:
        master = self._master_for_key(key)
        if tool not in TOOLS:
            raise self._error(f"unknown handoff tool {tool!r}")
        if not isinstance(args, dict):
            raise self._error(f"{tool}: arguments must be an object")
        author = args.get("author")
        if author not in (None, "") and author != master["handle"]:
            raise self._error(f"{tool} can only be used as {master['handle']}", 403)
        project = args.get("project")
        if project not in (None, "") and self._norm(self.board._normalise_project, project) != master["project"]:
            raise self._error(f"{master['handle']} can only manage project {master['project']}", 403)
        try:
            if tool == "board_replace_agent":
                return self.request_replace(master, args)
            if tool == "board_spawn_agent":
                return self.request_spawn(master, args)
            if tool == "board_schedule_restart":
                return self.request_restart(master, args)
            return self.request_list(master, args)
        except self.board.BoardError as exc:
            raise self._error(str(exc)) from None

    # -- storage ---------------------------------------------------------

    @staticmethod
    def _job(row: Any) -> dict[str, Any]:
        job = dict(row)
        job["params"] = _load(job["params"], {})
        job["progress"] = _load(job["progress"], {})
        return job

    def _get(self, con, job_id: int) -> dict[str, Any]:
        row = con.execute("SELECT * FROM handoffs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise self._error(f"handoff {job_id} does not exist", 404)
        return self._job(row)

    def job(self, job_id: int) -> dict[str, Any]:
        return self.board._read(lambda con: self._get(con, job_id))

    def _jobs(self, con, statuses: tuple[str, ...] = PENDING, project: str | None = None) -> list[dict]:
        sql = f"SELECT * FROM handoffs WHERE status IN ({','.join('?' * len(statuses))})"
        params: list[Any] = list(statuses)
        if project is not None:
            sql += " AND project = ?"
            params.append(project)
        return [self._job(row) for row in con.execute(sql + " ORDER BY id", tuple(params))]

    def _insert(self, con, master: dict, kind: str, status: str, params: dict,
                restart_id: int | None = None) -> int:
        now = self._now()
        cur = con.execute(
            "INSERT INTO handoffs (project, master, kind, status, params, progress, restart_id, "
            "instance, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            (master["project"], master["handle"], kind, status, _dump(params), restart_id,
             self.instance, now, now),
        )
        return int(cur.lastrowid)

    def _update(self, con, job_id: int, **fields: Any) -> None:
        if "progress" in fields:
            fields["progress"] = _dump(fields["progress"])
        fields["updated_at"] = self._now()
        columns = ", ".join(f"{name} = ?" for name in fields)
        con.execute(f"UPDATE handoffs SET {columns} WHERE id = ?", (*fields.values(), job_id))

    def _step(self, con, job_id: int, name: str, value: Any = True) -> dict:
        job = self._get(con, job_id)
        if job["status"] not in ("running", "resuming"):
            raise self._error(f"handoff {job_id} is {job['status']}", 409)
        progress = job["progress"]
        progress.setdefault("steps", {})[name] = value
        self._update(con, job_id, progress=progress)
        return progress

    def _has(self, job_id: int, name: str) -> bool:
        return name in self.job(job_id)["progress"].get("steps", {})

    def _agent(self, handle: str, con=None) -> dict[str, Any] | None:
        def read(c):
            row = c.execute("SELECT * FROM owned_agents WHERE handle = ?", (handle,)).fetchone()
            return dict(row) if row is not None else None
        return read(con) if con is not None else self.board._read(read)

    def reserved_handles(self, con) -> set[str]:
        out = set()
        for job in self._jobs(con, ("awaiting_restart", "queued", "running")):
            handle = job["params"].get("handle")
            if handle:
                out.add(handle)
        return out

    def _notice(self, con, room: str, kind: str, body: str, to: str | None = None,
                refs: str | None = None, claimed_by: str | None = None) -> int:
        now = self._now()
        cur = con.execute(
            "INSERT INTO messages (room, author, kind, body, refs, to_author, created_at, "
            "claimed_by, claimed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (room, self.board.SYSTEM_AUTHOR, kind, _clip_bytes(body, self.board.MAX_BODY_BYTES),
             refs, to, now, claimed_by, now if claimed_by else None),
        )
        return int(cur.lastrowid)

    # -- activity --------------------------------------------------------

    def record_activity(self, handle: str, status: str, events: list[dict], partial: str = "") -> None:
        items = [
            {"kind": str(e.get("kind") or "tool"), "label": _clip(e.get("label") or e.get("name"), 200),
             "status": str(e.get("status") or "")}
            for e in events[-60:] if isinstance(e, dict)
        ]
        text = _clip(partial, 4000) if status in ("cancelled", "error", "failed", "running") else ""
        if not items and not text:
            return

        def work(con):
            con.execute(
                "INSERT INTO owned_activity (handle, at, status, events, partial) VALUES (?, ?, ?, ?, ?)",
                (handle, self._now(), status, _dump(items), text or None),
            )
            con.execute(
                "DELETE FROM owned_activity WHERE handle = ? AND id NOT IN "
                "(SELECT id FROM owned_activity WHERE handle = ? ORDER BY id DESC LIMIT ?)",
                (handle, handle, ACTIVITY_KEEP),
            )

        try:
            self.board._write(work)
        except Exception as exc:  # noqa: BLE001 - activity is best effort
            self.board.log(f"handoff: could not record activity of {handle}: {exc}")

    def _snapshot_live(self, handle: str) -> None:
        live = self.service._live_state.get(handle)
        if not live:
            return
        self.record_activity(handle, "running", list(live.get("tools") or []),
                             "".join(live.get("reply") or []))

    # -- lifecycle -------------------------------------------------------

    def start(self, interval: float = 1.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                self._kick.wait(interval)
                self._kick.clear()
                if self._stop.is_set():
                    break
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001 - keep polling
                    self.board.log(f"handoff tick failed: {type(exc).__name__}: {exc}")

        self._thread = threading.Thread(target=loop, name="handoffs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._kick.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self._thread = None

    def _recover(self) -> None:
        interrupted = list(self.service.interrupted_at_start)

        def work(con):
            for job in self._jobs(con):
                if job["instance"] == self.instance:
                    continue
                progress = job["progress"]
                attempts = int(job["attempts"] or 0)
                status = job["status"]
                if job["kind"] == "restart":
                    known = list(progress.get("interrupted") or [])
                    steps = progress.setdefault("steps", {})
                    for handle in interrupted:
                        if handle not in known:
                            known.append(handle)
                        steps.pop(f"resume:{handle}", None)
                    steps.pop("report", None)
                    progress["interrupted"] = known
                    attempts += 1 if status == "resuming" else 0
                    if attempts > MAX_ATTEMPTS:
                        self._update(con, job["id"], status="failed", progress=progress,
                                     error="the board kept stopping while resuming after the restart")
                        continue
                    self._update(con, job["id"], status="resuming", progress=progress,
                                 instance=self.instance, attempts=attempts)
                    continue
                if status == "awaiting_restart":
                    self._update(con, job["id"], instance=self.instance)
                    continue
                attempts += 1
                if attempts > MAX_ATTEMPTS:
                    if not job["restart_id"]:
                        progress["failure_pending"] = True
                    self._update(con, job["id"], status="failed", attempts=attempts, progress=progress,
                                 error=f"gave up after {MAX_ATTEMPTS} interrupted attempts")
                    continue
                progress["notify"] = True
                steps = progress.setdefault("steps", {})
                if "deliver" in steps and job["params"].get("handle") in interrupted:
                    progress["redeliver"] = True
                self._update(con, job["id"], status="queued", progress=progress,
                             instance=self.instance, attempts=attempts)

        self.board._write(work)

    def _refresh_holds(self) -> None:
        holds: set[str] = set()
        for job in self.board._read(self._jobs):
            params = job["params"]
            if job["kind"] == "restart":
                holds.add(job["master"])
                if job["status"] == "resuming":
                    holds.update(job["progress"].get("interrupted") or [])
                    holds.update(item["agent"] for item in params.get("resume") or [])
            elif job["status"] in ("queued", "running"):
                for name in ("agent", "handle"):
                    if params.get(name):
                        holds.add(params[name])
        with self.service._lock:
            self.service._wake_hold = holds

    def _notify_change(self) -> None:
        self._refresh_holds()
        with self._changed:
            self._changed.notify_all()

    # -- validation ------------------------------------------------------

    def _check_capacity(self, con, project: str, provider: str, model: str,
                        replacing: str | None = None) -> None:
        limits = self.ms.load_limits(con)
        cfg = limits["providers"].get(provider)
        if cfg is None:
            raise self._error(f"provider {provider} is not configured")
        if not cfg["enabled"]:
            raise self._error(f"provider {provider} is disabled")
        if cfg["max_agents"] <= 0:
            raise self._error(f"provider {provider} allows no owned agents (max_agents is 0)")
        allowed = cfg["allowed_models"]
        if model and "*" not in allowed and model not in allowed:
            raise self._error(
                f"model {model} is not allowed for provider {provider} (allowed: {', '.join(allowed) or 'none'})"
            )
        if not allowed:
            raise self._error(f"provider {provider} has no allowed models")
        skip = replacing or ""
        active_project = con.execute(
            "SELECT COUNT(*) FROM owned_agents WHERE project = ? AND state != 'retired' AND handle != ?",
            (project, skip),
        ).fetchone()[0]
        if active_project >= limits["per_project_max_agents"]:
            raise self._error(
                f"project {project} is at its limit ({active_project}/{limits['per_project_max_agents']} owned agents)"
            )

    def _provider_model(self, args: dict, default_provider: str = "", default_model: str = "") -> tuple[str, str]:
        provider = str(args.get("provider") or default_provider or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", provider):
            raise self._error('provider is required, e.g. "opencode" or "cursor"')
        model = str(args.get("model") or "").strip()
        if not model and provider == default_provider:
            model = default_model
        if provider == "cursor" and model:
            model = self.ms.cursor_backend.canonical_model(model)
        elif provider == "claude" and model:
            model = self.ms.claude_backend.canonical_model(model)
        return provider, model

    def _new_handle(self, con, args: dict, provider: str) -> str:
        raw = args.get("handle")
        if raw in (None, ""):
            return self.service._next_handle(con, provider)
        handle = self._norm(self.board._normalise_author, raw)
        taken = (
            handle in ("human", self.board.SYSTEM_AUTHOR)
            or handle in self.reserved_handles(con)
            or con.execute("SELECT 1 FROM owned_agents WHERE handle = ?", (handle,)).fetchone()
            or con.execute("SELECT 1 FROM members WHERE author = ?", (handle,)).fetchone()
        )
        if taken:
            raise self._error(f"handle {handle} is already taken", 409)
        return handle

    def _room(self, con, project: str, raw: Any) -> str:
        room = self._norm(self.board._normalise_room, raw)
        row = con.execute("SELECT project FROM rooms WHERE id = ?", (room,)).fetchone()
        if row is None:
            raise self._error(f"room {room} does not exist", 404)
        if row["project"] != project:
            raise self._error(f"room {room} is not in project {project}", 403)
        return room

    def _worker(self, con, project: str, raw: Any, allow_retired: bool = False) -> dict[str, Any]:
        handle = self._norm(self.board._normalise_author, raw)
        row = self._agent(handle, con)
        if row is None or row["project"] != project:
            raise self._error(f"owned agent {handle} does not exist in project {project}", 404)
        if row["role"] != "worker":
            raise self._error(f"{handle} is a master agent; only workers can be handed off", 403)
        if row["state"] == "retired" and not allow_retired:
            raise self._error(f"owned agent {handle} is retired", 404)
        return row

    def _replace_params(self, con, master: dict, args: dict) -> dict:
        if not isinstance(args, dict):
            raise self._error("each replacement must be an object")
        old = self._worker(con, master["project"], args.get("agent"), allow_retired=True)
        for row in con.execute(
            "SELECT * FROM handoffs WHERE project = ? AND kind = 'replace' AND status NOT IN ('failed', 'cancelled')",
            (master["project"],),
        ):
            other = self._job(row)
            if other["params"].get("agent") == old["handle"]:
                raise self._error(
                    f"{old['handle']} already has replacement handoff {other['id']} ({other['status']})", 409
                )
        provider, model = self._provider_model(args, old["provider"], old["model"])
        self._check_capacity(con, master["project"], provider, model, replacing=old["handle"])
        return {
            "agent": old["handle"],
            "handle": self._new_handle(con, args, provider),
            "room": old["room"],
            "provider": provider,
            "model": model,
            "brief": self._text(args, "brief"),
            "summary": self._text(args, "summary"),
        }

    def _spawn_params(self, con, master: dict, args: dict) -> dict:
        if not isinstance(args, dict):
            raise self._error("each spawn must be an object")
        room = self._room(con, master["project"], args.get("room"))
        provider, model = self._provider_model(args)
        self._check_capacity(con, master["project"], provider, model)
        task = self._text(args, "task", MAX_TEXT - 256)
        refs = self.board._refs_arg(args)
        if refs and not task:
            raise self._error("refs needs a task")
        return {
            "handle": self._new_handle(con, args, provider),
            "room": room,
            "provider": provider,
            "model": model,
            "brief": self._text(args, "brief"),
            "task": task,
            "refs": refs,
        }

    def _check_pending(self, con, project: str, adding: int = 1) -> None:
        if len(self._jobs(con, PENDING, project)) + adding > MAX_PENDING:
            raise self._error(f"project {project} already has too many pending handoffs", 409)

    def _check_budget(self) -> None:
        if self.service._over_budget():
            raise self._error("the hourly token budget is used up; no new agents can start", 429)

    # -- requests --------------------------------------------------------

    def _enqueue(self, master: dict, kind: str, args: dict, build: Callable) -> tuple[str, dict]:
        self._check_budget()
        later = self._flag(args, "after_restart")

        def work(con):
            self._check_pending(con, master["project"])
            params = build(con, master, args)
            restart_id = None
            status = "queued"
            if later:
                status = "awaiting_restart"
                scheduled = [j for j in self._jobs(con, ("scheduled",), master["project"])]
                if scheduled:
                    restart_id = scheduled[0]["id"]
            return self._insert(con, master, kind, status, params, restart_id)

        job_id = self.board._write(work)
        self._notify_change()
        if later:
            job = self.job(job_id)
            when = (f"after restart handoff {job['restart_id']}" if job["restart_id"]
                    else "after the next restart you schedule with board_schedule_restart")
            return f"queued {kind} handoff {job_id} to run {when}\n" + self._describe(job), self._view(job)
        return self._wait(job_id)

    def request_replace(self, master: dict, args: dict) -> tuple[str, dict]:
        return self._enqueue(master, "replace", args, self._replace_params)

    def request_spawn(self, master: dict, args: dict) -> tuple[str, dict]:
        return self._enqueue(master, "spawn", args, self._spawn_params)

    def _wait(self, job_id: int) -> tuple[str, dict]:
        self._waiters.add(job_id)
        try:
            if self._thread is None or not self._thread.is_alive():
                self.tick()
            else:
                self._kick.set()
            deadline = time.monotonic() + WAIT_S
            with self._changed:
                while self.job(job_id)["status"] not in FINAL:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self._changed.wait(min(left, 0.5))
        finally:
            self._waiters.discard(job_id)
        job = self.job(job_id)
        if job["status"] == "failed":
            raise self._error(f"{job['kind']} handoff {job_id} failed: {job['error']}", 409)
        if job["status"] not in FINAL:
            def mark(con):
                current = self._get(con, job_id)
                if current["status"] in FINAL:
                    return
                progress = current["progress"]
                progress["notify"] = True
                self._update(con, job_id, progress=progress)
            self.board._write(mark)
            job = self.job(job_id)
            if job["status"] == "failed":
                raise self._error(f"{job['kind']} handoff {job_id} failed: {job['error']}", 409)
            if job["status"] not in FINAL:
                return (f"{job['kind']} handoff {job_id} is still {job['status']}; you will be woken "
                        f"if it fails. Check it with board_handoffs(id={job_id}).\n" + self._describe(job),
                        self._view(job))
        return self._describe(job), self._view(job)

    def request_restart(self, master: dict, args: dict) -> tuple[str, dict]:
        if not self._port:
            raise self._error("restarts need the standalone Web UI (./run.sh or webui.py)", 503)
        reason = self._text(args, "reason", 2048)
        resume_interrupted = self._flag(args, "resume_interrupted", True)
        raw_resume = args.get("resume") or []
        spawns = args.get("spawns") or []
        replacements = args.get("replacements") or []
        for name, value in (("resume", raw_resume), ("spawns", spawns), ("replacements", replacements)):
            if not isinstance(value, list):
                raise self._error(f"{name} must be a list")
        if spawns or replacements:
            self._check_budget()

        def work(con):
            project = master["project"]
            existing = self._jobs(con, ("scheduled", "restarting", "resuming"), project)
            if existing:
                raise self._error(f"restart handoff {existing[0]['id']} is already {existing[0]['status']}", 409)
            self._check_pending(con, project, 1 + len(spawns) + len(replacements))
            resume = []
            for item in raw_resume:
                entry = {"agent": item} if isinstance(item, str) else item
                if not isinstance(entry, dict):
                    raise self._error("resume entries are handles or {agent, instructions}")
                worker = self._worker(con, project, entry.get("agent"))
                resume.append({"agent": worker["handle"],
                               "instructions": self._text(entry, "instructions")})
            job_id = self._insert(con, master, "restart", "scheduled", {
                "reason": reason, "resume_interrupted": resume_interrupted, "resume": resume,
            })
            con.execute(
                "UPDATE handoffs SET restart_id = ?, updated_at = ? WHERE project = ? "
                "AND status = 'awaiting_restart' AND restart_id IS NULL",
                (job_id, self._now(), project),
            )
            for item in replacements:
                self._insert(con, master, "replace", "awaiting_restart",
                             self._replace_params(con, master, item), job_id)
            for item in spawns:
                self._insert(con, master, "spawn", "awaiting_restart",
                             self._spawn_params(con, master, item), job_id)
            return job_id

        job_id = self.board._write(work)
        self._notify_change()
        job = self.job(job_id)
        children = self._children(job_id)
        lines = [f"scheduled restart handoff {job_id}. The board restarts after your current turn ends; "
                 "end your turn now. You will be woken with the result."]
        lines.extend(self._describe(child) for child in children)
        view = self._view(job)
        view["queued"] = [self._view(child) for child in children]
        return "\n".join(lines), view

    def _children(self, restart_id: int) -> list[dict]:
        return self.board._read(lambda con: [
            self._job(row) for row in con.execute(
                "SELECT * FROM handoffs WHERE restart_id = ? ORDER BY id", (restart_id,))
        ])

    def request_list(self, master: dict, args: dict) -> tuple[str, dict]:
        project = master["project"]
        if args.get("cancel") not in (None, ""):
            job_id = self.board._int_arg(args, "cancel", minimum=1)

            def cancel(con):
                job = self._get(con, job_id)
                if job["project"] != project:
                    raise self._error(f"handoff {job_id} does not exist", 404)
                if job["status"] not in ("awaiting_restart", "queued", "scheduled") or job["progress"].get("steps"):
                    raise self._error(f"handoff {job_id} is {job['status']} and can no longer be cancelled", 409)
                self._update(con, job_id, status="cancelled")
                cancelled = [job_id]
                if job["kind"] == "restart":
                    for child in con.execute(
                        "SELECT id FROM handoffs WHERE restart_id = ? AND status = 'awaiting_restart'", (job_id,)
                    ).fetchall():
                        self._update(con, child["id"], status="cancelled")
                        cancelled.append(child["id"])
                return cancelled

            cancelled = self.board._write(cancel)
            self._notify_change()
            return "cancelled handoff " + ", ".join(map(str, cancelled)), {"cancelled": cancelled}
        if args.get("id") not in (None, ""):
            job = self.job(self.board._int_arg(args, "id", minimum=1))
            if job["project"] != project:
                raise self._error(f"handoff {job['id']} does not exist", 404)
            jobs = [job] + (self._children(job["id"]) if job["kind"] == "restart" else [])
        else:
            limit = self.board._int_arg(args, "limit", 10, minimum=1, maximum=50)
            jobs = self.board._read(lambda con: [
                self._job(row) for row in con.execute(
                    "SELECT * FROM handoffs WHERE project = ? ORDER BY id DESC LIMIT ?", (project, limit))
            ])
        text = "\n".join(self._describe(job) for job in jobs) or f"no handoffs in project {project}"
        return text, {"handoffs": [self._view(job) for job in jobs]}

    # -- views -----------------------------------------------------------

    def _view(self, job: dict) -> dict:
        progress = job["progress"]
        steps = {}
        for name, value in (progress.get("steps") or {}).items():
            if isinstance(value, dict):
                value = {k: v for k, v in value.items() if k != "brief"}
            steps[name] = value
        params = {k: v for k, v in job["params"].items() if k not in ("brief", "summary", "task", "refs")}
        return {
            "id": job["id"], "kind": job["kind"], "status": job["status"], "project": job["project"],
            "master": job["master"], "restart_id": job["restart_id"], "params": params, "steps": steps,
            "error": job["error"], "created_at": job["created_at"], "updated_at": job["updated_at"],
        }

    def _describe(self, job: dict) -> str:
        p = job["params"]
        steps = job["progress"].get("steps") or {}
        head = f"handoff {job['id']} {job['kind']} [{job['status']}]"
        if job["kind"] == "replace":
            head += f": {p['agent']} -> {p['handle']} ({p['provider']}{'/' + p['model'] if p.get('model') else ''}, #{p['room']})"
            moved = (steps.get("spawn") or {}).get("tasks")
            if moved is not None:
                head += "; tasks moved: " + (", ".join(f"[{s}]" for s in moved) or "none")
        elif job["kind"] == "spawn":
            head += f": {p['handle']} ({p['provider']}{'/' + p['model'] if p.get('model') else ''}, #{p['room']})"
            task = (steps.get("spawn") or {}).get("task")
            if task:
                head += f"; task [{task}]"
        else:
            if p.get("reason"):
                head += f": {p['reason']}"
            report = job["progress"].get("report")
            if report:
                head += "\n" + report
        if job["error"]:
            head += f"\n  error: {job['error']}"
        return head

    # -- runner ----------------------------------------------------------

    def tick(self) -> None:
        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            self._watch_restart()
            if self.service._wake_paused:
                return
            for job in self.board._read(self._jobs):
                if self._stop.is_set():
                    return
                job = self.job(job["id"])
                if job["kind"] == "restart" and job["status"] == "resuming":
                    self._resume(job)
                elif job["kind"] != "restart" and job["status"] in ("queued", "running") and not job["restart_id"]:
                    self._run(job)
            self._deliver_failures()
            self._maybe_restart()
        finally:
            self._tick_lock.release()

    def _run(self, job: dict) -> dict:
        job_id = job["id"]

        def claim(con):
            current = self._get(con, job_id)
            if current["status"] not in ("queued", "running", "awaiting_restart"):
                return None
            self._update(con, job_id, status="running", instance=self.instance)
            return self._get(con, job_id)

        claimed = self.board._write(claim)
        if claimed is None:
            return self.job(job_id)
        self._refresh_holds()
        try:
            master = self._agent(claimed["master"])
            if master is None or master["state"] == "retired":
                raise self._error(f"master agent {claimed['master']} is gone")
            if claimed["kind"] == "replace":
                self._do_replace(claimed)
            else:
                self._do_spawn(claimed)
            def finish(con):
                late = self._get(con, job_id)["progress"].get("late_failures") or []
                self._update(con, job_id, status="done", error=late[-1] if late else None)
            self.board._write(finish)
        except _Later:
            return self.job(job_id)
        except Exception as exc:  # noqa: BLE001 - every failure is reported on the job
            message = str(exc) or type(exc).__name__
            self.board.log(f"handoff {job_id} failed: {message}")

            def fail(con):
                current = self._get(con, job_id)
                progress = current["progress"]
                if not current["restart_id"] and (progress.get("notify") or job_id not in self._waiters):
                    progress["failure_pending"] = True
                self._update(con, job_id, status="failed", error=message[:1000], progress=progress)

            self.board._write(fail)
        self._notify_change()
        return self.job(job_id)

    def _deliver_failures(self) -> None:
        rows = self.board._read(lambda con: [
            self._job(row) for row in con.execute(
                "SELECT * FROM handoffs WHERE status IN ('failed', 'done') "
                "AND instr(progress, '\"failure_pending\":true') > 0 "
                "ORDER BY id")
        ])
        for job in rows:
            master = self._agent(job["master"])
            job_id = job["id"]

            def clear(con, job_id=job_id):
                progress = self._get(con, job_id)["progress"]
                progress.pop("failure_pending", None)
                self._update(con, job_id, progress=progress)

            if master is None or master["state"] == "retired":
                self.board._write(clear)
                continue
            if self._busy(master):
                continue
            text = f"agent-board: a handoff you queued failed.\n{self._describe(job)}\n{self.ms.OWNED_TURN_RULES}"
            try:
                self._start_turn(master["handle"], text, "wake", clear, retry=True)
            except _Later:
                continue
            except Exception as exc:  # noqa: BLE001
                self.board.log(f"handoff {job_id}: could not report failure: {exc}")
                self.board._write(clear)

    def _busy(self, agent: dict) -> bool:
        handle = agent["handle"]
        with self.service._lock:
            active = self.service._active.get(handle)
            return (agent["state"] == "running" or handle in self.service._waking
                    or (active is not None and not active["done"].is_set()))

    def _start_turn(self, handle: str, text: str, source: str, on_start: Callable[[Any], None],
                    retry: bool = False, on_late_failure: Callable[[Exception], None] | None = None) -> None:
        agent = self._agent(handle)
        if agent is None or agent["state"] == "retired":
            raise self._error(f"owned agent {handle} is gone", 404)
        if self._busy(agent):
            raise _Later()
        finished = threading.Event()
        sent = threading.Event()
        outcome: dict[str, Any] = {"turn": None, "abandoned": False, "watching": False}

        def begin(con):
            if outcome["abandoned"]:
                raise self._error(f"starting {handle}'s turn was abandoned")
            on_start(con)
            # prompt() records the user turn right after this callback.
            outcome["turn"] = con.execute("SELECT COALESCE(MAX(id), 0) FROM owned_turns").fetchone()[0]

        def end(exc):
            with self.service._lock:
                outcome["error"] = exc
                finished.set()
                watching = outcome["watching"]
            if exc is not None and watching and on_late_failure is not None:
                on_late_failure(exc)

        def committed() -> bool:
            mark = outcome["turn"]
            if mark is None:
                return False
            return self.board._read(lambda con: con.execute(
                "SELECT 1 FROM owned_turns WHERE handle = ? AND role = 'user' AND id > ?",
                (handle, mark)).fetchone()) is not None

        # Mark the agent's current mail as seen so the wake loop does not repeat it.
        latest = self.board._read(lambda con: con.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room = ?", (agent["room"],)).fetchone()[0])

        def restore_seen():
            if previous is None:
                self.service._wake_seen.pop(handle, None)
            else:
                self.service._wake_seen[handle] = previous

        with self.service._lock:
            previous = self.service._wake_seen.get(handle)
            self.service._wake_seen[handle] = max(int(latest), previous or 0)
            try:
                self.service.prompt_async(handle, _clip_bytes(text, MAX_BRIEF), source=source,
                                          _on_start=begin, _on_done=end, _on_sent=sent.set, _retry=retry)
            except Exception:
                restore_seen()
                raise
        deadline = time.monotonic() + START_TIMEOUT_S
        while True:
            sent.wait(0.02)
            with self.service._lock:
                if finished.is_set():
                    error = outcome.get("error")
                    if sent.is_set() and error is None:
                        return
                    if not committed():
                        restore_seen()
                    raise self._error(f"could not start {handle}'s turn: {error or 'the turn was cancelled'}")
                if sent.is_set():
                    outcome["watching"] = True
                    return
                if time.monotonic() > deadline:
                    if committed():
                        # Recorded but the provider is slow; keep watching for a failure.
                        outcome["watching"] = True
                        return
                    outcome["abandoned"] = True
                    restore_seen()
                    raise self._error(f"timed out starting {handle}'s turn")

    def _deliver(self, job_id: int, step: str, handle: str, text: str, source: str,
                 retry: bool = False, extra: Callable[[Any], None] | None = None) -> None:
        if self._has(job_id, step):
            return

        def on_start(con):
            self._step(con, job_id, step)
            if extra is not None:
                extra(con)

        def late(exc: Exception) -> None:
            self._late_failure(job_id, handle, exc)

        self._start_turn(handle, text, source, on_start, retry=retry,
                         on_late_failure=None if step == "report" else late)

    def _late_failure(self, job_id: int, handle: str, exc: Exception) -> None:
        """A delivered turn failed after the handoff moved on: record it and tell the master."""
        message = f"{handle}'s turn failed after the handoff: {exc}"[:1000]

        def work(con):
            job = self._get(con, job_id)
            progress = job["progress"]
            progress.setdefault("late_failures", []).append(message)
            fields: dict[str, Any] = {"error": message}
            if job["status"] in ("done", "running", "resuming"):
                progress["failure_pending"] = True
            self._update(con, job_id, progress=progress, **fields)

        try:
            self.board._write(work)
            self._kick.set()
        except Exception as err:  # noqa: BLE001
            self.board.log(f"handoff {job_id}: {message} ({err})")

    def _spawn_agent(self, job: dict, on_insert: Callable, replacing: str | None = None) -> None:
        p = job["params"]
        self._check_budget()
        self.service.spawn(
            job["project"], p["room"], p["provider"], p.get("model") or "", "", job["master"],
            handle=p["handle"], role="worker", wait_brief=False,
            _replacing=replacing, _on_insert=on_insert,
        )

    def _finish_delivery(self, job_id: int, handle: str, brief: str) -> None:
        job = self.job(job_id)
        if job["progress"].get("redeliver"):
            agent = self._agent(handle)
            if agent and agent["state"] == "stopped" and agent.get("stop_reason") == "service-down":
                self._deliver(job_id, f"redeliver:{job['attempts']}", handle,
                              self._resume_text(agent, "The board restarted while you were starting."),
                              "wake", retry=True)
            return
        self._deliver(job_id, "deliver", handle, brief, "brief")

    # -- spawn -----------------------------------------------------------

    def _do_spawn(self, job: dict) -> None:
        job_id, p = job["id"], job["params"]
        if not self._has(job_id, "spawn"):
            def on_insert(con, row):
                task_seq = None
                parts = [f"agent-board: {job['master']} started you as {row['handle']} in #{row['room']}."]
                if p.get("brief"):
                    parts.append(p["brief"])
                    con.execute("UPDATE owned_agents SET brief = ? WHERE handle = ?", (p["brief"], row["handle"]))
                if p.get("task"):
                    task_seq = self._notice(con, row["room"], "task",
                                            f"Task from {job['master']}:\n{p['task']}",
                                            to=row["handle"], refs=p.get("refs"), claimed_by=row["handle"])
                    refs = self.board._refs_text(p.get("refs"))
                    parts.append(
                        f"Your task is [{task_seq}] in #{row['room']}, already claimed for you. "
                        f"Answer it with kind=answer reply_to={task_seq} when done.\n{p['task']}"
                        + (f"\nrefs: {refs}" if refs else "")
                    )
                self._step(con, job_id, "spawn", {"handle": row["handle"], "task": task_seq,
                                                  "brief": "\n\n".join(parts)})

            self._spawn_agent(job, on_insert)
        info = self.job(job_id)["progress"]["steps"]["spawn"]
        if p.get("brief") or p.get("task"):
            self._finish_delivery(job_id, p["handle"], info["brief"])

    # -- replace ---------------------------------------------------------

    def _do_replace(self, job: dict) -> None:
        job_id, p = job["id"], job["params"]
        old_handle = p["agent"]
        if not self._has(job_id, "spawn"):
            old = self._agent(old_handle)
            if old is None:
                raise self._error(f"owned agent {old_handle} does not exist", 404)
            p["room"] = old["room"]
            interrupted = False
            if old["state"] != "retired":
                interrupted = self._busy(old)
                self.service._interrupt_turn(old_handle, wait=True, wait_waking=True)
                old = self._agent(old_handle)
                if self._busy(old):
                    raise self._error(f"{old_handle} did not stop its turn; it was not replaced", 409)

            def on_insert(con, new):
                current = self._agent(old_handle, con)
                tasks = self._tasks_of(con, job["project"], old_handle)
                asks = self.board._open_asks_for_project(con, job["project"], old_handle)
                claims = self.board._release_author_claims(con, job["project"], old_handle)
                brief = self._handoff_brief(con, job, current, new, tasks, asks, claims)
                now = self._now()
                old_link = con.execute(
                    "SELECT rooms FROM project_agent_links WHERE project = ? AND handle = ?",
                    (job["project"], old_handle),
                ).fetchone()
                if old_link is not None:
                    con.execute(
                        "INSERT INTO project_agent_links (project, handle, rooms, updated_at) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT(project, handle) DO UPDATE SET "
                        "rooms = excluded.rooms, updated_at = excluded.updated_at",
                        (job["project"], new["handle"], old_link["rooms"], now),
                    )
                if current["state"] != "retired":
                    con.execute("UPDATE owned_agents SET state = 'retired', stop_reason = 'master' "
                                "WHERE handle = ?", (old_handle,))
                for task in tasks:
                    con.execute(
                        "UPDATE messages SET claimed_by = ?, claimed_at = COALESCE(claimed_at, ?), "
                        "to_author = CASE WHEN to_author = ? THEN ? ELSE to_author END WHERE seq = ?",
                        (new["handle"], now, old_handle, new["handle"], task["seq"]),
                    )
                for ask in asks:
                    con.execute("UPDATE messages SET to_author = ? WHERE seq = ?", (new["handle"], ask["seq"]))
                standing = p.get("brief") or current.get("brief") or ""
                con.execute("UPDATE owned_agents SET brief = ? WHERE handle = ?", (standing, new["handle"]))
                moved = ", ".join(f"[{t['seq']}]" for t in tasks) or "none"
                self._notice(con, new["room"], "decision",
                             f"{job['master']} replaced {old_handle} with {new['handle']}. "
                             f"Open tasks moved to {new['handle']}: {moved}.")
                rooms = {new["room"], *(t["room"] for t in tasks), *(a["room"] for a in asks)}
                for room in rooms:
                    member = con.execute("SELECT cursor FROM members WHERE room = ? AND author = ?",
                                         (room, old_handle)).fetchone()
                    latest = con.execute("SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room = ?",
                                         (room,)).fetchone()[0]
                    cursor = int(member["cursor"]) if member and member["cursor"] else int(latest)
                    con.execute(
                        "INSERT OR IGNORE INTO members (room, author, joined_at, seen_at, cursor) "
                        "VALUES (?, ?, ?, ?, ?)", (room, new["handle"], now, now, cursor))
                self._step(con, job_id, "spawn", {
                    "handle": new["handle"], "tasks": [t["seq"] for t in tasks],
                    "asks": [a["seq"] for a in asks], "released_claims": claims, "brief": brief,
                })

            try:
                self._spawn_agent(job, on_insert, replacing=old_handle)
            except Exception:
                if interrupted and not self._has(job_id, "spawn"):
                    current = self._agent(old_handle)
                    if current and current["state"] == "idle":
                        try:
                            self.service.prompt_async(old_handle, self._resume_text(
                                current, "A replacement attempt stopped your turn but failed."), source="wake")
                        except Exception as exc:  # noqa: BLE001
                            self.board.log(f"handoff {job_id}: could not resume {old_handle}: {exc}")
                raise
        with self.service._lock:
            self.service._close_backend(old_handle)
        info = self.job(job_id)["progress"]["steps"]["spawn"]
        self._finish_delivery(job_id, p["handle"], info["brief"])

    def _tasks_of(self, con, project: str, handle: str) -> list[dict]:
        out = []
        for task in self.board._open_tasks_for_project(con, project):
            holder = task.get("claimed_by")
            if holder == handle:
                out.append(task)
            elif not holder and (
                task.get("to_author") == handle
                or (not task.get("to_author") and self.ms.body_mentions_handle(task["body"], handle))
            ):
                out.append(task)
        return out

    def _task_block(self, task: dict, limit: int) -> str:
        todos = self.board._todos_data(task.get("task_todos"))
        progress = self.board._progress_summary(todos, task.get("task_percent")) or "no progress recorded"
        lines = [f"Task [{task['seq']}] in #{task['room']} from {task['author']} ({progress}):",
                 _clip(task["body"], limit)]
        refs = self.board._refs_text(task.get("refs"))
        if refs:
            lines.append(f"refs: {refs}")
        if todos:
            lines.append("Checklist:")
            lines.extend(self.board._todo_lines(task))
        return "\n".join(lines)

    def _handoff_brief(self, con, job: dict, old: dict, new: dict, tasks: list[dict],
                       asks: list[dict], claims: list[str]) -> str:
        p = job["params"]
        old_handle, new_handle = old["handle"], new["handle"]
        sections = [
            f"agent-board handoff: {job['master']} replaced {old_handle} with you, {new_handle}, "
            f"in #{new['room']}. Continue {old_handle}'s work from where it stopped."
        ]
        if p.get("brief"):
            sections.append(f"Instructions from {job['master']}:\n{p['brief']}")
        standing = str(old.get("brief") or "").strip()
        if standing and standing != p.get("brief"):
            sections.append(f"{old_handle}'s standing brief:\n{_clip(standing, 3000)}")

        if tasks:
            share = max(1200, min(8000, 12000 // len(tasks)))
            blocks = [self._task_block(task, share) for task in tasks]
            sections.append(
                f"Open tasks now claimed for you ({len(tasks)}). They are already yours: keep the "
                "existing checklist and update it with board_task_progress(done=[n]) instead of "
                "replacing it. Answer each with kind=answer reply_to=<seq> in its room when done. "
                f"Mentions of {old_handle} in these tasks now mean you.\n\n" + "\n\n".join(blocks)
            )
        else:
            sections.append(f"{old_handle} had no open tasks.")
        if asks:
            sections.append("Open questions now addressed to you:\n" + "\n".join(
                f"[{a['seq']}] #{a['room']} from {a['author']}: {_clip(a['body'], 600)}" for a in asks[:8]))

        sections.append(f"What {old_handle} had done:\n" + self._summary(con, job, old, claims))

        messages = self._relevant_messages(con, job["project"], old, tasks)
        if messages:
            rendered = []
            for m in messages:
                arrow = f"->{m['reply_to']}" if m.get("reply_to") else ""
                to = f" to {m['to_author']}" if m.get("to_author") else ""
                refs = self.board._refs_text(m.get("refs"))
                rendered.append(f"[{m['seq']}] #{m['room']} {m['author']} {m['kind']}{arrow}{to}: "
                                f"{_clip(m['body'], 500)}" + (f" (refs: {refs})" if refs else ""))
            sections.append("Relevant board messages (read any in full with board_read seq=<n> full=true):\n"
                            + "\n".join(rendered))
        return _with_closing(
            "\n\n".join(sections),
            f"Call board_inbox in #{new['room']} to check for anything newer, then continue the work.")

    def _summary(self, con, job: dict, old: dict, claims: list[str]) -> str:
        handle = old["handle"]
        lines = []
        if job["params"].get("summary"):
            lines.append(f"From {job['master']}: {job['params']['summary']}")
        finished = con.execute(
            "SELECT a.seq, a.reply_to, a.room, a.body FROM messages a JOIN messages t ON t.seq = a.reply_to "
            "JOIN rooms r ON r.id = a.room WHERE r.project = ? AND a.author = ? AND a.kind = 'answer' "
            "AND t.kind = 'task' ORDER BY a.seq DESC LIMIT 5", (job["project"], handle)).fetchall()
        for row in reversed(finished):
            lines.append(f"- Finished task [{row['reply_to']}] in #{row['room']}: {_clip(row['body'], 300)}")
        if claims:
            lines.append("- Was editing these paths (claims released; check them for partial edits): "
                         + ", ".join(claims[:20]))
        activity = con.execute(
            "SELECT * FROM (SELECT * FROM owned_activity WHERE handle = ? ORDER BY id DESC LIMIT 3) ORDER BY id",
            (handle,)).fetchall()
        edits, commands, partial = [], [], ""
        for row in activity:
            for event in _load(row["events"], []):
                target = edits if event.get("kind") == "edit" else commands if event.get("kind") == "command" else None
                if target is not None:
                    label = event.get("label") or ""
                    if label in target:
                        target.remove(label)
                    target.append(label)
            if row["partial"]:
                partial = row["partial"]
        if edits:
            lines.append("- Recent edits: " + "; ".join(edits[-15:]))
        if commands:
            lines.append("- Recent commands:\n" + "\n".join(f"    {_clip(c, 160)}" for c in commands[-8:]))
        replies = con.execute(
            "SELECT text FROM (SELECT id, text FROM owned_turns WHERE handle = ? AND role = 'assistant' "
            "ORDER BY id DESC LIMIT 2) ORDER BY id", (handle,)).fetchall()
        for row in replies:
            if str(row["text"] or "").strip():
                lines.append(f"- Earlier reply: {_clip(row['text'], 1200)}")
        if partial:
            lines.append(f"- Unfinished reply from its last turn: {_clip(partial, 1500)}")
        if old.get("last_error"):
            lines.append(f"- Its last turn failed: {_clip(old['last_error'], 300)}")
        return "\n".join(lines) or "- No recorded activity."

    def _relevant_messages(self, con, project: str, old: dict, tasks: list[dict]) -> list[dict]:
        handle = old["handle"]
        task_seqs = {t["seq"] for t in tasks}
        rooms = {old["room"], *(t["room"] for t in tasks)}
        rows = con.execute(
            "SELECT m.* FROM messages m JOIN rooms r ON r.id = m.room WHERE r.project = ? "
            "AND m.kind != 'status' AND m.author != ? ORDER BY m.seq DESC LIMIT 400",
            (project, self.board.SYSTEM_AUTHOR)).fetchall()
        picked: dict[int, dict] = {}
        recent_room = 0
        decisions = 0
        for raw in rows:
            m = dict(raw)
            if m["seq"] in task_seqs:
                continue
            related = (
                m["author"] == handle or m.get("to_author") == handle or m.get("reply_to") in task_seqs
                or self.ms.body_mentions_handle(m["body"], handle)
            )
            if not related and m["room"] in rooms:
                if m["kind"] == "decision" and decisions < 4:
                    decisions += 1
                    related = True
                elif recent_room < 4 and m["room"] == old["room"]:
                    recent_room += 1
                    related = True
            if related:
                picked[m["seq"]] = m
            if len(picked) >= 14:
                break
        return [picked[seq] for seq in sorted(picked)]

    # -- restart ---------------------------------------------------------

    def _preflight(self) -> None:
        script = HERE / "restart.sh"
        if os.name == "nt" or not script.is_file() or not shutil.which("bash"):
            raise self._error("scheduled restarts need restart.sh and bash on this machine", 501)
        with tempfile.TemporaryDirectory(prefix="ab-preflight-") as tmp:
            env = {**os.environ, "AGENT_BOARD_HOME": tmp, "AGENT_BOARD_DB": str(Path(tmp) / "board.db")}
            code = ("import server, webui, master_service, handoff_service; server.init_db(); "
                    "assert not server._STORAGE_ERROR, server._STORAGE_ERROR")
            try:
                proc = subprocess.run([sys.executable, "-c", code], cwd=str(HERE), env=env,
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                raise self._error("the new board code took too long to load") from None
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
            raise self._error("the new board code does not load: " + " | ".join(tail))

    def _launch_restart(self) -> None:
        env = {**os.environ, "AGENT_BOARD_HOME": str(self.board.HOME),
               "AGENT_BOARD_DB": str(self.board.DB_PATH), "AGENT_BOARD_HOST": self._host,
               "AGENT_BOARD_PYTHON": sys.executable}
        for name in ("AGENT_BOARD_HANDLE", "AGENT_BOARD_ROOM", ADMIN_KEY_ENV, ADMIN_URL_ENV):
            env.pop(name, None)
        log_path = Path(self.board.HOME) / "restart.log"
        with open(log_path, "ab", buffering=0) as log:
            self._restart_proc = subprocess.Popen(
                ["bash", str(HERE / "restart.sh"), str(self._port)], cwd=str(HERE), env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )

    def _maybe_restart(self) -> None:
        scheduled = self.board._read(lambda con: self._jobs(con, ("scheduled",)))
        if not scheduled:
            return
        ready = []
        for job in scheduled:
            master = self._agent(job["master"])
            if master is None or master["state"] == "retired":
                self._abort_restart(job, f"master agent {job['master']} is gone", report=False)
                continue
            if not self._busy(master):
                ready.append(job)
        if not ready:
            return
        scheduled = self.board._read(lambda con: self._jobs(con, ("scheduled",)))
        try:
            self.preflight()
        except Exception as exc:  # noqa: BLE001
            for job in scheduled:
                self._abort_restart(job, f"restart not started: {exc}")
            return
        with self.service._lock:
            self.service._wake_paused = True
            running = self.board._read(lambda con: [
                row["handle"] for row in con.execute("SELECT handle FROM owned_agents WHERE state = 'running'")])
            interrupted = sorted(set(running) | set(self.service._waking) | set(self.service._active))
        for handle in interrupted:
            self._snapshot_live(handle)

        def mark(con):
            for job in self._jobs(con, ("scheduled",)):
                progress = job["progress"]
                progress["interrupted"] = interrupted
                self._update(con, job["id"], status="restarting", progress=progress, instance=self.instance)

        self.board._write(mark)
        self.board.log(f"handoff: restarting the board; interrupting {', '.join(interrupted) or 'no agents'}")
        try:
            self.restart_launcher()
        except Exception as exc:  # noqa: BLE001
            self._restart_failed(f"could not launch the restart: {exc}")

    def _watch_restart(self) -> None:
        proc = self._restart_proc
        if proc is None or proc.poll() is None:
            return
        self._restart_proc = None
        self._restart_failed(f"restart.sh exited with {proc.returncode} but this server is still running; "
                             f"see {Path(self.board.HOME) / 'restart.log'}")

    def _restart_failed(self, message: str) -> None:
        for job in self.board._read(lambda con: self._jobs(con, ("restarting",))):
            self._abort_restart(job, message)
        with self.service._lock:
            self.service._wake_paused = False

    def _abort_restart(self, job: dict, message: str, report: bool = True) -> None:
        def work(con):
            progress = self._get(con, job["id"])["progress"]
            if report:
                progress["failure_pending"] = True
            self._update(con, job["id"], status="failed", error=message[:1000], progress=progress)
            con.execute(
                "UPDATE handoffs SET status = 'cancelled', error = ?, updated_at = ? "
                "WHERE restart_id = ? AND status = 'awaiting_restart'",
                (f"restart handoff {job['id']} failed", self._now(), job["id"]))
        self.board._write(work)
        self.board.log(f"handoff {job['id']}: {message}")
        self._notify_change()

    def _resume_text(self, agent: dict, lead: str, instructions: str = "") -> str:
        handle = agent["handle"]

        def read(con):
            last = con.execute(
                "SELECT text FROM owned_turns WHERE handle = ? AND role = 'user' AND source != 'intro' "
                "ORDER BY id DESC LIMIT 1", (handle,)).fetchone()
            return (last["text"] if last else ""), self._tasks_of(con, agent["project"], handle)

        last, tasks = self.board._read(read)
        parts = [f"agent-board: {lead}"]
        if instructions:
            parts.append(f"New instructions:\n{instructions}")
        if last:
            parts.append(f"Your previous turn began with:\n{_clip(last, 4000)}")
        if tasks:
            parts.append("Your open tasks:\n\n" + "\n\n".join(self._task_block(t, 3000) for t in tasks[:4]))
        return _with_closing(
            "\n\n".join(parts),
            f"Check board_inbox in #{agent['room']} and continue where you left off. "
            f"{self.ms.OWNED_TURN_RULES}")

    def _resume(self, job: dict) -> None:
        job_id, p = job["id"], job["params"]
        master = self._agent(job["master"])
        if master is None or master["state"] == "retired":
            self._abort_restart(job, f"master agent {job['master']} is gone", report=False)
            return

        children = []
        for child in self._children(job_id):
            if child["status"] in ("awaiting_restart", "queued", "running"):
                child = self._run(child)
                if child["status"] not in FINAL:
                    return
            children.append(child)

        replaced = {c["params"]["agent"] for c in children if c["kind"] == "replace" and c["status"] == "done"}
        restart_masters = {j["master"] for j in self.board._read(lambda con: self._jobs(con, ("resuming",)))}
        explicit = {item["agent"]: item.get("instructions") or "" for item in p.get("resume") or []}
        targets: list[str] = []
        if p.get("resume_interrupted", True):
            targets.extend(job["progress"].get("interrupted") or [])
        targets.extend(h for h in explicit if h not in targets)

        for handle in targets:
            step = f"resume:{handle}"
            if self._has(job_id, step):
                continue
            agent = self._agent(handle)
            outcome = self._resume_one(job, agent, handle, step, explicit, replaced, restart_masters)
            if outcome is None:
                return
            if outcome:
                self.board._write(lambda con, s=step, o=outcome: self._step(con, job_id, s, o))

        job = self.job(job_id)
        steps = job["progress"].get("steps") or {}
        lines = [f"The board restarted (handoff {job_id})." + (f" Reason: {p['reason']}" if p.get("reason") else "")]
        failures = 0
        for child in children:
            lines.append(self._describe(child))
            failures += child["status"] == "failed"
        others = 0
        for handle in targets:
            value = steps.get(f"resume:{handle}")
            if value is None:
                continue
            agent = self._agent(handle)
            state = "resumed" if value is True else str(value)
            if agent is not None and agent["project"] != job["project"]:
                others += value is True
                continue
            if state.startswith("failed"):
                failures += 1
            lines.append(f"{handle}: {state}")
        if others:
            lines.append(f"Also resumed {others} interrupted agent(s) in other projects.")
        if not children and not targets:
            lines.append("No agents were interrupted and nothing was queued.")
        report = "\n".join(lines)

        def save(con):
            progress = self._get(con, job_id)["progress"]
            progress["report"] = report
            self._update(con, job_id, progress=progress)
        self.board._write(save)

        master = self._agent(job["master"])
        notice: dict[str, int] = {}

        def post(con):
            notice["seq"] = self._notice(con, master["room"], "note", report, to=master["handle"])
            late = self._get(con, job_id)["progress"].get("late_failures") or []
            count = failures + len(late)
            self._update(con, job_id, status="done", error=f"{count} step(s) failed" if count else None)

        text = f"agent-board: {report}\n\n{self.ms.OWNED_TURN_RULES}"
        try:
            self._deliver(job_id, "report", master["handle"], text, "wake", retry=True, extra=post)
        except _Later:
            return
        except Exception as exc:  # noqa: BLE001
            message = f"could not wake {master['handle']} with the result: {exc}"
            self.board._write(lambda con: self._update(con, job_id, status="failed", error=message[:1000]))
        if "seq" in notice:
            with self.service._lock:
                seen = self.service._wake_seen.get(master["handle"], 0)
                self.service._wake_seen[master["handle"]] = max(seen, notice["seq"])
        self._notify_change()

    def _resume_one(self, job, agent, handle, step, explicit, replaced, restart_masters) -> str | None:
        if agent is None or agent["state"] == "retired":
            return "skipped (retired)"
        if handle in replaced:
            return "skipped (replaced)"
        if handle in restart_masters:
            return "skipped (gets the restart report)"
        if agent["project"] != job["project"] and agent["project"] in {
            j["project"] for j in self.board._read(lambda con: self._jobs(con, ("resuming",)))
        }:
            return "skipped (handled by its own project's restart)"
        wanted = handle in explicit
        if self._busy(agent):
            return None if wanted else "skipped (already running)"
        if agent["state"] == "stopped":
            reason = agent.get("stop_reason") or "stopped"
            if reason not in self.ms.RETRYABLE_STOP_REASONS:
                return f"skipped (stopped: {reason})"
        elif not wanted:
            return "skipped (its turn had finished)"
        if self.service._over_budget():
            return "failed: the hourly token budget is used up"
        lead = ("The board restarted and interrupted your previous turn." if agent["state"] == "stopped"
                else f"The board restarted and {job['master']} asked you to continue.")
        text = self._resume_text(agent, lead, explicit.get(handle, ""))
        try:
            self._deliver(job["id"], step, handle, text, "wake", retry=True)
        except _Later:
            return None
        except Exception as exc:  # noqa: BLE001
            return f"failed: {exc}"
        return ""
