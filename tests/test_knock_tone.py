"""Runs the knock-tone decoder tests (tests/js/knock_tone_test.js) in Node, the same code the pages use."""

import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(__file__)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js isn't installed")
def test_knock_tone_decoder():
    result = subprocess.run(["node", os.path.join(HERE, "js", "knock_tone_test.js")],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
