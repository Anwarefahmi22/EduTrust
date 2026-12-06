from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse
from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BASE_DIR.parent
load_dotenv(PROJECT_ROOT / ".env")

APP_ENV = os.getenv("APP_ENV", "development")
DEBUG = os.getenv("DEBUG", "false").lower() == "true"
SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-unsafe-secret")
JWT_SECRET = os.getenv("JWT_SECRET", "dev-only-unsafe-jwt-secret")

# ---------------------------------------------------------------------------
# Production safety (post-merge verification finding D1): the DEV defaults above
# are published in .env.example, so a deployment that simply sets
# APP_ENV=production without real secrets would sign every JWT with a
# world-readable key. Fail fast on the deterministic dev values instead —
# empty, missing or weak values are equally rejected.
# ---------------------------------------------------------------------------
_DEV_SECRET_KEYS = {"dev-only-unsafe-secret", "dev-only-django-secret-change-me", "dev-test-secret"}
_DEV_JWT_SECRETS = {
    "dev-only-unsafe-jwt-secret",
    "dev-only-jwt-secret-change-me",
    "dev-test-jwt-secret-with-at-least-32-bytes",
}
IS_DEPLOYED = APP_ENV.lower() not in ("development", "dev", "test", "local", "ci")

if IS_DEPLOYED:
    _problems = []
    if not SECRET_KEY or SECRET_KEY in _DEV_SECRET_KEYS or len(SECRET_KEY) < 32:
        _problems.append("SECRET_KEY must be set to a non-default value of at least 32 characters")
    if not JWT_SECRET or JWT_SECRET in _DEV_JWT_SECRETS or len(JWT_SECRET) < 32:
        _problems.append("JWT_SECRET must be set to a non-default value of at least 32 characters")
    if _problems:
        raise ImproperlyConfigured(
            "Refusing to start with APP_ENV=" + APP_ENV + ": " + "; ".join(_problems) + ". "
            "Generate values with `python -c \"import secrets; print(secrets.token_urlsafe(48))\"`."
        )

