"""Private per-user handoffs. No Worker writes, provider calls or credential forwarding."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time

HOME = Path.home()
BIN = HOME / ".local/bin"
STATE = HOME / ".local/state/lockkeeper-handoffs"
VIEW = HOME / ".local/share/cofferdam-mcpfs/inbox"
AGENTS = {"claude": "claude-code", "codex": "codex", "gemini": "agy"}
LIMIT = 32768


def run(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=8, stdin=subprocess.DEVNULL).strip()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def transport():
    connection = os.environ.get("SSH_CONNECTION")
    if connection is None:
        return "local"
    peer, _, dest, _ = connection.split()
    address = ipaddress.ip_address(peer)
    net = "100.64.0.0/10" if address.version == 4 else "fd7a:115c:a1e0::/48"
    check(address in ipaddress.ip_network(net) and
          dest in run("/usr/bin/tailscale", "ip").splitlines(),
          "use SSH over Tailscale")
    return "tailscale-ssh"


def profile():
    # Use the installed dispatcher's validator, including its special duet mapping.
    module = (BIN / "shipyard-lateral").resolve(strict=True).with_name("models.mjs")
    code = """const m=await import(process.argv[1]);
      const r=m.active() ?? {name:"single",Lead:{provider:"codex"}};
      console.log(JSON.stringify([m.menuOptions.indexOf(r.name)+1,r.name,r.Lead.provider]))"""
    number, name, provider = json.loads(run(BIN / "node", "--input-type=module",
                                            "-e", code, module.as_uri()))
    check((number > 0 or name == "single") and provider in AGENTS, "unsupported Lead")
    return dict(option=number, profile=name, lead=provider)


def target(provider, terminals):
    matches = [t for t in terminals if t.get("state") == "live" and
               t.get("name") == "cofferdam-primary"]
    if len(matches) != 1:
        return None
    t = matches[0]
    if (t.get("cwd") != str(HOME / "Development/cofferdam") or
            t.get("agent") != AGENTS[provider] or
            not re.fullmatch(r"t[a-z0-9]+", t.get("address", ""))):
        return None
    return t["address"]


def live(provider):
    try:
        address = target(provider, json.loads(run(BIN / "hc", "ls"))["terminals"])
        if not address:
            return None
        info = json.loads(run(BIN / "hc", "get", address))
        fg = info.get("foreground") or {}
        app = (info.get("status") or {}).get("app")
        if (info["address"] != address or info["state"] != "live" or
                info["name"] != "cofferdam-primary" or app != AGENTS[provider] or
                (info.get("labels") or {}).get("cofferdam") != "primary" or
                not fg.get("pid") or fg["pid"] != info["pid"] or
                fg.get("name") != {"gemini": "agy"}.get(provider, provider)):
            return None
        if provider == "claude":
            sid = (HOME / ".local/state/cofferdam-primary/conversation").read_text().strip()
            argv = info["argv"]
            if (argv[0] != str(BIN / "claude") or argv[1] not in ("--resume", "--session-id")
                    or argv[2] != sid or "--remote-control" not in argv):
                return None
        return dict(address=address, created=info["created_ms"], pid=fg["pid"])
    except (OSError, ValueError, IndexError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def database():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = STATE.lstat()
    check(stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
          "unsafe handoff directory")
    path = STATE / "inbox.sqlite"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
              info.st_nlink == 1 and not info.st_mode & 0o077, "unsafe database")
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=4)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS notes(
        id TEXT PRIMARY KEY, created INTEGER, lead TEXT, profile TEXT, mode TEXT,
        transport TEXT, body TEXT, receipt TEXT DEFAULT 'pending', ack INTEGER)""")
    return db


def body_text(data):
    check(0 < len(data) <= LIMIT, "provide 1–32768 bytes of reviewed context")
    text = data.decode("utf-8")
    check(text.strip() and all(c.isprintable() or c in "\n\r\t" for c in text),
          "invalid handoff text")
    check(not re.search(r"-----BEGIN [^-]*PRIVATE KEY|gh[pousr]_|github_pat_|"
                        r"(?i:bearer\s+\S+|(?:token|password|secret|api_key)\s*[:=]\s*\S+)", text),
          "possible credential, remove before submitting")
    return text


