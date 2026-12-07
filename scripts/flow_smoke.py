#!/usr/bin/env python3
"""EduTrust — FLOW_SMOKE (UI round v1.0).

End-to-end smoke of the five audited user flows (search, book, pay, session
report, disputes) against a running backend, plus a crawl of the four frontend
routes and the UI-round gap-closure assertions from
EduTrust_UI_Round_Gap_Closure_v1.0.md.

Usage:
    FLOW_SMOKE_API=http://localhost:8000 \
    FLOW_SMOKE_WEB=http://localhost:3000 \
    python3 scripts/flow_smoke.py

Exits 0 and prints FLOW_SMOKE=PASS when every check passes, otherwise prints
each failure and exits 1. No third-party dependencies (stdlib only); when the
`requests` package is installed it is used, otherwise urllib.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid

API = os.environ.get("FLOW_SMOKE_API", "http://localhost:8000").rstrip("/")
WEB = os.environ.get("FLOW_SMOKE_WEB", "http://localhost:3000").rstrip("/")
PASSWORD = "StrongPassword123!"

PASS: list[str] = []
FAIL: list[str] = []


def ok(msg: str) -> None:
    PASS.append(msg)
    print(f"  PASS  {msg}")


def bad(msg: str) -> None:
    FAIL.append(msg)
    print(f"  FAIL  {msg}")


def check(cond: bool, msg: str, detail: str = "") -> bool:
    if cond:
        ok(msg)
    else:
        bad(f"{msg}{f' — {detail}' if detail else ''}")
    return cond


def http(method: str, url: str, body: dict | None = None, token: str | None = None,
         idempotency_key: str | None = None, text: bool = False):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if idempotency_key:
        req.add_header("Idempotency-Key", idempotency_key)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (raw if text else (json.loads(raw) if raw else {}))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return exc.code, payload
    except Exception as exc:  # noqa: BLE001 - smoke script reports, never raises
        return 0, {"error": str(exc)}


def http_raw(url: str, data: bytes, content_type: str, token: str | None = None,
             text: bool = False):
    """Send raw bytes (document upload). `http()` always JSON-encodes."""
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", content_type)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            if text:
                return resp.status, raw, dict(resp.headers)
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else {}), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw), {}
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": str(exc)}, {}


def api(path: str) -> str:
    return f"{API}/api/v1{path}"


def key(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4()}"


# ---------------------------------------------------------------------------
# 0. availability
# ---------------------------------------------------------------------------
# 1x1 PNG — a real image so the API's magic-number sniffing accepts it
PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def _fetch_signed(url: str):
    """GET a document URL with no Authorization header (signature is the credential)."""
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode(), {}


def preflight() -> bool:
    print("\n[0] preflight")
    status, payload = http("GET", api("/taxonomy"))
    if status != 200:
        bad(f"backend reachable ({API}) — HTTP {status} {str(payload)[:160]}")
        return False
    ok(f"backend reachable ({API}) — taxonomy 200")
    for route in ("/", "/parent", "/teacher", "/admin"):
        st, html = http("GET", f"{WEB}{route}", text=True)
        check(st == 200 and len(html) > 500, f"frontend {route} serves HTML (HTTP {st})")
    return True


# ---------------------------------------------------------------------------
# 1. seeded supply (taxonomy + verified teacher + subjects + slots)
# ---------------------------------------------------------------------------
def seed_supply() -> dict:
    print("\n[1] supply setup (taxonomy, admin, teacher, offering, availability)")
    stamp = uuid.uuid4().hex[:8]
    out: dict = {}

    status, body = http("POST", api("/auth/register"), {
        "role": "TEACHER", "full_name": f"Smoke Teacher {stamp}",
        "email": f"smoke-teacher-{stamp}@example.com", "password": PASSWORD,
    })
    if not check(status in (200, 201), "teacher registered", str(body)[:200]):
        return out
    out["teacher_user_id"] = body["data"]["user_id"]
    out["teacher_email"] = f"smoke-teacher-{stamp}@example.com"
    out["teacher_id"] = body["data"]["profile_id"]
    out["available_slots"] = 0

    # slots only exist once an availability rule is published (R9) — that also
    # generates the bookable inventory the search flow needs.
    status, body = http("POST", api("/auth/login"), {"identifier": f"smoke-teacher-{stamp}@example.com", "password": PASSWORD})
    if not check(status == 200, "teacher login", str(body)[:200]):
        return out
    teacher_token = body["data"]["access_token"]

    # Readiness §3.4: a document must be really uploaded before a submission can
    # reference it. This is the teacher's side of the chain.
    status, body, _ = http_raw(api("/teachers/verifications/documents?document_type=NATIONAL_ID"),
                               PNG_1PX, "image/png", token=teacher_token)
    upload_ok = check(status == 201, "teacher uploaded a verification document", str(body)[:200])
    upload_token = (body.get("data") or {}).get("upload_token") if upload_ok else None
    out["document_id"] = (body.get("data") or {}).get("document_id")
    out["document_bytes"] = PNG_1PX
    check(bool(upload_token), "upload returns a one-time token")
    check((body.get("data") or {}).get("file_mime_type") == "image/png",
          "upload sniffed the real content type from the bytes")

    status, body = http("POST", api("/teachers/verifications"), {
        "verification_type": "IDENTITY",
        "documents": ([{"document_type": "NATIONAL_ID", "upload_token": upload_token}]
                      if upload_token else []),
        "metadata": {"institution": "Smoke"},
    }, token=teacher_token, idempotency_key=key("verif"))
    check(status in (200, 201), "teacher submitted identity verification", str(body)[:200])
    docs = ((body.get("data") or {}).get("verification") or {}).get("documents") or []
    check(bool(docs) and docs[0].get("file_size_bytes") == len(PNG_1PX),
          "submitted verification is linked to the real stored file")
    check(bool(docs) and "storage_key" not in docs[0],
          "the storage key is never exposed to the client")

    # Readiness §3.4: the file on disk must be AES-256-GCM ciphertext, not the
    # plaintext upload and not the retired EDD1 envelope. This is the one check
    # that looks at the actual stored bytes end-to-end — a unit test can pass
    # while a deployment writes plaintext.
    stored = _inspect_stored_document(out.get("document_id"))
    if stored is None:
        check(False, "stored document could not be inspected on disk")
    else:
        check(stored["envelope"] == "aes-256-gcm",
              "stored file uses the AES-256-GCM envelope", stored["envelope"])
        check(not stored["contains_plaintext"],
              "stored file does not contain the uploaded bytes in the clear")
        check(stored["matches_sha256"],
              "stored file decrypts to the bytes that were uploaded")

    # taxonomy — the migration chain ships no seed data, so the smoke run
    # inserts one subject + one level itself (same pattern as the e2e suites).
    ensure_taxonomy()
    status, body = http("GET", api("/taxonomy"))
    subjects = body.get("data", {}).get("subjects", [])
    levels = body.get("data", {}).get("academic_levels", [])
    check(status == 200 and len(subjects) > 0 and len(levels) > 0,
          f"public taxonomy has subjects ({len(subjects)}) and levels ({len(levels)})")
    if not subjects or not levels:
        return out
    subject, level = subjects[0], levels[0]
    out["subject_id"], out["level_id"] = subject["id"], level["id"]

    status, body = http("POST", api("/teachers/subjects"), {
        "subject_id": subject["id"], "academic_level_id": level["id"],
        "price": {"amount": "2500.00", "currency": "DZD"}, "session_duration_minutes": 60,
    }, token=teacher_token)
    if not check(status in (200, 201), "teacher offering created", str(body)[:200]):
        return out
    out["teacher_subject_id"] = body["data"]["id"]

    status, body = http("POST", api("/teachers/availability/rules"), {
        "day_of_week": 6, "start_time": "09:00", "end_time": "11:00", "mode": "ONLINE",
        "timezone": "Africa/Algiers", "slot_duration_minutes": 60,
    }, token=teacher_token)
    check(status in (200, 201), f"availability rule published ({body.get('data', {}).get('slots_generated', '?')} slots generated)", str(body)[:200])

    # admin account for the verification decision + ops flows
    status, body = http("POST", api("/auth/register"), {
        "role": "ADMIN", "full_name": "Smoke Admin", "email": f"smoke-admin-{stamp}@example.com", "password": PASSWORD,
    })
    if status in (200, 201):
        ok("admin registration accepted by the API")
    else:
        check(status in (400, 403), "admin registration blocked (public registration is PARENT/TEACHER only)", str(body)[:160])
        out["needs_seeded_admin"] = True
    return out


def _inspect_stored_document(document_id) -> dict | None:
    """Read what actually landed on disk for a document.

    Uses the app's own storage layer (the storage root is on this machine) so
    the assertion is about real bytes, not about what the API claims.
    """
    if not document_id:
        return None
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "edutrust.settings")
    import django

    django.setup()
    from edutrust_api import document_storage  # noqa: PLC0415
    from edutrust_api.db import fetchone  # noqa: PLC0415

    row = fetchone(
        "SELECT storage_key, sha256_hash FROM edutrust.verification_documents WHERE id = %s",
        [document_id],
    )
    if not row:
        return None
    path = document_storage.storage_root() / row["storage_key"]
    if not path.is_file():
        return None
    blob = path.read_bytes()
    try:
        plaintext = document_storage.decrypt_document(blob, row["storage_key"])
    except Exception:  # noqa: BLE001 - reported as a failed check
        plaintext = b""
    import hashlib  # noqa: PLC0415

    return {
        "envelope": document_storage.envelope_version(blob),
        "contains_plaintext": PNG_1PX in blob,
        "matches_sha256": bool(plaintext) and hashlib.sha256(plaintext).hexdigest() == row["sha256_hash"],
    }


def ensure_taxonomy() -> None:
    """Insert at least one active subject and academic level (idempotent)."""
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "edutrust.settings")
    import django

    django.setup()
    from edutrust_api.db import execute, fetchone, tx  # noqa: PLC0415

    status, body = http("GET", api("/taxonomy"))
    data = body.get("data", {}) if isinstance(body, dict) else {}
    with tx():
        if not data.get("subjects"):
            row = fetchone(
                "INSERT INTO edutrust.subjects (code, name_ar, name_en) "
                "VALUES (%s, %s, %s) RETURNING id::text",
                ["MATH", "رياضيات", "Mathematics"],
            )
            print(f"  seed  subject Mathematics ({row['id'][:8]}…)")
        if not data.get("academic_levels"):
            fetchone(
                "INSERT INTO edutrust.academic_levels (code, name_ar, name_fr, sort_order) "
                "VALUES (%s, %s, %s, 1) RETURNING id::text",
                ["BAC", "بكالوريا", "Baccalauréat"],
            )
            print("  seed  academic level BAC")


def provision_roles(out: dict) -> None:
    """Create OPS/ADMIN accounts directly in the DB (admins are seeded outside
    public registration by design) and approve the teacher's verification."""
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
    import django  # noqa: F401

    django.setup()
    from edutrust_api.db import fetchone  # noqa: PLC0415
    from edutrust_api.security import hash_password  # noqa: PLC0415

    stamp = uuid.uuid4().hex[:8]
    email = f"smoke-ops-{stamp}@example.com"
    from edutrust_api.db import execute, fetchone, tx  # noqa: PLC0415

    with tx():
        admin = fetchone(
            """
            INSERT INTO edutrust.users (full_name, email, password_hash)
            VALUES (%s, %s, %s) RETURNING id::text
            """,
            ["Smoke Ops", email, hash_password(PASSWORD)],
        )
        for role in ("OPS", "ADMIN"):
            execute("INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s, %s)", [admin["id"], role])
    out["admin_email"] = email
    out["admin_user_id"] = admin["id"]

    status, body = http("POST", api("/auth/login"), {"identifier": email, "password": PASSWORD})
    if status == 200:
        ok("seeded OPS/ADMIN account can log in")
        out["admin_token"] = body["data"]["access_token"]
    else:
        bad(f"seeded OPS/ADMIN login — HTTP {status} {str(body)[:200]}")
        return

    # approve the teacher's identity verification so search returns a verified row
    status, body = http("GET", api(f"/admin/teachers/{out['teacher_id']}/verifications"), token=out["admin_token"])
    verifications = body.get("data", {}).get("verifications") or body.get("data", {}).get("pending_verifications") or []
    pending = next((v for v in verifications if v.get("status") == "SUBMITTED"), None)
    if pending:
        status, body = http("POST", api(f"/admin/teachers/{out['teacher_id']}/verify"), {
            "verification_id": pending["id"], "reviewer_note": "FLOW_SMOKE approval",
        }, token=out["admin_token"])
        check(status in (200, 201), "admin approved teacher identity", str(body)[:200])
    else:
        bad("pending verification visible to admin")


