import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import handoff as h


READY = dict(address="t1", state="done", turn=3, kind=None, paused=False, remote="unknown")
ROUTE = dict(lead="claude", profile="claude-gemini-codex")


@patch.object(h, "profile", new=lambda: ROUTE)
class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = patch.object(h, "STATE", Path(tmp.name) / "private")
        state.start()
        self.addCleanup(state.stop)
        self.db = h.database()
        self.addCleanup(self.db.close)
        self.route = dict(lead="claude", profile="claude-gemini-codex")

    def submit(self, mode="next"):
        return h.submit(self.db, "test $(touch x)\n", self.route, mode, "local")

    def test_next_silent_durable_idempotent(self):
        with patch.object(h, "live", side_effect=AssertionError):
            result = self.submit()
            self.assertEqual(result, self.submit())
        self.assertNotIn("body", result)
        db = h.database()
        self.addCleanup(db.close)
        self.assertEqual(len(h.pending(db)), 1)
        self.assertEqual(h.lookup(db, result["id"])["body"], "test $(touch x)\n")
        self.assertEqual((h.STATE / "inbox.sqlite").stat().st_mode & 0o077, 0)

    def test_read_only(self):
        key = self.submit()["id"]
        def call(name, **args):
            return h.call(self.db, "tools/call", dict(name=name, arguments=args))
        self.assertIn(key, str(call("pending")))
        self.assertIn("touch", str(call("fetch", id=key)))
        for name, value in [("ack", key), ("fetch", "../"), ("write", key)]:
            with self.assertRaises(ValueError):
                call(name, id=value)
        self.assertEqual(len(h.pending(self.db)), 1)

    def test_only_reference_sent(self):
        with patch.object(h, "live", return_value=READY), \
                patch.object(h, "profile", return_value=self.route), \
                patch.object(h.subprocess, "run", return_value=h.subprocess.CompletedProcess(
                    [], 0, '{"turn":1}')) as send:
            note = self.submit("live")
            self.submit("live")
            self.assertEqual(note["receipt"], "notified")
            send.assert_called_once()
            self.assertIn(note["id"], str(send.call_args))
            self.assertNotIn("touch", str(send.call_args))

    def test_no_guess_on_change(self):
        with patch.object(h, "live", side_effect=[READY, None]), \
                patch.object(h, "profile", return_value=self.route), \
                patch.object(h, "run", side_effect=AssertionError):
            self.assertEqual(self.submit("live")["receipt"], "pending")

    def test_no_wrong_provider(self):
        t = dict(state="live", name="cofferdam-primary", address="t9",
                 cwd=str(h.HOME / "Development/cofferdam"), agent="claude-code")
        self.assertIsNone(h.target("codex", [t]))
        self.assertIsNone(h.target("claude", [t, t]))
        self.assertEqual(h.target("claude", [t]), "t9")
        for role, agent in [("codex", "codex"), ("gemini", "agy")]:
            self.assertEqual(h.target(role, [dict(t, agent=agent, name=h.primary(role))]), "t9")

    def test_transport_and_input(self):
        for data in [b"", b"\x00", b"x"*32769, b"password=example", b"\x1b"]:
            with self.assertRaises(ValueError):
                h.body_text(data)
        with patch.dict(os.environ, SSH_CONNECTION="100.64.0.1 1 100.64.0.2 22"), \
                patch.object(h, "run", return_value="100.64.0.2"):
            self.assertEqual(h.transport(), "tailscale-ssh")
            os.environ["SSH_CONNECTION"] = "100.64.0.1 1 192.0.2.1 22"
            with self.assertRaises(ValueError):
                h.transport()

    def test_profile_changed(self):
        with patch.object(h, "live", return_value=READY), \
                patch.object(h, "profile", side_effect=[ROUTE,dict(lead="codex", profile="opus-fable")]), \
                patch.object(h, "run", side_effect=AssertionError):
            self.assertEqual(self.submit("live")["receipt"], "pending")

    def test_provider_unavailable(self):
        with patch.object(h, "live", return_value=None):
            self.assertEqual(self.submit("live")["receipt"], "pending")

    def test_unsafe_database(self):
        (h.STATE / "inbox.sqlite").chmod(0o644)
        with self.assertRaises(ValueError):
            h.database()

    def test_read_only_rpc(self):
        import io
        import json
        self.submit()
        data = json.dumps(dict(id=1, method="tools/call", params=dict(name="pending")))
        with patch("sys.stdin", io.StringIO(data)), patch("sys.stdout", io.StringIO()) as out:
            h.serve(self.db)
            self.assertIn("pending", out.getvalue())
        with self.assertRaises(h.sqlite3.OperationalError):
            self.db.execute("DELETE FROM notes")

    def test_replay_safe_states(self):
        for state in ["working", "blocked", "unknown", "waitingOnApproval"]:
            with patch.object(h, "live", return_value=dict(READY, state=state)), \
                    patch.object(h, "notify", side_effect=AssertionError):
                self.submit("live")
                h.replay(self.db)
        for props in [dict(paused=True), dict(remote="disconnected"),
                      dict(remote="login-required"), dict(kind="permission")]:
            with patch.object(h, "live", return_value=dict(READY, **props)):
                self.assertIsNone(h.replay(self.db))
        with patch.object(h, "live", return_value=dict(READY, state="idle")), \
                patch.object(h, "notify", return_value="notified") as send:
            self.assertEqual(h.replay(self.db), "notified")
            self.assertIsNone(h.replay(self.db))
            send.assert_called_once()

    def test_crash_no_duplicate(self):
        with patch.object(h, "live", return_value=READY), \
                patch.object(h, "notify", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.submit("live")
            self.assertIsNone(h.replay(self.db))
            self.assertEqual(h.pending(self.db)[0]["receipt"], "unconfirmed")

    def test_next_ack_and_wrong_profile_never_replay(self):
        self.submit("next")
        with patch.object(h, "live", return_value=None):
            key = self.submit("live")["id"]
        with patch.object(h, "live", side_effect=AssertionError):
            with patch.object(h, "profile", return_value=dict(ROUTE, profile="other")):
                h.replay(self.db)
            self.db.execute("UPDATE notes SET ack=1 WHERE id=?", (key,))
            h.replay(self.db)

    def test_raced_ack(self):
        with patch.object(h, "live", return_value=None):
            self.submit("live")
        def race(_):
            self.db.execute("UPDATE notes SET ack=1")
            return READY
        with patch.object(h, "live", side_effect=race), patch.object(h, "notify", side_effect=AssertionError):
            h.replay(self.db)

    def test_cli_guard_and_refusal(self):
        import subprocess
        denied = '{"error":{"kind":"status_mismatch","hint":"nothing was typed"}}'
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 1, "", denied)) as send:
            for state in ["idle", "done"]:
                self.assertEqual(h.notify(dict(READY, state=state), "a"*24), "pending")
                argv = send.call_args.args[0]
                self.assertEqual("--if" in argv, state == "idle")
                self.assertNotIn("--force", argv)
            send.side_effect = subprocess.TimeoutExpired([], 1)
            self.assertEqual(h.notify(READY, "a"*24), "unconfirmed")

    def test_indicators(self):
        self.assertEqual(h.remote_indicator("Remote Control disconnected"), "disconnected")
        self.assertEqual(h.remote_indicator("Remote Control connected"), "indicator-visible")
        self.assertEqual(h.remote_indicator("Claude"), "unknown")
        self.assertEqual(h.remote_indicator("Please run /login"), "login-required")

    def test_verified_providers(self):
        import json
        sid = "d0cccb5b-2f40-43f6-9286-5112b297b1db"
        (h.STATE / "conversation").write_text(sid)
        for provider, app, process, args in [
            ("claude", "claude-code", "claude", ["--resume", sid, "--remote-control"]),
            ("gemini", "antigravity", "agy", ["--conversation", sid, "--remote-control"]),
            ("codex", "codex", "codex", ["resume", sid])
        ]:
            t = dict(agent=app, address="t4", cwd=str(h.ROOT), state="live",
                     name=h.primary(provider), reported=True, turn=3, pid=27, created_ms=10,
                     labels=dict(cofferdam="primary"), foreground=dict(pid=27, name=process),
                     status=dict(app=app, state="done"), argv=[str(h.BIN/process), *args])
            def get(_, op, *unused):
                return {"ls": json.dumps(dict(terminals=[t])), "get": json.dumps(t), "read": ""}[op]
            with patch.object(h, "owner", return_value=h.STATE), patch.object(h, "run", side_effect=get):
                self.assertTrue(h.available(h.live(provider)))
                t["argv"][2] = "other"
                self.assertIsNone(h.live(provider))
