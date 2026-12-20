#!/usr/bin/env python3
"""webui.py - localhost command and control board for agent-board.

Serves a small single-page dashboard and a JSON API over the same SQLite
board used by the MCP server and CLI. Standard library only.

    python webui.py                 # foreground web server on 127.0.0.1:8787
    python webui.py --port 9000
    AGENT_BOARD_PORT=9000 python server.py    # MCP server + background web UI

The UI is enabled by default when server.py runs. Set AGENT_BOARD_WEB=0 (or
pass --no-web to server.py) to turn it off. Bind address and port come from
AGENT_BOARD_HOST (default 127.0.0.1) and AGENT_BOARD_PORT (default 8787).
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import threading
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
WEB_DIR = HERE / "webui"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
MAX_BODY = 64 * 1024
HUMAN_AUTHOR = "human"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- config / helpers


def board_host() -> str:
    return (os.environ.get("AGENT_BOARD_HOST") or DEFAULT_HOST).strip() or DEFAULT_HOST


def board_port() -> int:
    raw = (os.environ.get("AGENT_BOARD_PORT") or "").strip()
    if raw:
        try:
            value = int(raw)
            if 1 <= value <= 65535:
                return value
        except ValueError:
            pass
    return DEFAULT_PORT


def board_url(host: str | None = None, port: int | None = None) -> str:
    host = host or board_host()
    port = port or board_port()
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def web_disabled() -> bool:
    return (os.environ.get("AGENT_BOARD_WEB") or "").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
        "disabled",
    )


def load_server():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import server  # noqa: PLC0415

    return server


def _first(qs: dict, name: str, default: str | None = None) -> str | None:
    values = qs.get(name)
    if not values:
        return default
    return values[0]


def _qs_int(qs: dict, name: str) -> int | None:
    raw = _first(qs, name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} must be an integer")


def _qs_bool(qs: dict, name: str) -> bool:
    raw = _first(qs, name)
    if raw is None:
        return False
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _json_meta(board, port: int) -> dict:
    return {
        "version": board.VERSION,
        "root": str(HERE),
        "python": sys.executable,
        "server": str(HERE / "server.py"),
        "install": str(HERE / "install.py"),
        "client": str(HERE / "client" / "board.py"),
        "webui": str(HERE / "webui.py"),
        "board_url": board_url(port=port),
    }


# --------------------------------------------------------------------------- request handler


class BoardHandler(BaseHTTPRequestHandler):
    server_version = "agent-board-web/1.1"
    protocol_version = "HTTP/1.0"

    @property
    def board(self):
        return self.server.board  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep successful polling out of stderr/log
        pass

    # -- responses ----------------------------------------------------------

    def _send_bytes(self, status: int, body: bytes, content_type: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status: int, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            int(status),
            body,
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _send_error_json(self, status: int, message: str):
        self._send_json(status, {"ok": False, "error": message})

    def _read_json(self) -> dict:
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            return {}
        try:
            length = int(length_raw)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid Content-Length") from None
        if length < 0 or length > MAX_BODY:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body is too large (64 KB max)")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "request body is not valid JSON") from None
        if not isinstance(data, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON body must be an object")
        return data

    def _check_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return
        host = self.headers.get("Host", "")
        if urlparse(origin).netloc.lower() != host.lower():
            raise ApiError(HTTPStatus.FORBIDDEN, "cross-origin requests are not allowed")

    def _serve_static(self, path: str):
        entry = STATIC_FILES.get(path)
        if entry is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
            return
        filename, content_type = entry
        target = WEB_DIR / filename
        try:
            body = target.read_bytes()
        except OSError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "web UI asset is missing; reinstall or check webui/")
            return
        headers = {
            "Cache-Control": "no-cache",
            "X-Frame-Options": "DENY",
        }
        if filename == "index.html":
            headers["Content-Security-Policy"] = CSP
        elif filename == "favicon.svg":
            headers["Cache-Control"] = "public, max-age=3600"
        self._send_bytes(HTTPStatus.OK, body, content_type, headers)

    # -- request lifecycle --------------------------------------------------

    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, HEAD, POST, DELETE")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle(self, method: str):
        try:
            parsed = urlparse(self.path)
            path = parsed.path or "/"
            if path.startswith("/api/"):
                self._handle_api(method, parsed)
            elif method == "GET":
                self._serve_static(path)
            else:
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
        except ApiError as exc:
            self._send_error_json(exc.status, str(exc))
        except Exception as exc:  # keep serving; log details for the operator
            if isinstance(exc, BrokenPipeError) or isinstance(exc, ConnectionResetError):
                return
            try:
                self.board.log("web ui error:\n" + traceback.format_exc())
            except Exception:
                pass
            try:
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error; see server.log")
            except Exception:
                pass

    # -- API dispatch -------------------------------------------------------

    def _tool(self, name: str, args: dict) -> dict:
        try:
            text, payload = getattr(self.board, name)(args)
        except self.board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        return {"ok": True, "text": text, "data": payload}

    def _delete_room(self, raw_room: str) -> dict:
        board = self.board
        try:
            room = board._normalise_room(raw_room)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        def work(con):
            row = con.execute("SELECT id FROM rooms WHERE id = ?", (room,)).fetchone()
            if row is None:
                raise board.BoardError(f"room {room} does not exist")
            deleted = {
                "messages": con.execute(
                    "SELECT COUNT(*) FROM messages WHERE room = ?", (room,)
                ).fetchone()[0],
                "members": con.execute(
                    "SELECT COUNT(*) FROM members WHERE room = ?", (room,)
                ).fetchone()[0],
                "claims": con.execute(
                    "SELECT COUNT(*) FROM claims WHERE room = ?", (room,)
                ).fetchone()[0],
            }
            con.execute("DELETE FROM claims WHERE room = ?", (room,))
            con.execute("DELETE FROM members WHERE room = ?", (room,))
            con.execute("DELETE FROM messages WHERE room = ?", (room,))
            con.execute("DELETE FROM rooms WHERE id = ?", (room,))
            return {"room": room, "deleted": deleted}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    def _handle_api(self, method: str, parsed):
        path = parsed.path.rstrip("/") or "/"
        parts = [unquote(part) for part in path.split("/") if part]
        qs = parse_qs(parsed.query, keep_blank_values=True)

        if method in ("POST", "DELETE"):
            self._check_origin()

        if parts == ["api", "health"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            port = self.server.server_address[1]
            board = self.board
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "name": "agent-board",
                    "version": board.VERSION,
                    "url": board_url(port=port),
                    "db": str(board.DB_PATH),
                    "meta": _json_meta(board, port),
                },
            )
            return

        if parts == ["api", "state"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            self._send_json(HTTPStatus.OK, self._build_state(qs))
            return

        if parts == ["api", "rooms"]:
            if method == "GET":
                self._send_json(HTTPStatus.OK, {"ok": True, "rooms": self._build_state({})["rooms"]})
                return
            if method == "POST":
                body = self._read_json()
                author = body.get("author") or HUMAN_AUTHOR
                self._send_json(
                    HTTPStatus.CREATED,
                    self._tool(
                        "board_join",
                        {
                            "room": body.get("room"),
                            "author": author,
                            "purpose": body.get("purpose"),
                        },
                    ),
                )
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "rooms":
            if method == "DELETE":
                data = self._delete_room(parts[2])
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "text": (
                            f"room {data['room']} deleted "
                            f"({data['deleted']['messages']} messages removed)"
                        ),
                        "data": data,
                    },
                )
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) != 4 or parts[0] != "api" or parts[1] != "rooms":
            raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")

        room, action = parts[2], parts[3]

        if action == "messages":
            if method == "GET":
                args = {"room": room}
                for key in ("kind", "author", "to"):
                    value = _first(qs, key)
                    if value:
                        args[key] = value
                for key in ("since", "limit", "seq"):
                    value = _qs_int(qs, key)
                    if value is not None:
                        args[key] = value
                if _qs_bool(qs, "full"):
                    args["full"] = True
                self._send_json(HTTPStatus.OK, self._tool("board_read", args))
                return
            if method == "POST":
                body = self._read_json()
                args = {"room": room}
                for key in ("author", "kind", "body", "refs", "reply_to", "to"):
                    if key in body:
                        args[key] = body[key]
                self._send_json(HTTPStatus.CREATED, self._tool("board_post", args))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if method != "POST":
            if method == "GET" and action in ("roster", "asks"):
                args = {"room": room}
                if action == "asks":
                    to = _first(qs, "to")
                    if to:
                        args["to"] = to
                self._send_json(HTTPStatus.OK, self._tool(f"board_{action}", args))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        body = self._read_json()

        if action == "join":
            args = {"room": room, "author": body.get("author"), "purpose": body.get("purpose")}
            self._send_json(HTTPStatus.CREATED, self._tool("board_join", args))
            return

        if action == "inbox":
            args = {"room": room, "author": body.get("author")}
            for key in ("limit", "peek"):
                if key in body:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_inbox", args))
            return

        if action == "claim":
            args = {"room": room, "author": body.get("author"), "paths": body.get("paths")}
            for key in ("ttl_s", "reason"):
                if key in body:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_claim", args))
            return

        if action == "release":
            args = {"room": room, "author": body.get("author")}
            if "paths" in body:
                args["paths"] = body["paths"]
            self._send_json(HTTPStatus.OK, self._tool("board_release", args))
            return

        raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")

    # -- dashboard state ----------------------------------------------------

    def _build_state(self, qs: dict) -> dict:
        board = self.board
        limit = _qs_int(qs, "limit")
        if limit is None:
            limit = 300
        limit = max(1, min(limit, 1000))

        requested_raw = _first(qs, "room")
        requested = None
        if requested_raw:
            try:
                requested = board._normalise_room(requested_raw)
            except board.BoardError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        now = board._now_iso()

        def read(con):
            room_rows = con.execute(
                """
                SELECT r.id, r.created_at, r.purpose,
                       COUNT(m.seq) AS messages,
                       COALESCE(MAX(m.seq), 0) AS last_seq,
                       MAX(m.created_at) AS last_activity,
                       (SELECT COUNT(*) FROM members mb WHERE mb.room = r.id) AS members
                FROM rooms r
                LEFT JOIN messages m ON m.room = r.id
                GROUP BY r.id
                ORDER BY COALESCE(MAX(m.seq), 0) DESC, r.id ASC
                """
            ).fetchall()
            open_counts = {
                row["room"]: row["n"]
                for row in con.execute(
                    """
                    SELECT m.room AS room, COUNT(*) AS n
                    FROM messages m
                    WHERE m.kind = 'ask' AND NOT EXISTS (
                        SELECT 1 FROM messages a
                        WHERE a.room = m.room AND a.kind = 'answer' AND a.reply_to = m.seq
                    )
                    GROUP BY m.room
                    """
                )
            }
            claim_counts = {
                row["room"]: row["n"]
                for row in con.execute(
                    "SELECT room, COUNT(*) AS n FROM claims WHERE expires_at > ? GROUP BY room",
                    (now,),
                )
            }
            rooms = []
            for row in room_rows:
                item = dict(row)
                item["open_asks"] = open_counts.get(item["id"], 0)
                item["claims"] = claim_counts.get(item["id"], 0)
                rooms.append(item)

            selected = None
            if rooms:
                selected = requested if requested and any(item["id"] == requested for item in rooms) else rooms[0]["id"]

            if not selected:
                return rooms, None, None, [], 0, {}, []

            room_row = next(item for item in rooms if item["id"] == selected)
            message_rows = [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM messages WHERE room = ? ORDER BY seq DESC LIMIT ?",
                    (selected, limit),
                )
            ]
            message_rows.reverse()
            total_messages = con.execute(
                "SELECT COUNT(*) FROM messages WHERE room = ?", (selected,)
            ).fetchone()[0]
            kind_counts = {
                row["kind"]: row["n"]
                for row in con.execute(
                    "SELECT kind, COUNT(*) AS n FROM messages WHERE room = ? GROUP BY kind",
                    (selected,),
                )
            }
            claims = [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM claims WHERE room = ? AND expires_at > ? ORDER BY path",
                    (selected, now),
                )
            ]
            return rooms, selected, room_row, message_rows, total_messages, kind_counts, claims

        rooms, selected, room_row, message_rows, total_messages, kind_counts, claims = (
            board._read(read) or ([], None, None, [], 0, {}, [])
        )

        port = self.server.server_address[1]
        state = {
            "ok": True,
            "version": board.VERSION,
            "now": board._now_iso(),
            "url": board_url(port=port),
            "meta": _json_meta(board, port),
            "rooms": rooms,
            "room": None,
            "stats": {"messages": 0, "agents": 0, "open_asks": 0, "claims": 0, "shown_messages": 0},
        }

        if selected and room_row is not None:
            _, roster_payload = board.board_roster({"room": selected})
            _, asks_payload = board.board_asks({"room": selected})
            roster = roster_payload["roster"]
            asks = asks_payload["asks"]
            state["room"] = {
                "id": selected,
                "purpose": room_row["purpose"],
                "created_at": room_row["created_at"],
                "last_activity": room_row["last_activity"],
                "last_seq": room_row["last_seq"],
                "total_messages": total_messages,
                "messages": [board._message_payload(row) for row in message_rows],
                "kind_counts": kind_counts,
                "roster": roster,
                "claims": [board._claim_payload(row) for row in claims],
                "asks": asks,
            }
            state["stats"] = {
                "messages": total_messages,
                "agents": sum(1 for entry in roster if entry.get("author") != HUMAN_AUTHOR),
                "open_asks": len(asks),
                "claims": len(claims),
                "shown_messages": len(message_rows),
            }
        return state


# --------------------------------------------------------------------------- server


class BoardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, board):
        self.board = board
        super().__init__(address, BoardHandler)


def make_server(board, host: str | None = None, port: int | None = None) -> BoardHTTPServer:
    return BoardHTTPServer((host or board_host(), port or board_port()), board)


def start_background(server_module=None) -> BoardHTTPServer | None:
    """Start the web UI in a daemon thread. Never raises; logs failures."""
    if web_disabled():
        return None
    try:
        board = server_module or load_server()
    except Exception:
        return None
    try:
        httpd = make_server(board)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            board.log(
                f"web ui: port {board_port()} already in use; leaving existing server up"
            )
        else:
            board.log("web ui failed to start:\n" + traceback.format_exc())
        return None
    except Exception:
        board.log("web ui failed to start:\n" + traceback.format_exc())
        return None
    thread = threading.Thread(
        target=httpd.serve_forever,
        kwargs={"poll_interval": 0.5},
        name="agent-board-webui",
        daemon=True,
    )
    thread.start()
    port = httpd.server_address[1]
    board.log(f"web ui listening on {board_url(port=port)}")
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default=None, help=f"bind address (default {DEFAULT_HOST}, env AGENT_BOARD_HOST)")
    parser.add_argument("--port", type=int, default=None, help=f"port (default {DEFAULT_PORT}, env AGENT_BOARD_PORT)")
    args = parser.parse_args(argv)

    board = load_server()
    board.init_db()
    host = args.host or board_host()
    port = args.port or board_port()
    try:
        httpd = make_server(board, host, port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"agent-board: web ui is already running at {board_url(host, port)}")
            return 0
        print(f"agent-board: cannot start web ui on {host}:{port}: {exc}", file=sys.stderr)
        return 1

    bound_port = httpd.server_address[1]
    print(f"agent-board {board.VERSION}")
    print(f"web ui: {board_url(host, bound_port)}")
    print(f"db: {board.DB_PATH}")
    print("press Ctrl+C to stop")
    print()
    sys.stdout.flush()
    board.log(f"web ui foreground on {board_url(host, bound_port)} pid={os.getpid()}")
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nagent-board: web ui stopped")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
