"""Private, user-owned scratch. Never walk the worktree for deletion."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

TASK = re.compile("[0-9a-f]{32}")
BRANCH = re.compile(r"[a-z]+/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
GRACE = 300


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.lstat()
    if (path.resolve() != path or not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid()
            or s.st_mode & 0o077 or s.st_dev != Path.home().stat().st_dev):
        raise ValueError("Unsafe scratch directory")
    return path


def base():
    return private(Path.home()/".local/state/lk-tmp")


def allocate(task):
    if task != "shared" and not TASK.fullmatch(task):
        raise ValueError("Invalid task")
    return private(base()/task)


def queue(repo, branch, task):
    if not TASK.fullmatch(task) or not BRANCH.fullmatch(branch) or not (base()/task).is_dir():
        return
    with (base()/(task+".released")).open("x") as f:
        json.dump([repo, branch], f)


def busy(tree, tmp):
    paths = [str(tree), str(tmp)]
    for p in Path("/proc").glob("[0-9]*"):
        try:
            if p.stat().st_uid != os.getuid() or p.name == str(os.getpid()):
                continue
            for link in [p/"cwd", p/"exe", *(p/"fd").iterdir()]:
                try:
                    target = os.readlink(link)
                except FileNotFoundError:
                    continue
                if any(target == s or target.startswith(s+"/") for s in paths):
                    return True
            if any(os.fsencode(s) in (p/"maps").read_bytes() for s in paths):
                return True
            if os.fsencode(tmp) in (p/"environ").read_bytes():
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            # Non-dumpable login infrastructure cannot be inspected by the
            # unprivileged user. Unknown inaccessible processes defer cleanup.
            if p.exists() and (p/"comm").read_text().strip() not in (
                    "sshd-session", "systemd", "(sd-pam)", "ssh-agent"):

                return True
    return False


def clean_head(tree, branch, task, repo, snapshot, origin):
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=tree,
                                       env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")},
                                       timeout=12, text=True).strip()
    if (tree.resolve() != tree or git("rev-parse", "--show-toplevel") != str(tree)
            or git("remote", "get-url", "origin") != origin
            or git("branch", "--show-current") != branch
            or (Path(git("rev-parse", "--absolute-git-dir"))/"lockkeeper-task").read_text().strip() != task
            or git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")):
        return False
    head = git("rev-parse","HEAD")
    return (git("merge-base", head, "refs/remotes/origin/main") == head or
            any(e["repo"] == repo and e["task"] == task and e["branch"] == branch
                and e["sha"] == head for e in snapshot["pushes"]))


# Only recognized regenerated cache leaves can be removed. Preserve every
# other file, including private drafts, ignored files, nested Git and links.
CACHE = re.compile(r"(?:metro-cache/[0-9a-f]{2}/[0-9a-f]{16,}\.mp|"
                   r"node-compile-cache/v[0-9.]+-[\w-]+/[0-9a-f]{8})")


def prune(tmp):
    private(tmp)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(tmp, flags)
    try:
        if ".git" in os.listdir(parent):
            return False
        for family in ("metro-cache", "node-compile-cache"):
            try:
                cache = os.open(family, flags, dir_fd=parent)
            except (FileNotFoundError, NotADirectoryError):
                continue
            try:
                if ".git" in os.listdir(cache):
                    continue
                for sub in os.listdir(cache):
                    pattern = r"[0-9a-f]{2}" if family == "metro-cache" else r"v[0-9.]+-[\w-]+"
                    if not re.fullmatch(pattern, sub):
                        continue
                    try:
                        fd = os.open(sub, flags, dir_fd=cache)
                    except (FileNotFoundError, NotADirectoryError):
                        continue
                    try:
                        if os.fstat(fd).st_dev != os.fstat(parent).st_dev or ".git" in os.listdir(fd):
                            continue
                        for name in os.listdir(fd):
                            if not CACHE.fullmatch("/".join([family,sub,name])):
                                continue
                            s = os.stat(name, dir_fd=fd, follow_symlinks=False)
                            if stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid():
                                os.unlink(name, dir_fd=fd)
                    finally:
                        os.close(fd)
                    try:
                        os.rmdir(sub, dir_fd=cache)
                    except OSError:
                        pass
            finally:
                os.close(cache)
            try:
                os.rmdir(family, dir_fd=parent)
            except OSError:
                pass
    finally:
        os.close(parent)
    if any(tmp.iterdir()):
        return False
    tmp.rmdir()
    return True


def pending(repo):
    for marker in base().glob("*.released"):
        try:
            if (not marker.is_symlink() and marker.is_file() and marker.stat().st_size < 1024
                    and json.loads(marker.read_text())[0] == repo):
                return True
        except (IndexError, KeyError, TypeError, ValueError, OSError):
            continue
    return False


def collect(repo, snapshot, live, origin):
    for marker in base().glob("*.released"):
        task = marker.stem
        if not TASK.fullmatch(task) or marker.is_symlink() or not marker.is_file():
            continue
        try:
            if marker.stat().st_size >= 1024:
                continue
            owner, branch = json.loads(marker.read_text())
            if (owner != repo or not BRANCH.fullmatch(branch)
                    or time.time()-marker.stat().st_mtime < GRACE
                    or "lk-"+task[:24] in live
                    # A short suffix collision can only defer cleanup.
                    or any(n.startswith("lk-") and n.endswith("-"+task[:8]) for n in live)
                    or any(t["task"] == task or t["branch"] == branch for t in snapshot["tasks"])):
                continue
            tree = Path.home()/"Development/worktrees"/repo/branch
            tmp = base()/task
            if (not tmp.is_dir() or not tree.is_dir()
                    or not clean_head(tree, branch, task, repo, snapshot, origin) or busy(tree, tmp)):
                continue
            if prune(tmp):
                marker.unlink()
                print("Cleaned scratch", repo, task)
            else:
                marker.rename(marker.with_suffix(".retained"))
                print("Retained non-cache scratch", repo, task)
        except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
            continue
