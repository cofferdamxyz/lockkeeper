import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from reservations import Ledger, TTL, scope


class Reservations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Ledger(tmp.name + "/db")
        self.req = dict(repo="one", branch="dev/task", action="reserve", paths=["src/"], sha="head")

    def test_concurrent(self):
        gate = threading.Barrier(20)

        def take(i):
            gate.wait()
            try:
                self.db.request(dict(self.req, branch=f"dev/{i}", paths=[f"own/{i}", "shared"]))
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(20) as pool:
            self.assertEqual(sum(pool.map(take, range(20))), 1)
        tasks = self.db.request(dict(repo="one", action="activity"))["tasks"]
        self.assertEqual(len(tasks), 1)

    def test_scope(self):
        for p in ["", ".", "../x", "src//a", "/src", ".git", "*", "a\nb", "a/./b"]:
            with self.assertRaises(ValueError):
                scope([p])
        self.db.request(self.req)
        self.db.request(dict(self.req, repo="two"))
        self.db.request(dict(self.req, branch="dev/b", paths=["src2/a"]))
        for p in ["src", "src/x", "src2"]:
            with self.assertRaises(ValueError):
                self.db.request(dict(self.req, branch="dev/c", paths=[p]))

    def test_recovery(self):
        with patch("time.time", return_value=100):
            a = self.db.request(self.req)
        with patch("time.time", return_value=101 + TTL):
            b = self.db.request(self.req)
            for op in ["renew", "release"]:
                with self.assertRaises(ValueError):
                    self.db.request(dict(self.req, action=op, task=a["task"]))
            self.db.request(dict(self.req, action="renew", task=b["task"]))
            self.db.request(dict(self.req, action="release", task=b["task"]))

    def test_exact_expiry(self):
        start = 100
        replacement = dict(self.req, branch="dev/replacement")
        with patch("time.time", return_value=start):
            old = self.db.request(self.req)
        with patch("time.time", return_value=start + TTL - 1):
            with self.assertRaises(ValueError):
                self.db.request(replacement)
            tasks = self.db.request(dict(repo="one", action="activity"))["tasks"]
            self.assertEqual(
                [(t["branch"], t["task"], t["expires"]) for t in tasks],
                [(self.req["branch"], old["task"], start + TTL)],
            )
        with patch("time.time", return_value=start + TTL):
            new = self.db.request(replacement)
            self.assertNotEqual(new["task"], old["task"])
            with self.assertRaises(ValueError):
                self.db.request(dict(self.req, action="renew", task=old["task"]))
            tasks = self.db.request(dict(repo="one", action="activity"))["tasks"]
            self.assertEqual(
                [(t["branch"], t["task"], t["expires"]) for t in tasks],
                [(replacement["branch"], new["task"], new["expires"])],
            )

    def test_push(self):
        req = dict(self.req, task=self.db.request(self.req)["task"])
        for paths in [[], ["src/x", "other"], ["src2/file"]]:
            with self.assertRaises(ValueError), self.db.pushing(req, "base", paths):
                self.fail()
        with self.assertRaises(RuntimeError), self.db.pushing(req, "base", ["src/x"]):
            raise RuntimeError()
        self.assertFalse(self.db.request(dict(req, action="activity"))["pushes"])
        for _ in range(2):
            with self.db.pushing(req, "base", ["src/x"]):
                with self.assertRaises(ValueError):
                    self.db.request(dict(req, action="release"))
                with self.assertRaises(ValueError), self.db.pushing(req, "base", ["src/x"]):
                    self.fail()
        self.assertEqual(len(self.db.request(dict(req, action="activity"))["pushes"]), 1)

    def test_renew_before_expiry(self):
        start = 100
        renew_at = start + 100
        other = dict(self.req, branch="dev/other", paths=["src/x"])
        with patch("time.time", return_value=start):
            a = self.db.request(self.req)
        with patch("time.time", return_value=renew_at):
            renewed = self.db.request(dict(self.req, action="renew", task=a["task"]))
        self.assertEqual(renewed["expires"], renew_at + TTL)
        self.assertGreater(renewed["expires"], a["expires"])
        for now in [start + TTL + 1, renewed["expires"] - 1]:
            with patch("time.time", return_value=now):
                with self.assertRaises(ValueError):
                    self.db.request(other)
                tasks = self.db.request(dict(repo="one", action="activity"))["tasks"]
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]["task"], a["task"])
                self.assertEqual(tasks[0]["branch"], self.req["branch"])
                self.assertEqual(tasks[0]["paths"], ["src"])
                self.assertEqual(tasks[0]["expires"], renewed["expires"])
        with patch("time.time", return_value=renewed["expires"]):
            b = self.db.request(other)
            self.assertNotEqual(b["task"], a["task"])
            tasks = self.db.request(dict(repo="one", action="activity"))["tasks"]
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["task"], b["task"])
            self.assertEqual(tasks[0]["branch"], other["branch"])
            self.assertEqual(tasks[0]["paths"], ["src/x"])
            self.assertEqual(tasks[0]["expires"], renewed["expires"] + TTL)