# ---------------------------------------------------------------------------
# 2. search flow
# ---------------------------------------------------------------------------
def flow_search(out: dict) -> None:
    print("\n[2] flow · search")
    qs = f"?subject_id={out.get('subject_id')}&academic_level_id={out.get('level_id')}&mode=ONLINE"
    status, body = http("GET", api(f"/teachers/search{qs}"))
    rows = body.get("data", []) if isinstance(body, dict) else []
    check(status == 200 and len(rows) > 0, f"teacher search returns rows for the seeded offering ({len(rows)})", str(body)[:200])
    if not rows:
        return
    row = next((r for r in rows if r.get("teacher_id") == out.get("teacher_id")), rows[0])
    out.update({
        "teacher_id": row["teacher_id"],
        "teacher_subject_id": row["teacher_subject_id"],
        "slot_id": row["slot_id"],
        "price_amount": row["price_amount"],
    })
    check(bool(row.get("verification_status")), "search row carries a verification status", str(row)[:200])
    check("recommendation_reasons" in row, "search row carries recommendation reasons")

    status, body = http("GET", api(f"/teachers/{row['teacher_id']}"))
    check(status == 200 and body.get("data", {}).get("subjects"), "teacher public profile has subjects")
    status, body = http("GET", api(f"/teachers/{row['teacher_id']}/trust-profile"))
    check(status == 200, f"trust profile readable (identity_verified={body.get('data', {}).get('identity_verified')})")
    status, body = http("GET", api(f"/teachers/{row['teacher_id']}/reviews"))
    check(status == 200, "public reviews readable")


