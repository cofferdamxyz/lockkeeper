import json
import runpy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import scratch


class Scratch(unittest.TestCase):
    def setUp(self):
        h = tempfile.TemporaryDirectory()
        self.addCleanup(h.cleanup)
        self.home = Path(h.name).resolve()
        p = patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1")
        p.start()
        self.addCleanup(p.stop)
        self.repo, self.branch, self.task = "sample", "dev/a", "1"*32
        self.tree = self.home/"primary"
        self.tree.mkdir(parents=True)
        self.git("init","-q","-b","main")
        self.git("commit","--allow-empty","-qm","base")
        self.git("update-ref","refs/remotes/origin/main","HEAD")
        self.origin = "https://github.com/cofferdamxyz/sample.git"
        self.git("remote","add","origin",self.origin)
        linked = self.home/"Development/worktrees/sample/dev/a"
        self.git("worktree","add","-q","-b",self.branch,str(linked))
        self.tree = linked
        self.receipt = Path(self.git("rev-parse","--absolute-git-dir"))/"lockkeeper-task"
        self.receipt.write_text(self.task)
        self.tmp = scratch.allocate(self.task)
        self.leaf = self.tmp/"metro-cache/ab"/("a"*24+".mp")
        self.leaf.parent.mkdir(parents=True)
        self.leaf.write_text("cache")
        self.snapshot = dict(tasks=[],pushes=[])
        self.marker = self.tmp.with_suffix(".released")

    def git(self,*args):
        return subprocess.check_output(["git","-c","user.name=Fixture","-c","user.email=t@example.org",*args],
                                       cwd=self.tree,text=True).strip()

    def release(self):
        scratch.queue(self.repo,self.branch,self.task)
        os.utime(self.marker,(0,0))

    def collect(self,live=None):
        with patch.object(scratch,"busy",return_value=False):
            scratch.collect(self.repo,self.snapshot,live or {},self.origin)

    def test_scope(self):
        self.assertEqual(self.tmp.stat().st_mode & 0o777,0o700)
        for invalid in ["..","/tmp","x"*32,"../shared"]:
            with self.assertRaises(ValueError):
                scratch.allocate(invalid)
        other=scratch.base()/("2"*32)
        other.symlink_to(self.tmp)
        with self.assertRaises(ValueError):
            scratch.allocate(other.name)

    def test_release_grace_live_and_reuse(self):
        self.collect()
        self.assertTrue(self.leaf.exists())
        self.release()
        os.utime(self.marker,None)
        self.collect()
        self.assertTrue(self.leaf.exists())
        os.utime(self.marker,(0,0))
        self.collect({"lk-a-"+self.task[:8]:{}})
        self.assertTrue(self.leaf.exists())
        self.collect({"lk-"+self.task[:24]:{}})
        self.assertTrue(self.leaf.exists())
        self.snapshot["tasks"]=[dict(branch=self.branch,task="new")]
        self.collect()
        self.assertTrue(self.leaf.exists())
        self.snapshot["tasks"]=[]
        self.collect()
        self.assertFalse(self.tmp.exists())
        self.assertTrue(self.tree.exists())

    def test_dirty_untracked_staged_and_unpublished(self):
        self.release()
        new=self.tree/"draft"
        new.write_text("draft")
        self.collect()
        self.assertTrue(self.leaf.exists())
        self.git("add","draft")
        self.collect()
        self.assertTrue(self.leaf.exists())
        self.git("commit","-qm","local")
        self.collect()
        self.assertTrue(self.leaf.exists())
        self.snapshot["pushes"]=[dict(repo=self.repo,branch=self.branch,task="other",sha=self.git("rev-parse","HEAD"))]
        self.collect()
        self.assertTrue(self.leaf.exists())
        self.snapshot["pushes"][0]["task"]=self.task
        new.write_text("in progress")
        self.collect()
        self.assertTrue(self.leaf.exists())
        new.write_text("draft")
        self.collect()
        self.assertFalse(self.tmp.exists())

    def test_active_process(self):
        self.release()
        with subprocess.Popen(["sleep","30"],cwd=self.tmp) as proc:
            try:
                self.assertTrue(scratch.busy(self.tree,self.tmp))
                scratch.collect(self.repo,self.snapshot,{},self.origin)
                self.assertTrue(self.leaf.exists())
            finally:
                proc.terminate()

    def test_external_links_and_unknown_outputs(self):
        self.release()
        draft=self.tmp/"unpublished.patch"
        draft.write_text("work")
        link=self.tmp/"node-compile-cache"
        link.symlink_to(self.tree)
        symlink=self.leaf.with_name("f"*18+".mp")
        symlink.symlink_to(draft)
        self.collect()
        self.assertTrue(link.is_symlink() and symlink.is_symlink())
        self.assertEqual(draft.read_text(),"work")
        self.assertFalse(self.leaf.exists())
        self.assertTrue(self.marker.with_suffix(".retained").exists())

    def test_nested_git_roots(self):
        for parent in [self.tmp, self.tmp/"metro-cache", self.leaf.parent]:
            marker = parent/".git"
            marker.mkdir()
            self.assertFalse(scratch.prune(self.tmp))
            self.assertTrue(self.leaf.is_file())
            marker.rmdir()

    def test_wrong_origin_and_unknown_empty_dirs(self):
        self.release()
        unknown = [self.tmp/"draft", self.tmp/"metro-cache"/"outputs"]
        for path in unknown:
            path.mkdir()
        self.git("remote","set-url","origin",self.origin.replace("sample","other"))
        self.collect()
        self.assertTrue(self.leaf.exists() and self.marker.exists())
        self.git("remote","set-url","origin",self.origin)
        self.collect()
        self.assertFalse(self.leaf.exists())
        self.assertTrue(all(p.is_dir() for p in unknown))

    def test_linked_cli_receipts(self):
        main = runpy.run_path(str(Path(__file__).resolve().with_name("lockkeeper")))["main"]
        original = Path.read_text
        def read(path, *args, **kwargs):
            if str(path) == "/etc/lockkeeper.json":
                return json.dumps({"origin":self.origin.rsplit("/",1)[0]+"/"})
            return original(path,*args,**kwargs)

        lease = dict(branch=self.branch,task=self.task,expires=10)
        def gateway(action, **fields):
            if action == "activity":
                return dict(tasks=[lease],now=1)
            self.assertEqual(action,"release")
            return dict(released=allow and fields==dict(branch=self.branch,task=self.task))

        cwd = Path.cwd()
        self.addCleanup(os.chdir,cwd)
        os.chdir(self.tree)
        with patch.object(Path,"read_text",read), patch.dict(main.__globals__,request=gateway), \
                patch("builtins.print") as output, patch("sys.argv",["lockkeeper","release"]) as argv:
            allow = True
            self.receipt.unlink()
            with self.assertRaises(FileNotFoundError):
                main()
            self.receipt.write_text("2"*32)
            main()
            self.assertFalse(list(scratch.base().glob("*.released")))
            argv[1]="scratch"
            with self.assertRaises(ValueError):
                main()
            self.receipt.write_text(self.task)
            main()
            output.assert_called_with(self.tmp)
            argv[1]="release"
            allow = False
            main()
            self.assertFalse(self.marker.exists())
            allow = True
            main()
            self.assertTrue(self.marker.exists())
