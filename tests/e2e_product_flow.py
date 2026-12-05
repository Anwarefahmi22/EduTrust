"""Product-flow E2E — the complete parent journey against the live DEV API.

Covers, in one continuous scenario chain (no unit-test shortcuts):
  P1  Teacher onboarding + identity verification (VS7) until IDENTITY_VERIFIED
  P1b Control teacher (unverified) to prove the distinction is observable
  P2  Parent finds the verified teacher via public search + trust profile
  P3  Booking hold + mock payment (VS1/VS2) -> booking BOOKED, session SCHEDULED
  P4  Session start/complete (VS3) -> booking COMPLETED via DB trigger
  P5  Verified review (VS4) + admin moderation FLAG/RESTORE (VS6)
  P6  Payout processing (VS5, MANUAL_OPS/MOCK) -> PAID
  P7  Second booking + parent dispute (VS4) + admin resolution with
      FULL_REFUND (VS9) + refund lifecycle to SUCCEEDED (VS8)
  P8  Event-ledger + financial sanity assertions

Established E2E pattern (VS2-VS10/R7): isolated temporary PostgreSQL cluster +
full migration chain + Django dev server + scripted HTTP scenario checks +
direct-SQL state assertions. DEV mock only: no real payment, no real payout,
no credentials, no production exposure.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parent.parent
# Django settings must be importable in the main process for make_password()
# (same convention as the VS8 E2E); all settings have safe DEV defaults.
sys.path.insert(0, str(REPO / "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "edutrust.settings")
os.environ.setdefault("SECRET_KEY", "pf-e2e-secret")
os.environ.setdefault("JWT_SECRET", "pf-e2e-jwt-secret-with-at-least-32-bytes")
PG_BIN = os.environ.get("PG_BIN", "/home/user/.venv-edutrust/lib/python3.11/site-packages/pgserver/pginstall/bin")
PY = sys.executable or "python3"
BASE = Path(f"/tmp/product_flow_e2e_{os.getpid()}")
PORT = int(os.environ.get("PF_E2E_PGPORT", "55501"))
API_PORT = int(os.environ.get("PF_E2E_APIPORT", "8113"))
API = f"http://127.0.0.1:{API_PORT}"
DB = "edutrust_e2e"
PASSWORD = "StrongPassword123!"

_results: list[tuple[str, str, bool, str]] = []


def check(scenario: str, desc: str, ok: bool, detail: str = "") -> None:
    _results.append((scenario, desc, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {desc}" + (f" — {detail}" if detail and not ok else ""), flush=True)


def psql(sql: str) -> str:
    out = subprocess.run(
        [f"{PG_BIN}/psql", "-h", str(BASE / "socket"), "-p", str(PORT), DB, "-tA", "-c", sql],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def api(method: str, path: str, token: str | None = None, body: dict | None = None,
        idem: str | None = None, params: dict | None = None) -> tuple[int, dict]:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if idem:
        headers["Idempotency-Key"] = idem
    r = requests.request(method, API + path, json=body, headers=headers, params=params, timeout=15)
    try:
        payload = r.json()
    except ValueError:
        payload = {"_raw": r.text}
    return r.status_code, payload


def data_of(payload: dict) -> object:
    return payload.get("data")


def register_and_login(role: str, prefix: str) -> str:
    email = f"{prefix}-{uuid.uuid4()}@example.com"
    st, _ = api("POST", "/api/v1/auth/register", body={"role": role, "full_name": f"{role} {prefix}", "email": email, "password": PASSWORD})
    assert st == 201, f"register {role} failed: {st}"
    st, payload = api("POST", "/api/v1/auth/login", body={"identifier": email, "password": PASSWORD})
    assert st == 200, f"login {role} failed: {st}"
    return payload["data"]["access_token"]


def event_count(event_type: str, entity_id: str | None = None) -> int:
    where = f" AND entity_id='{entity_id}'" if entity_id else ""
    return int(psql(f"SELECT count(*) FROM edutrust.event_ledger WHERE event_type='{event_type}'{where}"))


def seed_admin_ops() -> tuple[str, str]:
    from django.contrib.auth.hashers import make_password
    pwd = make_password(PASSWORD)
    admin_email, ops_email = f"admin-pf-e2e-{uuid.uuid4()}@example.com", f"ops-pf-e2e-{uuid.uuid4()}@example.com"
    psql(f"INSERT INTO edutrust.users (full_name, email, password_hash) VALUES ('Admin PF E2E', '{admin_email}', '{pwd}')")
    psql(f"INSERT INTO edutrust.users (full_name, email, password_hash) VALUES ('OPS PF E2E', '{ops_email}', '{pwd}')")
    admin_id = psql(f"SELECT id FROM edutrust.users WHERE email='{admin_email}'")
    ops_id = psql(f"SELECT id FROM edutrust.users WHERE email='{ops_email}'")
    psql(f"INSERT INTO edutrust.user_roles (user_id, role) VALUES ('{admin_id}', 'ADMIN')")
    psql(f"INSERT INTO edutrust.user_roles (user_id, role) VALUES ('{ops_id}', 'OPS')")
    st, payload = api("POST", "/api/v1/auth/login", body={"identifier": admin_email, "password": PASSWORD})
    assert st == 200
    st, payload2 = api("POST", "/api/v1/auth/login", body={"identifier": ops_email, "password": PASSWORD})
    assert st == 200
    return payload["data"]["access_token"], payload2["data"]["access_token"]


def seed_reference_data() -> tuple[str, str]:
    subject_id, level_id = str(uuid.uuid4()), str(uuid.uuid4())
    psql(f"INSERT INTO edutrust.subjects (id, code, name_ar, name_en) VALUES ('{subject_id}', 'MATH-{subject_id[:8]}', 'رياضيات', 'Mathematics')")
    psql(f"INSERT INTO edutrust.academic_levels (id, code, name_ar, sort_order) VALUES ('{level_id}', 'BAC-{level_id[:8]}', 'بكالوريا', 1)")
    return subject_id, level_id


def future_slot(starts_in_days: int) -> tuple[str, str]:
    starts = (datetime.utcnow() + timedelta(days=starts_in_days)).replace(microsecond=0).isoformat()
    ends = (datetime.fromisoformat(starts) + timedelta(hours=1)).isoformat()
    return starts, ends


def teacher_setup(token: str, subject_id: str, level_id: str, price: str) -> tuple[str, str, str]:
    """Returns (teacher_profile_id, teacher_subject_id, first_slot_id) via public API."""
    st, payload = api("PATCH", "/api/v1/teachers/me", token, body={"bio": "Product-flow E2E teacher", "teaching_modes": ["ONLINE"], "experience_years": 5})
    assert st == 200, f"teachers/me PATCH: {st} {payload}"
    tp_id = payload["data"]["id"]
    st, payload = api("POST", "/api/v1/teachers/subjects", token,
                      body={"subject_id": subject_id, "academic_level_id": level_id, "price": {"amount": price}, "session_duration_minutes": 60})
    assert st == 201, f"teacher subject: {st} {payload}"
    ts_id = payload["data"]["id"]
    starts, ends = future_slot(10)
    st, payload = api("POST", "/api/v1/teachers/availability/slots", token,
                      body={"starts_at": starts, "ends_at": ends, "mode": "ONLINE"})
    assert st == 201, f"slot create: {st} {payload}"
    slot_id = payload["data"]["id"]
    return tp_id, ts_id, slot_id


def book_and_pay(token: str, student_id: str, ts_id: str, slot_id: str) -> tuple[str, str, str]:
    """Hold -> initiate -> mock succeed. Returns (booking_id, payment_id, session_id)."""
    st, payload = api("POST", "/api/v1/bookings/hold", token,
                      body={"student_id": student_id, "teacher_subject_id": ts_id, "availability_slot_id": slot_id},
                      idem=f"pf-hold-{uuid.uuid4()}")
    assert st == 201, f"hold: {st} {payload}"
    booking_id = payload["data"]["booking"]["id"]
    st, payload = api("POST", "/api/v1/payments/initiate", token,
                      body={"booking_id": booking_id, "provider": "OTHER"},
                      idem=f"pf-pay-{uuid.uuid4()}")
    assert st == 201, f"initiate: {st} {payload}"
    payment_id = payload["data"]["payment"]["id"]
    st, payload = api("POST", f"/api/v1/payments/{payment_id}/mock/succeed", token, body={})
    assert st == 200, f"mock succeed: {st} {payload}"
    session_id = payload["data"]["session_id"]
    return booking_id, payment_id, session_id


def main() -> int:
    print("PRODUCT FLOW E2E — full parent journey (DEV mock only)", flush=True)
    print(f"PG_BIN={PG_BIN}", flush=True)
    BASE.mkdir(parents=True, exist_ok=True)
    data_dir, sock_dir = BASE / "data", BASE / "socket"
    data_dir.mkdir(exist_ok=True)
    sock_dir.mkdir(exist_ok=True)
    server = None
    try:
        subprocess.run([f"{PG_BIN}/initdb", "-D", str(data_dir), "--auth-local=trust", "--auth-host=trust", "--no-instructions", "--encoding=UTF8"], check=True, capture_output=True)
        subprocess.run([f"{PG_BIN}/pg_ctl", "-D", str(data_dir), "-l", str(BASE / "pg.log"), "-o", f"-k {sock_dir} -p {PORT} -F", "start"], check=True, capture_output=True)
        subprocess.run([f"{PG_BIN}/createdb", "-h", str(sock_dir), "-p", str(PORT), DB], check=True, capture_output=True)
        env = dict(os.environ,
                   PATH=f"{PG_BIN}:{os.environ.get('PATH', '')}",
                   DATABASE_URL=f"postgresql://{os.environ.get('USER', 'user')}@localhost:{PORT}/{DB}",
                   APP_ENV="development", DEBUG="true", SECRET_KEY="pf-e2e-secret",
                   JWT_SECRET="pf-e2e-jwt-secret-with-at-least-32-bytes",
                   MOCK_PAYMENT_PROVIDER_ENABLED="true", REAL_PAYMENT_ENABLED="false", REAL_PAYOUT_ENABLED="false",
                   PYTHONPATH=str(REPO / "backend"), DJANGO_SETTINGS_MODULE="edutrust.settings")
        subprocess.run([PY, str(REPO / "scripts/run_migrations.py")], check=True, env=env, cwd=REPO, capture_output=True)
        server = subprocess.Popen([PY, str(REPO / "backend/manage.py"), "runserver", f"127.0.0.1:{API_PORT}", "--noreload"],
                                  env=env, cwd=REPO / "backend", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                if requests.get(API + "/health", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                time.sleep(0.5)
        else:
            raise RuntimeError("Django dev server did not start")

        admin_tok, ops_tok = seed_admin_ops()
        subject_id, level_id = seed_reference_data()

        # ---------------- P1: verified teacher onboarding (VS7) ----------------
        print("== P1_VERIFIED_TEACHER_ONBOARDING ==", flush=True)
        ttok = register_and_login("TEACHER", "pf-e2e-t1")
        tp1, ts1, slot_a = teacher_setup(ttok, subject_id, level_id, "2000.00")
        st, payload = api("POST", "/api/v1/teachers/verifications", ttok,
                          body={"verification_type": "IDENTITY",
                                "documents": [{"document_type": "ID_CARD", "upload_token": f"tok-{uuid.uuid4().hex[:12]}"}]},
                          idem=f"pf-verify-{uuid.uuid4()}")
        check("P1", "identity verification submitted -> 201, profile SUBMITTED",
              st == 201 and payload["data"]["profile_verification_status"] == "SUBMITTED", f"{st} {payload}")
        st, payload = api("GET", "/api/v1/teachers/verifications", ttok)
        vid = st == 200 and payload["data"]["verifications"][0]["id"] or ""
        check("P1", "teacher sees own SUBMITTED verification", st == 200 and payload["data"]["verifications"][0]["status"] == "SUBMITTED", f"{st}")
        st, payload = api("GET", "/api/v1/admin/teachers/pending-verification", admin_tok)
        teachers = (data_of(payload) or {}).get("teachers", []) if isinstance(data_of(payload), dict) else []
        pending = [t for t in teachers if t["id"] == tp1]
        check("P1", "admin pending list contains the teacher", st == 200 and len(pending) == 1 and pending[0]["pending_count"] == 1, f"{st}")
        st, payload = api("POST", f"/api/v1/admin/teachers/{tp1}/verify", admin_tok,
                          body={"verification_id": vid, "reviewer_note": "Identity confirmed (DEV E2E)"})
        check("P1", "admin approve -> profile IDENTITY_VERIFIED",
              st == 200 and payload["data"]["profile_verification_status"] == "IDENTITY_VERIFIED", f"{st} {payload}")
        st, payload = api("GET", f"/api/v1/teachers/{tp1}")
        check("P1", "public profile shows verification_status IDENTITY_VERIFIED + identity_verified",
              st == 200 and payload["data"]["verification_status"] == "IDENTITY_VERIFIED" and payload["data"]["identity_verified"] is True, f"{st}")
        st, payload = api("GET", f"/api/v1/teachers/{tp1}/trust-profile")
        check("P1", "public trust profile shows IDENTITY_VERIFIED", st == 200 and payload["data"]["verification_status"] == "IDENTITY_VERIFIED", f"{st}")
        check("P1", "TEACHER_VERIFIED event written exactly once", event_count("TEACHER_VERIFIED", vid) == 1)
        # R12 in-app core (UX Patch 16): the teacher gets the approved in-app notification
        tu1 = psql(f"SELECT user_id::text FROM edutrust.teacher_profiles WHERE id='{tp1}'")
        check("P1", "teacher in-app notification (IN_APP/TEACHER_VERIFIED/PENDING, approved copy)",
              psql(f"SELECT channel::text||'|'||COALESCE(event_type::text,'NULL')||'|'||status::text||'|'||title "
                   f"FROM edutrust.notifications WHERE user_id='{tu1}' AND entity_id='{vid}'")
              == "IN_APP|TEACHER_VERIFIED|PENDING|Verification approved")

        # ---------------- P1b: control teacher (unverified) ----------------
        print("== P1b_CONTROL_UNVERIFIED_TEACHER ==", flush=True)
        ttok2 = register_and_login("TEACHER", "pf-e2e-t2")
        tp2, ts2, slot_c = teacher_setup(ttok2, subject_id, level_id, "1800.00")
        st, payload = api("GET", f"/api/v1/teachers/{tp2}")
        check("P1b", "control teacher is UNVERIFIED with identity_verified=false",
              st == 200 and payload["data"]["verification_status"] == "UNVERIFIED" and payload["data"]["identity_verified"] is False, f"{st}")
        tu2 = psql(f"SELECT user_id::text FROM edutrust.teacher_profiles WHERE id='{tp2}'")
        check("P1b", "control (unverified) teacher has no in-app notifications",
              psql(f"SELECT count(*)::int FROM edutrust.notifications WHERE user_id='{tu2}'") == "0")

        # ---------------- P2: parent finds the verified teacher ----------------
        print("== P2_PARENT_FINDS_VERIFIED_TEACHER ==", flush=True)
        ptok = register_and_login("PARENT", "pf-e2e-p1")
        st, payload = api("POST", "/api/v1/students", ptok, body={"display_name": "Amine"})
        assert st == 201, f"student create: {st} {payload}"
        student_id = payload["data"]["id"]
        st, payload = api("GET", "/api/v1/teachers/search", params={"subject_id": subject_id})
        rows = data_of(payload) or []
        by_teacher = {r["teacher_id"]: r for r in rows}
        check("P2", "search returns both teachers with an available slot",
              st == 200 and tp1 in by_teacher and tp2 in by_teacher, f"{st} teachers={[r['teacher_id'] for r in rows]}")
        check("P2", "verified teacher row carries IDENTITY_VERIFIED status",
              tp1 in by_teacher and by_teacher[tp1]["verification_status"] == "IDENTITY_VERIFIED", f"{by_teacher.get(tp1)}")
        check("P2", "control teacher row carries UNVERIFIED status",
              tp2 in by_teacher and by_teacher[tp2]["verification_status"] == "UNVERIFIED", f"{by_teacher.get(tp2)}")
        check("P2", "search row exposes bookable slot + teacher_subject + price",
              tp1 in by_teacher and by_teacher[tp1]["slot_id"] == slot_a
              and by_teacher[tp1]["teacher_subject_id"] == ts1
              and by_teacher[tp1]["price_amount"] == "2000.00", f"{by_teacher.get(tp1)}")

        # ---------------- P3: booking + mock payment (journey A) ----------------
        print("== P3_BOOKING_AND_MOCK_PAYMENT ==", flush=True)
        st, payload = api("POST", "/api/v1/bookings/hold", ptok,
                          body={"student_id": student_id, "teacher_subject_id": ts1, "availability_slot_id": slot_a},
                          idem=f"pf-hold-{uuid.uuid4()}")
        check("P3", "hold -> 201 booking HELD", st == 201 and payload["data"]["booking"]["status"] == "HELD", f"{st} {payload}")
        booking_a = payload["data"]["booking"]["id"]
        check("P3", "slot A is HELD in DB", psql(f"SELECT status FROM edutrust.availability_slots WHERE id='{slot_a}'") == "HELD")
        check("P3", "BOOKING_CREATED + BOOKING_HELD events written",
              event_count("BOOKING_CREATED", booking_a) == 1 and event_count("BOOKING_HELD", booking_a) == 1)
        ptok2 = register_and_login("PARENT", "pf-e2e-p2")
        st, payload = api("POST", "/api/v1/students", ptok2, body={"display_name": "Other Kid"})
        other_student = payload["data"]["id"]
        st, payload = api("POST", "/api/v1/bookings/hold", ptok2,
                          body={"student_id": other_student, "teacher_subject_id": ts1, "availability_slot_id": slot_a},
                          idem=f"pf-hold-{uuid.uuid4()}")
        check("P3", "second parent cannot hold the same slot -> 409 BOOKING_SLOT_UNAVAILABLE",
              st == 409 and payload["error"]["code"] == "BOOKING_SLOT_UNAVAILABLE", f"{st} {payload}")
        st, payload = api("POST", "/api/v1/payments/initiate", ptok,
                          body={"booking_id": booking_a, "provider": "OTHER"},
                          idem=f"pf-pay-{uuid.uuid4()}")
        check("P3", "payment initiated -> 201 PENDING (mock OTHER provider)",
              st == 201 and payload["data"]["payment"]["status"] == "PENDING", f"{st} {payload}")
        payment_a = payload["data"]["payment"]["id"]
        amount_a = payload["data"]["payment"]["amount"]
        check("P3", "booking is PAYMENT_PENDING in DB", psql(f"SELECT status FROM edutrust.bookings WHERE id='{booking_a}'") == "PAYMENT_PENDING")
        st, payload = api("POST", f"/api/v1/payments/{payment_a}/mock/succeed", ptok, body={})
        check("P3", "mock success -> payment CONFIRMED, booking BOOKED, session SCHEDULED",
              st == 200 and payload["data"]["payment_status"] == "CONFIRMED"
              and payload["data"]["booking_status"] == "BOOKED"
              and payload["data"]["session_status"] == "SCHEDULED", f"{st} {payload}")
        session_a = payload["data"]["session_id"]
        ledger = psql(
            "SELECT COALESCE(sum(CASE WHEN direction='DEBIT' THEN amount::numeric ELSE -amount::numeric END),0) AS balance "
            "FROM edutrust.ledger_entries le JOIN edutrust.ledger_transactions lt ON lt.id=le.ledger_transaction_id "
            f"WHERE lt.payment_id='{payment_a}'")
        check("P3", "payment ledger entries balance to zero (debit = credits)", Decimal(ledger) == Decimal(0), f"balance={ledger}")
        ledger_count = psql(
            "SELECT count(*) FROM edutrust.ledger_entries le JOIN edutrust.ledger_transactions lt ON lt.id=le.ledger_transaction_id "
            f"WHERE lt.payment_id='{payment_a}'")
        check("P3", "payment ledger has exactly 3 entries (clearing debit, teacher payable, platform commission)", ledger_count == "3", f"count={ledger_count}")
        check("P3", "PAYMENT_CONFIRMED + BOOKING_CONFIRMED events written",
              event_count("PAYMENT_CONFIRMED", payment_a) == 1 and event_count("BOOKING_CONFIRMED", booking_a) == 1)

        # ---------------- P4: session execution + completion ----------------
        print("== P4_SESSION_COMPLETION ==", flush=True)
        st, payload = api("POST", f"/api/v1/sessions/{session_a}/start", ttok)
        check("P4", "teacher starts session -> STARTED", st == 200 and payload["data"]["status"] == "STARTED", f"{st} {payload}")
        st, payload = api("POST", f"/api/v1/sessions/{session_a}/complete", ttok)
        check("P4", "teacher completes session -> COMPLETED / PRESENT",
              st == 200 and payload["data"]["status"] == "COMPLETED" and payload["data"]["attendance_status"] == "PRESENT", f"{st} {payload}")
        check("P4", "booking auto-synced to COMPLETED by DB trigger", psql(f"SELECT status FROM edutrust.bookings WHERE id='{booking_a}'") == "COMPLETED")
        check("P4", "SESSION_STARTED + SESSION_COMPLETED events written",
              event_count("SESSION_STARTED", session_a) == 1 and event_count("SESSION_COMPLETED", session_a) == 1)
        st, payload = api("POST", f"/api/v1/sessions/{session_a}/report", ttok,
                          body={"topics_covered": ["Algebra I"], "skills_practiced": ["equation solving"],
                                "participation": "HIGH", "teacher_observations": "Strong session (DEV E2E).",
                                "next_objectives": ["Quadratics"]})
        check("P4", "teacher session report created (required before payout)",
              st == 201 and payload["data"]["session_id"] == session_a, f"{st} {payload}")
        check("P4", "REPORT_CREATED event + student progress events written",
              event_count("REPORT_CREATED", payload["data"]["id"]) == 1
              and int(psql(f"SELECT count(*) FROM edutrust.student_progress_events WHERE session_id='{session_a}'")) >= 3)

        # ---------------- P5: review (VS4) + moderation (VS6) ----------------
        print("== P5_REVIEW_AND_MODERATION ==", flush=True)
        st, payload = api("POST", f"/api/v1/sessions/{session_a}/review", ptok,
                          body={"rating": 5, "comment": "Excellent teacher, very clear explanations."},
                          idem=f"pf-review-{uuid.uuid4()}")
        check("P5", "parent review -> 201 verified + VISIBLE",
              st == 201 and payload["data"]["review"]["is_verified"] is True and payload["data"]["review"]["status"] == "VISIBLE",
              f"{st} {payload}")
        review_id = payload["data"]["review"]["id"]
        st, payload = api("POST", f"/api/v1/sessions/{session_a}/review", ptok,
                          body={"rating": 4, "comment": "again"}, idem=f"pf-review-{uuid.uuid4()}")
        check("P5", "duplicate review -> 409 DUPLICATE_REVIEW", st == 409 and payload["error"]["code"] == "DUPLICATE_REVIEW", f"{st} {payload}")
        st, payload = api("GET", f"/api/v1/teachers/{tp1}/reviews")
        visible = [rv for rv in (data_of(payload) or []) if rv["id"] == review_id]
        check("P5", "public teacher reviews show the VISIBLE review (no student data)",
              st == 200 and len(visible) == 1 and visible[0]["rating"] == 5
              and not any("student" in k for k in visible[0].keys()), f"{st} {payload}")
        check("P5", "REVIEW_CREATED event written", event_count("REVIEW_CREATED", review_id) == 1)
        st, payload = api("GET", "/api/v1/admin/reviews", admin_tok)
        check("P5", "admin review list contains the review", st == 200 and any(r["id"] == review_id for r in (data_of(payload) or [])), f"{st}")
        st, payload = api("POST", f"/api/v1/admin/reviews/{review_id}/moderate", ops_tok,
                          body={"action": "FLAG", "reason": "Moderation drill (DEV E2E)"}, idem=f"pf-mod-{uuid.uuid4()}")
        check("P5", "OPS FLAG -> review FLAGGED", st == 200 and payload["data"]["review"]["status"] == "FLAGGED", f"{st} {payload}")
        st, payload = api("GET", f"/api/v1/teachers/{tp1}/reviews")
        check("P5", "public reviews exclude the FLAGGED review", st == 200 and not any(rv["id"] == review_id for rv in (data_of(payload) or [])), f"{st}")
        st, payload = api("POST", f"/api/v1/admin/reviews/{review_id}/moderate", ops_tok,
                          body={"action": "RESTORE", "reason": "False positive (DEV E2E)"}, idem=f"pf-mod-{uuid.uuid4()}")
        check("P5", "OPS RESTORE -> review VISIBLE again", st == 200 and payload["data"]["review"]["status"] == "VISIBLE", f"{st} {payload}")
        st, payload = api("GET", f"/api/v1/teachers/{tp1}/reviews")
        check("P5", "public reviews show the restored review", st == 200 and any(rv["id"] == review_id for rv in (data_of(payload) or [])), f"{st}")

        # ---------------- P6: payout (VS5) ----------------
        print("== P6_PAYOUT ==", flush=True)
        st, payload = api("POST", "/api/v1/admin/payouts/process", ops_tok,
                          body={"teacher_id": tp1, "session_ids": [session_a]},
                          idem=f"pf-payout-{uuid.uuid4()}")
        check("P6", "OPS processes payout -> PAID with one item",
              st == 201 and payload["data"]["result"] == "PAID"
              and payload["data"]["payout"]["status"] == "PAID"
              and len(payload["data"]["items"]) == 1, f"{st} {payload}")
        payout_id = st == 201 and payload["data"]["payout"]["id"] or ""
        st, payload = api("GET", "/api/v1/teacher/payouts", ttok)
        check("P6", "teacher payout list contains the payout", st == 200 and any(p["id"] == payout_id for p in (data_of(payload) or [])), f"{st}")
        check("P6", "PAYOUT_ELIGIBLE + PAYOUT_PROCESSED events written",
              event_count("PAYOUT_ELIGIBLE", payout_id) == 1 and event_count("PAYOUT_PROCESSED", payout_id) == 1)

        # ---------------- P7: dispute -> resolution -> refund (journey B) ----------------
        print("== P7_DISPUTE_RESOLUTION_AND_REFUND ==", flush=True)
        starts_b, ends_b = future_slot(11)
        st, payload = api("POST", "/api/v1/teachers/availability/slots", ttok, body={"starts_at": starts_b, "ends_at": ends_b, "mode": "ONLINE"})
        slot_b = payload["data"]["id"]
        booking_b, payment_b, session_b = book_and_pay(ptok, student_id, ts1, slot_b)
        st, payload = api("POST", "/api/v1/disputes", ptok,
                          body={"category": "PAYMENT_REFUND", "booking_id": booking_b, "priority": 3,
                                "description": "Booked by mistake; requesting a full refund before the session takes place."},
                          idem=f"pf-dispute-{uuid.uuid4()}")
        check("P7", "parent opens dispute -> 201 OPEN priority 3",
              st == 201 and payload["data"]["dispute"]["status"] == "OPEN" and payload["data"]["dispute"]["priority"] == 3, f"{st} {payload}")
        dispute_id = payload["data"]["dispute"]["id"]
        st, payload = api("POST", "/api/v1/disputes", ptok,
                          body={"category": "OTHER", "booking_id": booking_b, "description": "second attempt"},
                          idem=f"pf-dispute-{uuid.uuid4()}")
        check("P7", "duplicate active dispute on same booking -> 409 DUPLICATE_DISPUTE",
              st == 409 and payload["error"]["code"] == "DUPLICATE_DISPUTE", f"{st} {payload}")
        st, payload = api("GET", "/api/v1/admin/disputes", ops_tok, params={"status": "OPEN"})
        check("P7", "admin/ops dispute list contains the OPEN dispute",
              st == 200 and any(d["id"] == dispute_id for d in (data_of(payload) or [])), f"{st}")
        amount_b = psql(f"SELECT amount::text FROM edutrust.payments WHERE id='{payment_b}'")
        st, payload = api("POST", f"/api/v1/admin/disputes/{dispute_id}/resolve", ops_tok,
                          body={"resolution": "Full refund granted: booking made in error before session.",
                                "action": "FULL_REFUND", "refund_amount": amount_b},
                          idem=f"pf-resolve-{uuid.uuid4()}")
        check("P7", "OPS resolve FULL_REFUND -> dispute RESOLVED + refund REQUESTED",
              st == 200 and payload["data"]["dispute"]["status"] == "RESOLVED"
              and "refund" in payload["data"] and payload["data"]["refund"]["status"] == "REQUESTED", f"{st} {payload}")
        refund_id = st == 200 and payload["data"]["refund"]["refund_id"] or ""
        check("P7", "DISPUTE_RESOLVED event written with refund linkage", event_count("DISPUTE_RESOLVED", dispute_id) == 1)
        st, payload = api("POST", f"/api/v1/admin/refunds/{refund_id}/approve", ops_tok,
                          body={"approved_amount": amount_b, "teacher_adjustment_amount": "0.00", "platform_adjustment_amount": amount_b},
                          idem=f"pf-approve-{uuid.uuid4()}")
        check("P7", "refund approve -> PROVIDER_PENDING, payment REFUND_PENDING",
              st == 200 and payload["data"]["refund"]["status"] == "PROVIDER_PENDING"
              and payload["data"]["payment_status"] == "REFUND_PENDING", f"{st} {payload}")
        st, payload = api("POST", f"/api/v1/admin/refunds/{refund_id}/mock/succeed", ops_tok, body={})
        check("P7", "mock refund success -> refund SUCCEEDED, payment REFUNDED",
              st == 200 and payload["data"]["refund_status"] == "SUCCEEDED" and payload["data"]["payment_status"] == "REFUNDED", f"{st} {payload}")
        check("P7", "DB terminal states: refund SUCCEEDED / payment REFUNDED / dispute RESOLVED",
              psql(f"SELECT status FROM edutrust.refunds WHERE id='{refund_id}'") == "SUCCEEDED"
              and psql(f"SELECT status FROM edutrust.payments WHERE id='{payment_b}'") == "REFUNDED"
              and psql(f"SELECT status FROM edutrust.disputes WHERE id='{dispute_id}'") == "RESOLVED")
        check("P7", "REFUND_SUCCEEDED + PAYMENT_REFUNDED events written",
              event_count("REFUND_SUCCEEDED", refund_id) == 1 and event_count("PAYMENT_REFUNDED", payment_b) == 1)
        booking_b_status = psql(f"SELECT status FROM edutrust.bookings WHERE id='{booking_b}'")
        slot_b_status = psql(f"SELECT status FROM edutrust.availability_slots WHERE id='{slot_b}'")
        # Owner decision (2026-08) + Addendum 5.4: a fully SUCCEEDED refund closes an
        # UNFULFILLED booking (session SCHEDULED here) -> booking REFUNDED, slot
        # released by the existing trg_bookings_sync_slot_status trigger.
        check("P7", "full refund released booking B + slot B (unfulfilled flow; Addendum 5.4)",
              booking_b_status == "REFUNDED" and slot_b_status == "AVAILABLE",
              f"booking={booking_b_status} slot={slot_b_status}")
        check("P7", "session B remains factual (SCHEDULED — never reverted, SM 14.5)",
              psql(f"SELECT status FROM edutrust.sessions WHERE id='{session_b}'") == "SCHEDULED")
        # R12 scope boundary: a SUCCEEDED refund is NOT in the approved in-app set (UX Patch 16)
        check("P7", "no in-app notification for a SUCCEEDED refund (scope boundary, R12)",
              psql(f"SELECT count(*)::int FROM edutrust.notifications WHERE entity_id='{refund_id}'") == "0")

        # ---------------- P7b: partial refund does NOT transition the booking ----------------
        print("== P7b_PARTIAL_REFUND_NO_BOOKING_TRANSITION ==", flush=True)
        booking_c, payment_c, session_c = book_and_pay(ptok, student_id, ts2, slot_c)
        st, payload = api("POST", f"/api/v1/payments/{payment_c}/refund", ops_tok,
                          body={"amount": "500.00", "currency": "DZD",
                                "reason": "Partial goodwill refund (DEV E2E)"},
                          idem=f"pf-part-ref-{uuid.uuid4()}")
        check("P7b", "OPS partial refund created -> REQUESTED (PARTIAL type)",
              st == 201 and payload["data"]["refund"]["status"] == "REQUESTED"
              and payload["data"]["refund"]["refund_type"] == "PARTIAL", f"{st} {payload}")
        refund_c_id = payload["data"]["refund"]["refund_id"]
        st, payload = api("POST", f"/api/v1/admin/refunds/{refund_c_id}/approve", ops_tok,
                          body={"approved_amount": "500.00", "teacher_adjustment_amount": "0.00",
                                "platform_adjustment_amount": "500.00"},
                          idem=f"pf-part-appr-{uuid.uuid4()}")
        check("P7b", "partial refund approved -> PROVIDER_PENDING", st == 200 and payload["data"]["refund"]["status"] == "PROVIDER_PENDING", f"{st} {payload}")
        st, payload = api("POST", f"/api/v1/admin/refunds/{refund_c_id}/mock/succeed", ops_tok, body={})
        check("P7b", "mock success -> refund SUCCEEDED, payment PARTIALLY_REFUNDED",
              st == 200 and payload["data"]["refund_status"] == "SUCCEEDED"
              and payload["data"]["payment_status"] == "PARTIALLY_REFUNDED", f"{st} {payload}")
        check("P7b", "partial refund does NOT transition the booking (stays BOOKED) and slot stays BOOKED (Addendum 5.3)",
              psql(f"SELECT status FROM edutrust.bookings WHERE id='{booking_c}'") == "BOOKED"
              and psql(f"SELECT status FROM edutrust.availability_slots WHERE id='{slot_c}'") == "BOOKED")
        check("P7b", "no in-app notification for a SUCCEEDED partial refund (scope boundary, R12)",
              psql(f"SELECT count(*)::int FROM edutrust.notifications WHERE entity_id='{refund_c_id}'") == "0")

        # ---------------- P8: ledger + financial sanity ----------------
        print("== P8_LEDGER_AND_SANITY ==", flush=True)
        balance = psql("SELECT COALESCE(sum(CASE WHEN direction='DEBIT' THEN amount::numeric ELSE -amount::numeric END),0) AS b "
                       "FROM edutrust.ledger_entries")
        check("P8", "entire ledger is balanced (total debit = total credit)", Decimal(balance) == Decimal(0), f"balance={balance}")
        for et in ("USER_REGISTERED", "BOOKING_CREATED", "PAYMENT_CONFIRMED", "SESSION_COMPLETED",
                   "REVIEW_CREATED", "TEACHER_VERIFIED", "PAYOUT_PROCESSED", "DISPUTE_OPENED",
                   "DISPUTE_RESOLVED", "REFUND_SUCCEEDED"):
            check(f"P8", f"event ledger contains {et}", event_count(et) >= 1)
        check("P8", "server runtime env has real-money flags disabled (mock only)",
              env.get("REAL_PAYMENT_ENABLED") == "false" and env.get("REAL_PAYOUT_ENABLED") == "false"
              and env.get("MOCK_PAYMENT_PROVIDER_ENABLED") == "true")

    finally:
        if server:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
        subprocess.run([f"{PG_BIN}/pg_ctl", "-D", str(data_dir), "stop", "-m", "fast"], capture_output=True)
        shutil.rmtree(BASE, ignore_errors=True)

    total = len(_results)
    failed = [c for c in _results if not c[2]]
    print(f"\nPRODUCT FLOW E2E RESULT: {total - len(failed)}/{total} checks passed", flush=True)
    for sc, desc, ok, detail in failed:
        print(f"  FAILED in {sc}: {desc} — {detail}", flush=True)
    if not failed:
        print("PRODUCT_FLOW_E2E=PASS", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
