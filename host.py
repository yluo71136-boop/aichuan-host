"""Aichuan Host — local, single-owner, synthetic chat demo. Python 3.10+."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import sqlite3
import uuid
import webbrowser
from contextlib import closing
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html"), "/screen.css": ("screen.css", "text/css"),
          "/screen.js": ("screen.js", "text/javascript")}
CMD = re.compile(r"^记住暗号[：:]\s*(.{1,80})$", re.S)


class Refuse(Exception):
    def __init__(self, code=400):
        self.code = code


def require(test, code=400):
    if not test:
        raise Refuse(code)


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", value)


def offline(previous, history, text):
    """Rules only. No model access, credentials, commands, tools or private context."""
    require(previous is None, 409)
    match = CMD.fullmatch(text)
    if match:
        return None, "记下了。这句暗号只留在当前会话里，重启后也可以问我。"
    if "暗号" in text:
        for asked, _ in reversed(history):
            found = CMD.fullmatch(asked)
            if found:
                return None, "这段对话的暗号是「" + found[1] + "」。"
        return None, "这段对话还没有暗号。试试输入「记住暗号：玫瑰星云」。"
    if "上一句" in text:
        return None, ("你上一句说「" + history[-1][0] + "」。") if history else "这是本会话第一句。"
    return None, "收到了，这是本会话第 %d 轮。可以问我「我的上一句是什么？」" % (len(history)+1)


@dataclass(frozen=True, repr=False)
class Turn:
    """Process-local extension input. The server reads prior pairs from SQLite."""
    thread: str
    request: str
    revision: int
    prior_ref: str | None
    history: tuple[tuple[str, str], ...]
    text: str


class Store:
    """Persist completed pairs transactionally. An unresolved attempt blocks its thread."""
    def __init__(self, directory, *, reply=offline, turn_handler=None):
        if turn_handler is not None and (reply is not offline or not callable(turn_handler)):
            raise ValueError("Choose a single handler")
        self.turn_handler = turn_handler
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("Use a separate data directory")
        self.path = directory / "host-demo.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Use a separate database")
        self.reply = reply
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS threads (
                  seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
                  revision INTEGER NOT NULL DEFAULT 0, native TEXT, pending TEXT);
                CREATE TABLE IF NOT EXISTS turns (
                  thread TEXT NOT NULL REFERENCES threads(id), revision INTEGER NOT NULL,
                  rid TEXT NOT NULL UNIQUE, question TEXT NOT NULL, answer TEXT NOT NULL,
                  PRIMARY KEY (thread, revision));
                CREATE TABLE IF NOT EXISTS focus (
                  slot INTEGER PRIMARY KEY CHECK(slot = 1), id TEXT NOT NULL REFERENCES threads(id));
            """)
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT id FROM focus").fetchone():
                self._new(db, str(uuid.uuid4()))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _new(db, tid):
        db.execute("INSERT INTO threads(id,title) VALUES (?,?)", (tid, "新会话"))
        db.execute("INSERT OR REPLACE INTO focus VALUES (1,?)", (tid,))

    @staticmethod
    def snapshot(db, tid=None):
        if tid is None:
            tid = db.execute("SELECT id FROM focus").fetchone()[0]
        row = db.execute("SELECT revision,pending FROM threads WHERE id=?", (tid,)).fetchone()
        require(row, 409)
        threads = [dict(id=i, title=t) for i,t in db.execute("SELECT id,title FROM threads ORDER BY seq DESC")]
        messages = []
        last_id = None
        for ask, answer, last_id in db.execute("SELECT question,answer,rid FROM turns WHERE thread=? ORDER BY revision", (tid,)):
            messages.extend([dict(role="user",content=ask),dict(role="assistant",content=answer)])
        return dict(thread=tid, threads=threads, revision=row[0], messages=messages,
                    last_id=last_id, pending=row[1] is not None)

    def handle(self, action, payload):
        require(type(payload) is dict)
        if action == "/send":
            return self._send(payload)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if action == "/new":
                require(set(payload)=={"id"} and valid_id(payload["id"]))
                if db.execute("SELECT 1 FROM threads WHERE id=?", (payload["id"],)).fetchone():
                    return self.snapshot(db)
                require(db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] < 100, 409)
                self._new(db,payload["id"])
            elif action == "/select":
                require(set(payload)=={"thread"} and valid_id(payload["thread"]))
                require(db.execute("SELECT 1 FROM threads WHERE id=?", (payload["thread"],)).fetchone(), 409)
                db.execute("UPDATE focus SET id=? WHERE slot=1",(payload["thread"],))
            else:
                require(action=="/state" and not payload)
            return self.snapshot(db)

    def _send(self, p):
        require(set(p)=={"id","thread","revision","text"})
        tid, rid, rev, text = (p[k] for k in ("thread","id","revision","text"))
        require(valid_id(tid) and valid_id(rid) and type(rev) is int and 0<=rev<500)
        require(type(text) is str and text.strip() and "\0" not in text and len(text.encode("utf-8"))<=2400)
        text=text.strip()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            require(db.execute("SELECT id FROM focus").fetchone()[0]==tid,409)
            existing=db.execute("SELECT thread,revision,question FROM turns WHERE rid=?",(rid,)).fetchone()
            if existing:
                require(existing==(tid,rev+1,text),409)
                return self.snapshot(db,tid)
            require(not db.execute("SELECT 1 FROM threads WHERE pending=?", (rid,)).fetchone(),409)
            claim=db.execute("UPDATE threads SET pending=? WHERE id=? AND revision=? AND pending IS NULL",
                             (rid,tid,rev))
            require(claim.rowcount==1,409)
            history=db.execute("SELECT question,answer FROM turns WHERE thread=? ORDER BY revision",(tid,)).fetchall()
            native=db.execute("SELECT native FROM threads WHERE id=?",(tid,)).fetchone()[0]
        # Keep the reservation when a response is interrupted. Never retry automatically.
        if self.turn_handler is None:
            native,answer=self.reply(native,history,text)
        else:
            native,answer=self.turn_handler(Turn(tid,rid,rev,native,tuple(history),text))
        require(native is None or (type(native) is str and native.isascii() and
                                   native.isprintable() and 1<=len(native)<=256), 503)
        require(type(answer) is str and answer.strip() and len(answer)<=8192 and "\0" not in answer,503)
        answer.encode("utf-8")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            title=" ".join(text.split())[:24]
            changed=db.execute("""UPDATE threads SET pending=NULL,revision=revision+1,native=?,
                title=CASE WHEN revision=0 THEN ? ELSE title END
                WHERE id=? AND pending=? AND revision=?""",(native,title,tid,rid,rev))
            require(changed.rowcount==1,409)
            db.execute("INSERT INTO turns VALUES(?,?,?,?,?)",(tid,rev+1,rid,text,answer))
            # A different tab may have changed the active chat while the turn ran.
            require_focus=db.execute("SELECT id FROM focus").fetchone()[0]==tid
            snapshot=self.snapshot(db,tid) if require_focus else None
        require(snapshot is not None,409)
        return snapshot


