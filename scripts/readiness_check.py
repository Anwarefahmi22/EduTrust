#!/usr/bin/env python3
"""EduTrust — production readiness check.

Verifies a *deployed* EduTrust instance, as opposed to `flow_smoke.py` which
drives the DEV business flows. Two layers:

1. **Configuration** (in-process, no network): refuses to report ready when the
   deployment runs with DEV secrets, mock providers or TLS hardening off.
2. **Live checks** (HTTP): liveness/readiness of the API, the four frontend
   routes, the same-origin `/api` proxy, security headers, and the admin seed
   state.

Usage:
    # live checks only, against a running instance
    python3 scripts/readiness_check.py --api http://localhost:8000 --web http://localhost:3000

    # configuration + live checks, inside a deployment (needs the backend env)
    APP_ENV=production ... PYTHONPATH=backend/ python3 scripts/readiness_check.py --config

Exit code 0 = ready, 1 = blocking problems, 2 = ready with warnings.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

BLOCK: list[str] = []
WARN: list[str] = []
OK: list[str] = []


def ok(msg: str) -> None:
    OK.append(msg)
    print(f"  PASS  {msg}")


def block(msg: str) -> None:
    BLOCK.append(msg)
    print(f"  BLOCK {msg}")


def warn(msg: str) -> None:
    WARN.append(msg)
    print(f"  WARN  {msg}")


def http(method: str, url: str, body: dict | None = None, token: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - diagnostics tool
        return 0, {}, str(exc)


# ---------------------------------------------------------------------------
# 1. configuration
# ---------------------------------------------------------------------------
def check_config() -> None:
    print("\n[config] runtime settings")
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "edutrust.settings")
    try:
        import django

        django.setup()
        from django.conf import settings
    except Exception as exc:  # noqa: BLE001
        block(f"settings could not load: {exc}")
        return

    deployed = getattr(settings, "IS_DEPLOYED", False)
    print(f"        APP_ENV={settings.APP_ENV} DEBUG={settings.DEBUG} deployed={deployed}")

    if not deployed:
        warn("APP_ENV is a development value — this is a DEV instance, not a production deployment")
        warn("DEV defaults allow mocked payments: no real money moves")
    if settings.DEBUG:
        block("DEBUG=true exposes tracebacks and settings on error pages")
    if getattr(settings, "MOCK_PAYMENT_PROVIDER_ENABLED", False):
        block("MOCK_PAYMENT_PROVIDER_ENABLED=true — /mock/* can confirm payments without a provider")
    if not getattr(settings, "REAL_PAYMENT_ENABLED", False):
        block("REAL_PAYMENT_ENABLED=false — no real payment provider is wired; bookings cannot be paid for real")
    if not getattr(settings, "REAL_PAYOUT_ENABLED", False):
        warn("REAL_PAYOUT_ENABLED=false — teacher payouts are manual/mock only")
    if not getattr(settings, "SECURE_SSL_REDIRECT", False):
        warn("SECURE_SSL_REDIRECT is off (only acceptable behind a redirecting proxy)")
    if not getattr(settings, "SECURE_HSTS_SECONDS", 0):
        warn("HSTS is off — set SECURE_HSTS_SECONDS once https is verified end-to-end")
    if "*" in getattr(settings, "ALLOWED_HOSTS", []):
        block("ALLOWED_HOSTS contains '*' — set the real hostnames")
    if "localhost" in getattr(settings, "ALLOWED_HOSTS", []) and deployed:
        warn("ALLOWED_HOSTS still lists localhost in a deployed environment")
    check_scheduler_config(deployed)
    check_document_storage(deployed)


def check_scheduler_config(deployed: bool) -> None:
    """Scheduler configuration (R21).

    Three distinct failures, all serious in production:
      * SCHEDULER_ENABLED=true with no runner process → enabled jobs never run,
        holds never expire, and the marketplace slowly locks up;
      * SCHEDULER_ENABLED=false in a deployed environment → nothing is
        scheduled at all, so every job depends on a human clicking Run;
      * a job paused after repeated failures, or a run abandoned mid-flight,
        → something is broken right now and needs a human.

    The last two are reported **even when SCHEDULER_ENABLED is false**: a paused
    job used to be invisible in exactly the configuration most deployments
    start from, which is the opposite of what a gate is for.
    """
    from django.conf import settings

    try:
        from edutrust_api import scheduler
    except Exception as exc:  # noqa: BLE001
        block(f"scheduler module failed to import: {exc}")
        return

    enabled = getattr(settings, "SCHEDULER_ENABLED", False)
    if enabled:
        ok(f"scheduler enabled (poll {getattr(settings, 'SCHEDULER_POLL_SECONDS', '?')}s, "
           f"stale threshold {getattr(settings, 'SCHEDULER_STALE_MULTIPLIER', 2)}x interval)")
    else:
        # Nothing is scheduled, which is a blocker in a deployment and a warning
        # in DEV — but DO NOT return here. The next checks look at the job table,
        # and that looked fine while a paused, failing job was invisible simply
        # because SCHEDULER_ENABLED was false.
        (block if deployed else warn)(
            "SCHEDULER_ENABLED=false — jobs only run via manual triggers "
            "(holds do not expire, payments are not reconciled on their own)"
        )
        for job in [j for j in scheduler.list_jobs() if j["is_enabled"]]:
            warn(f"job '{job['job_key']}' is enabled but no scheduler is configured — "
                 f"it will never run on its own")

    # abandoned runs: a job_runs row stuck in RUNNING means a runner died mid-job
    stuck = scheduler.stale_running_runs()
    for run in stuck:
        (block if deployed else warn)(
            f"job run for '{run['job_key']}' has been RUNNING since "
            f"{run['started_at']:%Y-%m-%d %H:%M} — a runner was terminated mid-job "
            f"(reconciled automatically on the next runner start)"
        )

    heartbeat = scheduler.heartbeat_status(
        stale_multiplier=getattr(settings, "SCHEDULER_STALE_MULTIPLIER", 2.0)
    )
    # paused jobs are covered by heartbeat["paused"] below regardless of the flag
    if heartbeat["enabled_jobs"] == 0:
        (warn if not deployed else block)(
            "no jobs are enabled — the scheduler process has nothing to do"
        )
    for job in heartbeat["stale"]:
        block(f"scheduler job '{job['job_key']}' is stale: last run "
              f"{job['stale_for_seconds']}s ago, interval {job['interval_seconds']}s "
              f"(> {getattr(settings, 'SCHEDULER_STALE_MULTIPLIER', 2)}x)")
    for job in heartbeat["paused"]:
        # a paused job is stopped on purpose after repeated failures: it needs a
        # human, so it blocks readiness rather than hiding in a warning
        block(f"scheduler job '{job['job_key']}' is paused after "
              f"{job['consecutive_failures']} failures — {job['last_error']}")
    if heartbeat["healthy"]:
        ok(f"scheduler heartbeat healthy ({heartbeat['enabled_jobs']} enabled job(s) on cadence)")


def check_document_storage(deployed: bool) -> None:
    """Verification-document storage (readiness §3.4).

    Section 3.4 used to read "metadata only — an operator approves a claim they
    cannot open". That is now real: uploads are stored encrypted on disk and
    opened through short-lived signed URLs. The gate checks the parts a
    deployment can silently get wrong.
    """
    from pathlib import Path

    from django.conf import settings

    driver = getattr(settings, "DOCUMENT_STORAGE_DRIVER", "local")
    if driver != "local":
        block(f"DOCUMENT_STORAGE_DRIVER={driver} is not implemented — only 'local' exists")
        return

    root = Path(getattr(settings, "DOCUMENT_STORAGE_ROOT", ".documents"))
    if not root.is_absolute():
        root = Path(settings.PROJECT_ROOT) / root
    # A storage root inside the web-served tree would expose identity documents
    # to anyone who can guess a filename, encryption or not.
    frontend = Path(settings.PROJECT_ROOT) / "frontend"
    if frontend in root.parents or root == frontend:
        block(f"DOCUMENT_STORAGE_ROOT ({root}) is inside the web-served frontend tree")
    elif (Path(settings.PROJECT_ROOT) / "frontend" / "public") in (root, *root.parents):
        block(f"DOCUMENT_STORAGE_ROOT ({root}) is inside frontend/public")
    else:
        ok(f"document storage root is outside the web tree ({root})")

    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".readiness-probe"
        probe.write_bytes(b"probe")
        probe.unlink()
        ok("document storage root is writable")
    except OSError as exc:
        (block if deployed else warn)(f"document storage root is not writable: {exc}")

    if not getattr(settings, "DOCUMENT_STORAGE_KEY", ""):
        (block if deployed else warn)(
            "DOCUMENT_STORAGE_KEY is unset — uploads fall back to a key derived "
            "from SECRET_KEY (DEV only); production refuses to encrypt"
        )
    else:
        ok("document encryption key is configured")

    if not getattr(settings, "DOCUMENT_URL_SECRET", ""):
        (warn if deployed else ok)(
            "DOCUMENT_URL_SECRET unset — signed URLs derive from SECRET_KEY with a "
            "domain-separated key (acceptable; set it to separate the two secrets)"
        )
    ok(f"document links expire after {getattr(settings, 'DOCUMENT_URL_TTL_SECONDS', '?')}s; "
       f"max upload {getattr(settings, 'DOCUMENT_MAX_BYTES', 0) // (1024 * 1024)} MB")

    # Files written before the AES-256-GCM swap are still readable, so nothing
    # breaks — but they are still encrypted with the retired construction, and
    # leaving them there is the thing the swap exists to stop. This is a warning
    # rather than a blocker because the fix is a command, not a deploy.
    try:
        from edutrust_api import document_storage

        summary = document_storage.migrate_storage_envelopes(dry_run=True)
    except Exception as exc:  # noqa: BLE001 - diagnostics tool
        warn(f"could not inspect stored document envelopes: {exc}")
        return
    legacy = summary["migrated"]  # in a dry run this counts "would migrate"
    if legacy:
        (warn)(f"{legacy} stored document(s) still use the retired EDD1 envelope — "
               f"run `manage.py migrate_documents`")
    else:
        ok("every stored document uses AES-256-GCM")


# ---------------------------------------------------------------------------
# 2. live instance
# ---------------------------------------------------------------------------
def check_api(api: str) -> None:
    print(f"\n[api] {api}")
    status, headers, body = http("GET", f"{api}/api/v1/taxonomy")
    if status == 200:
        ok("API responds 200 on a public endpoint (/api/v1/taxonomy)")
    else:
        block(f"API not serving public reads (HTTP {status}) — {body[:160]}")
        return
    try:
        data = json.loads(body)["data"]
        subjects, levels = len(data.get("subjects", [])), len(data.get("academic_levels", []))
        if subjects and levels:
            ok(f"taxonomy is seeded ({subjects} subjects, {levels} levels)")
        else:
            block("taxonomy is EMPTY — search filters in the UI cannot work (seed subjects + academic levels)")
    except Exception:  # noqa: BLE001
        block("taxonomy response is not the expected envelope")

    status, _, _ = http("GET", f"{api}/api/v1/teachers/search")
    ok(f"public teacher search responds (HTTP {status})") if status == 200 else block(f"teacher search HTTP {status}")

    # security headers on API responses
    h = {k.lower(): v for k, v in headers.items()}
    if "strict-transport-security" in h:
        ok("API sends HSTS")
    else:
        warn("API sends no HSTS header (expected when TLS is terminated upstream)")

    # admin seed state: does a platform account exist?
    status, _, body = http("POST", f"{api}/api/v1/auth/login",
                           {"identifier": "readiness-probe@invalid", "password": "x" * 20})
    if status in (400, 401):
        ok("login endpoint enforces credentials (probe rejected)")
    else:
        warn(f"unexpected login probe status {status}")
    print("        note: account existence is verified by the deployer running")
    print("        `manage.py create_platform_admin` — there is no public admin sign-up.")


def check_web(web: str) -> None:
    print(f"\n[web] {web}")
    for route in ("/", "/parent", "/teacher", "/admin"):
        status, headers, body = http("GET", f"{web}{route}")
        if status == 200 and len(body) > 500:
            ok(f"{route} renders (HTTP 200, {len(body)} bytes)")
        else:
            block(f"{route} failed (HTTP {status})")
        h = {k.lower(): v for k, v in headers.items()}
        if "x-frame-options" not in h and "content-security-policy" not in h:
            warn(f"{route} sends no X-Frame-Options/CSP (Next defaults; check the proxy)")

    status, _, body = http("GET", f"{web}/api/v1/taxonomy")
    if status == 200:
        ok("same-origin /api proxy works (browser never calls the backend host directly)")
    else:
        block(f"same-origin /api proxy failed (HTTP {status}) — the consoles cannot reach the API")

    status, _, body = http("GET", f"{web}/")
    if status == 200:
        if "Live catalogue" in body:
            ok("landing page server-fetches the live catalogue")
        else:
            warn("landing page served its offline fallback (check API_INTERNAL_BASE_URL / BACKEND_PROXY_TARGET)")


def main() -> int:
    parser = argparse.ArgumentParser(description="EduTrust production readiness check")
    parser.add_argument("--api", default=os.getenv("READINESS_API", "http://localhost:8000"))
    parser.add_argument("--web", default=os.getenv("READINESS_WEB", "http://localhost:3000"))
    parser.add_argument("--config", action="store_true", help="also evaluate runtime settings in-process")
    parser.add_argument("--skip-live", action="store_true", help="configuration checks only")
    parser.add_argument(
        "--expect",
        choices=["ready", "warnings", "not-blocked", "blocked"],
        help=(
            "assert the outcome instead of just reporting it. CI uses this so a "
            "step means something specific: a job that runs a gate and ignores "
            "its exit code proves nothing. 'not-blocked' accepts READY or "
            "READY_WITH_WARNINGS."
        ),
    )
    parser.add_argument(
        "--block-reason",
        action="append",
        default=[],
        metavar="TEXT",
        help="with --expect blocked: require every listed reason to appear in the "
             "blocker list, so a run cannot pass by being blocked for an unrelated "
             "reason. Repeatable.",
    )
    args = parser.parse_args()

    print("EduTrust readiness check")
    if args.config:
        check_config()
    if not args.skip_live:
        check_api(args.api.rstrip("/"))
        check_web(args.web.rstrip("/"))

    print(f"\n{len(OK)} pass, {len(WARN)} warn, {len(BLOCK)} block")
    if BLOCK:
        print("READINESS=BLOCKED")
        for b in BLOCK:
            print(f"  - {b}")
        outcome, code = "blocked", 1
    elif WARN:
        print("READINESS=READY_WITH_WARNINGS")
        for w in WARN:
            print(f"  - {w}")
        outcome, code = "warnings", 2
    else:
        print("READINESS=READY")
        outcome, code = "ready", 0

    if args.expect:
        accepted = {
            "ready": {"ready"},
            "warnings": {"warnings"},
            "not-blocked": {"ready", "warnings"},
            "blocked": {"blocked"},
        }[args.expect]
        if outcome not in accepted:
            print(f"\nEXPECTATION_FAILED — expected {args.expect}, got {outcome}")
            return 1
        missing = [r for r in args.block_reason if not any(r in b for b in BLOCK)]
        if missing:
            print(f"\nEXPECTATION_FAILED — blocked, but not for: {', '.join(missing)}")
            return 1
        print(f"EXPECTATION_MET — {args.expect}")
        return 0
    return code


if __name__ == "__main__":
    raise SystemExit(main())
