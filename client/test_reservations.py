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