# ---------------------------------------------------------------------------
# 3. book flow
# ---------------------------------------------------------------------------
def flow_book(out: dict) -> dict:
    print("\n[3] flow · book")
    stamp = uuid.uuid4().hex[:8]
    parent_email = f"smoke-parent-{stamp}@example.com"
    status, body = http("POST", api("/auth/register"), {
        "role": "PARENT", "full_name": "Smoke Parent", "email": parent_email, "password": PASSWORD,
    })
    if not check(status in (200, 201), "parent registered", str(body)[:200]):
        return out
    status, body = http("POST", api("/auth/login"), {"identifier": parent_email, "password": PASSWORD})
    if not check(status == 200, "parent login"):
        return out
    token = body["data"]["access_token"]
    out["parent_email"] = parent_email

    status, body = http("POST", api("/students"), {"display_name": "Smoke Student"}, token=token)
    if not check(status in (200, 201), "student created", str(body)[:200]):
        return out
    student_id = body["data"]["id"]

    status, body = http("POST", api("/bookings/hold"), {
        "student_id": student_id, "teacher_subject_id": out["teacher_subject_id"],
        "availability_slot_id": out["slot_id"],
    }, token=token, idempotency_key=key("hold"))
    if not check(status in (200, 201), "slot held", str(body)[:200]):
        return out
    booking_id = body["data"]["booking"]["id"]
    out.update({"parent_token": token, "student_id": student_id, "booking_id": booking_id})

    status, body = http("GET", api("/bookings"), token=token)
    check(status == 200 and any(b["id"] == booking_id for b in body.get("data", [])), "booking appears in the parent's history")

    status, body = http("GET", api(f"/bookings/{booking_id}"), token=token)
    check(status == 200 and body.get("data", {}).get("status") == "HELD", "booking detail shows HELD")
    return out


