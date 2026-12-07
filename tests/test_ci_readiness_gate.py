"""CI gate: the readiness check's `--expect` assertion mode.

`readiness_check.py` is used by CI as an *assertion*, not a report. A job that
runs a gate and ignores its exit code proves nothing, so `--expect` makes the
expected outcome explicit and fails when reality differs — including when the
gate is blocked for the wrong reason.

What must hold (and what each test pins):

1. `--expect blocked` succeeds only when there is actually a blocker;
2. `--block-reason` requires the blocker to be the *expected* one — a gate
   blocked for an unrelated reason is a gate that has stopped testing what you
   think it tests;
3. `--expect ready` fails while mock payments are configured (the current
   state of this codebase, which is the point);
4. `--expect not-blocked` fails today, and would pass only once the payment
   gaps are closed;
5. without `--expect`, the historical exit codes (1/2/0) are unchanged, so the
   existing gate behaviour and its callers are unaffected.

These run the real script as a subprocess with a controlled environment, because
the thing being tested is its exit code.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "readiness_check.py"


def _run(*args: str, **env) -> subprocess.CompletedProcess:
    environment = {
        **os.environ,
        "APP_ENV": "ci",
        "DJANGO_SETTINGS_MODULE": "edutrust.settings",
        "SECRET_KEY": "ci-only-secret-key-not-used-anywhere-real-000000",
        "JWT_SECRET": "ci-only-jwt-secret-not-used-anywhere-real-000000",
        "MOCK_PAYMENT_PROVIDER_ENABLED": "true",
        "REAL_PAYMENT_ENABLED": "false",
        "DEBUG": "false",
        "PYTHONPATH": f"{ROOT / 'backend'}:{ROOT}",
        **env,
    }
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--config", "--skip-live", *args],
        cwd=str(ROOT), env=environment, capture_output=True, text=True, timeout=180,
    )


def test_blocked_expectation_passes_when_a_blocker_exists():
    result = _run("--expect", "blocked")
    assert result.returncode == 0, result.stdout
    assert "EXPECTATION_MET" in result.stdout


def test_expected_block_reason_is_required():
    ok = _run("--expect", "blocked", "--block-reason", "MOCK_PAYMENT_PROVIDER_ENABLED")
    assert ok.returncode == 0, ok.stdout

    wrong = _run("--expect", "blocked", "--block-reason", "HSTS is off")
    assert wrong.returncode == 1, (
        "a run blocked for an unrelated reason must not satisfy the expectation"
    )
    assert "EXPECTATION_FAILED" in wrong.stdout
    assert "HSTS is off" in wrong.stdout


def test_ready_expectation_fails_while_payments_are_mocked():
    result = _run("--expect", "ready")
    assert result.returncode == 1
    assert "expected ready, got blocked" in result.stdout


def test_not_blocked_expectation_fails_while_payments_are_mocked():
    result = _run("--expect", "not-blocked")
    assert result.returncode == 1
    assert "expected not-blocked, got blocked" in result.stdout


def test_exit_codes_are_unchanged_without_expect():
    """Existing callers (and the documented 0/1/2 contract) must not drift."""
    result = _run()
    assert result.returncode == 1, "blockers still exit 1"
    assert "READINESS=BLOCKED" in result.stdout


def test_debug_is_reported_as_a_blocker():
    result = _run("--expect", "blocked", "--block-reason", "DEBUG=true", DEBUG="true")
    assert result.returncode == 0, result.stdout
