import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class Client(unittest.TestCase):
    def setUp(self):
        self.client = runpy.run_path(str(Path(__file__).with_name("lockkeeper")))
        self.env = self.client["start"].__globals__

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
                self.client["details"](term, Path("/tree"), dict(task="id"))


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