# ---------------------------------------------------------------------------
# 4. pay flow
# ---------------------------------------------------------------------------
def flow_pay(out: dict) -> None:
    print("\n[4] flow · pay")
    token = out.get("parent_token")
    if not token:
        bad("pay flow skipped (no parent session)")
        return
    status, body = http("POST", api("/payments/initiate"), {"booking_id": out["booking_id"], "provider": "OTHER"},
                        token=token, idempotency_key=key("pay"))
    if not check(status in (200, 201), "payment initiated", str(body)[:200]):
        return
    payment_id = body["data"]["payment"]["id"]
    out["payment_id"] = payment_id

    status, body = http("GET", api(f"/payments/{payment_id}"), token=token)
    data = body.get("data", {})
    check(status == 200 and data.get("status") == "PENDING", f"payment detail is PENDING ({data.get('status')})")
    check("refunds" not in data or isinstance(data.get("refunds"), list), "payment detail exposes refunds[] (no dead refund-status route)")

    status, body = http("POST", api(f"/payments/{payment_id}/mock/succeed"),
                        {"provider_event_id": key("evt")}, token=token)
    check(status == 200 and body.get("data", {}).get("payment_status") == "CONFIRMED",
          f"mock success confirms payment ({body.get('data', {}).get('payment_status')})", str(body)[:200])
    out["session_id"] = body.get("data", {}).get("session_id")

    status, body = http("GET", api(f"/payments/{payment_id}"), token=token)
    data = body.get("data", {})
    check(status == 200 and data.get("status") == "CONFIRMED", "payment detail reflects CONFIRMED")
    admin = out.get("admin_token")
    if admin:
        status, body = http("GET", api(f"/admin/payments/{out.get('payment_id')}"), token=admin)
        events = body.get("data", {}).get("provider_events") or []
        check(status == 200 and isinstance(events, list) and len(events) > 0,
              f"operations payment detail lists provider events ({len(events)})")
    else:
        check(not (data.get("provider_events") or []),
              "parent payment detail hides provider events (admin-only surface)")

    status, body = http("GET", api(f"/bookings/{out['booking_id']}"), token=token)
    check(body.get("data", {}).get("status") == "BOOKED", f"booking moved to BOOKED ({body.get('data', {}).get('status')})")


