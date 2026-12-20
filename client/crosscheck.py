#!/usr/bin/env python3
"""Cross-check harness: the agent-board CLI client vs server.py over stdio MCP.

NOT the conformance suite - it is not collected by it and is meant to be run by
hand. It needs the server (server.py) and writes only to an isolated, throwaway
database under the system temp dir; the real ~/.agent-board/board.db
is never opened for writing.

    python client/crosscheck.py                       # uses ../server.py
    python client/crosscheck.py --server /path/server.py --keep

It prints PASS/FAIL per behaviour, then a PATCH 1-4 section for the server fixes
it knows about (ask limit/count, clock date, author rule, legacy refs/newlines),
and exits 0 only when every check passes.
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CLIENT = os.path.join(HERE, "board.py")
DEFAULT_SERVER = os.path.join(os.path.dirname(HERE), "server.py")
REAL = os.path.expanduser("~/.agent-board/board.db")
PY = sys.executable

FAILS = []
SERVERS = []
PATCH = {}


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (("  -- " + str(detail)) if detail else ""))
    if not ok:
        FAILS.append(name)
    return ok


def head(title):
    print("\n=== " + title)


def env_for(tmp):
    env = os.environ.copy()
    env["AGENT_BOARD_DB"] = os.path.join(tmp, "board.db")
    env["AGENT_BOARD_HOME"] = tmp
    env["AGENT_BOARD_SESSION"] = "crosscheck"
    return env


def cli(env, *args):
    p = subprocess.run(
        [PY, CLIENT, *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env,
    )
    return p.returncode, p.stdout, p.stderr


def dbq(env, sql, params=()):
    con = sqlite3.connect(env["AGENT_BOARD_DB"])
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def insert_row(env, room, author, kind, body, refs, created_at):
    con = sqlite3.connect(env["AGENT_BOARD_DB"])
    try:
        con.execute(
            "insert or ignore into rooms(id, created_at, purpose) values (?, ?, 'probe')",
            (room, created_at),
        )
        cur = con.execute(
            "insert into messages(room, author, kind, body, refs, reply_to, created_at) "
            "values (?, ?, ?, ?, ?, NULL, ?)",
            (room, author, kind, body, refs, created_at),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


class Server:
    def __init__(self, path, env):
        self.session = env.get("AGENT_BOARD_SESSION") or None
        self.p = subprocess.Popen(
            [PY, path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1, env=env,
        )
        SERVERS.append(self)
        self.next_id = 0
        self.info = self.rpc("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "crosscheck", "version": "1"},
        })
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, msg):
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def read(self):
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("server closed stdout")
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue

    def rpc(self, method, params=None):
        self.next_id += 1
        mid = self.next_id
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        while True:
            reply = self.read()
            if reply.get("id") == mid:
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply["result"]

    def call(self, name, **args):
        if self.session and "author" in args and "session" not in args:
            args["session"] = self.session
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        text = result["content"][0]["text"] if result.get("content") else ""
        return text, bool(result.get("isError"))

    def close(self):
        try:
            self.p.stdin.close()
        except Exception:
            pass
        try:
            self.p.terminate()
            self.p.wait(timeout=5)
        except Exception:
            try:
                self.p.kill()
            except Exception:
                pass


def seq_of(text):
    match = re.search(r"posted \[(\d+)\]", text)
    return int(match.group(1)) if match else None


def main(argv):
    parser = argparse.ArgumentParser(
        prog="crosscheck.py",
        description="Cross-check the agent-board CLI against server.py on an isolated DB.",
    )
    parser.add_argument("--server", default=DEFAULT_SERVER, help="path to server.py")
    parser.add_argument("--client", default=DEFAULT_CLIENT, help="path to board.py")
    parser.add_argument("--keep", action="store_true", help="keep the temp DB and print its path")
    args = parser.parse_args(argv)

    global CLIENT
    CLIENT = args.client
    for path, label in ((args.server, "server"), (args.client, "client"),):
        if not os.path.exists(path):
            print("crosscheck: %s not found: %s" % (label, path), file=sys.stderr)
            return 2

    real_before = os.stat(REAL).st_mtime_ns if os.path.exists(REAL) else None
    tmp = tempfile.mkdtemp(prefix="ab-crosscheck-")
    env = env_for(tmp)
    print("server: %s" % args.server)
    print("client: %s" % args.client)
    print("temp db: %s" % env["AGENT_BOARD_DB"])

    try:
        head("1. server on an isolated DB")
        srv = Server(args.server, env)
        print("initialize:", json.dumps(srv.info.get("serverInfo")), "| protocol", srv.info.get("protocolVersion"))
        log_path = os.path.join(tmp, "server.log")
        log_text = open(log_path, encoding="utf-8", errors="replace").read() if os.path.exists(log_path) else ""
        print("server.log:", log_text.strip().splitlines()[-1] if log_text.strip() else "(empty)")
        check("server created the temp db", os.path.exists(env["AGENT_BOARD_DB"]))
        check("AGENT_BOARD_DB honoured (server log points at it)",
              env["AGENT_BOARD_DB"].replace("\\", "/") in log_text.replace("\\", "/"))
        check("startup did not touch the real board.db",
              real_before == (os.stat(REAL).st_mtime_ns if os.path.exists(REAL) else None))

        head("2. client post -> MCP read")
        rc, out, err = cli(env, "post", "xroom", "--as", "codex", "--kind", "note",
                           "--body", "client to mcp: projection returns 51 rows")
        print("client:", out.strip(), "| rc", rc, "| stderr:", err.strip())
        cseq = seq_of(out)
        text, is_err = srv.call("board_read", room="xroom", since=0)
        print("mcp board_read:\n" + text)
        check("MCP sees the client's row", "projection returns 51 rows" in text and not is_err)

        head("2b. MCP post -> client read")
        text, is_err = srv.call("board_post", room="xroom", author="planner", kind="note",
                                body="mcp to client: staging reproduces")
        print("mcp board_post:", text, "| isError", is_err)
        mseq = seq_of(text)
        rc, out, err = cli(env, "read", "xroom", "--since", str(cseq))
        print("client read:\n" + out.strip())
        check("client sees the server's row", "staging reproduces" in out)
        check("server handed back a seq", mseq is not None)

        head("3. created_at parity")
        rows = dbq(env, "select seq, author, created_at from messages where seq in (?, ?) order by seq", (cseq, mseq))
        for row in rows:
            print("  seq %s %-8s %s" % (row["seq"], row["author"], row["created_at"]))
        pattern = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        check("both stamps are ISO-8601 UTC with Z",
              all(pattern.match(row["created_at"]) for row in rows),
              [row["created_at"] for row in rows])

        head("4. table/column compatibility (server-created db)")
        cols = dbq(env, "pragma table_info(messages)")
        print("  columns:", [(c["name"], c["type"], "NOT NULL" if c["notnull"] else "null") for c in cols])
        print("  foreign keys:", [tuple(r) for r in dbq(env, "pragma foreign_key_list(messages)")])
        print("  indexes:", [r["name"] for r in dbq(env, "pragma index_list(messages)")])
        print("  journal:", dbq(env, "pragma journal_mode")[0][0])
        core_columns = ["seq", "room", "author", "kind", "body", "refs", "reply_to", "created_at", "to_author"]
        column_names = [c["name"] for c in cols]
        check("columns match the spec, in order (1.1 appends to_author, 1.2 appends edited_at, then pinned_at)",
              column_names[: len(core_columns)] == core_columns
              and set(column_names[len(core_columns):]) <= {"edited_at", "pinned_at"})
        check("room FK present", any(True for _ in dbq(env, "pragma foreign_key_list(messages)")))
        check("index messages_room_seq present",
              any(r["name"] == "messages_room_seq" for r in dbq(env, "pragma index_list(messages)")))

        head("5. author round-trip: planner from both paths")
        rc, out, _ = cli(env, "post", "xroom", "--as", "planner", "--kind", "status",
                         "--body", "client status one")
        print("client post:", out.strip())
        rc, roster, err = cli(env, "roster", "xroom")
        print("client roster:\n" + roster.strip())
        planner_lines = [l for l in roster.splitlines() if l.split() and l.split()[0] == "planner"]
        check("client roster: exactly one planner entry", len(planner_lines) == 1, planner_lines)
        text, _ = srv.call("board_roster", room="xroom")
        print("mcp board_roster:\n" + text)
        check("MCP roster: exactly one planner entry", text.count("planner") == 1, text.count("planner"))

        head("6. reply_to / asks, both directions")
        rc, out, err = cli(env, "post", "xroom", "--as", "planner", "--kind", "ask",
                           "--body", "codex: is the probe fixed?")
        aseq = seq_of(out)
        print("client ask:", out.strip())
        text, _ = srv.call("board_asks", room="xroom")
        print("mcp board_asks (open):\n" + text)
        check("MCP lists the client's ask", ("[%d]" % aseq) in text)
        text, is_err = srv.call("board_post", room="xroom", author="codex", kind="answer",
                                body="yes, fixed", reply_to=aseq)
        print("mcp answer:", text)
        text, _ = srv.call("board_asks", room="xroom")
        print("mcp board_asks (after answer):", text.strip())
        rc, asks_out, asks_err = cli(env, "asks", "xroom")
        print("client asks (after answer):", asks_out.strip() or "(no message lines)", "|", asks_err.strip())
        check("MCP ask cleared by the answer", "no open questions" in text)
        check("client asks agrees (0 unanswered)",
              "0 unanswered ask(s)" in asks_err and asks_out.strip() == "")

        text, _ = srv.call("board_post", room="xroom", author="planner", kind="ask",
                           body="mcp: any regression?")
        mseq2 = seq_of(text)
        print("mcp ask:", text)
        rc, asks_out, asks_err = cli(env, "asks", "xroom")
        print("client asks (open):\n" + asks_out.strip())
        check("client lists the MCP ask", ("[%d]" % mseq2) in asks_out)
        rc, out, err = cli(env, "post", "xroom", "--as", "codex", "--kind", "answer",
                           "--body", "none", "--reply-to", str(mseq2))
        print("client answer:", out.strip())
        text, _ = srv.call("board_asks", room="xroom")
        print("mcp board_asks (after client answer):", text.strip())
        check("MCP ask cleared by the client's answer", "no open questions" in text)

        head("7. refs parity")
        rc, out, _ = cli(env, "post", "xroom", "--as", "codex", "--kind", "artifact",
                         "--body", "draft patch", "--ref", "file:src/query.py",
                         "--ref", "artifact:reports/p.md")
        rseq = seq_of(out)
        print("client post:", out.strip(), "| db refs:", dbq(env, "select refs from messages where seq=?", (rseq,))[0]["refs"])
        text, _ = srv.call("board_read", room="xroom", seq=rseq, full=True)
        print("mcp board_read:", text)
        check("server renders the client's refs", "refs: file:src/query.py artifact:reports/p.md" in text, text)
        text, _ = srv.call("board_post", room="xroom", author="planner", kind="artifact",
                           body="mcp artifact", refs=[{"kind": "file", "id": "tests/t.py"}])
        mseq3 = seq_of(text)
        print("mcp board_post:", text)
        rc, out, err = cli(env, "read", "xroom", "--full", str(mseq3))
        print("client read:", out.strip())
        check("client renders the server's refs", "refs=file:tests/t.py" in out, out.strip())

        head("8. reply_to refusal (typo must not post)")
        rc, out, err = cli(env, "post", "xroom", "--as", "codex", "--kind", "note",
                           "--body", "typo", "--reply-to", "9999")
        print("rc:", rc, "| stdout:", repr(out), "| stderr:", err.strip())
        check("client refuses a typo'd reply_to", rc != 0 and "9999" in err, rc)
        check("nothing was written", dbq(env, "select count(*) from messages where body='typo'")[0][0] == 0)
        rc, out, err = cli(env, "post", "xroom", "--as", "codex", "--kind", "note",
                           "--body", "forced", "--reply-to", "9999", "--force-reply-to")
        print("forced rc:", rc, "| stdout:", out.strip(), "| stderr:", err.strip())
        check("--force-reply-to posts", rc == 0)
        text, is_err = srv.call("board_post", room="xroom", author="codex", kind="note",
                                body="mcp typo", reply_to=99999)
        print("mcp typo reply_to: isError", is_err, "|", text)
        check("server also refuses a typo'd reply_to", is_err)

        head("9. concurrent writes: 50 client + 50 MCP in one room")
        def client_post(i):
            return cli(env, "post", "race", "--as", "client-racer", "--kind", "note",
                       "--body", "client %02d" % i)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(client_post, i) for i in range(50)]
            mcp_errors = []
            for i in range(50):
                text, is_err = srv.call("board_post", room="race", author="mcp-racer",
                                        kind="note", body="mcp %02d" % i)
                if is_err:
                    mcp_errors.append(text)
            results = [f.result() for f in futures]

        client_errors = [err.strip() for rc, out, err in results if rc != 0]
        client_ok = sum(1 for rc, out, err in results if rc == 0 and out.startswith("posted ["))
        print("client posts ok:", client_ok, "| errors:", len(client_errors), client_errors[:2])
        print("mcp posts ok:", 50 - len(mcp_errors), "| errors:", mcp_errors[:2])
        counts = {r["author"]: r["n"] for r in dbq(env, "select author, count(*) as n from messages where room='race' group by author")}
        print("race rows by author:", counts)
        seqs = [r["seq"] for r in dbq(env, "select seq from messages where room='race' order by seq")]
        print("race seq:", seqs[0], "..", seqs[-1], "| rows", len(seqs), "| distinct", len(set(seqs)))
        check("50 client posts succeeded", client_ok == 50, client_errors[:2])
        check("50 MCP posts succeeded", not mcp_errors, mcp_errors[:2])
        check("100 rows, 50 per author", counts == {"client-racer": 50, "mcp-racer": 50})
        check("seq contiguous and unique", seqs == list(range(seqs[0], seqs[0] + len(seqs))))
        check("sqlite integrity_check ok", dbq(env, "pragma integrity_check")[0][0] == "ok")

        head("10. db created by the client, then opened by the server")
        tmp2 = tempfile.mkdtemp(prefix="ab-crosscheck-clientfirst-")
        env2 = env_for(tmp2)
        rc, out, err = cli(env2, "join", "beta", "--as", "codex", "--purpose", "client-first")
        print("client join:", out.strip(), "|", err.strip())
        rc, out, err = cli(env2, "post", "beta", "--as", "codex", "--kind", "note",
                           "--body", "written before the server existed")
        print("client post:", out.strip())
        cols2 = dbq(env2, "pragma table_info(messages)")
        print("client-created columns:", [(c["name"], "NOT NULL" if c["notnull"] else "null") for c in cols2])
        check("client-created schema carries NOT NULL and the FK",
              any(c["name"] == "room" and c["notnull"] for c in cols2)
              and any(True for _ in dbq(env2, "pragma foreign_key_list(messages)")))
        srv2 = Server(args.server, env2)
        text, is_err = srv2.call("board_read", room="beta", since=0)
        print("mcp board_read:", text.strip(), "| isError", is_err)
        check("server reads the client's message", "written before the server existed" in text and not is_err)
        text, is_err = srv2.call("board_post", room="beta", author="planner", kind="note",
                                 body="server wrote into the client schema")
        print("mcp board_post:", text, "| isError", is_err)
        rc, out, err = cli(env2, "read", "beta", "--since", "1")
        print("client read:\n" + out.strip())
        check("client reads the server's row in its own schema",
              "server wrote into the client schema" in out)
        srv2.close()

        # ---------------------------------------------------------------- patches
        head("11. server patch probes")

        print("\n-- PATCH 1: board_asks counts every open ask and lists them like the client")
        asks_room = "pa-asks"
        ask_seqs = []
        for i in range(55):
            text, is_err = srv.call("board_post", room=asks_room, author="planner",
                                    kind="ask", body="open question %02d" % i)
            if not is_err:
                ask_seqs.append(seq_of(text))
        text, _ = srv.call("board_asks", room=asks_room)
        listed = [l for l in text.splitlines() if l.startswith("[")]
        header = test_first_line(text)
        rc, cls_out, cls_err = cli(env, "asks", asks_room)
        client_listed = [l for l in cls_out.splitlines() if l.startswith("[")]
        m = re.search(r"(\d+) unanswered ask", cls_err)
        client_total = int(m.group(1)) if m else None
        total_match = re.search(r"of (\d+)\b", header) or re.search(r":\s*(\d+)", header)
        server_total = int(total_match.group(1)) if total_match else None
        print("  server header:", header, "| server listed", len(listed))
        print("  client header:", cls_err.strip(), "| client listed", len(client_listed))
        ok1a = server_total == 55 and client_total == 55
        ok1b = len(listed) == 55 and len(client_listed) == 55
        check("PATCH 1a: both report the true total (55)", ok1a,
              "server total %s / client total %s" % (server_total, client_total))
        check("PATCH 1b: both list all 55 (identical behaviour)", ok1b,
              "server %d / client %d" % (len(listed), len(client_listed)))
        PATCH[1] = ok1a and ok1b

        print("\n-- PATCH 2: clock shows MM-DD HH:MM for older messages")
        clock_seq = insert_row(env, "pa-clock", "codex", "note", "from another day", None,
                               "2026-12-01T09:11:00Z")
        expected = datetime(2026, 12, 1, 9, 11, tzinfo=timezone.utc).astimezone().strftime("%m-%d %H:%M")
        text, _ = srv.call("board_read", room="pa-clock", since=0)
        rc, out, err = cli(env, "read", "pa-clock")
        print("  expected stamp:", expected)
        print("  server:", text.strip().splitlines()[0] if text.strip() else "(none)")
        print("  client:", out.strip().splitlines()[0] if out.strip() else "(none)")
        ok2 = expected in text and expected in out
        check("both sides stamp the older message with its date", ok2)
        PATCH[2] = ok2

        print("\n-- PATCH 3: authors with whitespace / over 64 chars are refused")
        text, mcp_space = srv.call("board_post", room="pa-author", author="two words",
                                   kind="note", body="should not land")
        rc, out, err = cli(env, "post", "pa-author", "--as", "two words", "--kind", "note",
                           "--body", "should not land")
        print("  mcp 'two words': isError", mcp_space, "|", text.strip())
        print("  client 'two words': rc", rc, "|", err.strip())
        long_author = "x" * 100
        text2, mcp_long = srv.call("board_post", room="pa-author", author=long_author,
                                   kind="note", body="should not land")
        print("  mcp 100-char author: isError", mcp_long, "|", text2.strip())
        ok3 = mcp_space and mcp_long and rc != 0
        check("both sides refuse whitespace and >64-char authors", ok3,
              "mcp_space=%s mcp_long=%s client_rc=%s" % (mcp_space, mcp_long, rc))
        PATCH[3] = ok3

        print("\n-- PATCH 4a: refs stored as \"kind:id\" strings still render")
        legacy_seq = insert_row(env, "pa-refs", "codex", "artifact", "legacy refs",
                                json.dumps(["file:legacy.txt"]), "2026-12-05T12:00:00Z")
        text, _ = srv.call("board_read", room="pa-refs", seq=legacy_seq, full=True)
        rc, out, err = cli(env, "read", "pa-refs", "--full", str(legacy_seq))
        print("  server:", text.strip())
        print("  client:", out.strip())
        ok4a = "file:legacy.txt" in text and "refs=file:legacy.txt" in out
        check("both sides render legacy string refs", ok4a)

        print("\n-- PATCH 4b: newlines survive the compact list view")
        text, _ = srv.call("board_post", room="pa-lines", author="codex", kind="note",
                           body="first line\nsecond line")
        line_seq = seq_of(text)
        text, _ = srv.call("board_read", room="pa-lines", since=0)
        rc, out, err = cli(env, "read", "pa-lines")
        print("  server:\n" + text.strip())
        print("  client:\n" + out.strip())
        ok4b = "first line second line" not in text and "second line" in text and "second line" in out
        check("both sides keep the line break", ok4b, "collapsed" if "first line second line" in text else "")
        PATCH[4] = ok4a and ok4b
        check("PATCH 4 as a whole (refs + newlines)", PATCH[4], "4a=%s 4b=%s" % (ok4a, ok4b))

        head("summary")
        real_after = os.stat(REAL).st_mtime_ns if os.path.exists(REAL) else None
        print("real board.db unchanged:", real_before == real_after,
              "| mtime_ns", real_before, "->", real_after)
        for number in sorted(PATCH):
            print("PATCH %d: %s" % (number, "closed" if PATCH[number] else "OPEN"))
        print("failures:", FAILS or "none")
    except Exception:
        traceback.print_exc()
        print("failures:", FAILS or "none")
        return 2
    finally:
        for server in SERVERS:
            server.close()
        if args.keep:
            print("kept:", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    return 1 if FAILS else 0


def test_first_line(text):
    return text.strip().splitlines()[0] if text.strip() else "(none)"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