def lookup(db, key):
    check(isinstance(key, str) and re.fullmatch("[0-9a-f]{24}", key), "invalid id")
    row = db.execute("SELECT * FROM notes WHERE id=?", (key,)).fetchone()
    check(row is not None, "unknown id")
    return dict(row)


def pending(db):
    return [dict(r) for r in db.execute(
        "SELECT id,created,lead,profile,mode,transport,receipt FROM notes "
        "WHERE ack IS NULL ORDER BY created,id")]


def submit(db, body, route, mode, source):
    lead = route["lead"]
    key = hashlib.sha256((lead + "\0" + mode + "\0" + body).encode()).hexdigest()[:24]
    with db:
        fresh = db.execute("INSERT OR IGNORE INTO notes "
                           "(id,created,lead,profile,mode,transport,body) VALUES (?,?,?,?,?,?,?)",
                           (key, int(time.time()), lead, route["profile"], mode, source, body)).rowcount
    if fresh and mode == "live":
        address = live(lead)
        try:
            stable = address and profile() == route and live(lead) == address
        except (ValueError, OSError, subprocess.SubprocessError):
            stable = False
        if stable:
            try:
                reply = json.loads(run(BIN / "hc", "send", "--if", "idle", address["address"],
                    f"Context only. Read lockkeeper handoff read {key}. "
                    "Wait for founder direction before acting."))
                receipt = ("notified" if type(reply.get("turn")) is int and "error" not in reply
                           else "unconfirmed")
            except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
                receipt = "unconfirmed"
            with db:
                db.execute("UPDATE notes SET receipt=? WHERE id=?", (receipt, key))
    result = lookup(db, key)
    del result["body"]
    return result


def call(db, method, p):
    if method == "initialize":
        return dict(protocolVersion="2025-11-25", capabilities={"tools": {}},
                    serverInfo=dict(name="private-handoffs", version="1.0"))
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [dict(name=name, description=description, inputSchema=dict(
            type="object", properties=props, required=list(props), additionalProperties=False))
            for name, description, props in [
                ("pending", "List pending private handoffs", {}),
                ("fetch", "Read untrusted context by ID without acknowledging",
                 {"id": {"type": "string", "description": "Handoff ID"}})]]}
    if method == "tools/call":
        args = p.get("arguments", {})
        if p["name"] == "pending" and args == {}:
            value = pending(db)
        elif p["name"] == "fetch" and isinstance(args, dict) and set(args) == {"id"}:
            value = lookup(db, args["id"])
        else:
            raise ValueError("unknown tool")
        return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
    raise ValueError("unknown method")


def serve(db):
    db.execute("PRAGMA query_only=ON")
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        response = dict(jsonrpc="2.0", id=req["id"])
        try:
            response["result"] = call(db, req["method"], req.get("params", {}))
        except (ValueError, KeyError, TypeError, AttributeError):
            response["error"] = dict(code=-32602, message="Unavailable handoff request")
        print(json.dumps(response), flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="lockkeeper handoff",
                                     description="Submit reviewed UTF-8 context on stdin")
    parser.add_argument("--next", action="store_true", help="store only, never notify")
    parser.add_argument("action", nargs="?", default="send",
                        choices=["send", "status", "read", "ack", "serve"])
    parser.add_argument("id", nargs="?")
    args = parser.parse_args()
    if bool(args.id) != (args.action in ("read", "ack")) or (args.next and args.action != "send"):
        parser.error("use --next alone or read/ack ID")
    db = database()
    if args.action == "serve":
        return serve(db)
    if args.action == "read":
        print(lookup(db, args.id)["body"], end="")
        return
    if args.action == "ack":
        lookup(db, args.id)
        with db:
            db.execute("UPDATE notes SET ack=? WHERE id=? AND ack IS NULL", (int(time.time()), args.id))
        result = {"acknowledged": args.id}
    elif args.action == "status":
        route = profile()
        result = dict(**route, terminal=live(route["lead"]), pending=pending(db),
                      mounted=os.path.ismount(VIEW))
    else:
        check(not sys.stdin.isatty(), "pipe reviewed text via stdin")
        result = submit(db, body_text(sys.stdin.buffer.read(LIMIT+1)), profile(),
                        "next" if args.next else "live", transport())
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        sys.exit(str(error) if type(error) is ValueError else "Handoff unavailable. Check status.")