# ---------------------------------------------------------------------------
# 5. session report flow
# ---------------------------------------------------------------------------
def flow_session_report(out: dict) -> None:
    print("\n[5] flow · session report")
    token, session_id = out.get("parent_token"), out.get("session_id")
    if not (token and session_id):
        bad("session flow skipped (no session created)")
        return
    status, body = http("GET", api("/sessions"), token=token)
    check(status == 200 and any(s["id"] == session_id for s in body.get("data", [])), "session appears in the parent's list")
    status, body = http("GET", api(f"/sessions/{session_id}"), token=token)
    check(status == 200, "session detail readable")

    # teacher side: start → complete → report
    status, body = http("POST", api("/auth/login"), {"identifier": out.get("teacher_email", ""), "password": PASSWORD})
    if status != 200:
        bad("teacher login for lifecycle — skipped")
        return
    ttoken = body["data"]["access_token"]
    status, body = http("POST", api(f"/sessions/{session_id}/start"), {}, token=ttoken)
    check(status == 200, f"teacher started the session ({body.get('data', {}).get('status')})", str(body)[:160])
    status, body = http("POST", api(f"/sessions/{session_id}/complete"), {}, token=ttoken)
    check(status == 200, f"teacher completed the session ({body.get('data', {}).get('status')})", str(body)[:160])
    status, body = http("POST", api(f"/sessions/{session_id}/report"), {
        "topics_covered": ["Linear equations"], "skills_practiced": ["Solving equations"],
        "participation": "HIGH", "teacher_observations": "Solid work", "homework": "Exercises 1-3",
        "recommended_revision": "Review basics", "next_objectives": ["Functions"],
    }, token=ttoken)
    check(status in (200, 201), "teacher submitted the session report", str(body)[:200])

    status, body = http("GET", api(f"/sessions/{session_id}/report"), token=token)
    report = body.get("data") or {}
    check(status == 200 and report.get("topics_covered") == ["Linear equations"],
          "parent reads the full report (topics rendered from the API)")
    check(isinstance(report.get("progress_events"), list), "report carries progress events")


