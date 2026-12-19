"""One SQLite ledger per trusted gateway. Caller validates repo, branch and peer."""
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing

TTL = 3600
PIN = 420  # longer than the gateway process lifetime


def scope(paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= 100:
        raise ValueError("Supply 1 to 100 paths")
    result = set()
    for path in paths:
        if not isinstance(path, str) or not path.isprintable() or len(path) > 512:
            raise ValueError("Invalid path")
        path = path.removesuffix("/")
        if any(p in ("", ".", "..", ".git") for p in path.split("/")) or set(path) & set("*?[]\\"):
            raise ValueError("Use literal repository-relative paths")
        result.add(path)
    if sum(map(len, result)) > 4096:
        raise ValueError("Scope too large")
    return sorted(result)


def covers(parent, path):
    return parent == path or path.startswith(parent + "/")


class Ledger:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS leases(
                repo TEXT, branch TEXT, task TEXT UNIQUE, paths TEXT, expires INTEGER,
                busy INTEGER DEFAULT 0, PRIMARY KEY(repo,branch))""")
            db.execute("""CREATE TABLE IF NOT EXISTS pushes(
                repo TEXT, branch TEXT, sha TEXT, base TEXT, task TEXT, pushed INTEGER,
                PRIMARY KEY(repo,branch,sha))""")
            now = int(time.time())
            db.execute("DELETE FROM leases WHERE max(expires,busy)<=?", (now,))
            yield db, now

    def request(self, req):
        repo, branch, op = req["repo"], req.get("branch"), req["action"]
        with self.transaction() as (db, now):
            if op == "activity":
                tasks = [dict(r, paths=json.loads(r["paths"])) for r in
                         db.execute("SELECT * FROM leases WHERE repo=?", (repo,))]
                events = [dict(r) for r in db.execute(
                    "SELECT rowid AS seq,* FROM pushes WHERE repo=? ORDER BY rowid DESC LIMIT 50", (repo,))]
                return dict(tasks=tasks, pushes=events, now=now)
            key = (repo, branch)
            if op == "reserve":
                paths = scope(req["paths"])
                for row in db.execute("SELECT * FROM leases WHERE repo=?", (repo,)):
                    if row["branch"] == branch or any(
                            covers(a, b) or covers(b, a) for a in paths for b in json.loads(row["paths"])):
                        raise ValueError("Reserved by " + row["branch"])
                task = secrets.token_hex(16)
                db.execute("INSERT INTO leases(repo,branch,task,paths,expires) VALUES(?,?,?,?,?)",
                           (*key, task, json.dumps(paths), now + TTL))
                return dict(task=task, expires=now + TTL)
            row = self.owned(db, req)
            if op == "release":
                if row["busy"] > now:
                    raise ValueError("Push in progress")
                db.execute("DELETE FROM leases WHERE task=?", (row["task"],))
                return dict(released=True)
            if op != "renew" or row["expires"] <= now:
                raise ValueError("Cannot renew")
            db.execute("UPDATE leases SET expires=? WHERE task=?", (now + TTL, row["task"]))
            return dict(expires=now + TTL)

    @staticmethod
    def owned(db, req):
        row = db.execute("SELECT * FROM leases WHERE repo=? AND branch=? AND task=?",
                         (req["repo"], req["branch"], req.get("task"))).fetchone()
        if not row:
            raise ValueError("Missing or expired reservation")
        return row

    @contextmanager
    def pushing(self, req, base, changed):
        with self.transaction() as (db, now):
            row = self.owned(db, req)
            if row["busy"] > now or row["expires"] <= now:
                raise ValueError("Busy or expired reservation")
            paths = json.loads(row["paths"])
            if not changed or any(not any(covers(p, f) for p in paths) for f in changed):
                raise ValueError("Empty diff or paths outside reservation")
            db.execute("UPDATE leases SET busy=? WHERE task=?", (now + PIN, row["task"]))
        # Never hold the database write lock across network I/O.
        success = False
        try:
            yield
            success = True
        finally:
            with self.transaction() as (db, now):
                if success:
                    db.execute("INSERT OR IGNORE INTO pushes VALUES(?,?,?,?,?,?)",
                               (row["repo"], row["branch"], req["sha"], base, row["task"], now))
                    db.execute("DELETE FROM pushes WHERE rowid <= (SELECT max(rowid)-2000 FROM pushes)")
                db.execute("UPDATE leases SET busy=0 WHERE task=?", (row["task"],))
