import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


class ModelCommand(unittest.TestCase):
    def test_local_driver_only(self):
        api = runpy.run_path(str(Path(__file__).with_name("lockkeeper")))
        for args in (["list"], ["use", "codex-claude-gemini"], ["preview", "a;echo"]):
            with patch.object(sys, "argv", ["lockkeeper", "models", *args]), \
                    patch("os.execv", side_effect=FileNotFoundError) as execute:
                with self.assertRaises(FileNotFoundError):
                    api["main"]()
                driver = Path.home() / ".local/bin/shipyard-lateral"
                execute.assert_called_once_with(driver, [str(driver), "models", *args])