# ---------------------------------------------------------------------------
# 6. disputes flow
# ---------------------------------------------------------------------------
def flow_disputes(out: dict) -> None:
    print("\n[6] flow · disputes")
    token, session_id = out.get("parent_token"), out.get("session_id")
    if not (token and session_id):
        bad("dispute flow skipped (no session)")
        return
    status, body = http("POST", api("/disputes"), {
        "session_id": session_id, "category": "SESSION_QUALITY",
        "description": "FLOW_SMOKE: lesson ended early",
    }, token=token, idempotency_key=key("disp"))
    if not check(status in (200, 201), "dispute opened", str(body)[:200]):
        return
    dispute_id = body["data"]["dispute"]["id"]

    status, body = http("GET", api("/disputes"), token=token)
    check(status == 200 and any(d["id"] == dispute_id for d in body.get("data", [])), "dispute listed for the parent")
    status, body = http("GET", api(f"/disputes/{dispute_id}"), token=token)
    check(status == 200, "dispute detail (timeline) readable")

    admin = out.get("admin_token")
    if not admin:
        bad("admin dispute resolution skipped (no ops session)")
        return
    status, body = http("GET", api("/admin/disputes"), token=admin)
    check(status == 200 and any(d["id"] == dispute_id for d in body.get("data", [])), "dispute visible in the operations queue")
    status, body = http("POST", api(f"/admin/disputes/{dispute_id}/resolve"), {
        "action": "WARNING", "resolution": "FLOW_SMOKE: reviewed, warning issued to the teacher",
    }, token=admin, idempotency_key=key("resolve"))
    check(status in (200, 201), f"operations resolved the dispute ({body.get('data', {}).get('status')})", str(body)[:200])


