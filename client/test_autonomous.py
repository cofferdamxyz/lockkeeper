import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import handoff as h

ROUTE = dict(lead="claude", profile="claude-gemini-codex")
SPEC = dict(task="Count headings", repo="example", paths=["README.md"], access="read")
READY = dict(state="done", kind=None, remote="unknown", paused=False, pid=123)


class Autonomous(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "example/.git").mkdir(parents=True)
        (root / "example/README.md").touch()
        for mock in [patch.object(h, "STATE", root / "db"), patch.object(h, "ROOT", root / "workspace"),
                     patch.object(h, "profile", return_value=ROUTE),
                     patch.object(h, "live", return_value=READY),
                     patch.object(h, "notify", return_value="notified"),
                     patch.object(h.subprocess, "check_output", side_effect=self.command),
                     patch.object(os, "getppid", return_value=123)]:
            mock.start()
            self.addCleanup(mock.stop)
        self.db = h.database()
        self.addCleanup(self.db.close)
        self.dispatcher = ROUTE["profile"]
        self.floor = "routine"
        self.rev = "a"*40

    def command(self, argv, **kw):
        if "remote" in argv:
            return "https://github.com/cofferdamxyz/example.git"
        if "branch" in argv:
            return "main"
        if "status" in argv:
            return ""
        if "preview" in argv:
            self.assertEqual(kw["env"]["PATH"].split(":")[0], str(h.BIN))
            return json.dumps(dict(repo="example", scope="eligible for lease checks",
                                   profile=ROUTE["profile"], tier=self.floor, dispatcher=self.dispatcher))
        return self.rev

    def send(self, **changes):
        return h.submit(self.db, json.dumps(dict(SPEC, **changes)), ROUTE, "task", "local")["id"]

    def step(self, key, stage, detail=""):
        return h.transition(self.db, key, stage, detail)

    def test_callbacks_and_reconnect(self):
        key = self.send()
        self.assertEqual(self.step(key, "accepted")["task"], SPEC["task"])
        self.step(key, "started")
        self.step(key, "completed", "14 headings")
        self.assertEqual(self.send(), key)
        h.notify.assert_called_once()
        self.assertTrue(h.notify.call_args.kwargs["task"])
        self.assertNotIn(SPEC["task"], h.task_prompt(key))
        if sys.platform.startswith("linux"):
            with patch("sys.stdout", new_callable=io.StringIO) as out:
                h.watch(self.db, key, 1)
                self.assertEqual([json.loads(s)["stage"] for s in out.getvalue().splitlines()],
                                 ["accepted", "started", "completed"])

    def test_non_task_modes(self):
        for mode in ["next", "live"]:
            key = h.submit(self.db, "old notes", ROUTE, mode, "local")["id"]
            with self.assertRaises(ValueError):
                self.step(key, "accepted")
        h.notify.assert_called_once()
        self.assertFalse(h.notify.call_args.kwargs["task"])

    def test_unsafe_assignment(self):
        for change in [dict(paths=["../README.md"]), dict(paths=[]), dict(task="Resume E02"),
                       dict(access="deploy"), dict(repo="../example"), dict(extra=True)]:
            with self.assertRaises(ValueError):
                self.send(**change)
        for tier in ["security", "blocked"]:
            self.floor = tier
            with self.assertRaises(ValueError):
                self.send()
        with self.assertRaises(ValueError):
            h.submit(self.db, "legacy text", ROUTE, "task", "local")
        h.notify.assert_not_called()

    def test_block_and_serialization(self):
        key = self.send()
        second = self.send(task="Check links")
        self.assertEqual(h.lookup(self.db, second)["receipt"], "pending")
        with self.assertRaises(ValueError):
            self.step(second, "accepted")
        self.step(key, "blocked", "insufficient scope")
        h.replay(self.db)
        self.assertEqual(h.lookup(self.db, second)["receipt"], "notified")

    def test_changed_scope_and_duplicate(self):
        key = self.send()
        with self.assertRaises(ValueError):
            self.step(key, "completed", "skipped")
        self.step(key, "accepted")
        with self.assertRaises(ValueError):
            self.step(key, "accepted")
        self.rev = "b"*40
        with self.assertRaises(ValueError):
            self.step(key, "started")
        self.step(key, "blocked", "base changed")
        with self.assertRaises(ValueError):
            self.step(key, "blocked", "duplicate")

    def test_wrong_primary(self):
        key = self.send()
        with patch.object(os, "getppid", return_value=1), self.assertRaises(ValueError):
            self.step(key, "accepted")
        with patch.object(h, "profile", return_value=dict(ROUTE, profile="opus-fable")), self.assertRaises(ValueError):
            self.step(key, "accepted")
        self.assertEqual(h.events(self.db, key), [])

    def test_mutation_rejected(self):
        key = self.send()
        self.db.execute("UPDATE notes SET body=replace(body,'Count','Delete') WHERE id=?", (key,))
        self.db.commit()
        with self.assertRaises(ValueError):
            self.step(key, "accepted")

    def test_effective_dispatcher_change_holds(self):
        self.dispatcher = "opus56"
        key = self.send()
        self.dispatcher = ROUTE["profile"]
        with self.assertRaises(ValueError):
            self.step(key, "accepted")
        self.dispatcher = "opus56"
        self.assertEqual(self.step(key, "accepted")["dispatcher"], "opus56")
        self.dispatcher = ROUTE["profile"]
        with self.assertRaises(ValueError):
            self.step(key, "started")
        self.step(key, "blocked", "dispatcher changed")
        self.dispatcher = None
        with self.assertRaises(ValueError):
            self.send()

    def test_context_cli(self):
        with patch.object(h, "database", return_value=self.db), patch.object(h, "transport", return_value="local"), \
                patch.object(sys, "argv", ["handoff", "--context"]), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"do nothing"))), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            h.main()
            self.assertEqual(json.loads(out.getvalue())["mode"], "live")
            self.assertFalse(h.notify.call_args.kwargs["task"])

    def test_no_task_ack(self):
        key = self.send()
        with patch.object(h, "database", return_value=self.db), \
                patch.object(sys, "argv", ["handoff", "ack", key]), self.assertRaises(ValueError):
            h.main()
        self.assertIsNone(h.lookup(self.db, key)["ack"])

    def test_noninteractive_ssh_path(self):
        with patch.dict(os.environ, PATH="/usr/local/bin:/usr/bin:/bin"):
            self.send()
