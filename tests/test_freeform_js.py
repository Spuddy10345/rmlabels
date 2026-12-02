"""The Freeform editor's pure maths (rmlabels/web/static/freeform.js), tested with Node's own test runner."""
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent / "js" / "freeform.test.cjs"


def test_editor_maths():
    node = shutil.which("node")
    if not node:
        pytest.skip("node isn't installed")
    run = subprocess.run([node, "--test", str(TESTS)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