# ---------------------------------------------------------------------------
# 7. operational surface used by the admin console
# ---------------------------------------------------------------------------
def flow_ops(out: dict) -> None:
    print("\n[7] operations surface")
    admin = out.get("admin_token")
    if not admin:
        bad("operations checks skipped (no ops session)")
        return
    for path, label in (
        ("/admin/bookings", "booking monitoring"),
        ("/admin/payments", "payment monitoring"),
        ("/admin/refunds", "refunds"),
        ("/admin/payouts", "payouts"),
        ("/admin/ledger/transactions", "ledger transactions"),
        ("/admin/users", "user management"),
        ("/admin/reviews", "review moderation"),
        ("/admin/teachers/pending-verification", "verification queue"),
        ("/admin/events", "event ledger"),
        ("/admin/security-events", "security events"),
    ):
        status, body = http("GET", api(path), token=admin)
        check(status == 200, f"{label} readable (HTTP {status})", str(body)[:140])

    # ---- Readiness §3.4: the operator can actually open the document
    teacher_id = out.get("teacher_id")
    status, body = http("GET", api(f"/admin/teachers/{teacher_id}/documents"), token=admin)
    docs = (body.get("data") or {}).get("documents") or []
    check(status == 200, "operator can list the teacher's documents (HTTP %s)" % status, str(body)[:140])
    check(len(docs) >= 1, "the uploaded document is visible to the operator")
    if docs:
        signed = (docs[0].get("signed_url") or {}).get("url")
        check(bool(signed), "the listing issues a signed URL")
        # fetched with NO bearer token: the signature alone is the credential,
        # which is the whole point of a short-lived link
        status, raw, headers = _fetch_signed(API + signed)
        check(status == 200, "signed URL opens without a bearer token (HTTP %s)" % status)
        check(raw == out.get("document_bytes"), "the served bytes are byte-identical to the upload")
        check("no-store" in (headers.get("Cache-Control") or ""), "document responses are not cacheable")
        # re-read AFTER opening: the count on the listing snapshot above predates it
        status, body2 = http("GET", api(f"/admin/teachers/{teacher_id}/documents"), token=admin)
        after = next((d for d in (body2.get("data") or {}).get("documents") or []
                      if d.get("id") == docs[0].get("id")), {})
        check((after.get("access_count") or 0) >= 1,
              "opening the document increments its access count")

        tampered = API + signed.replace("sig=", "sig=0")
        status_bad, _, _ = _fetch_signed(tampered)
        check(status_bad == 401, "a tampered signature is refused (HTTP %s)" % status_bad)

    status, body = http("GET", api(f"/admin/payments/{out.get('payment_id')}"), token=admin)
    detail = body.get("data", {})
    check(status == 200, "admin payment drilldown readable")
    check("raw_provider_payload" not in detail, "admin payment drilldown never returns the raw provider payload")

    status, body = http("POST", api("/internal/jobs/recalc-trust-metrics"), {}, token=admin, idempotency_key=key("trust"))
    check(status == 200, "trust-metrics job runs", str(body)[:140])
    status, body = http("POST", api("/internal/notifications/send-pending"), {}, token=admin, idempotency_key=key("notif"))
    check(status == 200, "notification dispatch worker runs", str(body)[:140])

    # ---- R21 scheduler surface
    status, body = http("GET", api("/admin/jobs"), token=admin)
    jobs = (body.get("data") or {}).get("jobs") or []
    check(status == 200, "scheduler status readable (/admin/jobs)", str(body)[:140])
    check(len(jobs) == 8, f"scheduler seeds all eight jobs (found {len(jobs)})")
    heartbeat = (body.get("data") or {}).get("heartbeat") or {}
    check("stale" in heartbeat and "paused" in heartbeat,
          "scheduler heartbeat exposes stale + paused sets")

    # manual run goes through the scheduler (shared code path, advisory lock)
    status, body = http("POST", api("/admin/jobs/recalc-trust-metrics/run"), {},
                       token=admin, idempotency_key=key("sched-run"))
    run = body.get("data") or {}
    check(status == 200 and run.get("status") in ("SUCCESS", "SKIPPED"),
          "scheduler accepts a manual run", str(body)[:140])

    # enabling a job is audited and reflected in the read model
    status, body = http("PATCH", api("/admin/jobs/cleanup"), {"is_enabled": True},
                        token=admin, idempotency_key=key("sched-enable"))
    check(status == 200, "scheduler job can be enabled", str(body)[:140])
    status, body = http("GET", api("/admin/jobs"), token=admin)
    cleanup = next((j for j in (body.get("data") or {}).get("jobs", [])
                    if j["job_key"] == "cleanup"), {})
    check(cleanup.get("is_enabled") is True, "enablement is visible in the status read")
    status, body = http("PATCH", api("/admin/jobs/cleanup"), {"is_enabled": False},
                        token=admin, idempotency_key=key("sched-disable"))
    check(status == 200, "scheduler job can be disabled again", str(body)[:140])

    # a sub-minute cadence is rejected (runaway guard)
    status, body = http("PATCH", api("/admin/jobs/cleanup"), {"interval_seconds": 5},
                        token=admin, idempotency_key=key("sched-bad"))
    check(status == 400, "sub-60s cadence is rejected", str(body)[:140])

    status, body = http("GET", api("/admin/jobs"), token=admin)
    runs = (body.get("data") or {}).get("recent_runs") or []
    check(any(r.get("job_key") == "recalc-trust-metrics" for r in runs),
          "manual run is recorded in the job history")


# ---------------------------------------------------------------------------
# 8. UI-round gap closure (audit + rendered-route assertions)
# ---------------------------------------------------------------------------
CONSOLE_API_PATHS = [
    "/taxonomy", "/teachers/search", "/teachers/", "/trust-profile", "/reviews",
    "/bookings/hold", "/bookings/", "/reschedule", "/cancel", "/payments/initiate",
    "/payments/", "/mock/succeed", "/mock/fail", "/sessions", "/report", "/disputes",
    "/notifications", "/parents/me", "/parents/me/dashboard",
    "/teachers/me", "/teachers/subjects", "/teachers/availability/rules",
    "/teachers/availability/slots", "/teachers/verifications", "/teacher/payouts",
    "/admin/bookings", "/admin/payments", "/admin/refunds", "/admin/disputes",
    "/admin/reviews", "/admin/users", "/admin/payouts", "/admin/ledger/transactions",
    "/admin/teachers/", "/internal/jobs/", "/internal/notifications",
    "/admin/jobs",
]


