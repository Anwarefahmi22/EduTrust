"""Deployment-readiness guards (post-merge verification).

Three things must never silently regress, because each one turns a deployment
into something unsafe rather than merely broken:

1. an instance marked as deployed must refuse to boot with the published DEV
   secrets (otherwise every JWT is forgeable with a value in .env.example);
2. deployed instances must default to TLS hardening, while DEV keeps plain
   http working for the sandbox preview;
3. a fresh database has no ADMIN/OPS account and no public sign-up, so the
   `create_platform_admin` command is the only supported way into /admin.
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from django.db import connection

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
BASE_ENV = {
    **os.environ,
    "PYTHONPATH": f"{BACKEND}{os.pathsep}{ROOT}",
    "DJANGO_SETTINGS_MODULE": "edutrust.settings",
    # keep the import side-effect-free w.r.t. the test database credentials
    "DATABASE_URL": os.environ.get("DATABASE_URL", "postgresql://postgres@localhost/edutrust_test"),
    "MOCK_PAYMENT_PROVIDER_ENABLED": "true",
    "REAL_PAYMENT_ENABLED": "false",
}

PROBE = (
    "import django; django.setup();"
    "from django.conf import settings as s;"
    "print('PROBE', s.SECURE_SSL_REDIRECT, s.SECURE_HSTS_SECONDS, s.SESSION_COOKIE_SECURE)"
)


def run_probe(**env_overrides) -> subprocess.CompletedProcess:
    env = {**BASE_ENV, **env_overrides}
    return subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


# ---------------------------------------------------------------------------
# 1. secrets guard
# ---------------------------------------------------------------------------
def test_deployed_instance_refuses_published_dev_secrets():
    # Pin the exact values published in .env.example — the ambient environment
    # may carry strong secrets, which would (correctly) let the app boot.
    result = run_probe(
        APP_ENV="production",
        SECRET_KEY="dev-only-django-secret-change-me",
        JWT_SECRET="dev-only-jwt-secret-change-me",
    )
    assert result.returncode != 0, result.stdout
    assert "ImproperlyConfigured" in result.stderr
    assert "SECRET_KEY" in result.stderr and "JWT_SECRET" in result.stderr


def test_deployed_instance_refuses_empty_secrets():
    result = run_probe(APP_ENV="production", SECRET_KEY="", JWT_SECRET="")
    assert result.returncode != 0, result.stdout
    assert "at least 32 characters" in result.stderr


def test_deployed_instance_refuses_short_secrets():
    result = run_probe(APP_ENV="production", SECRET_KEY="short", JWT_SECRET="alsoshort")
    assert result.returncode != 0, result.stdout
    assert "at least 32 characters" in result.stderr


def test_deployed_instance_accepts_strong_secrets_and_enables_tls_hardening():
    strong_a = "x" * 40 + "a1"
    strong_b = "y" * 40 + "b2"
    result = run_probe(APP_ENV="production", SECRET_KEY=strong_a, JWT_SECRET=strong_b)
    assert result.returncode == 0, result.stderr
    assert "PROBE True 31536000 True" in result.stdout


def test_development_keeps_http_preview_working():
    result = run_probe(APP_ENV="development")
    assert result.returncode == 0, result.stderr
    assert "PROBE False 0 False" in result.stdout


# ---------------------------------------------------------------------------
# 2. platform-admin bootstrap
# ---------------------------------------------------------------------------
def _run_command(*args: str, **env_overrides) -> subprocess.CompletedProcess:
    env = {**BASE_ENV, **env_overrides}
    return subprocess.run(
        [sys.executable, str(BACKEND / "manage.py"), "create_platform_admin", *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def sql_one(query: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(query, params or [])
        return cur.fetchone()


@pytest.fixture()
def cleanup_account():
    created: list[str] = []

    def register(email: str) -> None:
        created.append(email)

    yield register

    with connection.cursor() as cur:
        for email in created:
            cur.execute(
                "DELETE FROM edutrust.security_events WHERE user_id IN "
                "(SELECT id FROM edutrust.users WHERE lower(email::text)=lower(%s))",
                [email],
            )
            cur.execute("DELETE FROM edutrust.users WHERE lower(email::text)=lower(%s)", [email])


def test_create_platform_admin_creates_a_working_admin_account(cleanup_account):
    email = f"readiness-admin-{uuid.uuid4().hex[:8]}@example.com"
    cleanup_account(email)
    result = _run_command(
        "--email", email, "--name", "Readiness Admin", "--roles", "OPS,ADMIN",
        "--password", "ReadinessPassword123!",
    )
    assert result.returncode == 0, result.stderr
    assert "Platform account created" in result.stdout

    user = sql_one("SELECT id::text, status::text FROM edutrust.users WHERE lower(email::text)=lower(%s)", [email])
    assert user is not None and user[1] == "ACTIVE"
    roles = sorted(sql_one(
        "SELECT array_agg(role::text ORDER BY role::text) FROM edutrust.user_roles WHERE user_id=%s", [user[0]]
    )[0])
    assert roles == ["ADMIN", "OPS"]
    # the seed action is audited
    audited = sql_one(
        "SELECT count(*)::int FROM edutrust.security_events WHERE user_id=%s AND event_type='ADMIN_ACCESS'",
        [user[0]],
    )[0]
    assert audited >= 1


def test_create_platform_admin_refuses_duplicates_weak_passwords_and_unknown_roles(cleanup_account):
    email = f"readiness-admin-{uuid.uuid4().hex[:8]}@example.com"
    cleanup_account(email)
    first = _run_command("--email", email, "--roles", "ADMIN", "--password", "ReadinessPassword123!")
    assert first.returncode == 0, first.stderr

    duplicate = _run_command("--email", email, "--roles", "ADMIN", "--password", "ReadinessPassword123!")
    assert duplicate.returncode != 0 and "already exists" in (duplicate.stderr + duplicate.stdout)

    weak_email = f"readiness-weak-{uuid.uuid4().hex[:8]}@example.com"
    cleanup_account(weak_email)
    weak = _run_command("--email", weak_email, "--roles", "ADMIN", "--password", "short")
    assert weak.returncode != 0 and "at least 12 characters" in (weak.stderr + weak.stdout)

    bad_role_email = f"readiness-role-{uuid.uuid4().hex[:8]}@example.com"
    cleanup_account(bad_role_email)
    bad_role = _run_command("--email", bad_role_email, "--roles", "ROOT", "--password", "ReadinessPassword123!")
    assert bad_role.returncode != 0 and "Unknown role" in (bad_role.stderr + bad_role.stdout)


def test_create_platform_admin_requires_explicit_ack_in_deployed_env(cleanup_account):
    email = f"readiness-prod-{uuid.uuid4().hex[:8]}@example.com"
    cleanup_account(email)
    blocked = _run_command(
        "--email", email, "--roles", "ADMIN", "--password", "ReadinessPassword123!",
        APP_ENV="production",
        SECRET_KEY="z" * 40 + "c3",
        JWT_SECRET="w" * 40 + "d4",
    )
    assert blocked.returncode != 0
    assert "i-know-this-is-production" in (blocked.stderr + blocked.stdout)
    assert sql_one("SELECT count(*)::int FROM edutrust.users WHERE lower(email::text)=lower(%s)", [email])[0] == 0
