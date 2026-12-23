import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class Client(unittest.TestCase):
    def setUp(self):
        self.client = runpy.run_path(str(Path(__file__).with_name("lockkeeper")))
        self.env = self.client["start"].__globals__

    def test_pinned_release(self):
        task = "a" * 32
        receipt = Mock()
        request = Mock(return_value={"released": True})
        scratch = Mock()
        with patch.dict(self.env, request=request, receipt=lambda root: receipt,
                        run=Mock(side_effect=["org/repo.git", "/tree", "dev/task"] * 2),
                        scratch_module=lambda: scratch), patch("builtins.print"), \
                patch.object(Path, "read_text", return_value='{"origin":"org/"}'), \
                patch("sys.argv", ["lockkeeper", "release", "--expected-task", task]):
            receipt.read_text.side_effect = ["b" * 32, task, "c" * 32]
            with self.assertRaisesRegex(ValueError, "Reservation replaced"):
                self.client["main"]()
            request.assert_not_called()
            scratch.queue.assert_not_called()
            self.client["main"]()
            request.assert_called_once_with("release", branch="dev/task", task=task)
            scratch.queue.assert_called_once_with("repo", "dev/task", task)

    def test_core_open_and_reuse(self):
        item = dict(task="id", branch="dev/task")
        term = dict(address="t1", state="live", name="lk-id", cwd="/tree", labels={"lockkeeper":"id"})
        run = Mock(side_effect=[json.dumps(x) for x in [
            {"terminals":[]}, term, {"terminals":[term]}, term]])
        with patch.dict(self.env, run=run, current=Mock(return_value=(item, 100))), patch("builtins.print"):
            self.client["open_tree"](Path("/tree"))
            self.client["open_tree"](Path("/tree"))
        self.assertEqual([c.args[1] for c in run.call_args_list], ["ls", "run", "ls", "get"])
        self.assertIn("lockkeeper=id", run.call_args_list[1].args)


    def test_title_identity(self):
        c = self.client
        row = dict(branch="codex/OT2.Peer_auth", task="1234567890abcdef" * 2)
        name = c["terminal_name"](row)
        self.assertEqual(name, "lk-ot2-peer-auth-12345678")
        self.assertLessEqual(len(c["terminal_name"](dict(row, branch="codex/"+"x"*100))), 32)
        old = "lk-" + row["task"][:24]
        self.assertEqual(c["lookup"]({old: {"name":old}}, row)["name"], old)
        with self.assertRaises(ValueError):
            c["lookup"]({name:1, old:2}, row)
        bad = dict(state="live", address="t1", name=name, cwd="/tree",
                   labels={"lockkeeper":row["task"][:8]+"bad"})
        with patch.dict(self.env, run=Mock(return_value=json.dumps(bad))):
            with self.assertRaises(ValueError):
                c["details"](bad, Path("/tree"), row)

    def test_setup_failure_releases_only_new_task(self):
        run = Mock(side_effect=["", "base", OSError()])
        request = Mock(return_value={"task": "new"})
        with patch.dict(self.env, run=run, repo="demo", config={"fetch": ["fetch"]},
                        request=request), patch.object(Path, "exists", return_value=False):
            with self.assertRaises(OSError):
                self.client["start"]("dev/task", ["src"])
        request.assert_called_with("release", branch="dev/task", task="new")
        self.assertEqual(run.call_args.args[-1], "base")

    def test_core_renewal(self):
        tree = "worktree /main\0branch refs/heads/main\0\0worktree /tree\0branch refs/heads/dev/x\0\0"
        for state, cwd, ttl, receipt, renew in [
                ("working", "/tree/src", 1800, "id", True),
                ("working", "/tree", 1801, "id", False),
                ("working", "/tree", 0, "id", False),
                ("working", "/tree2", 1, "id", False),
                ("working", "/tree", 1, "old", False),
                ("working", None, 1, "id", False),
                ("idle", "/tree", 1, "id", False),
                ("blocked", "/tree", 1, "id", False)]:
            item = dict(branch="dev/x", task="id", expires=100 + ttl)
            term = dict(name="lk-id", address="ta", state="live", status=state, cwd="/tree")
            data = dict(term, labels={"lockkeeper":"id"}, reported=True,
                        foreground={"cwd":cwd}, status={"state":state})
            run = Mock(side_effect=[json.dumps({"terminals":[term]}), tree, json.dumps(data)])
            request = Mock(return_value=dict(tasks=[item], now=100))
            current = Mock(return_value=(dict(item, task=receipt), 100))
            with patch.dict(self.env, run=run, request=request, repo="demo", current=current), patch("builtins.print"):
                self.client["pulse"](Path("/main"))
            self.assertEqual(request.call_count, 2 if renew else 1)
            if renew:
                request.assert_called_with("renew", branch="dev/x", task="id")

    def test_reject_remote_and_wrong_label(self):
        term = dict(name="lk-id", address="remote/t2", state="live", cwd="/tree")
        run = Mock(side_effect=[json.dumps({"terminals":[term]}), json.dumps(term)])
        with patch.dict(self.env, run=run):
            self.assertEqual(self.client["terminals"](), {})
            with self.assertRaises(ValueError):
                self.client["details"](term, Path("/tree"), dict(task="id", branch="dev/task"))


    def test_current_generation_and_expiry(self):
        for task, expires in [("previous", 102), ("id", 100)]:
            item = dict(branch="dev/x", task=task, expires=expires)
            file = Mock()
            file.read_text.return_value = "id"
            with patch.dict(self.env, run=Mock(return_value="dev/x"), receipt=Mock(return_value=file),
                            request=Mock(return_value=dict(tasks=[item], now=100))):
                with self.assertRaises(ValueError):
                    self.client["current"](Path("/repo"))

    def test_staged_scope(self):
        lease = dict(busy=0, paths=["src"], branch="dev/x")
        with patch.dict(self.env, current=Mock(return_value=(lease, 100))), patch("builtins.print"):
            with patch("subprocess.check_output", return_value=b"src/ok\0"):
                self.client["check"](Path("/repo"))
            for staged in [b"src2/x\0", b"other\0src/new\0", b" src/x\0"]:
                with patch("subprocess.check_output", return_value=staged), self.assertRaises(ValueError):
                    self.client["check"](Path("/repo"))

    def test_event_target_and_queued_delivery(self):
        target = dict(address="t2", created=3, pid=4, claude_pid=7)
        live = dict(address="t2", created_ms=3, pid=4, state="live", status={"app":"claude-code"},
                    foreground={"name":"claude", "pid":7})
        event = dict(repo="demo", run="job", job="work-one", provider="gemini",
                     reason="credits_exhausted", entries=2, target=target)
        core = Mock(side_effect=[live, dict(turn=4, started=False)])
        with patch.dict(self.env, core=core):
            self.assertTrue(self.client["event"](event)["delivered"])
        self.assertEqual(core.call_args.args[:2], ("send", "t2"))
        self.assertIn("2 changed", core.call_args.args[2])
        for changed in [dict(pid=5), dict(foreground={"name":"claude", "pid":8}), dict(state="finished"), dict(status={"app":"bash"})]:
            core = Mock(return_value=dict(live, **changed))
            with patch.dict(self.env, core=core):
                self.assertFalse(self.client["event"](event)["delivered"])
            core.assert_called_once_with("get", "t2")
        with self.assertRaises(ValueError):
            self.client["event"](dict(event, job="unsafe\ntext"))

    def test_pinned_provisioner(self):
        with patch.dict(self.env, repo="lockkeeper"), patch.object(Path, "is_file", return_value=True), patch("subprocess.run") as run:
            self.client["provision"](Path("/tree"), "abc")
            self.assertEqual(run.call_args.args[0][-2:], ["lockkeeper", "abc"])
            self.assertEqual(run.call_args.kwargs["cwd"], Path("/tree"))
            self.assertTrue(run.call_args.kwargs["check"])