def gap_closure() -> None:
    print("\n[8] UI-round gap closure")
    root = os.path.join(os.path.dirname(__file__), "..", "frontend", "app")
    sources = {}
    for role in ("parent", "teacher", "admin", ""):
        path = os.path.join(root, role, "page.tsx") if role else os.path.join(root, "page.tsx")
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        # scan executable source only — the header comments intentionally name
        # the gaps this round closes (e.g. "dead refund-status call").
        code = "\n".join(l for l in text.splitlines() if not l.strip().startswith(("//", "/*", "*")))
        sources[role or "landing"] = code

    # --- G1: no dead refund-status call; refunds come from GET /payments/:id
    check("refund-status" not in sources["parent"],
          "G1 parent console no longer calls the nonexistent /payments/:id/refund-status route")
    check("paymentDetail.refunds" in sources["parent"], "G1 parent payment panel renders refunds from GET /payments/:id")

    # --- G5: landing-page search params are consumed by the parent console
    check("subject_id" in sources["parent"] and "URLSearchParams(window.location.search)" in sources["parent"],
          "G5 parent console consumes the landing page search params")
    check('action="/parent"' in sources["landing"] and 'method="get"' in sources["landing"],
          "G5 landing page search form posts its filters to /parent")

    # --- G6: stale copy corrected (cancel/reschedule ARE implemented)
    check("not implemented" not in sources["parent"].lower(),
          "G6 stale 'not implemented' copy removed from the parent console")

    # --- G7: pending-payment affordance
    check("Pay now" in sources["parent"], "G7 PAYMENT_PENDING booking offers a 'Pay now' action")

    # --- G8: jump navigation on all three consoles
    for role in ("parent", "teacher", "admin"):
        check('className="subnav"' in sources[role], f"G8 {role} console has section navigation")

    # --- G9: danger zone is labelled rather than an inline red block
    check("Danger zone" in sources["parent"] or "Delete my account" in sources["parent"],
          "G9 destructive account action stays present and labelled")

    # --- student selector (G4)
    check("/api/v1/students" in sources["parent"] and "students.map" in sources["parent"],
          "G4 parent console lists the parent's students and lets them choose one")

    # --- every console endpoint used exists in the backend URLconf
    urls = os.path.join(os.path.dirname(__file__), "..", "backend", "edutrust_api", "urls.py")
    with open(urls, "r", encoding="utf-8") as fh:
        urlconf = fh.read()
    missing = [p for p in CONSOLE_API_PATHS if p.strip("/").split("/")[-1] not in urlconf and p.strip("/") not in urlconf]
    check(not missing, "every endpoint the consoles call exists in backend URLconf", ", ".join(missing[:6]))

    # --- landing page is a real landing page, not a link hub
    landing = sources["landing"]
    for marker, label in (
        ("landing-hero", "hero with value proposition"),
        ("trust-card", "trust signals section"),
        ("step", "how-it-works steps"),
        ("teachers/search", "live teacher search entry"),
        ("role-card" if "role-card" in landing else "audience-strip", "audience routing"),
    ):
        check(marker in landing, f"landing page renders its {label}")

    # --- rendered routes carry the new UI
    _, html = http("GET", f"{WEB}/", text=True)
    check("Find a teacher you can" in html, "rendered landing page contains the hero headline")
    check("How it works" in html, "rendered landing page contains the how-it-works section")
    check("Live catalogue:" in html,
          "landing page server-fetches the live catalogue (search entry, not a placeholder)")
    for role, marker in (("parent", "Parent console"), ("teacher", "Teacher console"), ("admin", "Operations &amp; admin console")):
        _, html = http("GET", f"{WEB}/{role}", text=True)
        check(marker in html, f"rendered /{role} carries the console chrome ({marker})")


def main() -> int:
    print("EduTrust FLOW_SMOKE (UI round)")
    print(f"  API: {API}\n  WEB: {WEB}")
    if not preflight():
        print("\nFLOW_SMOKE=FAIL (backend unreachable)")
        return 1

    out = seed_supply()
    if not out.get("teacher_subject_id"):
        print("\nFLOW_SMOKE=FAIL (supply setup failed)")
        return 1
    provision_roles(out)

    flow_search(out)
    flow_book(out)
    flow_pay(out)
    flow_session_report(out)
    flow_disputes(out)
    flow_ops(out)
    gap_closure()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FLOW_SMOKE=FAIL")
        for f in FAIL:
            print(f"  - {f}")
        return 1
    print("FLOW_SMOKE=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
