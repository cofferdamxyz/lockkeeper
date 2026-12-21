import os
from unittest.mock import patch
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest

client = Path(__file__).with_name("lockkeeper")
api = runpy.run_path(str(client))


class Tiers(unittest.TestCase):
    def test_floors(self):
        for path, level in [("docs/guide.md","routine"), ("src/view.tsx","complex"),
                            ("src/", "security"), ("docs/CLAUDE.md","security"),
                            ("src/lib/PassKey.ts","security"), (".github/workflows/x.yml","security"),
                            ("keys/foo.pem","blocked"), ("example/.env.local","blocked")]:
            self.assertEqual(api["tier"](path), level, path)
        self.assertEqual(api["classify"](["docs/guide.md", "secret.ts"])["floor"], "security")

    def test_bad_paths(self):
        for bad in ("../x", "/x", "a//b", "x/*", "a/.git/config", ""):
            with self.assertRaises(ValueError):
                api["tier"](bad)

    def test_cli(self):
        record = json.loads(subprocess.check_output(
            [sys.executable, str(client), "tier", "--", "foo.ts", "src/wallet.ts"]))
        self.assertEqual(record["floor"], "security")

    @patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="fixture-session-123456")
    def test_claude_worker(self):
        event = dict(provider="claude", reason="complete", repo="demo", run="pilot",
                     job="work-demo", target=api["event_target"]("desktop"))
        self.assertIn("Run collect", api["event"](event)["message"])
