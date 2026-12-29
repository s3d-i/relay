import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from research_relay.__main__ import main
from research_relay.state import git, runtime_dir


ROOT = Path(__file__).resolve().parents[1]
HERMETIC_ENV_KEYS = ("CLAUDE_PROJECT_DIR", "RELAY_ROLE", "T3CODE_THREAD_ID")


class RepoCase(unittest.TestCase):
    def setUp(self):
        saved_env = {key: os.environ.pop(key, None) for key in HERMETIC_ENV_KEYS}
        self.addCleanup(self._restore_env, saved_env)
        self.tmp = tempfile.TemporaryDirectory(prefix="relay-test-")
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve() / "code with spaces"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "Relay Test")
        git(self.repo, "config", "user.email", "relay-test@example.invalid")
        git(self.repo, "commit", "--allow-empty", "-m", "code baseline")
        self.runtime = runtime_dir(self.repo)

    @staticmethod
    def _restore_env(saved_env):
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def cli(self, *args):
        """(exit code, parsed JSON from stdout, or from stderr on failure)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(a) for a in args])
        text = out.getvalue() or err.getvalue()
        return code, json.loads(text) if text.strip() else None
