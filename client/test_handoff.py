import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import handoff as h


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
        with patch.object(h, "live", return_value={"address": "t1"}), \
                patch.object(h, "profile", return_value=self.route), \
                patch.object(h, "run", return_value='{"turn":1}') as send:
            note = self.submit("live")
            self.submit("live")
            self.assertEqual(note["receipt"], "notified")
            send.assert_called_once()
            self.assertIn(note["id"], str(send.call_args))
            self.assertNotIn("touch", str(send.call_args))

    def test_no_guess_on_change(self):
        with patch.object(h, "live", side_effect=[{"address":"t1"}, None]), \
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
            self.assertEqual(h.target(role, [dict(t, agent=agent)]), "t9")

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
        with patch.object(h, "live", return_value={"address":"t1"}), \
                patch.object(h, "profile", return_value=dict(lead="codex")), \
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
