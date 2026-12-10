"""Step 3b: the offline evaluation command enforces its hard gates."""

from __future__ import annotations

import os
import subprocess
import sys


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    env = {
        key: value for key, value in os.environ.items()
        if key not in {"ANTHROPIC_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY"}
    }
    return subprocess.run(
        [sys.executable, "-m", "evals.run_step3b_evals", *args],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_step3b_eval_runs_offline_and_prints_gated_summary():
    result = _run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "recorded LLM responses" in result.stdout
    assert "100.0% (15/15)" in result.stdout
    assert "origin/destination state" in result.stdout
    assert "15/15" in result.stdout
    assert "ambiguity decisions" in result.stdout
    assert "6/6" in result.stdout
    assert "confirmed fields overwritten" in result.stdout
    assert "plugin calls with memory content" in result.stdout


def test_deliberately_broken_eval_returns_nonzero():
    result = _run("--self-test-broken")
    assert result.returncode == 1
    assert "HARD GATE FAILED: routing exact match" in result.stdout
    assert "93.3% (14/15)" in result.stdout
