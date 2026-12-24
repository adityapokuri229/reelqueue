"""Share post.json between your laptop and the GitHub Actions runner through the content repo."""
import subprocess

from .errors import ReelqueueError


class Git:
    def __init__(self, root):
        self.root = root
        self.remote = bool(self._run("rev-parse", "--abbrev-ref", "@{u}", ok=True))

    def _run(self, *args, ok=False):
        p = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True)
        if p.returncode and not ok:
            raise ReelqueueError(f"git {args[0]} failed: {p.stderr.strip()}")
        return "" if p.returncode else p.stdout.strip()

    def pull(self):
        """Start from what the runner last wrote. A stale copy is how days get double-booked."""
        if self.remote:
            self._run("pull", "-q", "--rebase", "--autostash")

    def save(self, paths, message):
        paths = sorted(str(p) for p in paths)
        self._run("add", "--", *paths)
        if not self._run("diff", "--cached", "--name-only", "--", *paths):
            return
        self._run("commit", "-qm", message, "--", *paths)
        if not self.remote:
            print("warning: this branch has no upstream, so GitHub Actions cannot see the change; push it")
            return
        for attempt in range(3):
            try:
                self.pull()
                return self._run("push", "-q")
            except ReelqueueError:
                if attempt == 2:
                    raise