JWT_ACCESS_TTL_SECONDS = int(os.getenv("JWT_ACCESS_TTL_SECONDS", "900"))
REFRESH_TOKEN_TTL_DAYS = int(os.getenv("REFRESH_TOKEN_TTL_DAYS", "30"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
MOCK_PAYMENT_PROVIDER_ENABLED = os.getenv("MOCK_PAYMENT_PROVIDER_ENABLED", "true").lower() == "true"
REAL_PAYMENT_ENABLED = os.getenv("REAL_PAYMENT_ENABLED", "false").lower() == "true"
REAL_PAYOUT_ENABLED = os.getenv("REAL_PAYOUT_ENABLED", "false").lower() == "true"
BOOKING_HOLD_DURATION_SECONDS = int(os.getenv("BOOKING_HOLD_DURATION_SECONDS", "600"))

# ---------------------------------------------------------------------------
# Verification document storage (readiness §3.4)
# ---------------------------------------------------------------------------
# Files live OUTSIDE the repo and are never served by the web tier. The app
# decrypts and streams; the storage root must not be a static mount.
DOCUMENT_STORAGE_DRIVER = os.getenv("DOCUMENT_STORAGE_DRIVER", "local")
DOCUMENT_STORAGE_ROOT = os.getenv("DOCUMENT_STORAGE_ROOT", ".documents")
# Encryption key for documents at rest. Required in a deployed environment —
# a DEV fallback derived from SECRET_KEY keeps local uploads readable across
# restarts. Generate with: python -c "import secrets;print(secrets.token_urlsafe(48))"
DOCUMENT_STORAGE_KEY = os.getenv("DOCUMENT_STORAGE_KEY", "")
# Signing key for time-limited document URLs (falls back to SECRET_KEY with a
# domain-separated derivation so a URL key cannot forge JWTs).
DOCUMENT_URL_SECRET = os.getenv("DOCUMENT_URL_SECRET", "")
DOCUMENT_URL_TTL_SECONDS = int(os.getenv("DOCUMENT_URL_TTL_SECONDS", "300"))
DOCUMENT_MAX_BYTES = int(os.getenv("DOCUMENT_MAX_BYTES", str(8 * 1024 * 1024)))
# Django refuses to even read a raw request body above this limit, which would
# 500 *before* the upload handler could return a clean error. Keep it above
# DOCUMENT_MAX_BYTES so an oversized upload gets our VALIDATION_ERROR instead.
DATA_UPLOAD_MAX_MEMORY_SIZE = DOCUMENT_MAX_BYTES + (1024 * 1024)

# ---------------------------------------------------------------------------
# R21 task scheduler
# ---------------------------------------------------------------------------
# SCHEDULER_ENABLED mirrors "is a `manage.py run_scheduler` process deployed".
# It is read by the admin Jobs view and by the readiness gate; the runner itself
# does not consult it (if the process is running, the operator meant it).
SCHEDULER_ENABLED = os.getenv("SCHEDULER_ENABLED", "false").lower() == "true"
SCHEDULER_POLL_SECONDS = int(os.getenv("SCHEDULER_POLL_SECONDS", "20"))
# A job is reported stale once now - last_run_at exceeds this multiple of its
# own interval. 2x tolerates one missed tick (a long running predecessor, a
# deploy) without crying wolf, while still catching a dead scheduler.
SCHEDULER_STALE_MULTIPLIER = float(os.getenv("SCHEDULER_STALE_MULTIPLIER", "2"))

# The sandbox live preview exposes each port at https://{port}-{sandboxId}.e2b.app.
# The wildcard keeps the backend's own preview origin accepted (the frontend
# proxies /api to the backend in-sandbox, so this is not required for the
# primary dashboard preview, but it makes a direct API preview load too).
# Note: this Django version's is_same_domain() only treats a LEADING PERIOD as
# a subdomain wildcard (".e2b.app"), so both spellings are listed to cover the
# preview proxy hosts regardless of Django version.
ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,0.0.0.0,*.e2b.app,.e2b.app").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "edutrust_api",
]

MIDDLEWARE = [
    "edutrust_api.middleware.RequestIDMiddleware",
    "edutrust_api.middleware.SimpleCORSMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "edutrust_api.middleware.StructuredRequestLogMiddleware",
]

ROOT_URLCONF = "edutrust.urls"
WSGI_APPLICATION = "edutrust.wsgi.application"
ASGI_APPLICATION = "edutrust.asgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/edutrust_dev")
parsed = urlparse(DATABASE_URL)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parsed.path.lstrip("/"),
        "USER": parsed.username or "",
        "PASSWORD": parsed.password or "",
        "HOST": parsed.hostname or "",
        "PORT": str(parsed.port or 5432),
        "OPTIONS": {"options": "-c search_path=edutrust,public"},
    }
}
if parsed.query:
    # Keep simple for DEV; unix socket URLs should be supplied through host query only if needed later.
    pass

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["edutrust_api.auth.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": [],
    "EXCEPTION_HANDLER": "edutrust_api.errors.exception_handler",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.AnonRateThrottle", "rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"anon": "10000/min", "user": "10000/min"},
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "jsonish": {"format": '{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}'},
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "jsonish"}},
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
}

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True

# Transport hardening, enabled once the app is actually deployed. Kept off in
# DEV so the local http:// preview keeps working. Overridable for setups that
# terminate TLS at a proxy that already redirects (SECURE_SSL_REDIRECT=false).
SECURE_SSL_REDIRECT = os.getenv("SECURE_SSL_REDIRECT", "true" if IS_DEPLOYED else "false").lower() == "true"
SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "31536000" if IS_DEPLOYED else "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = IS_DEPLOYED
SECURE_HSTS_PRELOAD = IS_DEPLOYED
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = IS_DEPLOYED
CSRF_COOKIE_SECURE = IS_DEPLOYED
