"""Every console script must import on its own, in a fresh interpreter.

The unit tests import modules in whatever order the test files happen to use, which can hide
an import cycle that only bites when a CLI is the first thing loaded (it once broke
`ocs-oracle-schema`: ocs.store -> ocs.charging -> abmf -> ocs.store.base).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EntryPointImportTest(unittest.TestCase):
    def test_every_console_script_imports_in_a_fresh_interpreter(self) -> None:
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts: dict[str, str] = pyproject["project"]["scripts"]
        self.assertTrue(scripts)
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        for name, target in scripts.items():
            module, _, attr = target.partition(":")
            with self.subTest(script=name):
                proc = subprocess.run(  # noqa: S603 - fixed argv built from pyproject.toml
                    [sys.executable, "-c", f"import {module} as m; getattr(m, {attr!r})"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