def unique_fields(pairs):
    obj=dict(pairs)
    require(len(obj)==len(pairs))
    return obj


class Handler(BaseHTTPRequestHandler):
    server_version="AichuanOffline"
    sys_version=""
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self,*args):
        pass

    def output(self, code, value, mime="application/json"):
        if not isinstance(value, bytes):
            value=json.dumps(value,ensure_ascii=False).encode("utf8")
        self.send_response(code)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(value)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(value)

    def do_GET(self):
        if self.headers.get_all("Host")!=[self.server.authority] or self.path not in ASSETS:
            return self.output(404,{})
        filename,mime=ASSETS[self.path]
        self.output(200,(ROOT/filename).read_bytes(),mime)

    def do_POST(self):
        try:
            require(self.path in ("/state","/select","/new","/send"),404)
            require(self.headers.get_all("Host")==[self.server.authority] and
                    self.headers.get_all("Origin")==["http://"+self.server.authority],403)
            key=self.headers.get_all("X-Host-Key",[])
            require(len(key)==1 and hmac.compare_digest(key[0].encode(), self.server.key.encode()),403)
            require(self.headers.get_content_type()=="application/json" and "Transfer-Encoding" not in self.headers)
            lengths=self.headers.get_all("Content-Length",[])
            require(len(lengths)==1 and re.fullmatch(r"[0-9]{1,5}",lengths[0]))
            n=int(lengths[0])
            require(0<n<=16384,413)
            data=self.rfile.read(n)
            require(len(data)==n)
            payload=json.loads(data.decode("utf8"),object_pairs_hook=unique_fields)
            state=self.server.store.handle(self.path,payload)
        except Refuse as err:
            return self.output(err.code,{})
        except (UnicodeError, ValueError, RecursionError):
            return self.output(400,{})
        except Exception:
            return self.output(503,{})
        self.output(200,state)


def serve(store):
    httpd=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    httpd.key=secrets.token_urlsafe(32)
    httpd.authority="127.0.0.1:"+str(httpd.server_port)
    httpd.store=store
    return httpd


if __name__=="__main__":
    args=argparse.ArgumentParser(description="Standalone offline chat demo")
    args.add_argument("--data",type=Path,default=Path.home()/".aichuan-host-demo")
    args.add_argument("--no-browser",action="store_true")
    config=args.parse_args()
    os.umask(0o077)
    with serve(Store(config.data)) as http:
        url="http://"+http.authority+"/#"+http.key
        print("Local offline demo only. Keep this temporary link private.",flush=True)
        print(url,flush=True)
        if not config.no_browser:
            webbrowser.open(url)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