class PrimarySnapshot(unittest.TestCase):
    def setUp(self):
        import tempfile
        import errno
        self.client = runpy.run_path(str(Path(__file__).with_name("lockkeeper")))
        self.brief = self.client["brief"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git = self.root / ".git"
        self.git.mkdir()
        self.path = self.git / "lockkeeper-readonly.json"
        self.branch, self.head = "main", "a"*40
        self.denied = PermissionError(errno.EPERM, "sandbox")
        self.live = dict(now=100, tasks=[dict(repo="demo", branch="dev/b", paths=["a"],
                         task="private-id", expires=500)], pushes=["private-event"])
        self.request = Mock(return_value=self.live)
        def git(*args, cwd=None):
            return {"--show-current": self.branch, "HEAD": self.head,
                    "--absolute-git-dir": str(self.git)}[args[-1]]
        for ctx in (patch.dict(self.brief.__globals__, repo="demo", run=git, request=self.request),
                    patch("time.time", return_value=101), patch("builtins.print")):
            self.output = ctx.start()
            self.addCleanup(ctx.stop)

    def publish(self):
        self.brief(self.root, True)
        self.request.side_effect = self.denied
        self.output.reset_mock()

    def test_snapshot_never_calls_gateway(self):
        self.brief(self.root)
        self.assertFalse(self.path.exists())
        self.publish()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.request.reset_mock()
        self.client["offline_brief"](self.root)
        self.request.assert_not_called()
        output = str(self.output.call_args_list)
        self.assertIn("Read-only snapshot", output)
        self.assertIn("dev/b", output)
        for bad in ("Current", "private-id", "private-event"):
            self.assertNotIn(bad, output)
        for share in (False, True):
            with self.assertRaises(PermissionError):
                self.brief(self.root, share)

    def test_checkout_and_expiry(self):
        self.publish()
        for now in (99, 400):
            with patch("time.time", return_value=now), self.assertRaises(ValueError):
                self.client["offline_brief"](self.root)
        for field, value in (("branch", "dev/x"), ("head", "b"*40)):
            with patch.object(self, field, value), self.assertRaises(ValueError):
                self.client["offline_brief"](self.root)
        (self.git / "lockkeeper-task").touch()
        with self.assertRaises(ValueError):
            self.client["offline_brief"](self.root)

    def test_expired_lease_and_unsafe_file(self):
        self.live["tasks"][0]["expires"] = 101
        self.publish()
        with self.assertRaises(ValueError):
            self.client["offline_brief"](self.root)
        self.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.client["offline_brief"](self.root)
        self.path.unlink()
        self.path.symlink_to(self.git / "other")
        with self.assertRaises(OSError):
            self.client["offline_brief"](self.root)

    def test_missing_and_live_check(self):
        with self.assertRaises(FileNotFoundError):
            self.client["offline_brief"](self.root)
        self.publish()
        (self.git / "lockkeeper-task").write_text("id")
        with self.assertRaises(PermissionError):
            self.client["current"](self.root)

    def test_changed_checkout_cannot_publish(self):
        def moved(*args):
            self.head = "b"*40
            return self.live
        self.request.side_effect = moved
        with self.assertRaises(ValueError):
            self.brief(self.root, True)
        self.assertFalse(self.path.exists())

    def test_wrong_repo_and_linked_tree(self):
        self.publish()
        with patch.dict(self.brief.__globals__, repo="other"), self.assertRaises(ValueError):
            self.client["offline_brief"](self.root)
        with self.assertRaises(ValueError):
            self.client["offline_brief"](self.root / "linked")
