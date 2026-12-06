from __future__ import annotations

from datetime import timedelta
import uuid
from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from .audit import write_event, write_security_event
from .auth import make_access_token
from .db import execute, fetchall, fetchone, tx
from .errors import ApiError
from .security import generate_token, hash_password, hash_token, verify_password

PUBLIC_REGISTRATION_ROLES = {"PARENT", "TEACHER"}


def get_roles(user_id: str) -> list[str]:
    return [r["role"] for r in fetchall("SELECT role::text AS role FROM edutrust.user_roles WHERE user_id = %s ORDER BY role", [user_id])]


def register_user(data: dict, request_id: str | None = None) -> dict:
    role = str(data.get("role") or "").upper()
    if role not in PUBLIC_REGISTRATION_ROLES:
        raise ApiError("VALIDATION_ERROR", "Public registration supports PARENT or TEACHER only.", 400, {"field": "role"})
    full_name = (data.get("full_name") or "").strip()
    email = (data.get("email") or "").strip().lower() or None
    phone = (data.get("phone_e164") or "").strip() or None
    password = data.get("password") or ""
    if not full_name or (not email and not phone) or len(password) < 8:
        raise ApiError("VALIDATION_ERROR", "full_name, phone/email, and password are required.", 400)
    with tx():
        user = fetchone(
            """
            INSERT INTO edutrust.users (full_name, phone_e164, email, password_hash, preferred_locale)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id::text, full_name, email::text, phone_e164::text
            """,
            [full_name, phone, email, hash_password(password), data.get("preferred_locale") or "ar-DZ"],
        )
        execute("INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s, %s)", [user["id"], role])
        if role == "PARENT":
            profile = fetchone("INSERT INTO edutrust.parent_profiles (user_id) VALUES (%s) RETURNING id::text", [user["id"]])
        else:
            profile = fetchone(
                "INSERT INTO edutrust.teacher_profiles (user_id, public_name) VALUES (%s, %s) RETURNING id::text",
                [user["id"], full_name],
            )
        write_event("USER_REGISTERED", "user", user["id"], actor_user_id=user["id"], actor_role=role, request_id=request_id, metadata={"role": role})
    return {"user_id": user["id"], "role": role, "profile_id": profile["id"]}


def login(identifier: str, password: str, request_id: str | None = None, user_agent: str | None = None, ip_address: str | None = None) -> dict:
    user = fetchone(
        """
        SELECT id::text, password_hash, status::text AS status
        FROM edutrust.users
        WHERE lower(email::text) = lower(%s) OR phone_e164::text = %s
        """,
        [identifier, identifier],
    )
    if not user or user["status"] != "ACTIVE" or not verify_password(password, user["password_hash"]):
        if user:
            write_security_event("LOGIN_FAILED", user_id=user["id"], severity=2, metadata={"request_id": request_id})
        raise ApiError("AUTH_INVALID_CREDENTIALS", "Invalid credentials.", 401)
    refresh_token = generate_token()
    expires_at = timezone.now() + timedelta(days=settings.REFRESH_TOKEN_TTL_DAYS)
    with tx():
        session = fetchone(
            """
            INSERT INTO edutrust.auth_sessions (user_id, refresh_token_hash, device_label, ip_address, user_agent, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id::text
            """,
            [user["id"], hash_token(refresh_token), "DEV client", ip_address, user_agent, expires_at],
        )
        roles = get_roles(user["id"])
        execute("UPDATE edutrust.users SET last_login_at = now() WHERE id = %s", [user["id"]])
        write_event("USER_LOGIN", "auth_session", session["id"], actor_user_id=user["id"], actor_role=roles[0] if roles else None, request_id=request_id)
    return {"user_id": user["id"], "roles": roles, "access_token": make_access_token(user["id"], roles, session["id"]), "refresh_token": refresh_token, "expires_in": settings.JWT_ACCESS_TTL_SECONDS}


def logout(user_id: str, session_id: str, request_id: str | None = None):
    with tx():
        execute("UPDATE edutrust.auth_sessions SET revoked_at = now() WHERE id = %s AND user_id = %s AND revoked_at IS NULL", [session_id, user_id])
        write_security_event("TOKEN_REVOKED", user_id=user_id, severity=1, metadata={"request_id": request_id, "session_id": session_id})
        write_event("SECURITY_EVENT", "auth_session", session_id, actor_user_id=user_id, actor_role=None, request_id=request_id, metadata={"event": "TOKEN_REVOKED"})


def create_student(parent_user_id: str, data: dict, request_id: str | None = None) -> dict:
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id = %s", [parent_user_id])
    if not parent:
        raise ApiError("FORBIDDEN", "Parent profile is required.", 403)
    display_name = (data.get("display_name") or "").strip()
    if not display_name:
        raise ApiError("VALIDATION_ERROR", "display_name is required.", 400)
    with tx():
        student = fetchone(
            """
            INSERT INTO edutrust.student_profiles (parent_id, display_name, birth_year, academic_level_id, school_year, primary_goal, preferred_mode, consent_status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s, 'GRANTED')::edutrust.consent_status)
            RETURNING id::text, display_name, status::text
            """,
            [parent["id"], display_name, data.get("birth_year"), data.get("academic_level_id"), data.get("school_year"), data.get("primary_goal"), data.get("preferred_mode"), data.get("consent_status")],
        )
        write_event("STUDENT_PROFILE_CREATED", "student", student["id"], actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id)
    return student


def get_student(parent_user_id: str, student_id: str) -> dict:
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id = %s", [parent_user_id])
    if not parent:
        raise ApiError("FORBIDDEN", "Parent profile is required.", 403)
    student = fetchone(
        """
        SELECT id::text, display_name, status::text, parent_id::text
        FROM edutrust.student_profiles
        WHERE id = %s AND parent_id = %s
        """,
        [student_id, parent["id"]],
    )
    if not student:
        raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
    return student

# ---- Vertical Slice 1 services ----
import hashlib
from datetime import datetime, timedelta, timezone as py_timezone
from decimal import Decimal


def current_teacher_profile(user_id: str) -> dict:
    teacher = fetchone(
        """
        SELECT id::text, user_id::text, public_name, bio, methodology, experience_years,
               languages, teaching_modes::text[] AS teaching_modes, base_wilaya_code, base_commune,
               service_area, verification_status::text AS verification_status, listing_status::text AS listing_status
        FROM edutrust.teacher_profiles WHERE user_id = %s
        """,
        [user_id],
    )
    if not teacher:
        raise ApiError("TEACHER_PROFILE_NOT_FOUND", "Teacher profile not found.", 404)
    return teacher


def update_teacher_profile(user_id: str, data: dict, request_id: str | None = None) -> dict:
    teacher = current_teacher_profile(user_id)
    allowed = {
        "public_name", "bio", "methodology", "experience_years", "languages", "teaching_modes",
        "base_wilaya_code", "base_commune", "service_area",
    }
    updates = {k: v for k, v in (data or {}).items() if k in allowed}
    if not updates:
        return teacher
    set_parts = []
    params = []
    for key, value in updates.items():
        if key == "teaching_modes":
            set_parts.append(f"{key} = %s::edutrust.teaching_mode[]")
        else:
            set_parts.append(f"{key} = %s")
        params.append(value)
    params.append(teacher["id"])
    with tx():
        updated = fetchone(
            f"""
            UPDATE edutrust.teacher_profiles
            SET {', '.join(set_parts)}
            WHERE id = %s
            RETURNING id::text, public_name, bio, methodology, experience_years,
                      languages, teaching_modes::text[] AS teaching_modes, base_wilaya_code, base_commune,
                      service_area, verification_status::text AS verification_status, listing_status::text AS listing_status
            """,
            params,
        )
        write_event("TEACHER_PROFILE_UPDATED", "teacher", updated["id"], actor_user_id=user_id, actor_role="TEACHER", request_id=request_id)
    return updated


def add_teacher_subject(user_id: str, data: dict, request_id: str | None = None) -> dict:
    teacher = current_teacher_profile(user_id)
    subject_id = data.get("subject_id")
    academic_level_id = data.get("academic_level_id")
    amount = data.get("price_amount") or (data.get("price") or {}).get("amount")
    duration = data.get("session_duration_minutes") or 60
    if not subject_id or not academic_level_id or not amount:
        raise ApiError("VALIDATION_ERROR", "subject_id, academic_level_id, and price amount are required.", 400)
    # R9 remainder: mirror the DDL CHECKs so bad input is 400, not a DB 500.
    try:
        if Decimal(str(amount)) <= 0:
            raise ValueError
    except Exception:
        raise ApiError("VALIDATION_ERROR", "price amount must be greater than 0.", 400, {"field": "price_amount"})
    try:
        duration = int(duration)
    except Exception:
        raise ApiError("VALIDATION_ERROR", "session_duration_minutes must be an integer.", 400,
                       {"field": "session_duration_minutes"})
    if duration < 30 or duration > 240:
        raise ApiError("VALIDATION_ERROR", "session_duration_minutes must be between 30 and 240.", 400,
                       {"field": "session_duration_minutes"})
    with tx():
        row = fetchone(
            """
            INSERT INTO edutrust.teacher_subjects (teacher_id, subject_id, academic_level_id, price_amount, session_duration_minutes)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id::text, teacher_id::text, subject_id::text, academic_level_id::text, price_amount::text, currency, session_duration_minutes, is_active
            """,
            [teacher["id"], subject_id, academic_level_id, amount, duration],
        )
        write_event("TEACHER_PROFILE_UPDATED", "teacher_subject", row["id"], actor_user_id=user_id, actor_role="TEACHER", request_id=request_id)
    return row


def list_teacher_subjects(user_id: str) -> list[dict]:
    teacher = current_teacher_profile(user_id)
    return fetchall(
        """
        SELECT ts.id::text, ts.teacher_id::text, ts.subject_id::text, s.code AS subject_code, COALESCE(s.name_en, s.name_ar) AS subject_name,
               ts.academic_level_id::text, al.code AS academic_level_code, COALESCE(al.name_fr, al.name_ar) AS academic_level_name,
               ts.price_amount::text, ts.currency, ts.session_duration_minutes, ts.is_active
        FROM edutrust.teacher_subjects ts
        JOIN edutrust.subjects s ON s.id = ts.subject_id
        JOIN edutrust.academic_levels al ON al.id = ts.academic_level_id
        WHERE ts.teacher_id = %s
        ORDER BY s.code, al.sort_order
        """,
        [teacher["id"]],
    )


# ---------------------------------------------------------------------------
# R9 remainder — Teacher-subject PATCH/DELETE (API §8.1/§8.3).
#
# Recorded decisions (2026-08 session instruction — most sensible defaults):
# - PATCH /teachers/subjects/:id updates the commercial fields of the
#   offering: price_amount (or price{amount}) and session_duration_minutes,
#   plus is_active (reactivation after a deactivate). subject_id /
#   academic_level_id are NOT mutable: the bookings table has a composite
#   FK (teacher_subject_id, teacher_id, subject_id, academic_level_id) that
#   would break for existing bookings — a different subject/level is a new
#   offering (delete + create). Bounds mirror the DDL CHECKs (price > 0,
#   duration 30–240) so bad input is 400, not a DB 500.
# - DELETE /teachers/subjects/:id is a SOFT DEACTIVATE (is_active=false),
#   exactly as §8.1 states ("Deactivate offering"). Idempotent. The
#   existing consumers (search, public profile, hold) already filter
#   ts.is_active, so a deactivated offering stops appearing and stops being
#   bookable immediately. Existing bookings are NOT touched — they carry
#   their own subject tuple and price; when future active bookings exist the
#   response carries future_bookings_active + warning
#   "FUTURE_BOOKED_UNAFFECTED" (same convention as the R9 rules PATCH).
# - Both actions emit TEACHER_PROFILE_UPDATED on entity teacher_subject
#   (§8.1 event column; the same event add_teacher_subject writes).
# - Ownership: own rows only; a foreign or missing row is 404
#   RESOURCE_NOT_FOUND (never reveal other teachers' rows).
# - The add path (add_teacher_subject) now validates the same bounds —
#   previously a 600-minute duration would 500 on the DB CHECK.
# ---------------------------------------------------------------------------
def _teacher_subject_row(teacher_id: str, teacher_subject_id: str, for_update: bool = False) -> dict:
    row = fetchone(
        """
        SELECT id::text, teacher_id::text, subject_id::text, academic_level_id::text,
               price_amount::text, currency, session_duration_minutes, is_active
        FROM edutrust.teacher_subjects WHERE id=%s AND teacher_id=%s
        """ + ("FOR UPDATE" if for_update else ""),
        [teacher_subject_id, teacher_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Teacher subject not found.", 404)
    return row


def update_teacher_subject(user_id: str, teacher_subject_id: str, data: dict, request_id: str | None = None) -> dict:
    teacher = current_teacher_profile(user_id)
    with tx():
        current = _teacher_subject_row(teacher["id"], teacher_subject_id, for_update=True)
        amount = data.get("price_amount")
        if amount is None and isinstance(data.get("price"), dict):
            amount = data["price"].get("amount")
        duration = data.get("session_duration_minutes")
        is_active = data.get("is_active")
        set_parts, params = [], []
        if amount is not None:
            try:
                price = Decimal(str(amount))
            except Exception:
                raise ApiError("VALIDATION_ERROR", "price amount must be a number.", 400, {"field": "price_amount"})
            if price <= 0:
                raise ApiError("VALIDATION_ERROR", "price amount must be greater than 0.", 400, {"field": "price_amount"})
            set_parts.append("price_amount = %s")
            params.append(price)
        if duration is not None:
            try:
                duration = int(duration)
            except Exception:
                raise ApiError("VALIDATION_ERROR", "session_duration_minutes must be an integer.", 400,
                               {"field": "session_duration_minutes"})
            if duration < 30 or duration > 240:
                raise ApiError("VALIDATION_ERROR", "session_duration_minutes must be between 30 and 240.", 400,
                               {"field": "session_duration_minutes"})
            set_parts.append("session_duration_minutes = %s")
            params.append(duration)
        if is_active is not None:
            if not isinstance(is_active, bool):
                raise ApiError("VALIDATION_ERROR", "is_active must be a boolean.", 400, {"field": "is_active"})
            set_parts.append("is_active = %s")
            params.append(is_active)
        if not set_parts:
            return current
        params.append(teacher_subject_id)
        row = fetchone(
            f"""
            UPDATE edutrust.teacher_subjects SET {', '.join(set_parts)}, updated_at=now()
            WHERE id=%s
            RETURNING id::text, teacher_id::text, subject_id::text, academic_level_id::text,
                      price_amount::text, currency, session_duration_minutes, is_active
            """,
            params,
        )
        write_event("TEACHER_PROFILE_UPDATED", "teacher_subject", row["id"], actor_user_id=user_id,
                    actor_role="TEACHER", request_id=request_id,
                    metadata={"fields": [p.split(" =")[0] for p in set_parts]})
    return row


def deactivate_teacher_subject(user_id: str, teacher_subject_id: str, request_id: str | None = None) -> dict:
    teacher = current_teacher_profile(user_id)
    with tx():
        row = _teacher_subject_row(teacher["id"], teacher_subject_id, for_update=True)
        future_bookings = fetchone(
            """
            SELECT count(*)::int AS n FROM edutrust.bookings
            WHERE teacher_subject_id=%s AND status IN ('HELD','PAYMENT_PENDING','BOOKED') AND scheduled_start > now()
            """,
            [teacher_subject_id],
        )["n"]
        updated = fetchone(
            """
            UPDATE edutrust.teacher_subjects SET is_active=false, updated_at=now()
            WHERE id=%s
            RETURNING id::text, teacher_id::text, subject_id::text, academic_level_id::text,
                      price_amount::text, currency, session_duration_minutes, is_active
            """,
            [teacher_subject_id],
        )
        write_event("TEACHER_PROFILE_UPDATED", "teacher_subject", teacher_subject_id, actor_user_id=user_id,
                    actor_role="TEACHER", request_id=request_id,
                    metadata={"action": "TEACHER_SUBJECT_DEACTIVATED", "future_bookings_active": future_bookings})
    result = {"teacher_subject": updated, "future_bookings_active": future_bookings}
    if future_bookings:
        result["warning"] = "FUTURE_BOOKED_UNAFFECTED"
    return result


def create_availability_slot(user_id: str, data: dict, request_id: str | None = None) -> dict:
    teacher = current_teacher_profile(user_id)
    starts_at = data.get("starts_at") or data.get("starts_at_utc")
    ends_at = data.get("ends_at") or data.get("ends_at_utc")
    mode = data.get("mode") or "ONLINE"
    if not starts_at or not ends_at:
        raise ApiError("VALIDATION_ERROR", "starts_at and ends_at are required.", 400)
    with tx():
        row = fetchone(
            """
            INSERT INTO edutrust.availability_slots (teacher_id, starts_at, ends_at, mode, status)
            VALUES (%s, %s, %s, %s::edutrust.teaching_mode, 'AVAILABLE')
            RETURNING id::text, teacher_id::text, starts_at, ends_at, mode::text, status::text
            """,
            [teacher["id"], starts_at, ends_at, mode],
        )
        write_event("SLOT_CREATED", "availability_slot", row["id"], actor_user_id=user_id, actor_role="TEACHER", request_id=request_id)
    return row


def list_teacher_availability(user_id: str) -> list[dict]:
    teacher = current_teacher_profile(user_id)
    return fetchall(
        """
        SELECT id::text, teacher_id::text, starts_at, ends_at, mode::text, status::text, held_until
        FROM edutrust.availability_slots
        WHERE teacher_id = %s
        ORDER BY starts_at
        """,
        [teacher["id"]],
    )


def block_unblock_slot(user_id: str, slot_id: str, block: bool, reason: str | None, request_id: str | None = None) -> dict:
    teacher = current_teacher_profile(user_id)
    target_status = "BLOCKED" if block else "AVAILABLE"
    allowed_current = "AVAILABLE" if block else "BLOCKED"
    with tx():
        slot = fetchone("SELECT id::text, status::text FROM edutrust.availability_slots WHERE id=%s AND teacher_id=%s FOR UPDATE", [slot_id, teacher["id"]])
        if not slot:
            raise ApiError("RESOURCE_NOT_FOUND", "Availability slot not found.", 404)
        if slot["status"] != allowed_current:
            raise ApiError("INVALID_STATE_TRANSITION", "Slot cannot be updated from its current state.", 422, {"current_status": slot["status"]})
        row = fetchone(
            """
            UPDATE edutrust.availability_slots
            SET status=%s::edutrust.availability_slot_status, blocked_reason=%s, updated_at=now()
            WHERE id=%s
            RETURNING id::text, teacher_id::text, starts_at, ends_at, mode::text, status::text
            """,
            [target_status, reason, slot_id],
        )
        write_event("SLOT_BLOCKED" if block else "SLOT_UPDATED", "availability_slot", row["id"], actor_user_id=user_id, actor_role="TEACHER", request_id=request_id)
    return row


def teacher_public_profile(teacher_id: str) -> dict:
    teacher = fetchone(
        """
        SELECT tp.id::text, tp.public_name, tp.bio, tp.methodology, tp.experience_years,
               tp.languages, tp.teaching_modes::text[] AS teaching_modes, tp.service_area,
               tp.verification_status::text AS verification_status, tp.listing_status::text AS listing_status,
               COALESCE(tm.completed_sessions_count,0) AS completed_sessions_count,
               tm.attendance_rate::text, tm.cancellation_rate::text, tm.verified_rating::text, COALESCE(tm.review_count,0) AS review_count
        FROM edutrust.teacher_profiles tp
        LEFT JOIN edutrust.teacher_trust_metrics tm ON tm.teacher_id = tp.id
        WHERE tp.id = %s
        """,
        [teacher_id],
    )
    if not teacher:
        raise ApiError("RESOURCE_NOT_FOUND", "Teacher not found.", 404)
    teacher["subjects"] = fetchall(
        """
        SELECT ts.id::text AS teacher_subject_id, ts.subject_id::text, s.code AS subject_code, COALESCE(s.name_en, s.name_ar) AS subject_name,
               ts.academic_level_id::text, al.code AS academic_level_code, COALESCE(al.name_fr, al.name_ar) AS academic_level_name,
               ts.price_amount::text, ts.currency, ts.session_duration_minutes
        FROM edutrust.teacher_subjects ts
        JOIN edutrust.subjects s ON s.id = ts.subject_id
        JOIN edutrust.academic_levels al ON al.id = ts.academic_level_id
        WHERE ts.teacher_id=%s AND ts.is_active
        ORDER BY s.code, al.sort_order
        """,
        [teacher_id],
    )
    teacher["available_slots"] = fetchall(
        """
        SELECT id::text, starts_at, ends_at, mode::text, status::text
        FROM edutrust.availability_slots
        WHERE teacher_id=%s AND status='AVAILABLE' AND starts_at > now()
        ORDER BY starts_at LIMIT 10
        """,
        [teacher_id],
    )
    # VS7 (V4): additive per-type verified booleans (approved API 8.5 / PRD 8.4
    # shape). Existing fields preserved for backward compatibility.
    approved_types = {
        r["t"]
        for r in fetchall(
            "SELECT verification_type::text AS t FROM edutrust.teacher_verifications WHERE teacher_id=%s AND status='APPROVED'",
            [teacher_id],
        )
    }
    teacher["identity_verified"] = "IDENTITY" in approved_types
    teacher["qualifications_verified"] = "QUALIFICATION" in approved_types
    return teacher


def search_teachers(params: dict) -> list[dict]:
    subject_id = params.get("subject_id")
    academic_level_id = params.get("academic_level_id")
    mode = params.get("mode")
    where = ["ts.is_active", "avs.status='AVAILABLE'", "avs.starts_at > now()"]
    sql_params = []
    if subject_id:
        where.append("ts.subject_id=%s"); sql_params.append(subject_id)
    if academic_level_id:
        where.append("ts.academic_level_id=%s"); sql_params.append(academic_level_id)
    if mode:
        where.append("avs.mode=%s::edutrust.teaching_mode"); sql_params.append(mode)
    rows = fetchall(
        f"""
        SELECT DISTINCT ON (tp.id)
          tp.id::text AS teacher_id, tp.public_name, tp.verification_status::text AS verification_status, tp.listing_status::text AS listing_status,
          ts.id::text AS teacher_subject_id, ts.price_amount::text, ts.currency, ts.session_duration_minutes,
          s.code AS subject_code, al.code AS academic_level_code,
          avs.id::text AS slot_id, avs.starts_at, avs.ends_at, avs.mode::text,
          COALESCE(tm.completed_sessions_count,0) AS completed_sessions_count,
          tm.verified_rating::text AS verified_rating,
          COALESCE(tm.review_count,0) AS review_count,
          tm.attendance_rate::text AS attendance_rate
        FROM edutrust.teacher_profiles tp
        JOIN edutrust.teacher_subjects ts ON ts.teacher_id=tp.id
        JOIN edutrust.subjects s ON s.id=ts.subject_id
        JOIN edutrust.academic_levels al ON al.id=ts.academic_level_id
        JOIN edutrust.availability_slots avs ON avs.teacher_id=tp.id
        LEFT JOIN edutrust.teacher_trust_metrics tm ON tm.teacher_id=tp.id
        WHERE {' AND '.join(where)}
        ORDER BY tp.id, COALESCE(tm.completed_sessions_count,0) DESC, avs.starts_at ASC
        LIMIT 50
        """,
        sql_params,
    )
    for row in rows:
        reasons = []
        if subject_id: reasons.append(f"Matches requested subject {row['subject_code']}")
        if academic_level_id: reasons.append(f"Matches academic level {row['academic_level_code']}")
        if mode: reasons.append(f"Has available {mode} slot")
        if row.get("completed_sessions_count"): reasons.append(f"{row['completed_sessions_count']} verified sessions")
        row["recommendation_reasons"] = reasons or ["Has available tutoring slot"]
    return rows


def _idempotency_begin(scope: str, actor_user_id: str, key: str | None, request_hash: str, path: str) -> dict | None:
    if not key:
        raise ApiError("IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required.", 400)
    actor_key = f"user:{actor_user_id}"
    existing = fetchone(
        "SELECT id::text, request_hash, status::text, response_status, response_body, resource_id::text, expires_at FROM edutrust.api_idempotency_keys WHERE scope=%s AND actor_key=%s AND idempotency_key=%s FOR UPDATE",
        [scope, actor_key, key],
    )
    if existing:
        if existing["request_hash"] != request_hash:
            raise ApiError("IDEMPOTENCY_KEY_CONFLICT", "Idempotency key was used with a different request.", 409)
        if existing["status"] == "COMPLETED":
            if isinstance(existing.get("response_body"), str):
                existing["response_body"] = __import__('json').loads(existing["response_body"])
            return existing
        # Stuck-lock reclaim (R15 job 8): a PROCESSING/FAILED row whose
        # retention window (expires_at, 24h default) has passed belongs to an
        # attempt that never completed (crash / lost response). The row lock
        # is held by THIS transaction, so no live attempt owns it — delete
        # the stale row and fall through to a fresh insert instead of
        # blocking the key forever with IDEMPOTENCY_REQUEST_PROCESSING.
        if existing["status"] in ("PROCESSING", "FAILED") and existing["expires_at"] <= timezone.now():
            execute("DELETE FROM edutrust.api_idempotency_keys WHERE id=%s", [existing["id"]])
        else:
            raise ApiError("IDEMPOTENCY_REQUEST_PROCESSING", "This request is already processing.", 409)
    fetchone(
        """
        INSERT INTO edutrust.api_idempotency_keys (scope, idempotency_key, actor_user_id, actor_key, request_method, request_path, request_hash, locked_until)
        VALUES (%s, %s, %s, %s, 'POST', %s, %s, now() + interval '24 hours')
        RETURNING id::text
        """,
        [scope, key, actor_user_id, actor_key, path, request_hash],
    )
    return None


def _idempotency_complete(scope: str, actor_user_id: str, key: str, response_status: int, response_body: dict, resource_type: str, resource_id: str):
    from django.core.serializers.json import DjangoJSONEncoder
    execute(
        """
        UPDATE edutrust.api_idempotency_keys
        SET status='COMPLETED', response_status=%s, response_body=%s::jsonb, resource_type=%s, resource_id=%s
        WHERE scope=%s AND actor_key=%s AND idempotency_key=%s
        """,
        [response_status, __import__('json').dumps(response_body, cls=DjangoJSONEncoder), resource_type, resource_id, scope, f"user:{actor_user_id}", key],
    )


# ---------------------------------------------------------------------------
# R8 — Parent completion (API §6.2–6.3 + PRD §8.1): profile read/update +
# dashboard summary.
#
# Recorded decisions (2026-08 session instruction — most sensible defaults):
# - GET /parents/me returns the contract fields (id, user_id, full_name,
#   preferred_language, created_at) plus phone_e164/email (PRD §8.1: the
#   parent manages name, phone/email and language — they must be readable).
# - PATCH /parents/me accepts preferred_language (allowlist ar/fr/en — the
#   platform's trilingual content model; parent_profiles default 'ar'),
#   full_name, phone_e164, email (PRD §8.1 authorizes name + phone/email;
#   §6.3 shows language under "non-sensitive profile fields"). Email is
#   normalized lowercase like registration; uniqueness conflicts -> 409
#   EMAIL_IN_USE / PHONE_IN_USE; empty values -> 400. Unknown/empty PATCH
#   returns the current profile (same convention as update_teacher_profile).
#   (phone_e164 is public.citext, same as registration inserts.)
# - Events (§6.1: "ADMIN_ACTION only if admin; otherwise optional profile
#   event"; the event_type enum has no PARENT_PROFILE_UPDATED and
#   migrations are frozen): no ledger event for name/language edits;
#   changing a LOGIN IDENTIFIER (email/phone) writes SECURITY_EVENT to the
#   Event Ledger (PRD §8.1: "Sensitive actions are logged in Event
#   Ledger"). The endpoint is PARENT-only, so the admin branch never
#   applies here.
# - Dashboard (§6.1 is a one-liner — "Parent dashboard summary", no event;
#   shape defined here as the sensible default): lightweight counts + the
#   next upcoming session —
#   students{count(ACTIVE)}; bookings{action_required(HELD/PAYMENT_PENDING),
#   upcoming(future BOOKED), completed, cancelled(CANCELLED/EXPIRED)};
#   sessions{scheduled, completed}; reviews{pending = completed sessions
#   without a review}; disputes{open(OPEN/UNDER_REVIEW via the parent's
#   bookings OR sessions)}; notifications{unread(status != READ)};
#   next_session = soonest SCHEDULED session (id/status/window) or null.
# ---------------------------------------------------------------------------
_PARENT_LANGUAGES = ("ar", "fr", "en")


def get_parent_me(user_id: str) -> dict:
    row = fetchone(
        """
        SELECT pp.id::text, pp.user_id::text, u.full_name, pp.preferred_language,
               u.phone_e164::text, u.email::text, pp.created_at
        FROM edutrust.parent_profiles pp
        JOIN edutrust.users u ON u.id = pp.user_id
        WHERE pp.user_id = %s
        """,
        [user_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Parent profile not found.", 404)
    return row


def update_parent_me(user_id: str, data: dict, request_id: str | None = None) -> dict:
    allowed = {"preferred_language", "full_name", "phone_e164", "email"}
    updates = {k: v for k, v in (data or {}).items() if k in allowed}
    if not updates:
        return get_parent_me(user_id)
    if "preferred_language" in updates and updates["preferred_language"] not in _PARENT_LANGUAGES:
        raise ApiError("VALIDATION_ERROR", "preferred_language must be one of ar, fr, en.", 400,
                       {"field": "preferred_language"})
    if "full_name" in updates and not (str(updates["full_name"]) or "").strip():
        raise ApiError("VALIDATION_ERROR", "full_name cannot be empty.", 400, {"field": "full_name"})
    email_value = phone_value = None
    if "email" in updates:
        email_value = (str(updates["email"]) or "").strip().lower() or None
        if not email_value:
            raise ApiError("VALIDATION_ERROR", "email cannot be empty.", 400, {"field": "email"})
    if "phone_e164" in updates:
        phone_value = (str(updates["phone_e164"]) or "").strip() or None
        if not phone_value:
            raise ApiError("VALIDATION_ERROR", "phone_e164 cannot be empty.", 400, {"field": "phone_e164"})
    with tx():
        if email_value and fetchone("SELECT id FROM edutrust.users WHERE lower(email::text) = lower(%s) AND id <> %s",
                                    [email_value, user_id]):
            raise ApiError("EMAIL_IN_USE", "This email is already registered.", 409)
        if phone_value and fetchone("SELECT id FROM edutrust.users WHERE phone_e164::text = %s AND id <> %s",
                                    [phone_value, user_id]):
            raise ApiError("PHONE_IN_USE", "This phone number is already registered.", 409)
        name_value = (str(updates["full_name"]) or "").strip() if "full_name" in updates else None
        if "full_name" in updates:
            execute("UPDATE edutrust.users SET full_name=%s, updated_at=now() WHERE id=%s", [name_value, user_id])
        if email_value is not None:
            execute("UPDATE edutrust.users SET email=%s, updated_at=now() WHERE id=%s", [email_value, user_id])
        if phone_value is not None:
            execute("UPDATE edutrust.users SET phone_e164=%s, updated_at=now() WHERE id=%s", [phone_value, user_id])
        if "preferred_language" in updates:
            execute("UPDATE edutrust.parent_profiles SET preferred_language=%s, updated_at=now() WHERE user_id=%s",
                    [updates["preferred_language"], user_id])
        identifier_fields = [f for f in ("email", "phone_e164") if f in updates]
        if identifier_fields:
            write_event("SECURITY_EVENT", "user", user_id, actor_user_id=user_id, actor_role="PARENT",
                        request_id=request_id, metadata={"action": "LOGIN_IDENTIFIER_CHANGED", "fields": identifier_fields})
    return get_parent_me(user_id)


def get_parent_dashboard(user_id: str) -> dict:
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [user_id])
    if not parent:
        raise ApiError("RESOURCE_NOT_FOUND", "Parent profile not found.", 404)
    pid = parent["id"]
    students = fetchone(
        "SELECT count(*)::int AS n FROM edutrust.student_profiles WHERE parent_id=%s AND status='ACTIVE'", [pid])
    bookings = fetchone(
        """
        SELECT count(*) FILTER (WHERE status IN ('HELD','PAYMENT_PENDING'))::int AS action_required,
               count(*) FILTER (WHERE status='BOOKED' AND scheduled_start >= now())::int AS upcoming,
               count(*) FILTER (WHERE status='COMPLETED')::int AS completed,
               count(*) FILTER (WHERE status IN ('CANCELLED','EXPIRED'))::int AS cancelled
        FROM edutrust.bookings WHERE parent_id=%s
        """,
        [pid],
    )
    sessions = fetchone(
        """
        SELECT count(*) FILTER (WHERE status='SCHEDULED')::int AS scheduled,
               count(*) FILTER (WHERE status='COMPLETED')::int AS completed
        FROM edutrust.sessions WHERE parent_id=%s
        """,
        [pid],
    )
    reviews_pending = fetchone(
        """
        SELECT count(*)::int AS n FROM edutrust.sessions s
        WHERE s.parent_id=%s AND s.status='COMPLETED'
          AND NOT EXISTS (SELECT 1 FROM edutrust.reviews r WHERE r.session_id = s.id)
        """,
        [pid],
    )
    disputes_open = fetchone(
        """
        SELECT count(*)::int AS n FROM edutrust.disputes d
        WHERE d.status IN ('OPEN','UNDER_REVIEW')
          AND (d.booking_id IN (SELECT id FROM edutrust.bookings WHERE parent_id=%s)
               OR d.session_id IN (SELECT id FROM edutrust.sessions WHERE parent_id=%s))
        """,
        [pid, pid],
    )
    unread = fetchone(
        "SELECT count(*)::int AS n FROM edutrust.notifications WHERE user_id=%s AND status <> 'READ'", [user_id])
    next_session = fetchone(
        """
        SELECT id::text, status::text, scheduled_start, scheduled_end
        FROM edutrust.sessions WHERE parent_id=%s AND status='SCHEDULED'
        ORDER BY scheduled_start LIMIT 1
        """,
        [pid],
    )
    return {
        "students": {"count": students["n"]},
        "bookings": {"action_required": bookings["action_required"], "upcoming": bookings["upcoming"],
                     "completed": bookings["completed"], "cancelled": bookings["cancelled"]},
        "sessions": {"scheduled": sessions["scheduled"], "completed": sessions["completed"]},
        "reviews": {"pending": reviews_pending["n"]},
        "disputes": {"open": disputes_open["n"]},
        "notifications": {"unread": unread["n"]},
        "next_session": next_session,
    }


def hold_booking(parent_user_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    request_hash = hashlib.sha256(json.dumps(data or {}, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("booking_hold", parent_user_id, idempotency_key, request_hash, "/api/v1/bookings/hold")
        if replay:
            return replay["response_body"]
        parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [parent_user_id])
        if not parent:
            raise ApiError("FORBIDDEN", "Parent profile is required.", 403)
        student_id = data.get("student_id")
        slot_id = data.get("availability_slot_id")
        teacher_subject_id = data.get("teacher_subject_id")
        if not student_id or not slot_id or not teacher_subject_id:
            raise ApiError("VALIDATION_ERROR", "student_id, teacher_subject_id, and availability_slot_id are required.", 400)
        student = fetchone("SELECT id::text FROM edutrust.student_profiles WHERE id=%s AND parent_id=%s", [student_id, parent["id"]])
        if not student:
            raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
        offer = fetchone(
            """
            SELECT ts.id::text, ts.teacher_id::text, ts.subject_id::text, ts.academic_level_id::text, ts.price_amount, ts.currency, ts.session_duration_minutes,
                   avs.starts_at, avs.ends_at, avs.mode::text, avs.status::text
            FROM edutrust.teacher_subjects ts
            JOIN edutrust.availability_slots avs ON avs.teacher_id=ts.teacher_id
            WHERE ts.id=%s AND avs.id=%s AND ts.is_active
            """,
            [teacher_subject_id, slot_id],
        )
        if not offer:
            raise ApiError("BOOKING_SLOT_UNAVAILABLE", "The selected slot is no longer available.", 409)
        if offer["status"] != "AVAILABLE":
            raise ApiError("BOOKING_SLOT_UNAVAILABLE", "The selected slot is no longer available.", 409)
        booking = fetchone(
            """
            INSERT INTO edutrust.bookings (booking_number, parent_id, student_id, teacher_id, teacher_subject_id, subject_id, academic_level_id, availability_slot_id, scheduled_start, scheduled_end, mode, price_amount, currency, status, hold_expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::edutrust.teaching_mode, %s, %s, 'HELD', now() + (%s * interval '1 second'))
            RETURNING id::text, status::text, parent_id::text, student_id::text, teacher_id::text, availability_slot_id::text, scheduled_start, scheduled_end, price_amount::text, currency, hold_expires_at
            """,
            [f"B-{uuid.uuid4().hex[:10]}", parent["id"], student_id, offer["teacher_id"], teacher_subject_id, offer["subject_id"], offer["academic_level_id"], slot_id, offer["starts_at"], offer["ends_at"], offer["mode"], offer["price_amount"], offer["currency"], settings.BOOKING_HOLD_DURATION_SECONDS],
        )
        write_event("BOOKING_CREATED", "booking", booking["id"], actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id)
        write_event("BOOKING_HELD", "booking", booking["id"], actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id)
        response = {"booking": booking}
        _idempotency_complete("booking_hold", parent_user_id, idempotency_key, 201, response, "booking", booking["id"])
        return response



def confirm_booking_dev_mock(parent_user_id: str, booking_id: str, request_id: str | None = None) -> dict:
    """Deprecated DEV compatibility endpoint.

    Routes through the new payment initiation + mock provider event pathway so there
    is not a second booking/payment/session business logic path.
    """
    idem = f"dev-confirm-payment-{booking_id}"
    payment_response = initiate_payment(parent_user_id, {"booking_id": booking_id, "provider": "OTHER"}, idem, request_id=request_id)
    payment_id = payment_response["payment"]["id"]
    return process_mock_provider_event(payment_id, "payment.confirmed", provider_event_id=f"dev-confirm-event-{booking_id}", request_id=request_id)


def list_bookings_for_user(user_id: str, roles: list[str], scope: str | None = None) -> list[dict]:
    if scope == "teacher" or "TEACHER" in roles and scope != "parent":
        teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [user_id])
        if not teacher:
            return []
        return fetchall(
            """
            SELECT b.id::text, b.status::text, b.scheduled_start, b.scheduled_end, b.price_amount::text, b.currency,
                   sp.display_name AS student_display_name, b.teacher_id::text, b.parent_id::text
            FROM edutrust.bookings b JOIN edutrust.student_profiles sp ON sp.id=b.student_id
            WHERE b.teacher_id=%s ORDER BY b.scheduled_start DESC
            """,
            [teacher["id"]],
        )
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [user_id])
    if not parent:
        return []
    return fetchall(
        """
        SELECT b.id::text, b.status::text, b.scheduled_start, b.scheduled_end, b.price_amount::text, b.currency,
               tp.public_name AS teacher_name, b.teacher_id::text, b.student_id::text
        FROM edutrust.bookings b JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        WHERE b.parent_id=%s ORDER BY b.scheduled_start DESC
        """,
        [parent["id"]],
    )


def get_booking_for_user(user_id: str, roles: list[str], booking_id: str) -> dict:
    row = fetchone(
        """
        SELECT b.id::text, b.status::text, b.parent_id::text, b.teacher_id::text, b.student_id::text, b.scheduled_start, b.scheduled_end,
               b.price_amount::text, b.currency, pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
        FROM edutrust.bookings b
        JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        WHERE b.id=%s
        """,
        [booking_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Booking not found.", 404)
    if row["parent_user_id"] != user_id and row["teacher_user_id"] != user_id and "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "You do not have access to this booking.", 403)
    # VS8 (Addendum v1.1 section 8.2): refund_summary when applicable.
    refund_rows = fetchall(
        "SELECT status::text, approved_amount, currency FROM edutrust.refunds WHERE booking_id=%s ORDER BY created_at",
        [booking_id],
    )
    if refund_rows:
        total = sum((r["approved_amount"] for r in refund_rows if r["approved_amount"] is not None), Decimal("0"))
        active = next((r["status"] for r in reversed(refund_rows) if r["status"] in REFUND_ACTIVE_STATUSES), None)
        row["refund_summary"] = {
            "has_refund_activity": True,
            "active_refund_status": active,
            "total_approved_refund_amount": str(total.quantize(Decimal("0.01"))),
            "currency": "DZD",
        }
    return row


def _create_cancellation_refund(booking: dict, user_id: str, actor_role: str, reason: str,
                               request_id: str | None, reason_code: str) -> str | None:
    """Refund ELIGIBILITY for a cancelled paid booking (R4 D6 / R5 D6): a FULL
    refund row in REQUESTED on the latest CONFIRMED payment. Approval and
    amounts stay in the VS8 OPS refund workflow. An existing active refund on
    the payment is reused, never duplicated. Returns the refund id or None."""
    payment = fetchone(
        "SELECT id::text, amount::text, currency, provider FROM edutrust.payments WHERE booking_id=%s AND status='CONFIRMED' ORDER BY confirmed_at DESC",
        [booking["id"]],
    )
    if not payment:
        return None
    existing = fetchone(
        "SELECT id::text FROM edutrust.refunds WHERE payment_id=%s AND status IN ('REQUESTED','APPROVED','PROVIDER_PENDING','SUCCEEDED') ORDER BY created_at",
        [payment["id"]],
    )
    if existing:
        return existing["id"]
    row = fetchone(
        """
        INSERT INTO edutrust.refunds (payment_id, booking_id, provider, refund_type, status, requested_amount, currency, reason, reason_code, idempotency_key, requested_by_user_id)
        VALUES (%s,%s,%s,'FULL','REQUESTED',%s,%s,%s,%s,%s,%s)
        RETURNING id::text
        """,
        [payment["id"], booking["id"], payment["provider"], payment["amount"], payment["currency"],
         f"Cancellation: {reason}", reason_code, f"cancel-refund-{payment['id']}", user_id],
    )
    write_event("REFUND_REQUESTED", "refund", row["id"], actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"booking_id": booking["id"], "reason_code": reason_code})
    return row["id"]


# ---------------------------------------------------------------------------
# R4 — Booking cancellation (API §11.6 + State Machines §6.3 side flows).
#
# Recorded decisions (2026-08 session instruction — most sensible defaults,
# note the decision):
# - Actors: PARENT (own booking), TEACHER (own booking), OPS/ADMIN (any
#   booking). `reason` is required for every actor (contract stores reason +
#   actor; OPS/ADMIN override needs one too).
# - Cancellable states: HELD, PAYMENT_PENDING, BOOKED (SM §6.3 source
#   states). Everything else (COMPLETED/EXPIRED/CANCELLED/DISPUTED) -> 409
#   INVALID_STATE_TRANSITION ("Cannot cancel COMPLETED booking").
# - Deadline: no cancellation deadline is defined in any policy artifact
#   (Product Ops Policy Decisions has none) -> default: PARENT/TEACHER may
#   cancel until `scheduled_start`; after that only OPS/ADMIN override.
# - Session side (SM: SCHEDULED/STARTED -> CANCELLED via booking cancellation
#   flow, "Lock booking + session"): a linked SCHEDULED/STARTED session is
#   cancelled in the same transaction. A COMPLETED or NO_SHOW_* session means
#   the outcome is already resolved -> 409 for everyone ("No completed
#   session" condition); dispute/refund flows are the remedy there.
# - Slot: released back to AVAILABLE (held_* cleared) exactly like the
#   hold-expiry job — the partial unique index ux_one_active_booking_per_slot
#   is the slot authority, so release = free for rebooking.
# - Refunds ("may create refund eligibility"): when the booking has a
#   CONFIRMED payment and `requested_refund: true`, a FULL refund row is
#   created in status REQUESTED (reason_code BOOKING_CANCELLED,
#   requested_by = actor) — eligibility only; amounts/approval stay in the
#   VS8 OPS refund workflow. If an active refund already exists for that
#   payment, no second row is created (existing id returned).
# - Payments: a still-PENDING/FAILED payment on the cancelled booking is left
#   untouched (payment-timeout job owns that lifecycle).
# - Events: BOOKING_CANCELLED (actor + reason + session/refund metadata; the
#   event_type enum has no SESSION_CANCELLED, so the session cancel is
#   recorded in the booking event metadata) + REFUND_REQUESTED when a refund
#   row is created. Notifications: parent + teacher "Booking cancelled"
#   (Architecture 20.2 event, sensible-default extension convention).
# - Teacher cancellation metrics ("affects cancellation metrics", §11.6):
#   no cancellation metric is defined in the R16 trust-metric formulas ->
#   out of scope here; the facts are queryable from event_ledger + bookings.
# ---------------------------------------------------------------------------
def cancel_booking(user_id: str, roles: list[str], booking_id: str, data: dict,
                   idempotency_key: str | None = None, request_id: str | None = None) -> dict:
    import json
    reason = (data.get("reason") or "").strip()
    if len(reason) < 3:
        raise ApiError("VALIDATION_ERROR", "reason is required (at least 3 characters).", 400)
    requested_refund = bool(data.get("requested_refund"))
    is_ops = "OPS" in roles or "ADMIN" in roles
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else ("TEACHER" if "TEACHER" in roles else "PARENT"))
    request_hash = hashlib.sha256(json.dumps({"booking_id": booking_id, "data": data or {}}, sort_keys=True, default=str).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("booking_cancel", user_id, idempotency_key, request_hash, f"/api/v1/bookings/{booking_id}/cancel")
        if replay:
            return replay["response_body"]
        booking = fetchone(
            """
            SELECT b.id::text, b.status::text, b.scheduled_start, b.availability_slot_id::text,
                   b.parent_id::text, b.teacher_id::text, b.price_amount::text, b.currency,
                   pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
            FROM edutrust.bookings b
            JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
            JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
            WHERE b.id=%s
            FOR UPDATE OF b
            """,
            [booking_id],
        )
        if not booking:
            raise ApiError("RESOURCE_NOT_FOUND", "Booking not found.", 404)
        if not is_ops and booking["parent_user_id"] != user_id and booking["teacher_user_id"] != user_id:
            raise ApiError("FORBIDDEN", "You do not have access to this booking.", 403)
        if booking["status"] not in ("HELD", "PAYMENT_PENDING", "BOOKED"):
            raise ApiError("INVALID_STATE_TRANSITION", "Booking cannot be cancelled from its current state.", 422,
                           {"booking_status": booking["status"]})
        if not is_ops and booking["scheduled_start"] <= timezone.now():
            raise ApiError("CANCELLATION_DEADLINE_PASSED", "This booking can only be cancelled by OPS/ADMIN after its start time.", 409)
        session = fetchone(
            "SELECT id::text, status::text FROM edutrust.sessions WHERE booking_id=%s ORDER BY created_at FOR UPDATE",
            [booking_id],
        )
        session_cancelled_id = None
        if session and session["status"] in ("COMPLETED", "NO_SHOW_STUDENT", "NO_SHOW_TEACHER"):
            raise ApiError("SESSION_NOT_CANCELLABLE", "The session outcome is already resolved; use the dispute/refund flows.", 409,
                           {"session_status": session["status"]})
        if session and session["status"] in ("SCHEDULED", "STARTED"):
            execute("UPDATE edutrust.sessions SET status='CANCELLED', updated_at=now() WHERE id=%s", [session["id"]])
            session_cancelled_id = session["id"]
        execute(
            """
            UPDATE edutrust.bookings
            SET status='CANCELLED', cancellation_reason=%s, cancelled_by_user_id=%s, cancelled_at=now(), updated_at=now()
            WHERE id=%s
            """,
            [reason, user_id, booking_id],
        )
        execute(
            "UPDATE edutrust.availability_slots SET status='AVAILABLE', held_until=NULL, held_by_parent_id=NULL, updated_at=now() WHERE id=%s",
            [booking["availability_slot_id"]],
        )
        refund_id = None
        if requested_refund and booking["status"] == "BOOKED":
            refund_id = _create_cancellation_refund(booking, user_id, actor_role, f"Cancellation: {reason}", request_id, "BOOKING_CANCELLED")
        write_event("BOOKING_CANCELLED", "booking", booking_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id,
                    metadata={"reason": reason, "previous_status": booking["status"],
                              "session_cancelled_id": session_cancelled_id, "refund_id": refund_id})
        # R12/R4 notifications: parent + teacher "Booking cancelled".
        _notify_in_app(booking["parent_user_id"], "BOOKING_CANCELLED", "booking", booking_id)
        _notify_in_app(booking["teacher_user_id"], "BOOKING_CANCELLED", "booking", booking_id)
        updated = fetchone(
            "SELECT id::text, status::text, cancellation_reason, cancelled_by_user_id::text, cancelled_at, scheduled_start, scheduled_end, price_amount::text, currency FROM edutrust.bookings WHERE id=%s",
            [booking_id],
        )
        response = {
            "booking": updated,
            "session_cancelled_id": session_cancelled_id,
            "refund_id": refund_id,
            "slot_released": True,
        }
        _idempotency_complete("booking_cancel", user_id, idempotency_key, 200, response, "booking", booking_id)
        return response


# ---------------------------------------------------------------------------
# R5 — Booking reschedule (API §11.7). Model chosen (session instruction +
# §11.7 option 1, "preferred for auditability"): CONTROLLED OPERATION = cancel
# the old booking + create a new HELD booking, linked in event metadata. Not
# a silent slot mutation.
#
# Recorded decisions (2026-08 session instruction — most sensible defaults):
# - Actors: PARENT/TEACHER (own booking), OPS/ADMIN (any). §11.1's summary
#   lists PARENT/TEACHER/OPS; ADMIN is included for operational parity with
#   §11.6 cancel — hold is PARENT-only, so without ADMIN here an operator
#   could not complete a reschedule through the API at all.
# - Body: {"new_availability_slot_id", "reason" (>=3), "requested_refund"
#   (optional, DEFAULT TRUE — a paid reschedule should not silently strand
#   the old payment; set false to defer the decision)} + Idempotency-Key
#   (booking_reschedule scope).
# - New slot rules: must exist, belong to the SAME teacher (a time change,
#   not a rebooking with someone else), be a different slot, start in the
#   future, and be AVAILABLE (same check as hold).
# - State/deadline/session/slot-release semantics are exactly R4's (the old
#   booking IS cancelled): HELD/PAYMENT_PENDING/BOOKED only; parent/teacher
#   before scheduled_start; linked SCHEDULED/STARTED session cancelled,
#   resolved outcomes refuse; old slot released to AVAILABLE.
# - Price is PRESERVED from the old booking (reschedule changes the time,
#   not the agreed price). teacher_subject/window/mode come from the new
#   slot's tuple; the new booking starts as HELD with the standard hold
#   expiry — payment moves through the normal initiate flow. (A payment
#   "transfer" mechanism does not exist in the schema — payments are
#   booking-bound — so refund eligibility on the old payment is the
#   contract's stated money consequence.)
# - Refund: same helper as R4 (reason_code 'RESCHEDULED' on this path).
# - Events (SM §11.1: reschedule emits "BOOKING_CANCELLED + new booking
#   events"): BOOKING_CANCELLED on the old booking with
#   rescheduled_to_booking_id metadata + BOOKING_CREATED/BOOKING_HELD on the
#   new one with rescheduled_from_booking_id metadata. There is no
#   BOOKING_RESCHEDULED value in the event_type enum (migrations are frozen).
# - Notifications: parent + teacher "Booking rescheduled" (event_type NULL —
#   enum has no reschedule value; copy is the approved-style default).
# ---------------------------------------------------------------------------
def reschedule_booking(user_id: str, roles: list[str], booking_id: str, data: dict,
                       idempotency_key: str | None = None, request_id: str | None = None) -> dict:
    import json
    reason = (data.get("reason") or "").strip()
    if len(reason) < 3:
        raise ApiError("VALIDATION_ERROR", "reason is required (at least 3 characters).", 400)
    new_slot_id = (data.get("new_availability_slot_id") or "").strip()
    if not new_slot_id:
        raise ApiError("VALIDATION_ERROR", "new_availability_slot_id is required.", 400)
    requested_refund = bool(data.get("requested_refund", True))
    # R5 completion (queue item "has_active_bookings confirmation", NOTE'd
    # default D11): rescheduling a BOOKED booking is money-moved + live-session
    # destructive (session cancelled, refund requested). The caller must
    # acknowledge it explicitly with confirm_active_bookings=true; otherwise
    # 409 ACTIVE_BOOKINGS_CONFIRMATION_REQUIRED carries the pre-flight facts
    # (has_active_bookings + states) so a UI can render the confirmation.
    # HELD/PAYMENT_PENDING reschedules need no acknowledgement (nothing
    # irreversible yet) and behave exactly as before. The flag is recorded in
    # the BOOKING_CANCELLED audit metadata when given.
    confirm_active_bookings = bool(data.get("confirm_active_bookings", False))
    is_ops = "OPS" in roles or "ADMIN" in roles
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else ("TEACHER" if "TEACHER" in roles else "PARENT"))
    request_hash = hashlib.sha256(json.dumps({"booking_id": booking_id, "data": data or {}}, sort_keys=True, default=str).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("booking_reschedule", user_id, idempotency_key, request_hash, f"/api/v1/bookings/{booking_id}/reschedule")
        if replay:
            return replay["response_body"]
        booking = fetchone(
            """
            SELECT b.id::text, b.status::text, b.scheduled_start, b.availability_slot_id::text,
                   b.parent_id::text, b.student_id::text, b.teacher_id::text, b.teacher_subject_id::text,
                   b.subject_id::text, b.academic_level_id::text, b.price_amount::text, b.currency, b.mode::text,
                   pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
            FROM edutrust.bookings b
            JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
            JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
            WHERE b.id=%s
            FOR UPDATE OF b
            """,
            [booking_id],
        )
        if not booking:
            raise ApiError("RESOURCE_NOT_FOUND", "Booking not found.", 404)
        if not is_ops and booking["parent_user_id"] != user_id and booking["teacher_user_id"] != user_id:
            raise ApiError("FORBIDDEN", "You do not have access to this booking.", 403)
        if booking["status"] not in ("HELD", "PAYMENT_PENDING", "BOOKED"):
            raise ApiError("INVALID_STATE_TRANSITION", "Booking cannot be rescheduled from its current state.", 422,
                           {"booking_status": booking["status"]})
        if booking["status"] == "BOOKED" and not confirm_active_bookings:
            pre = fetchone(
                """
                SELECT
                  (SELECT status::text FROM edutrust.payments WHERE booking_id=%s ORDER BY created_at DESC LIMIT 1) AS payment_status,
                  (SELECT status::text FROM edutrust.sessions WHERE booking_id=%s ORDER BY created_at LIMIT 1) AS session_status
                """,
                [booking_id, booking_id],
            )
            raise ApiError("ACTIVE_BOOKINGS_CONFIRMATION_REQUIRED",
                           "This booking has active obligations (paid + scheduled); resend with confirm_active_bookings=true to acknowledge the consequences (session cancelled, refund requested).",
                           409, {"has_active_bookings": True, "booking_status": booking["status"],
                                 "payment_status": pre["payment_status"], "session_status": pre["session_status"]})
        if not is_ops and booking["scheduled_start"] <= timezone.now():
            raise ApiError("CANCELLATION_DEADLINE_PASSED", "This booking can only be rescheduled by OPS/ADMIN after its start time.", 409)
        if new_slot_id == booking["availability_slot_id"]:
            raise ApiError("RESCHEDULE_SAME_SLOT", "new_availability_slot_id must differ from the current slot.", 400)
        slot = fetchone(
            "SELECT id::text, teacher_id::text, starts_at, ends_at, mode::text, status::text FROM edutrust.availability_slots WHERE id=%s FOR UPDATE",
            [new_slot_id],
        )
        if not slot:
            raise ApiError("BOOKING_SLOT_UNAVAILABLE", "The selected slot is no longer available.", 409)
        if slot["teacher_id"] != booking["teacher_id"]:
            raise ApiError("SLOT_TEACHER_MISMATCH", "The new slot must belong to the same teacher.", 400)
        if slot["starts_at"] <= timezone.now():
            raise ApiError("SLOT_IN_PAST", "The new slot must start in the future.", 400)
        if slot["status"] != "AVAILABLE":
            raise ApiError("BOOKING_SLOT_UNAVAILABLE", "The selected slot is no longer available.", 409)
        session = fetchone(
            "SELECT id::text, status::text FROM edutrust.sessions WHERE booking_id=%s ORDER BY created_at FOR UPDATE",
            [booking_id],
        )
        session_cancelled_id = None
        if session and session["status"] in ("COMPLETED", "NO_SHOW_STUDENT", "NO_SHOW_TEACHER"):
            raise ApiError("SESSION_NOT_CANCELLABLE", "The session outcome is already resolved; use the dispute/refund flows.", 409,
                           {"session_status": session["status"]})
        if session and session["status"] in ("SCHEDULED", "STARTED"):
            execute("UPDATE edutrust.sessions SET status='CANCELLED', updated_at=now() WHERE id=%s", [session["id"]])
            session_cancelled_id = session["id"]
        # New booking first (its id lands in the old booking's event metadata).
        new_booking = fetchone(
            """
            INSERT INTO edutrust.bookings (booking_number, parent_id, student_id, teacher_id, teacher_subject_id, subject_id, academic_level_id, availability_slot_id, scheduled_start, scheduled_end, mode, price_amount, currency, status, hold_expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::edutrust.teaching_mode, %s, %s, 'HELD', now() + (%s * interval '1 second'))
            RETURNING id::text, status::text, scheduled_start, scheduled_end, price_amount::text, currency
            """,
            [f"B-{uuid.uuid4().hex[:10]}", booking["parent_id"], booking["student_id"], booking["teacher_id"],
             booking["teacher_subject_id"], booking["subject_id"], booking["academic_level_id"], new_slot_id,
             slot["starts_at"], slot["ends_at"], slot["mode"], booking["price_amount"], booking["currency"],
             settings.BOOKING_HOLD_DURATION_SECONDS],
        )
        execute(
            """
            UPDATE edutrust.bookings
            SET status='CANCELLED', cancellation_reason=%s, cancelled_by_user_id=%s, cancelled_at=now(), updated_at=now()
            WHERE id=%s
            """,
            [f"Rescheduled: {reason}", user_id, booking_id],
        )
        execute(
            "UPDATE edutrust.availability_slots SET status='AVAILABLE', held_until=NULL, held_by_parent_id=NULL, updated_at=now() WHERE id=%s",
            [booking["availability_slot_id"]],
        )
        refund_id = None
        if requested_refund and booking["status"] == "BOOKED":
            refund_id = _create_cancellation_refund(booking, user_id, actor_role, f"Rescheduled: {reason}", request_id, "RESCHEDULED")
        write_event("BOOKING_CANCELLED", "booking", booking_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id,
                    metadata={"reason": reason, "previous_status": booking["status"], "reschedule": True,
                              "rescheduled_to_booking_id": new_booking["id"],
                              "has_active_bookings": booking["status"] == "BOOKED",
                              "confirmed_active_bookings": confirm_active_bookings,
                              "session_cancelled_id": session_cancelled_id, "refund_id": refund_id})
        write_event("BOOKING_CREATED", "booking", new_booking["id"], actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"rescheduled_from_booking_id": booking_id, "reschedule": True})
        write_event("BOOKING_HELD", "booking", new_booking["id"], actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"rescheduled_from_booking_id": booking_id, "reschedule": True})
        _notify_in_app(booking["parent_user_id"], "BOOKING_RESCHEDULED", "booking", new_booking["id"])
        _notify_in_app(booking["teacher_user_id"], "BOOKING_RESCHEDULED", "booking", new_booking["id"])
        response = {
            "booking": new_booking,
            "rescheduled_from_booking_id": booking_id,
            "session_cancelled_id": session_cancelled_id,
            "refund_id": refund_id,
            "has_active_bookings": booking["status"] == "BOOKED",
            "confirmed_active_bookings": confirm_active_bookings,
        }
        _idempotency_complete("booking_reschedule", user_id, idempotency_key, 200, response, "booking", new_booking["id"])
        return response


def expire_held_bookings() -> dict:
    """Hold-expiry core (Planning §11 job 1: 'Expire stale booking holds —
    Idempotent; lock booking/slot'). HELD bookings past hold_expires_at ->
    EXPIRED + slot released, under FOR UPDATE locks. Safe to retry. Returns
    {'expired': n, 'ids': [booking ids]}."""
    with tx():
        rows = fetchall(
            """
            SELECT id::text, availability_slot_id::text
            FROM edutrust.bookings
            WHERE status='HELD' AND hold_expires_at IS NOT NULL AND hold_expires_at < now()
            FOR UPDATE
            """
        )
        for row in rows:
            execute("UPDATE edutrust.bookings SET status='EXPIRED', updated_at=now() WHERE id=%s", [row["id"]])
            execute("UPDATE edutrust.availability_slots SET status='AVAILABLE', held_until=NULL, held_by_parent_id=NULL, updated_at=now() WHERE id=%s", [row["availability_slot_id"]])
        return {"expired": len(rows), "ids": [row["id"] for row in rows]}


def run_hold_expiry_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/expire-held-bookings (R15 job 1 of 8 — Planning §11
    'Hold expiry job | Expire stale booking holds | Idempotent; lock
    booking/slot'; 'All jobs must be idempotent and safe to retry').

    Recorded decisions (2026-08 session instruction — most sensible defaults):
    - Manual OPS/ADMIN trigger, same convention as the R15 notification worker
      (there is no scheduler in DEV; recurring execution is R21 ops
      infrastructure). Audited (ADMIN_ACTION EXPIRE_HELD_BOOKINGS +
      ADMIN_ACCESS). The core expire_held_bookings() is itself idempotent
      (status-guarded rows + FOR UPDATE locks), so repeated triggers are safe.
    - Only HELD bookings past hold_expires_at are touched; PAYMENT_PENDING
      bookings belong to the separate payment-timeout job (Planning §11 job 2,
      'do not auto-confirm without provider proof' — not implemented here).
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    result = expire_held_bookings()
    write_event("ADMIN_ACTION", "booking", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "EXPIRE_HELD_BOOKINGS", "job": True,
                                                 "expired": result["expired"]})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_hold_expiry", "request_id": request_id})
    return result


def run_payment_timeout_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/payment-timeout (R15 job 2 of 8 — Planning §11
    'Payment timeout/reconciliation job | Detect stale payment pending
    states | Do not auto-confirm without provider proof').

    Recorded decisions (2026-08 session instruction — most sensible defaults):
    - Manual OPS/ADMIN trigger, same convention as job 1 / the R15 notification
      worker (no scheduler in DEV; recurring execution is R21). Audited
      (ADMIN_ACTION RUN_PAYMENT_TIMEOUT_JOB + ADMIN_ACCESS jobs_payment_timeout).
    - TIMEOUT half: PAYMENT_PENDING bookings past their own hold_expires_at ->
      EXPIRED + slot released (AVAILABLE, hold fields cleared). Job 1
      explicitly deferred PAYMENT_PENDING bookings to this job; the deadline is
      the booking's existing hold_expires_at (no new policy invented).
    - RECONCILIATION half (never invents provider state):
      * a PROCESSED 'payment.failed' provider proof on an open (INITIATED/
        PENDING) payment -> payment reconciled to FAILED (failed_at set,
        PAYMENT_FAILED event + in-app parent notification — same effect as the
        mock/fail path, but driven by the stored proof).
      * a PROCESSED 'payment.confirmed' provider proof on a payment still
        open is a contradictory state (unreachable under the atomic provider-
        event processing; re-applying the confirmation would double-post the
        ledger). The job does NOT auto-confirm and does NOT re-apply: it flags
        the payment in `reconciliation_required` and writes the existing
        PAYMENT_RECONCILIATION_REQUIRED anomaly event. This is the explicit
        enforcement of the critical rule 'do not auto-confirm without provider
        proof'.
      * no proof -> the payment is left untouched (no auto-confirm, no
        invented failure). A late provider confirmation still flows through
        the designed R6 late-payment path (confirm + auto-refund).
    - DETECTION half: open payments on hold-expired bookings (any booking
      state) are reported as `stale_open_payments` — detection only, no
      state change (they remain late-payment candidates).
    - Idempotent: every mutation is state-guarded (FOR UPDATE locks on
      booking + payments); a repeated run makes zero changes and only
      re-reports the lingering stale pending payments.
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    summary = {
        "expired_bookings": 0, "expired_booking_ids": [],
        "failures_reconciled": 0,
        "reconciliation_required": [],
        "stale_open_payments": 0, "stale_open_payment_ids": [],
    }
    with tx():
        bookings = fetchall(
            """
            SELECT b.id::text, b.availability_slot_id::text
            FROM edutrust.bookings b
            WHERE b.status='PAYMENT_PENDING'
              AND b.hold_expires_at IS NOT NULL AND b.hold_expires_at <= now()
            ORDER BY b.hold_expires_at
            FOR UPDATE
            """
        )
        for booking in bookings:
            payments = fetchall(
                """
                SELECT p.id::text, p.status::text
                FROM edutrust.payments p
                WHERE p.booking_id=%s AND p.status IN ('INITIATED','PENDING')
                ORDER BY p.created_at
                FOR UPDATE
                """,
                [booking["id"]],
            )
            for payment in payments:
                confirmed_proof = fetchone(
                    """
                    SELECT id::text FROM edutrust.payment_provider_events
                    WHERE payment_id=%s AND provider='OTHER' AND event_type='payment.confirmed' AND status='PROCESSED'
                    LIMIT 1
                    """,
                    [payment["id"]],
                )
                failed_proof = fetchone(
                    """
                    SELECT id::text, provider_event_id FROM edutrust.payment_provider_events
                    WHERE payment_id=%s AND provider='OTHER' AND event_type='payment.failed' AND status='PROCESSED'
                    LIMIT 1
                    """,
                    [payment["id"]],
                )
                if confirmed_proof:
                    # Contradictory state — flag, never auto-confirm (critical rule).
                    summary["reconciliation_required"].append(payment["id"])
                    write_event("PAYMENT_RECONCILIATION_REQUIRED", "payment", payment["id"],
                                actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                                metadata={"job": "payment_timeout", "contradiction": "confirmed_proof_with_open_payment"})
                elif failed_proof:
                    execute("UPDATE edutrust.payments SET status='FAILED', failed_at=now(), updated_at=now() WHERE id=%s", [payment["id"]])
                    summary["failures_reconciled"] += 1
                    write_event("PAYMENT_FAILED", "payment", payment["id"],
                                actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                                metadata={"job": "payment_timeout", "provider_event_id": failed_proof["provider_event_id"]})
                    _notify_payment_failed(payment["id"])
                else:
                    summary["stale_open_payments"] += 1
                    summary["stale_open_payment_ids"].append(payment["id"])
            execute("UPDATE edutrust.bookings SET status='EXPIRED', updated_at=now() WHERE id=%s", [booking["id"]])
            execute("UPDATE edutrust.availability_slots SET status='AVAILABLE', held_until=NULL, held_by_parent_id=NULL, updated_at=now() WHERE id=%s", [booking["availability_slot_id"]])
            summary["expired_bookings"] += 1
            summary["expired_booking_ids"].append(booking["id"])
        # Detection: lingering open payments on hold-expired bookings in any
        # state (e.g. expired by an earlier run — late-payment candidates).
        lingering = fetchall(
            """
            SELECT p.id::text
            FROM edutrust.payments p JOIN edutrust.bookings b ON b.id=p.booking_id
            WHERE p.status IN ('INITIATED','PENDING')
              AND b.hold_expires_at IS NOT NULL AND b.hold_expires_at <= now()
              AND b.status <> 'PAYMENT_PENDING'
            ORDER BY p.created_at
            """
        )
        for row in lingering:
            if row["id"] not in summary["stale_open_payment_ids"]:
                summary["stale_open_payments"] += 1
                summary["stale_open_payment_ids"].append(row["id"])
    write_event("ADMIN_ACTION", "payment", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "RUN_PAYMENT_TIMEOUT_JOB", "job": True,
                          "expired_bookings": summary["expired_bookings"],
                          "failures_reconciled": summary["failures_reconciled"],
                          "reconciliation_required": len(summary["reconciliation_required"]),
                          "stale_open_payments": summary["stale_open_payments"]})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_payment_timeout", "request_id": request_id})
    return summary


def run_trust_metrics_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/recalc-trust-metrics (R15 job 5 of 8 / R16 —
    Planning §11 'Metrics worker | Recalculate teacher trust metrics | Only
    worker can update derived metrics'; SM §13.4 'reviews + sessions +
    bookings + disputes -> Metrics Worker -> teacher_trust_metrics ->
    Teacher Trust Profile API'; schema trigger trg_teacher_trust_metrics_
    protect blocks every writer except one with
    edutrust.internal_metric_update=on).

    Recorded decisions (2026-08 session instruction — most sensible defaults;
    the derived-metric spec is partly INFERRED, so each definition is noted):
    - Manual OPS/ADMIN trigger, same convention as jobs 1/2 (no scheduler in
      DEV; recurring execution is R21). Audited (ADMIN_ACTION
      RECALC_TRUST_METRICS + ADMIN_ACCESS jobs_trust_metrics).
    - Pure recalculation from the source-of-truth tables (sessions, reviews,
      bookings, disputes) — one set-based upsert for every teacher_profile, so
      the table always mirrors the sources; idempotent by construction.
    - Metric definitions (schema columns are the fixed target):
      * completed_sessions_count = sessions status COMPLETED.
      * verified_rating = AVG(reviews.rating) over is_verified + status
        VISIBLE reviews only — moderated states (FLAGGED/HIDDEN/REMOVED) are
        moderation interventions excluded from the 'verified' aggregate
        (SM §10.3: REMOVED 'excluded from ... metrics'; the product principle
        is verified reviews). NULL when none.
      * review_count = same population as verified_rating.
      * attendance_rate = 100 * attended / (attended + teacher_absent) where
        attended = attendance_status IN (PRESENT, PARTIAL, STUDENT_ABSENT)
        (teacher was at the appointment; PARTIAL counts as attended;
        STUDENT_ABSENT means the teacher showed) and teacher_absent =
        TEACHER_ABSENT. NO_SHOW_TEACHER requires admin confirmation (SM §8.6),
        so the status is authoritative when computed. NULL when no assessable
        session.
      * cancellation_rate = 100 * CANCELLED / (BOOKED + COMPLETED + CANCELLED)
        bookings — booking-level (a cancellation while PAYMENT_PENDING has no
        session, so session-level would understate). NULL when none.
      * dispute_rate = 100 * disputes (status OPEN/UNDER_REVIEW/RESOLVED —
        REJECTED/CANCELLED are dismissed) attached to a settled session
        (COMPLETED/NO_SHOW_*) / settled sessions, capped at 100 (multiple
        disputes can attach to one settled session; the schema CHECK keeps
        the column 0-100). NULL when none.
      * repeat_booking_rate = 100 * students with >= 2 delivered bookings
        (BOOKED/COMPLETED) / distinct students with delivered bookings. NULL
        when none.
      * avg_response_seconds = NULL — no response-time source exists in the
        approved schema; not invented.
    - Only this worker path sets edutrust.internal_metric_update=on (SET
      LOCAL inside its transaction), satisfying 'only worker can update
      derived metrics' — the trigger guard is verified by tests.
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    with tx():
        execute("SET LOCAL edutrust.internal_metric_update = on")
        updated = execute(
            """
            WITH s AS (
              SELECT teacher_id,
                count(*) FILTER (WHERE status = 'COMPLETED')::int AS completed_sessions_count,
                CASE WHEN count(*) FILTER (WHERE attendance_status IN ('PRESENT','PARTIAL','STUDENT_ABSENT','TEACHER_ABSENT')) > 0
                     THEN round(100.0 * count(*) FILTER (WHERE attendance_status IN ('PRESENT','PARTIAL','STUDENT_ABSENT'))
                                / count(*) FILTER (WHERE attendance_status IN ('PRESENT','PARTIAL','STUDENT_ABSENT','TEACHER_ABSENT')), 2)
                     ELSE NULL END AS attendance_rate,
                count(*) FILTER (WHERE status IN ('COMPLETED','NO_SHOW_STUDENT','NO_SHOW_TEACHER'))::int AS settled_sessions
              FROM edutrust.sessions
              GROUP BY teacher_id
            ),
            b AS (
              SELECT teacher_id,
                CASE WHEN count(*) FILTER (WHERE status IN ('BOOKED','COMPLETED','CANCELLED')) > 0
                     THEN round(100.0 * count(*) FILTER (WHERE status = 'CANCELLED')
                                / count(*) FILTER (WHERE status IN ('BOOKED','COMPLETED','CANCELLED')), 2)
                     ELSE NULL END AS cancellation_rate,
                count(DISTINCT student_id) FILTER (WHERE status IN ('BOOKED','COMPLETED'))::int AS delivered_students
              FROM edutrust.bookings
              GROUP BY teacher_id
            ),
            rs AS (
              SELECT teacher_id, count(*)::int AS repeat_students
              FROM (
                SELECT teacher_id, student_id
                FROM edutrust.bookings
                WHERE status IN ('BOOKED','COMPLETED')
                GROUP BY teacher_id, student_id
                HAVING count(*) >= 2
              ) t
              GROUP BY teacher_id
            ),
            d AS (
              SELECT ses.teacher_id, count(*)::int AS disputes
              FROM edutrust.disputes dip
              JOIN edutrust.sessions ses ON ses.id = dip.session_id
              WHERE dip.status IN ('OPEN','UNDER_REVIEW','RESOLVED')
                AND ses.status IN ('COMPLETED','NO_SHOW_STUDENT','NO_SHOW_TEACHER')
              GROUP BY ses.teacher_id
            ),
            r AS (
              SELECT teacher_id,
                round(avg(rating)::numeric, 2) AS verified_rating,
                count(*)::int AS review_count
              FROM edutrust.reviews
              WHERE is_verified AND status = 'VISIBLE'
              GROUP BY teacher_id
            )
            INSERT INTO edutrust.teacher_trust_metrics AS m
              (teacher_id, completed_sessions_count, attendance_rate, cancellation_rate,
               avg_response_seconds, verified_rating, review_count, dispute_rate,
               repeat_booking_rate, calculated_at)
            SELECT tp.id,
              COALESCE(s.completed_sessions_count, 0),
              s.attendance_rate,
              b.cancellation_rate,
              NULL,
              r.verified_rating,
              COALESCE(r.review_count, 0),
              CASE WHEN s.settled_sessions > 0
                   THEN LEAST(100.0, round(100.0 * COALESCE(d.disputes, 0) / s.settled_sessions, 2))
                   ELSE NULL END,
              CASE WHEN b.delivered_students > 0
                   THEN round(100.0 * COALESCE(rs.repeat_students, 0) / b.delivered_students, 2)
                   ELSE NULL END,
              now()
            FROM edutrust.teacher_profiles tp
            LEFT JOIN s ON s.teacher_id = tp.id
            LEFT JOIN b ON b.teacher_id = tp.id
            LEFT JOIN rs ON rs.teacher_id = tp.id
            LEFT JOIN d ON d.teacher_id = tp.id
            LEFT JOIN r ON r.teacher_id = tp.id
            ON CONFLICT (teacher_id) DO UPDATE SET
              completed_sessions_count = EXCLUDED.completed_sessions_count,
              attendance_rate = EXCLUDED.attendance_rate,
              cancellation_rate = EXCLUDED.cancellation_rate,
              avg_response_seconds = EXCLUDED.avg_response_seconds,
              verified_rating = EXCLUDED.verified_rating,
              review_count = EXCLUDED.review_count,
              dispute_rate = EXCLUDED.dispute_rate,
              repeat_booking_rate = EXCLUDED.repeat_booking_rate,
              calculated_at = EXCLUDED.calculated_at
            """
        )
    write_event("ADMIN_ACTION", "teacher", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "RECALC_TRUST_METRICS", "job": True, "teachers_updated": updated})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_trust_metrics", "request_id": request_id})
    return {"teachers_updated": updated}


def run_payout_eligibility_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/payout-eligibility (R15 job 6 of 8 — Planning §11
    'Payout eligibility job | Identify eligible payouts | Include refund
    exposure and disputes').

    Recorded decisions (2026-08 session instruction — most sensible defaults):
    - Manual OPS/ADMIN trigger, same convention as jobs 1/2/5 (no scheduler in
      DEV; recurring execution is R21). Audited (ADMIN_ACTION
      RUN_PAYOUT_ELIGIBILITY_JOB + ADMIN_ACCESS jobs_payout_eligibility).
    - IDENTIFY ONLY: the job creates ELIGIBLE payout drafts (payouts
      PENDING->ELIGIBLE per SM 12.3 'authority: PayoutService' — this job is
      the PayoutService path) with payout_items + a DRAFT TEACHER_PAYOUT
      ledger + PAYOUT_ELIGIBLE event, exactly the creation half of the
      existing manual create_and_process_payout flow. It does NOT move a
      payout to PROCESSING/PAID — mock provider execution stays a manual
      OPS/ADMIN act (SM 12.3/12.5; the DRAFT ledger is only ever POSTED on a
      successful PAID).
    - Eligibility reuses the exact SM §12.2 + Addendum 10.5 rules already
      enforced by _payout_ineligibility_reasons (COMPLETED session, session
      report, CONFIRMED payment, no OPEN/UNDER_REVIEW dispute on session or
      booking — the 'disputes' part of the job spec —, no FULL refund on the
      booking) plus net>0 where the net comes from _calculate_session_net
      (gross - platform commission - PARTIAL refund exposure from
      APPROVED/PROVIDER_PENDING/SUCCEEDED — the 'refund exposure' part of the
      job spec, per Planning §10.5). The DB trigger
      validate_payout_item_eligibility remains the final guard on every item
      insert.
    - Idempotent: a session already referenced by a payout_item is never
      eligible again (payouts have no cancel path in the current schema, so
      items are permanent); a repeated run creates zero payouts unless new
      sessions became eligible (e.g. a dispute was resolved).
    - One payout draft per teacher per run (all of that teacher's currently
      eligible sessions), deterministic lock order (teacher_id, session_id).
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    summary = {"payouts_created": 0, "payouts": [], "sessions_identified": 0, "skipped": {}}
    with tx():
        candidates = fetchall(
            """
            SELECT s.id::text AS session_id, s.teacher_id::text AS teacher_id, s.booking_id::text,
                   b.platform_commission_bps
            FROM edutrust.sessions s
            JOIN edutrust.bookings b ON b.id = s.booking_id
            WHERE s.status = 'COMPLETED'
              AND NOT EXISTS (SELECT 1 FROM edutrust.payout_items pi WHERE pi.session_id = s.id)
              AND EXISTS (SELECT 1 FROM edutrust.session_reports sr WHERE sr.session_id = s.id)
              AND EXISTS (SELECT 1 FROM edutrust.payments p WHERE p.booking_id = s.booking_id AND p.status = 'CONFIRMED')
              AND NOT EXISTS (SELECT 1 FROM edutrust.refunds rf WHERE rf.booking_id = s.booking_id AND rf.refund_type = 'FULL')
              AND NOT EXISTS (
                    SELECT 1 FROM edutrust.disputes d
                    WHERE d.status IN ('OPEN','UNDER_REVIEW')
                      AND (d.session_id = s.id OR d.booking_id = s.booking_id)
              )
            ORDER BY s.teacher_id, s.id
            """
        )
        by_teacher: dict[str, list[dict]] = {}
        for cand in candidates:
            row = _payout_session_row_for_update(cand["session_id"])  # FOR UPDATE + state re-check
            if row["teacher_id"] != cand["teacher_id"] or row["status"] != "COMPLETED":
                continue
            # Concurrent-run safety: if another run (or the manual flow)
            # claimed this session between our scan and our lock, skip it
            # cleanly instead of tripping the payout_items.session_id UNIQUE.
            if fetchone("SELECT 1 AS one FROM edutrust.payout_items WHERE session_id=%s", [row["session_id"]]):
                continue
            reasons, payment = _payout_ineligibility_reasons(row)  # service-level re-evaluation
            if reasons:
                reason = reasons[0]["reason"]
                summary["skipped"][reason] = summary["skipped"].get(reason, 0) + 1
                continue
            net = _calculate_session_net(row, payment["amount"])
            if net <= 0:
                summary["skipped"]["NET_PAYABLE_ZERO"] = summary["skipped"].get("NET_PAYABLE_ZERO", 0) + 1
                continue
            by_teacher.setdefault(cand["teacher_id"], []).append((row, net))
        for teacher_id, items in by_teacher.items():
            total = sum(net for _, net in items)
            payout = fetchone(
                """
                INSERT INTO edutrust.payouts (teacher_id, amount, currency, status)
                VALUES (%s, %s, 'DZD', 'PENDING')
                RETURNING id::text, teacher_id::text, amount::text, currency, status::text
                """,
                [teacher_id, total],
            )
            for row, net in items:
                execute(
                    "INSERT INTO edutrust.payout_items (payout_id, teacher_id, session_id, amount, currency) VALUES (%s, %s, %s, %s, 'DZD')",
                    [payout["id"], teacher_id, row["session_id"], net],
                )
            # PENDING -> ELIGIBLE (SM 12.3: authority PayoutService/OPS admin process).
            execute("UPDATE edutrust.payouts SET status='ELIGIBLE', eligible_at=now(), updated_at=now() WHERE id=%s", [payout["id"]])
            ledger_tx = fetchone(
                """
                INSERT INTO edutrust.ledger_transactions (transaction_type, status, payout_id, reference)
                VALUES ('TEACHER_PAYOUT', 'DRAFT', %s, %s)
                RETURNING id::text
                """,
                [payout["id"], f"payout:{payout['id']}"],
            )
            execute(
                """
                INSERT INTO edutrust.ledger_entries (ledger_transaction_id, account_type, direction, amount, memo)
                VALUES (%s, 'TEACHER_PAYABLE', 'DEBIT', %s, %s),
                       (%s, 'TEACHER_CASH', 'CREDIT', %s, %s)
                """,
                [ledger_tx["id"], total, f"payout {payout['id']} (job)", ledger_tx["id"], total, f"payout {payout['id']} (job)"],
            )
            write_event(
                "PAYOUT_ELIGIBLE", "payout", payout["id"],
                actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                metadata={"session_ids": [row["session_id"] for row, _ in items],
                          "item_count": len(items), "total": str(total), "job": True},
            )
            summary["payouts_created"] += 1
            summary["sessions_identified"] += len(items)
            summary["payouts"].append({"payout_id": payout["id"], "teacher_id": teacher_id, "amount": str(total), "item_count": len(items)})
    write_event("ADMIN_ACTION", "payout", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "RUN_PAYOUT_ELIGIBILITY_JOB", "job": True,
                          "payouts_created": summary["payouts_created"],
                          "sessions_identified": summary["sessions_identified"]})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_payout_eligibility", "request_id": request_id})
    return summary


def run_provider_reconciliation_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/provider-reconciliation (R15 job 7 of 8 —
    Planning §11 'Provider reconciliation job | Reconcile payment/refund/
    payout provider states | Must be auditable').

    Recorded decisions (2026-08 session instruction — most sensible defaults):
    - Manual OPS/ADMIN trigger, same convention as jobs 1/2/5/6 (no scheduler
      in DEV; recurring execution is R21).
    - RECONCILIATION = verification, not mutation: a read-only, cluster-wide
      cross-check of the stored business states against the stored provider
      proof (PROCESSED rows in payment_provider_events — the DEV mock
      provider's identity is 'OTHER'; payouts prove themselves via
      provider_reference). The job makes NO state changes: corrections stay
      the manual paths already approved (job 2 reconciles stale open
      payments from proof; reconcile_refund applies out-of-band proof;
      payout re-processing is a manual OPS/ADMIN act).
    - Checks (mismatch = reported, never auto-fixed):
      * payments: CONFIRMED without a PROCESSED 'payment.confirmed' proof,
        FAILED without a PROCESSED 'payment.failed' proof, or an open
        (INITIATED/PENDING) payment that DOES carry a PROCESSED proof (the
        stale-pending state job 2 is designed to reconcile).
      * refunds: SUCCEEDED without a PROCESSED 'refund.succeeded' proof
        (or, for the manual out-of-band path, without reconciliation
        proof on the row — reconcile_refund records
        reconciliation_source/reference/reconciled_at instead of a
        provider event), FAILED without a PROCESSED 'refund.failed'
        proof (or reconciliation proof), or PROVIDER_PENDING that
        already carries a PROCESSED result event (state not advanced
        despite proof). REQUESTED/APPROVED/PROVIDER_PENDING without a
        result event are normal in-flight states (reported as in_flight,
        not mismatches).
      * payouts: PAID without a provider_reference (the mock provider always
        sets one on success), FAILED WITH a provider_reference; PROCESSING
        is reported as in_flight (mock execution is synchronous, so a
        persisted PROCESSING row is crash residue).
    - 'Must be auditable': every run writes ADMIN_ACTION
      RUN_PROVIDER_RECONCILIATION_JOB (job flag + per-domain counts + up to
      20 mismatch ids) + ADMIN_ACCESS jobs_provider_reconciliation; the full
      mismatch lists are returned in the response.
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    mismatches = {"payment": [], "refund": [], "payout": []}
    in_flight = {"payment": 0, "refund": 0, "payout": 0}
    with tx():
        # --- payments ---
        checked_p = 0
        for row in fetchall(
            """
            SELECT p.id::text, p.status::text,
                   EXISTS (SELECT 1 FROM edutrust.payment_provider_events e
                           WHERE e.payment_id=p.id AND e.status='PROCESSED' AND e.event_type='payment.confirmed') AS has_confirmed_proof,
                   EXISTS (SELECT 1 FROM edutrust.payment_provider_events e
                           WHERE e.payment_id=p.id AND e.status='PROCESSED' AND e.event_type='payment.failed') AS has_failed_proof
            FROM edutrust.payments p
            ORDER BY p.created_at
            """
        ):
            status = row["status"]
            if status in ("INITIATED", "PENDING"):
                if row["has_confirmed_proof"] or row["has_failed_proof"]:
                    mismatches["payment"].append({"id": row["id"], "status": status,
                                                  "issue": "PROOF_WITHOUT_STATE (job 2 will reconcile on next run)"})
                else:
                    in_flight["payment"] += 1
                continue
            if status == "CONFIRMED":
                checked_p += 1
                if not row["has_confirmed_proof"]:
                    mismatches["payment"].append({"id": row["id"], "status": status, "issue": "MISSING_CONFIRMED_PROOF"})
            elif status == "FAILED":
                checked_p += 1
                if not row["has_failed_proof"]:
                    mismatches["payment"].append({"id": row["id"], "status": status, "issue": "MISSING_FAILED_PROOF"})
        # --- refunds ---
        checked_r = 0
        for row in fetchall(
            """
            SELECT r.id::text, r.status::text,
                   EXISTS (SELECT 1 FROM edutrust.payment_provider_events e
                           WHERE e.refund_id=r.id AND e.status='PROCESSED' AND e.event_type='refund.succeeded') AS has_succeeded_proof,
                   EXISTS (SELECT 1 FROM edutrust.payment_provider_events e
                           WHERE e.refund_id=r.id AND e.status='PROCESSED' AND e.event_type='refund.failed') AS has_failed_proof,
                   r.reconciliation_source IS NOT NULL AS has_reconciliation_proof
            FROM edutrust.refunds r
            ORDER BY r.created_at
            """
        ):
            status = row["status"]
            if status == "PROVIDER_PENDING":
                if row["has_succeeded_proof"] or row["has_failed_proof"]:
                    mismatches["refund"].append({"id": row["id"], "status": status, "issue": "PROOF_WITHOUT_STATE"})
                else:
                    in_flight["refund"] += 1
                continue
            if status in ("SUCCEEDED", "FAILED"):
                checked_r += 1
                # Provider proof OR the manual out-of-band reconciliation
                # proof (reconcile_refund stores reconciliation_source/
                # reference/reconciled_at on the row instead of a provider
                # event) are both legitimate terminal-state evidence.
                ok = (row["has_succeeded_proof"] if status == "SUCCEEDED" else row["has_failed_proof"]) \
                    or row["has_reconciliation_proof"]
                if not ok:
                    mismatches["refund"].append({"id": row["id"], "status": status,
                                                 "issue": "MISSING_" + ("SUCCEEDED" if status == "SUCCEEDED" else "FAILED") + "_PROOF"})
        # --- payouts ---
        checked_y = 0
        for row in fetchall("SELECT id::text, status::text, provider_reference FROM edutrust.payouts ORDER BY created_at"):
            status = row["status"]
            if status == "PROCESSING":
                in_flight["payout"] += 1
                continue
            if status in ("PAID", "FAILED"):
                checked_y += 1
                if status == "PAID" and not row["provider_reference"]:
                    mismatches["payout"].append({"id": row["id"], "status": status, "issue": "MISSING_PROVIDER_REFERENCE"})
                elif status == "FAILED" and row["provider_reference"]:
                    mismatches["payout"].append({"id": row["id"], "status": status, "issue": "UNEXPECTED_PROVIDER_REFERENCE"})
    summary = {
        "payment": {"checked": checked_p, "in_flight": in_flight["payment"], "mismatches": mismatches["payment"]},
        "refund": {"checked": checked_r, "in_flight": in_flight["refund"], "mismatches": mismatches["refund"]},
        "payout": {"checked": checked_y, "in_flight": in_flight["payout"], "mismatches": mismatches["payout"]},
        "total_mismatches": len(mismatches["payment"]) + len(mismatches["refund"]) + len(mismatches["payout"]),
    }
    write_event("ADMIN_ACTION", "payment", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "RUN_PROVIDER_RECONCILIATION_JOB", "job": True,
                          "payment_mismatches": len(mismatches["payment"]),
                          "refund_mismatches": len(mismatches["refund"]),
                          "payout_mismatches": len(mismatches["payout"]),
                          "total_mismatches": summary["total_mismatches"],
                          "mismatch_ids": [m["id"] for m in
                                           mismatches["payment"] + mismatches["refund"] + mismatches["payout"]][:20]})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_provider_reconciliation", "request_id": request_id})
    return summary


def run_cleanup_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/cleanup (R15 job 8 of 8 — Planning §11 'Cleanup
    job | Expire idempotency keys / sessions per policy | Preserve
    audit/ledger history').

    Recorded decisions (2026-08 session instruction — most sensible defaults):
    - Manual OPS/ADMIN trigger, same convention as jobs 1/2/5/6/7 (no
      scheduler in DEV; recurring execution is R21).
    - RETENTION POLICY (the schema already encodes it): idempotency keys
      expire at `expires_at` (NOT NULL, default now()+24h); auth sessions
      expire at `expires_at` (refresh-token TTL). Rows past `expires_at`
      are DELETEd — deletion is the expiry mechanism (the v1.3 lifecycle
      trigger allows retention-only updates on terminal rows and does not
      guard DELETE; no FK references either table).
    - 'Preserve audit/ledger history': ONLY api_idempotency_keys and
      auth_sessions are touched. event_ledger, security_events and the
      ledger tables are never modified by this job.
    - Stuck PROCESSING keys (the 'locked_until never set' defect): a
      PROCESSING row past `expires_at` is an attempt that never completed
      (crash / lost response) and would block its key forever. Two layers
      fix it: (1) `_idempotency_begin` now reclaims an expired
      PROCESSING/FAILED row on next use of the key (delete + fresh insert,
      under the row lock); (2) this job deletes expired rows of every
      status, counting the stuck PROCESSING subset separately. New key
      inserts now also populate `locked_until` (= expires_at) so the
      column is no longer never-set; `expires_at` remains the authority.
    - Auth sessions: only expired rows are deleted. Revoked-but-unexpired
      rows are kept (they are the revocation record); deleting an expired
      row is behavior-identical for auth (missing row and revoked row both
      fail as SESSION_REVOKED / AUTH_INVALID_REFRESH_TOKEN).
    - Batched deletes (1000/batch) to bound lock time; idempotent (a
      re-run deletes 0); every run audited (ADMIN_ACTION
      RUN_CLEANUP_JOB + ADMIN_ACCESS jobs_cleanup).
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    BATCH = 1000
    with tx():
        # --- idempotency keys: expired rows of every status ---
        idem_total = 0
        idem_by_status: dict[str, int] = {}
        while True:
            rows = fetchall(
                """
                DELETE FROM edutrust.api_idempotency_keys
                WHERE id IN (SELECT id FROM edutrust.api_idempotency_keys
                             WHERE expires_at <= now() LIMIT %s)
                RETURNING status::text
                """,
                [BATCH],
            )
            if not rows:
                break
            for row in rows:
                idem_by_status[row["status"]] = idem_by_status.get(row["status"], 0) + 1
            idem_total += len(rows)
            if len(rows) < BATCH:
                break
        # --- auth sessions: expired rows only ---
        auth_total = 0
        auth_revoked = 0
        while True:
            rows = fetchall(
                """
                DELETE FROM edutrust.auth_sessions
                WHERE id IN (SELECT id FROM edutrust.auth_sessions
                             WHERE expires_at <= now() LIMIT %s)
                RETURNING revoked_at IS NOT NULL AS was_revoked
                """,
                [BATCH],
            )
            if not rows:
                break
            auth_total += len(rows)
            auth_revoked += sum(1 for row in rows if row["was_revoked"])
            if len(rows) < BATCH:
                break
    # Readiness §3.4: uploads that were never attached to a verification (a form
    # filled in and abandoned) are deleted after 48h, files included. Only
    # unclaimed rows with a live token are touched — never an attached document,
    # because an approved verification must keep its evidence.
    purged_uploads = purge_stale_document_uploads(older_than_hours=48)
    summary = {
        "idempotency_keys_expired": idem_total,
        "idempotency_keys_by_status": idem_by_status,
        "stuck_processing_reclaimed": idem_by_status.get("PROCESSING", 0),
        "auth_sessions_expired": auth_total,
        "auth_sessions_revoked_expired": auth_revoked,
        "purged_document_uploads": purged_uploads["purged_document_uploads"],
    }
    write_event("ADMIN_ACTION", "auth_session", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "RUN_CLEANUP_JOB", "job": True,
                          "idempotency_keys_expired": idem_total,
                          "stuck_processing_reclaimed": summary["stuck_processing_reclaimed"],
                          "auth_sessions_expired": auth_total,
                          "purged_document_uploads": summary["purged_document_uploads"]})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_cleanup", "request_id": request_id})
    return summary


# ---- R9 availability rules (API §10.3–10.5) + R15 job 3 slot generation ----
# day_of_week convention: 0=Sunday .. 6=Saturday (the DDL CHECK is 0..6 and
# the API §10.3 example day_of_week=6 is a Saturday). Slot boundaries are
# generated in the rule's IANA timezone and stored as UTC instants.

import zoneinfo as _zoneinfo
from datetime import date as _date, datetime as _dt, time as _dtime, timedelta as _td, timezone as _dtz

RULE_MODES = ("ONLINE", "IN_PERSON", "HYBRID")
SLOT_GEN_HORIZON_DAYS = 28  # bounded horizon (API §10.3: "4–8 weeks"; default 4)
SLOT_DEFAULT_MINUTES = 60


def _parse_hhmm(value, field: str) -> _dtime:
    try:
        return _dtime.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", f"{field} must be HH:MM or HH:MM:SS.", 400)


def _rule_timezone(name: str):
    try:
        return _zoneinfo.ZoneInfo(name)
    except (_zoneinfo.ZoneInfoNotFoundError, ValueError, TypeError):
        raise ApiError("VALIDATION_ERROR", f"timezone '{name}' is not a valid IANA timezone.", 400)


def _parse_isodate(value, field: str):
    if value in (None, ""):
        return None
    try:
        return _date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", f"{field} must be an ISO date (YYYY-MM-DD).", 400)


def _rule_slot_minutes(rule: dict) -> int:
    """Slot length for a rule: median duration of its already-generated
    slots (the DDL has no per-rule duration column — recorded decision: the
    generation length is derived from the rule's own slots), fallback 60.
    Callers creating/patching a rule pass the request's
    slot_duration_minutes explicitly for the initial batch."""
    row = fetchone(
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (ends_at - starts_at)) / 60.0) AS m "
        "FROM edutrust.availability_slots WHERE rule_id=%s",
        [rule["id"]],
    )
    if row and row["m"] is not None:
        return max(1, int(round(float(row["m"]))))
    return SLOT_DEFAULT_MINUTES


def _rule_window_spans(start_t: _dtime, end_t: _dtime, slot_minutes: int) -> list[tuple[_dtime, _dtime]]:
    total = (end_t.hour * 60 + end_t.minute) - (start_t.hour * 60 + start_t.minute)
    n_full = total // slot_minutes
    if n_full <= 0:
        return [(start_t, end_t)]  # window shorter than one slot: one window-length slot
    spans = []
    base = start_t.hour * 60 + start_t.minute
    for i in range(n_full):
        s = base + i * slot_minutes
        e = s + slot_minutes
        spans.append((_dtime(s // 60, s % 60), _dtime(e // 60, e % 60)))
    return spans


def _rule_occurrences(rule: dict, slot_minutes: int, date_from: _date, date_to: _date):
    """Candidate (starts_utc, ends_utc) instants for one rule over a date
    range (dates interpreted in the rule timezone). Incomplete window tails
    are dropped (recorded decision: uniform fixed-length slots)."""
    tz = _rule_timezone(rule["timezone"])
    spans = _rule_window_spans(rule["start_time"], rule["end_time"], slot_minutes)
    d = date_from
    while d <= date_to:
        if (d.weekday() + 1) % 7 == rule["day_of_week"]:
            for ts, te in spans:
                s = _dt.combine(d, ts, tzinfo=tz).astimezone(_dtz.utc)
                e = _dt.combine(d, te, tzinfo=tz).astimezone(_dtz.utc)
                yield s, e
        d += _td(days=1)


def _rule_gen_bounds(rule: dict, horizon_days: int = SLOT_GEN_HORIZON_DAYS):
    """[from, to] dates (rule timezone) for generation: intersection of the
    rolling horizon from today with the rule's effective range."""
    tz = _rule_timezone(rule["timezone"])
    today = _dt.now(tz).date()
    frm = max(today, rule["effective_from"])
    to = today + _td(days=horizon_days)
    if rule["effective_to"] is not None:
        to = min(to, rule["effective_to"])
    return frm, to


def _generate_rule_slots(rule: dict, slot_minutes: int, date_from: _date, date_to: _date,
                         teacher_id: str | None = None):
    """Insert AVAILABLE slots for a rule's occurrences; never touches any
    existing slot (Planning §11 job 3: 'Do not alter booked slots
    silently'). Candidates that would overlap an active (AVAILABLE/HELD/
    BOOKED) slot are skipped and reported (API §10.5). Returns
    (created_count, skipped_list)."""
    created = 0
    skipped: list[dict] = []
    if date_from > date_to:
        return created, skipped
    teacher_id = teacher_id or rule["teacher_id"]
    for s, e in _rule_occurrences(rule, slot_minutes, date_from, date_to):
        conflict = fetchone(
            "SELECT id::text FROM edutrust.availability_slots "
            "WHERE teacher_id=%s AND status = ANY (ARRAY['AVAILABLE','HELD','BOOKED']::edutrust.availability_slot_status[]) "
            "AND tstzrange(starts_at, ends_at, '[)') && tstzrange(%s::timestamptz, %s::timestamptz, '[)') LIMIT 1",
            [teacher_id, s, e],
        )
        if conflict:
            skipped.append({"starts_at": s.isoformat(), "conflicting_slot_id": conflict["id"]})
            continue
        try:
            with tx():  # savepoint: the DB exclusion constraint is the final guard (API §10.5)
                execute(
                    "INSERT INTO edutrust.availability_slots (teacher_id, rule_id, starts_at, ends_at, mode, timezone, status) "
                    "VALUES (%s, %s, %s, %s, %s::edutrust.teaching_mode, %s, 'AVAILABLE')",
                    [teacher_id, rule["id"], s, e, rule["mode"], rule["timezone"]],
                )
            created += 1
        except IntegrityError:
            skipped.append({"starts_at": s.isoformat(), "conflicting_slot_id": None})
    return created, skipped


def _validate_rule_fields(data: dict, existing: dict | None = None) -> dict:
    merged = dict(existing or {})
    if "day_of_week" in data:
        try:
            dow = int(data["day_of_week"])
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_ERROR", "day_of_week must be an integer 0 (Sunday) .. 6 (Saturday).", 400)
        if not 0 <= dow <= 6:
            raise ApiError("VALIDATION_ERROR", "day_of_week must be an integer 0 (Sunday) .. 6 (Saturday).", 400)
        merged["day_of_week"] = dow
    if "start_time" in data:
        merged["start_time"] = _parse_hhmm(data["start_time"], "start_time")
    if "end_time" in data:
        merged["end_time"] = _parse_hhmm(data["end_time"], "end_time")
    if "start_time" in data or "end_time" in data:
        if merged.get("end_time", _dtime(0, 0)) <= merged.get("start_time", _dtime(0, 0)):
            raise ApiError("VALIDATION_ERROR", "end_time must be after start_time.", 400)
    if "mode" in data:
        mode = str(data["mode"] or "").strip().upper()
        if mode not in RULE_MODES:
            raise ApiError("VALIDATION_ERROR", f"mode must be one of {', '.join(RULE_MODES)}.", 400)
        merged["mode"] = mode
    if "timezone" in data:
        tz_name = str(data["timezone"] or "").strip()
        _rule_timezone(tz_name)
        merged["timezone"] = tz_name
    if "effective_from" in data:
        merged["effective_from"] = _parse_isodate(data["effective_from"], "effective_from") or _date.today()
    if "effective_to" in data:
        merged["effective_to"] = _parse_isodate(data["effective_to"], "effective_to")
    if merged.get("effective_to") is not None and merged.get("effective_from") is not None \
            and merged["effective_to"] < merged["effective_from"]:
        raise ApiError("VALIDATION_ERROR", "effective_to must be on or after effective_from.", 400)
    return merged


def _rule_row(rule_id: str, teacher_id: str) -> dict:
    row = fetchone(
        "SELECT id::text, teacher_id::text, day_of_week, start_time, end_time, mode::text, timezone, "
        "effective_from, effective_to, is_active FROM edutrust.availability_rules WHERE id=%s AND teacher_id=%s",
        [rule_id, teacher_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Availability rule not found.", 404)
    return row


def create_availability_rule(user_id: str, data: dict, request_id: str | None = None) -> dict:
    """POST /teachers/availability/rules (API §10.3): create a recurring
    rule and generate its concrete slots for the bounded horizon (default
    28 days). Recorded decision: generated occurrences that overlap an
    existing active slot are skipped and reported (the rule is still
    created) rather than failing the whole request."""
    teacher = current_teacher_profile(user_id)
    fields = _validate_rule_fields(data)
    for req in ("day_of_week", "start_time", "end_time"):
        if req not in fields:
            raise ApiError("VALIDATION_ERROR", f"{req} is required.", 400)
    fields.setdefault("mode", "ONLINE")
    fields.setdefault("timezone", "Africa/Algiers")
    fields.setdefault("effective_from", None)
    try:
        slot_minutes = int(data.get("slot_duration_minutes") or SLOT_DEFAULT_MINUTES)
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", "slot_duration_minutes must be an integer.", 400)
    if not 1 <= slot_minutes <= 1440:
        raise ApiError("VALIDATION_ERROR", "slot_duration_minutes must be between 1 and 1440.", 400)
    with tx():
        rule = fetchone(
            """
            INSERT INTO edutrust.availability_rules
              (teacher_id, day_of_week, start_time, end_time, mode, timezone, effective_from, effective_to)
            VALUES (%s, %s, %s, %s, %s::edutrust.teaching_mode, %s, COALESCE(%s, CURRENT_DATE), %s)
            RETURNING id::text, teacher_id::text, day_of_week, start_time, end_time, mode::text, timezone,
                      effective_from, effective_to, is_active
            """,
            [teacher["id"], fields["day_of_week"], fields["start_time"], fields["end_time"],
             fields["mode"], fields["timezone"], fields.get("effective_from"), fields.get("effective_to")],
        )
        frm, to = _rule_gen_bounds(rule)
        created, skipped = _generate_rule_slots(rule, slot_minutes, frm, to)
        # API §10 table: 'SLOT_CREATED or availability event via metadata' —
        # one event per rule creation carrying the generation counts.
        write_event("SLOT_CREATED", "availability_rule", rule["id"], actor_user_id=user_id,
                    actor_role="TEACHER", request_id=request_id,
                    metadata={"slots_generated": created, "skipped_overlaps": len(skipped)})
    return {**rule, "slots_generated": created, "skipped_overlaps": skipped}


def list_availability_rules(user_id: str) -> list[dict]:
    teacher = current_teacher_profile(user_id)
    return fetchall(
        "SELECT id::text, teacher_id::text, day_of_week, start_time, end_time, mode::text, timezone, "
        "effective_from, effective_to, is_active, created_at FROM edutrust.availability_rules "
        "WHERE teacher_id=%s ORDER BY day_of_week, start_time",
        [teacher["id"]],
    )


def update_availability_rule(user_id: str, rule_id: str, data: dict, request_id: str | None = None) -> dict:
    """PATCH /teachers/availability/rules/:id (API §10.4): prospective only.
    BOOKED slots are never touched; HELD slots remain until hold expiry or
    cancellation; future AVAILABLE slots generated by the rule are
    regenerated under the new parameters; the response warns when future
    booked sessions are unaffected."""
    teacher = current_teacher_profile(user_id)
    with tx():
        rule = fetchone(
            "SELECT id::text, teacher_id::text, day_of_week, start_time, end_time, mode::text, timezone, "
            "effective_from, effective_to, is_active FROM edutrust.availability_rules "
            "WHERE id=%s AND teacher_id=%s FOR UPDATE",
            [rule_id, teacher["id"]],
        )
        if not rule:
            raise ApiError("RESOURCE_NOT_FOUND", "Availability rule not found.", 404)
        merged = _validate_rule_fields(data, rule)
        # Slot length: explicit request value, else derived from existing
        # slots BEFORE they are regenerated away.
        if data.get("slot_duration_minutes") is not None:
            try:
                slot_minutes = int(data["slot_duration_minutes"])
            except (TypeError, ValueError):
                raise ApiError("VALIDATION_ERROR", "slot_duration_minutes must be an integer.", 400)
            if not 1 <= slot_minutes <= 1440:
                raise ApiError("VALIDATION_ERROR", "slot_duration_minutes must be between 1 and 1440.", 400)
        else:
            slot_minutes = _rule_slot_minutes(rule)
        future_booked = fetchone(
            "SELECT count(*)::int AS n FROM edutrust.availability_slots "
            "WHERE rule_id=%s AND status='BOOKED' AND starts_at >= now()",
            [rule_id],
        )["n"]
        # §10.4: future AVAILABLE generated slots may be updated/cancelled —
        # regenerate them; BOOKED/HELD are left exactly as they are.
        execute("DELETE FROM edutrust.availability_slots WHERE rule_id=%s AND status='AVAILABLE' AND starts_at >= now()",
                [rule_id])
        execute(
            "UPDATE edutrust.availability_rules SET day_of_week=%s, start_time=%s, end_time=%s, "
            "mode=%s::edutrust.teaching_mode, timezone=%s, effective_from=%s, effective_to=%s WHERE id=%s",
            [merged["day_of_week"], merged["start_time"], merged["end_time"], merged["mode"],
             merged["timezone"], merged["effective_from"], merged["effective_to"], rule_id],
        )
        updated = dict(rule)
        updated.update(merged)
        frm, to = _rule_gen_bounds(updated)
        created, skipped = _generate_rule_slots(updated, slot_minutes, frm, to)
        write_event("SLOT_UPDATED", "availability_rule", rule_id, actor_user_id=user_id,
                    actor_role="TEACHER", request_id=request_id,
                    metadata={"slots_generated": created, "skipped_overlaps": len(skipped),
                              "future_booked_kept": future_booked})
    return {**updated, "slots_generated": created, "skipped_overlaps": skipped,
            "future_booked_kept": future_booked,
            "warning": "FUTURE_BOOKED_UNAFFECTED" if future_booked else None}


def deactivate_availability_rule(user_id: str, rule_id: str, request_id: str | None = None) -> dict:
    """DELETE /teachers/availability/rules/:id (API §10 table: 'Deactivate
    own rule'): is_active=false; future AVAILABLE slots generated by the
    rule are CANCELLED (§10.4 'may be updated/cancelled'); BOOKED/HELD are
    untouched. Idempotent (re-deactivating is a no-op)."""
    teacher = current_teacher_profile(user_id)
    with tx():
        rule = fetchone(
            "SELECT id::text, teacher_id::text, is_active FROM edutrust.availability_rules "
            "WHERE id=%s AND teacher_id=%s FOR UPDATE",
            [rule_id, teacher["id"]],
        )
        if not rule:
            raise ApiError("RESOURCE_NOT_FOUND", "Availability rule not found.", 404)
        cancelled = 0
        if rule["is_active"]:
            execute("UPDATE edutrust.availability_rules SET is_active=false WHERE id=%s", [rule_id])
            cancelled = execute(
                "UPDATE edutrust.availability_slots SET status='CANCELLED' "
                "WHERE rule_id=%s AND status='AVAILABLE' AND starts_at >= now()",
                [rule_id],
            )
            write_event("SLOT_UPDATED", "availability_rule", rule_id, actor_user_id=user_id,
                        actor_role="TEACHER", request_id=request_id,
                        metadata={"deactivated": True, "future_slots_cancelled": cancelled})
    return {"id": rule_id, "is_active": False, "future_slots_cancelled": cancelled}


def run_slot_generation_job(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/jobs/generate-slots (R15 job 3 of 8 — Planning §11
    'Slot generation job | Generate concrete slots from availability rules |
    Do not alter booked slots silently'). Implemented together with the R9
    availability-rules CRUD it draws from (API §10.3: 'Background job may
    extend future slots').

    Recorded decisions (2026-08 session instruction — most sensible defaults):
    - Manual OPS/ADMIN trigger, same convention as jobs 1/2/5/6/7/8 (no
      scheduler in DEV; recurring execution is R21).
    - Rolling horizon: for every ACTIVE rule, ensure AVAILABLE slots exist
      through today + 28 days (rule timezone), bounded by the rule's
      effective range (API §10.3's 'bounded horizon, e.g. 4–8 weeks';
      default 4 weeks).
    - 'Do not alter booked slots silently': the job only INSERTS new
      AVAILABLE slots. It never updates or deletes any existing slot;
      candidates overlapping an active (AVAILABLE/HELD/BOOKED) slot are
      skipped and reported (API §10.5; the DB exclusion constraint is the
      final guard).
    - Slot length per rule is derived (median of the rule's existing slot
      durations; fallback 60 min — the DDL has no per-rule duration column).
    - Idempotent: a re-run generates 0 once the horizon is populated;
      concurrent runs serialize on the rules rows (FOR UPDATE).
    - Audited: ADMIN_ACTION RUN_SLOT_GENERATION_JOB + ADMIN_ACCESS
      jobs_generate_slots. No per-slot ledger events (recorded decision:
      generation runs would otherwise bloat the event ledger weekly; the
      rule CRUD endpoints carry the §10 SLOT_CREATED/SLOT_UPDATED events).
    """
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    summary = {"rules_processed": 0, "slots_generated": 0, "skipped_overlaps": [], "rules_skipped": {}}
    with tx():
        rules = fetchall("SELECT * FROM edutrust.availability_rules WHERE is_active ORDER BY teacher_id, id FOR UPDATE")
        for rule in rules:
            try:
                frm, to = _rule_gen_bounds(rule)
            except ApiError:
                summary["rules_skipped"]["INVALID_TIMEZONE"] = summary["rules_skipped"].get("INVALID_TIMEZONE", 0) + 1
                continue
            slot_minutes = _rule_slot_minutes(rule)
            created, skipped = _generate_rule_slots(rule, slot_minutes, frm, to)
            summary["rules_processed"] += 1
            summary["slots_generated"] += created
            summary["skipped_overlaps"].extend(skipped)
    write_event("ADMIN_ACTION", "availability_rule", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "RUN_SLOT_GENERATION_JOB", "job": True,
                          "rules_processed": summary["rules_processed"],
                          "slots_generated": summary["slots_generated"],
                          "skipped_overlaps": len(summary["skipped_overlaps"])})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "jobs_generate_slots", "request_id": request_id})
    return summary

# ---- Vertical Slice 2 payment lifecycle services (DEV mock only) ----

def _serialize_row(row: dict) -> dict:
    from django.core.serializers.json import DjangoJSONEncoder
    import json
    return json.loads(json.dumps(row, cls=DjangoJSONEncoder))


def _payment_response(payment: dict) -> dict:
    return {"payment": _serialize_row(payment)}


def initiate_payment(parent_user_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    booking_id = str(data.get("booking_id")) if data.get("booking_id") is not None else None
    provider = data.get("provider") or "OTHER"
    if provider != "OTHER":
        raise ApiError("PAYMENT_PROVIDER_NOT_AVAILABLE", "Only DEV mock payment provider is enabled.", 400)
    if not booking_id:
        raise ApiError("VALIDATION_ERROR", "booking_id is required.", 400)
    request_hash = hashlib.sha256(json.dumps({"booking_id": booking_id, "provider": provider}, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("payment_initiate", parent_user_id, idempotency_key, request_hash, "/api/v1/payments/initiate")
        if replay:
            return replay["response_body"]
        booking = fetchone(
            """
            SELECT b.*, b.id::text AS id_text, pp.user_id::text AS parent_user_id
            FROM edutrust.bookings b JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
            WHERE b.id=%s FOR UPDATE
            """,
            [booking_id],
        )
        if not booking or booking["parent_user_id"] != parent_user_id:
            raise ApiError("RESOURCE_NOT_FOUND", "Booking not found.", 404)
        if str(booking["status"]) not in ("HELD", "PAYMENT_PENDING"):
            raise ApiError("INVALID_STATE_TRANSITION", "Payment cannot be initiated for this booking state.", 422, {"booking_status": str(booking["status"])})
        if booking["hold_expires_at"] is not None and booking["hold_expires_at"] <= timezone.now():
            execute("UPDATE edutrust.bookings SET status='EXPIRED', updated_at=now() WHERE id=%s", [booking_id])
            raise ApiError("BOOKING_HOLD_EXPIRED", "The booking hold has expired.", 409)
        existing = fetchone(
            """
            SELECT id::text, booking_id::text, parent_id::text, provider::text, provider_transaction_id, amount::text, currency, status::text, initiated_at, confirmed_at, failed_at
            FROM edutrust.payments
            WHERE booking_id=%s AND status IN ('INITIATED','PENDING')
            ORDER BY created_at DESC LIMIT 1
            """,
            [booking_id],
        )
        if existing:
            response = _payment_response(existing)
            _idempotency_complete("payment_initiate", parent_user_id, idempotency_key, 200, response, "payment", existing["id"])
            return response
        payment = fetchone(
            """
            INSERT INTO edutrust.payments (booking_id, parent_id, provider, idempotency_key, amount, currency, status, raw_provider_payload)
            VALUES (%s, %s, 'OTHER', %s, %s, %s, 'PENDING', %s::jsonb)
            RETURNING id::text, booking_id::text, parent_id::text, provider::text, provider_transaction_id, amount::text, currency, status::text, initiated_at, confirmed_at, failed_at
            """,
            [booking_id, booking["parent_id"], idempotency_key, booking["price_amount"], booking["currency"], '{"provider":"MockPaymentProvider","phase":"initiate"}'],
        )
        execute("UPDATE edutrust.bookings SET status='PAYMENT_PENDING', updated_at=now() WHERE id=%s", [booking_id])
        write_event("PAYMENT_INITIATED", "payment", payment["id"], actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id, metadata={"dev_mock": True})
        response = _payment_response(payment)
        _idempotency_complete("payment_initiate", parent_user_id, idempotency_key, 201, response, "payment", payment["id"])
        return response


def get_payment_for_user(user_id: str, roles: list[str], payment_id: str) -> dict:
    payment = fetchone(
        """
        SELECT p.id::text, p.booking_id::text, p.parent_id::text, p.provider::text, p.provider_transaction_id, p.amount::text, p.currency, p.status::text,
               p.initiated_at, p.confirmed_at, p.failed_at, b.status::text AS booking_status, pp.user_id::text AS parent_user_id
        FROM edutrust.payments p
        JOIN edutrust.bookings b ON b.id=p.booking_id
        JOIN edutrust.parent_profiles pp ON pp.id=p.parent_id
        WHERE p.id=%s
        """,
        [payment_id],
    )
    if not payment:
        raise ApiError("RESOURCE_NOT_FOUND", "Payment not found.", 404)
    if payment["parent_user_id"] != user_id and "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "You do not have access to this payment.", 403)
    payment["provider_events"] = fetchall(
        """
        SELECT id::text, provider::text, provider_event_id, provider_transaction_id, event_type, status::text, received_at, processed_at
        FROM edutrust.payment_provider_events WHERE payment_id=%s ORDER BY received_at
        """,
        [payment_id],
    ) if "ADMIN" in roles else []
    # VS8 (Addendum v1.1 section 8.1): refunds[] summary when refund activity exists.
    refunds = fetchall(
        """
        SELECT id::text AS refund_id, status::text, refund_type::text, requested_amount::text, approved_amount::text,
               currency, reason, created_at, approved_at, provider_submitted_at, completed_at
        FROM edutrust.refunds WHERE payment_id=%s ORDER BY created_at
        """,
        [payment_id],
    )
    if refunds:
        payment["refunds"] = _serialize_row_rows(refunds)
    return payment


def _create_parent_payment_ledger(payment: dict, booking: dict, *, late_payment: bool = False):
    amount = Decimal(str(payment["amount"]))
    if late_payment:
        tx = fetchone(
            """
            INSERT INTO edutrust.ledger_transactions (transaction_type, status, booking_id, payment_id, reference)
            VALUES ('PARENT_PAYMENT','POSTED',%s,%s,'late-payment-refund-liability') RETURNING id::text
            """,
            [booking["id"], payment["id"]],
        )
        execute("INSERT INTO edutrust.ledger_entries (ledger_transaction_id, account_type, direction, amount, memo) VALUES (%s,'PAYMENT_PROVIDER_CLEARING','DEBIT',%s,'late payment received'),(%s,'REFUND_PAYABLE','CREDIT',%s,'late payment refund liability')", [tx["id"], amount, tx["id"], amount])
        return tx
    commission = (amount * Decimal(str(booking["platform_commission_bps"])) / Decimal("10000")).quantize(Decimal("0.01"))
    teacher_payable = amount - commission
    tx = fetchone(
        """
        INSERT INTO edutrust.ledger_transactions (transaction_type, status, booking_id, payment_id, reference)
        VALUES ('PARENT_PAYMENT','POSTED',%s,%s,'mock-payment-confirmed') RETURNING id::text
        """,
        [booking["id"], payment["id"]],
    )
    execute(
        """
        INSERT INTO edutrust.ledger_entries (ledger_transaction_id, account_type, direction, amount, memo)
        VALUES (%s,'PAYMENT_PROVIDER_CLEARING','DEBIT',%s,'mock payment received'),
               (%s,'TEACHER_PAYABLE','CREDIT',%s,'teacher payable'),
               (%s,'PLATFORM_REVENUE','CREDIT',%s,'platform commission')
        """,
        [tx["id"], amount, tx["id"], teacher_payable, tx["id"], commission],
    )
    return tx


def process_mock_provider_event(payment_id: str, event_type: str, provider_event_id: str | None = None, force_session_failure: bool = False, request_id: str | None = None) -> dict:
    if not settings.MOCK_PAYMENT_PROVIDER_ENABLED or settings.REAL_PAYMENT_ENABLED:
        raise ApiError("FORBIDDEN", "Mock provider controls are DEV-only.", 403)
    if event_type not in ("payment.confirmed", "payment.failed"):
        raise ApiError("VALIDATION_ERROR", "Unsupported mock event type.", 400)
    provider_event_id = provider_event_id or f"mock_evt_{uuid.uuid4()}"
    with tx():
        existing_event = fetchone(
            "SELECT id::text, status::text, payment_id::text FROM edutrust.payment_provider_events WHERE provider='OTHER' AND provider_event_id=%s FOR UPDATE",
            [provider_event_id],
        )
        if existing_event and existing_event["status"] == "PROCESSED":
            payment = fetchone("SELECT id::text, booking_id::text, status::text FROM edutrust.payments WHERE id=%s", [existing_event["payment_id"]])
            sessions = fetchall("SELECT id::text, status::text FROM edutrust.sessions WHERE booking_id=(SELECT booking_id FROM edutrust.payments WHERE id=%s)", [existing_event["payment_id"]])
            return {"duplicate": True, "provider_event_id": provider_event_id, "payment": payment, "sessions": sessions}
        payment = fetchone(
            """
            SELECT p.*, p.id::text AS id_text, b.id::text AS booking_id_text, b.status::text AS booking_status, b.hold_expires_at,
                   b.parent_id, b.student_id, b.teacher_id, b.subject_id, b.academic_level_id, b.scheduled_start, b.scheduled_end, b.platform_commission_bps, b.availability_slot_id::text
            FROM edutrust.payments p JOIN edutrust.bookings b ON b.id=p.booking_id
            WHERE p.id=%s FOR UPDATE
            """,
            [payment_id],
        )
        if not payment:
            raise ApiError("RESOURCE_NOT_FOUND", "Payment not found.", 404)
        if existing_event and existing_event["status"] == "FAILED":
            execute("UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=processing_attempts+1, updated_at=now() WHERE id=%s", [existing_event["id"]])
            event_id = existing_event["id"]
        elif not existing_event:
            ev = fetchone(
                """
                INSERT INTO edutrust.payment_provider_events (provider, provider_event_id, provider_transaction_id, event_type, status, payment_id, amount, currency, normalized_payload)
                VALUES ('OTHER', %s, %s, %s, 'RECEIVED', %s, %s, %s, %s::jsonb)
                RETURNING id::text
                """,
                [provider_event_id, f"mock_tx_{payment_id}", event_type, payment_id, payment["amount"], payment["currency"], '{"provider":"MockPaymentProvider"}'],
            )
            event_id = ev["id"]
            write_event("PAYMENT_PROVIDER_EVENT_RECEIVED" if False else "PAYMENT_INITIATED", "payment_provider_event", event_id, request_id=request_id, metadata={"event_type": event_type, "dev_mock": True})
            execute("UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=processing_attempts+1, updated_at=now() WHERE id=%s", [event_id])
        else:
            raise ApiError("PAYMENT_PROVIDER_EVENT_IN_PROGRESS", "Provider event is already being processed or rejected.", 409)

        if event_type == "payment.failed":
            execute("UPDATE edutrust.payments SET status='FAILED', failed_at=now(), provider_transaction_id=%s, updated_at=now() WHERE id=%s", [f"mock_tx_{payment_id}", payment_id])
            execute("UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now(), updated_at=now() WHERE id=%s", [event_id])
            write_event("PAYMENT_FAILED", "payment", payment_id, request_id=request_id, metadata={"provider_event_id": provider_event_id, "dev_mock": True})
            # R12 extension: parent notified in-app (same tx).
            _notify_payment_failed(payment_id)
            return {"duplicate": False, "provider_event_id": provider_event_id, "payment_status": "FAILED", "booking_status": payment["booking_status"], "session_id": None}

        # payment.confirmed
        unfulfillable = payment["booking_status"] in ("EXPIRED", "CANCELLED") or (payment["hold_expires_at"] is not None and payment["hold_expires_at"] <= timezone.now())
        execute("UPDATE edutrust.payments SET status='CONFIRMED', confirmed_at=now(), provider_transaction_id=%s, updated_at=now() WHERE id=%s", [f"mock_tx_{payment_id}", payment_id])
        confirmed_payment = {"id": payment_id, "amount": payment["amount"]}
        booking_for_ledger = {"id": payment["booking_id_text"], "platform_commission_bps": payment["platform_commission_bps"]}
        if unfulfillable:
            if payment["booking_status"] not in ("EXPIRED", "CANCELLED"):
                execute("UPDATE edutrust.bookings SET status='EXPIRED', updated_at=now() WHERE id=%s", [payment["booking_id"]])
            _create_parent_payment_ledger(confirmed_payment, booking_for_ledger, late_payment=True)
            refund = fetchone(
                """
                INSERT INTO edutrust.refunds (payment_id, booking_id, provider, refund_type, status, requested_amount, currency, reason, reason_code, idempotency_key, requested_by_user_id)
                VALUES (%s,%s,'OTHER','FULL','REQUESTED',%s,%s,'Late payment after booking expiry','LATE_PAYMENT_AFTER_EXPIRY',%s,NULL)
                RETURNING id::text, status::text
                """,
                [payment_id, payment["booking_id"], payment["amount"], payment["currency"], f"late-refund-{payment_id}"],
            )
            execute("UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now(), updated_at=now() WHERE id=%s", [event_id])
            write_event("PAYMENT_CONFIRMED", "payment", payment_id, request_id=request_id, metadata={"late_payment": True, "dev_mock": True})
            write_event("PAYMENT_RECONCILIATION_REQUIRED", "payment", payment_id, request_id=request_id, metadata={"refund_id": refund["id"], "dev_mock": True})
            write_event("REFUND_REQUESTED", "refund", refund["id"], request_id=request_id, metadata={"late_payment": True})
            return {"duplicate": False, "provider_event_id": provider_event_id, "payment_status": "CONFIRMED", "booking_status": "EXPIRED", "session_id": None, "refund_id": refund["id"], "reconciliation_required": True}

        if payment["booking_status"] != "PAYMENT_PENDING":
            raise ApiError("INVALID_STATE_TRANSITION", "Payment cannot confirm booking from current state.", 422, {"booking_status": payment["booking_status"]})
        execute("UPDATE edutrust.bookings SET status='BOOKED', updated_at=now() WHERE id=%s", [payment["booking_id"]])
        if force_session_failure:
            raise ApiError("FORCED_SESSION_FAILURE", "Forced session creation failure for atomicity test.", 500)
        session = fetchone(
            """
            INSERT INTO edutrust.sessions (booking_id, parent_id, student_id, teacher_id, subject_id, academic_level_id, scheduled_start, scheduled_end, status)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'SCHEDULED')
            RETURNING id::text, status::text
            """,
            [payment["booking_id"], payment["parent_id"], payment["student_id"], payment["teacher_id"], payment["subject_id"], payment["academic_level_id"], payment["scheduled_start"], payment["scheduled_end"]],
        )
        _create_parent_payment_ledger(confirmed_payment, booking_for_ledger, late_payment=False)
        execute("UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now(), updated_at=now() WHERE id=%s", [event_id])
        write_event("PAYMENT_CONFIRMED", "payment", payment_id, request_id=request_id, metadata={"provider_event_id": provider_event_id, "dev_mock": True})
        write_event("BOOKING_CONFIRMED", "booking", payment["booking_id"], request_id=request_id, metadata={"session_id": session["id"], "dev_mock": True})
        # R12 extension: parent + teacher notified in-app (same tx).
        _notify_payment_confirmed(payment_id)
        return {"duplicate": False, "provider_event_id": provider_event_id, "payment_status": "CONFIRMED", "booking_status": "BOOKED", "session_id": session["id"], "session_status": session["status"]}



# A-50 (High-Fidelity UI Design v1.0) Payment Monitoring screen support:
# provider/status filters + refund/reconciliation indicators on the list.
# The raw provider payload stays hidden at list level too — only a presence
# boolean is exposed (same redaction convention as the R13 detail read; an
# audited raw-payload read is NOT implemented — 'hidden by default' is the
# terminal behavior in DEV). Unknown filter values are ignored (no 500 from
# an enum cast), matching the R13 bookings-list 'ignore unknown' convention.
_PAYMENT_PROVIDER_VALUES = {"CIB", "EDAHABIA", "CASH_PILOT", "BANK_TRANSFER", "OTHER"}
_PAYMENT_STATUS_VALUES = {"NOT_STARTED", "INITIATED", "PENDING", "CONFIRMED", "FAILED",
                          "REFUND_PENDING", "REFUNDED", "PARTIALLY_REFUNDED", "DISPUTED"}


def list_admin_payments(admin_user_id: str, params: dict | None = None, request_id: str | None = None) -> list[dict]:
    write_event("ADMIN_ACTION", "payments", None, actor_user_id=admin_user_id, actor_role="ADMIN", request_id=request_id, metadata={"action": "READ_ADMIN_PAYMENTS"})
    params = params or {}
    conds: list[str] = []
    sql_params: list = []
    provider = str(params.get("provider") or "").strip()
    if provider in _PAYMENT_PROVIDER_VALUES:
        conds.append("p.provider::text=%s")
        sql_params.append(provider)
    status = str(params.get("status") or "").strip()
    if status in _PAYMENT_STATUS_VALUES:
        conds.append("p.status::text=%s")
        sql_params.append(status)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = fetchall(
        f"""
        SELECT p.id::text, p.booking_id::text, p.provider::text, p.provider_transaction_id, p.amount::text, p.currency, p.status::text,
               p.initiated_at, p.confirmed_at, p.failed_at, p.refunded_at, b.status::text AS booking_status,
               COUNT(ppe.id)::int AS provider_event_count,
               (p.raw_provider_payload IS DISTINCT FROM '{{}}'::jsonb) AS raw_provider_payload_present,
               (SELECT count(*)::int FROM edutrust.refunds r WHERE r.payment_id=p.id) AS refund_count,
               (SELECT r2.status::text FROM edutrust.refunds r2 WHERE r2.payment_id=p.id ORDER BY r2.created_at DESC LIMIT 1) AS latest_refund_status,
               (SELECT COALESCE(bool_or(r3.reconciliation_source IS NOT NULL), false) FROM edutrust.refunds r3 WHERE r3.payment_id=p.id) AS has_reconciliation
        FROM edutrust.payments p
        JOIN edutrust.bookings b ON b.id=p.booking_id
        LEFT JOIN edutrust.payment_provider_events ppe ON ppe.payment_id=p.id
        {where}
        GROUP BY p.id, b.status
        ORDER BY p.created_at DESC
        LIMIT 100
        """,
        sql_params,
    )
    return _serialize_row_rows(rows)


def list_admin_events(admin_user_id: str, request_id: str | None = None) -> list[dict]:
    write_event("ADMIN_ACTION", "event_ledger", None, actor_user_id=admin_user_id, actor_role="ADMIN", request_id=request_id, metadata={"action": "READ_EVENT_LEDGER"})
    return fetchall(
        """
        SELECT id::text, event_type::text, entity_type, entity_id::text, actor_user_id::text, created_at, metadata
        FROM edutrust.event_ledger
        ORDER BY created_at DESC
        LIMIT 100
        """
    )


# ---- R13 (VS10 plan candidate F3) Admin monitoring completion — the two
# approved monitoring reads from API Architecture section 21.2 that were not
# yet implemented: GET /admin/bookings (SUPPORT/OPS/ADMIN) and the redacted
# GET /admin/payments/:id (OPS/ADMIN). Reads are audited (ADMIN_ACTION +
# ADMIN_ACCESS security event), matching the VS4 dispute-list / VS6 review-read
# precedent. No financial side effects. ----

def list_admin_bookings(user_id: str, roles: list[str], params: dict, request_id: str | None = None) -> dict:
    """Admin booking monitoring list (Architecture API 21.2: SUPPORT/OPS/ADMIN,
    'Monitor bookings'). Filters: status, parent_id, teacher_id, student_id,
    from/to (created_at). Keyset pagination (limit default 20 max 100,
    cursor), same convention as list_admin_disputes. Exposure limited to the
    display names already used by the dispute list (no contact/PII fields)."""
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else "SUPPORT")
    write_event("ADMIN_ACTION", "bookings", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_ADMIN_BOOKINGS", "admin_list": True})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "bookings", "request_id": request_id})
    conds: list[str] = []
    sql_params: list = []
    for field, column in (("status", "b.status::text"), ("parent_id", "b.parent_id::text"),
                          ("teacher_id", "b.teacher_id::text"), ("student_id", "b.student_id::text")):
        value = str(params.get(field) or "").strip()
        if value:
            conds.append(f"{column}=%s")
            sql_params.append(value)
    frm = str(params.get("from") or "").strip()
    to = str(params.get("to") or "").strip()
    if frm:
        conds.append("b.created_at >= %s")
        sql_params.append(frm)
    if to:
        conds.append("b.created_at <= %s")
        sql_params.append(to)
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    cursor = str(params.get("cursor") or "").strip()
    if cursor:
        conds.append("b.created_at < (SELECT created_at FROM edutrust.bookings WHERE id=%s)")
        sql_params.append(cursor)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = fetchall(
        f"""
        SELECT b.id::text, b.booking_number, b.status::text, b.mode::text,
               b.scheduled_start, b.scheduled_end, b.price_amount::text, b.currency,
               b.hold_expires_at, b.cancellation_reason, b.cancelled_by_user_id::text, b.cancelled_at,
               b.created_at,
               u.full_name AS parent_display_name, sp.display_name AS student_display_name,
               tp.public_name AS teacher_public_name,
               s.code AS subject_code, COALESCE(s.name_en, s.name_ar) AS subject_name,
               al.code AS academic_level_code, COALESCE(al.name_fr, al.name_ar) AS academic_level_name,
               p.id::text AS payment_id, p.status::text AS payment_status, p.amount::text AS payment_amount,
               se.id::text AS session_id, se.status::text AS session_status,
               d.id::text AS dispute_id, d.status::text AS dispute_status
        FROM edutrust.bookings b
        JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
        JOIN edutrust.users u ON u.id=pp.user_id
        JOIN edutrust.student_profiles sp ON sp.id=b.student_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        JOIN edutrust.subjects s ON s.id=b.subject_id
        JOIN edutrust.academic_levels al ON al.id=b.academic_level_id
        LEFT JOIN edutrust.payments p
               ON p.id=(SELECT p2.id FROM edutrust.payments p2 WHERE p2.booking_id=b.id ORDER BY p2.created_at DESC LIMIT 1)
        LEFT JOIN edutrust.sessions se ON se.booking_id=b.id
        LEFT JOIN edutrust.disputes d
               ON d.id=(SELECT d2.id FROM edutrust.disputes d2 WHERE d2.booking_id=b.id AND d2.status IN ('OPEN','UNDER_REVIEW') ORDER BY d2.created_at DESC LIMIT 1)
        {where}
        ORDER BY b.created_at DESC
        LIMIT {limit + 1}
        """,
        sql_params,
    )
    has_more = len(rows) > limit
    items = _serialize_row_rows(rows[:limit])
    return {
        "data": items,
        "pagination": {"limit": limit, "next_cursor": items[-1]["id"] if has_more else None, "has_more": has_more},
    }


def get_admin_payment_detail(user_id: str, roles: list[str], payment_id: str, request_id: str | None = None) -> dict:
    """Admin payment detail (Architecture API 21.2: OPS/ADMIN, 'redacted by
    default'). Role matrix: even OPS/ADMIN see 'Limited/redacted' — the raw
    provider payload and normalized event payloads are NEVER returned; their
    presence is exposed as booleans only. Audited (ADMIN_ACTION +
    ADMIN_ACCESS security event)."""
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "payment", payment_id, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_PAYMENT_DETAIL"})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "payment", "entity_id": payment_id, "request_id": request_id})
    row = fetchone(
        """
        SELECT p.id::text, p.booking_id::text, p.parent_id::text, p.provider::text, p.provider_transaction_id,
               p.idempotency_key, p.amount::text, p.currency, p.provider_fee_amount::text, p.status::text,
               p.initiated_at, p.confirmed_at, p.failed_at, p.refunded_at, p.created_at, p.updated_at,
               (p.raw_provider_payload IS DISTINCT FROM '{}'::jsonb) AS raw_provider_payload_present,
               b.id::text AS booking_id_out, b.booking_number, b.status::text AS booking_status,
               b.scheduled_start AS booking_scheduled_start, b.scheduled_end AS booking_scheduled_end,
               tp.public_name AS teacher_public_name, sp.display_name AS student_display_name,
               s.code AS subject_code, COALESCE(s.name_en, s.name_ar) AS subject_name,
               al.code AS academic_level_code, COALESCE(al.name_fr, al.name_ar) AS academic_level_name
        FROM edutrust.payments p
        JOIN edutrust.bookings b ON b.id=p.booking_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        JOIN edutrust.student_profiles sp ON sp.id=b.student_id
        JOIN edutrust.subjects s ON s.id=b.subject_id
        JOIN edutrust.academic_levels al ON al.id=b.academic_level_id
        WHERE p.id=%s
        """,
        [payment_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Payment not found.", 404)
    refunds = fetchall(
        """
        SELECT r.id::text, r.refund_type::text, r.status::text, r.requested_amount::text, r.approved_amount::text,
               r.currency, r.provider_refund_id, r.dispute_id::text, r.reason_code, r.approved_at,
               r.provider_submitted_at, r.completed_at, r.failed_at
        FROM edutrust.refunds r WHERE r.payment_id=%s ORDER BY r.created_at
        """,
        [payment_id],
    )
    events = fetchall(
        """
        SELECT e.id::text, e.provider_event_id, e.provider_transaction_id, e.provider_refund_id,
               e.event_type, e.status::text, e.amount::text, e.currency, e.occurred_at, e.received_at,
               e.processed_at, e.processing_attempts,
               (e.normalized_payload IS DISTINCT FROM '{}'::jsonb) AS normalized_payload_present
        FROM edutrust.payment_provider_events e WHERE e.payment_id=%s ORDER BY e.received_at
        """,
        [payment_id],
    )
    payment = _serialize_row_rows([row])[0]
    payment["raw_provider_payload_present"] = bool(payment["raw_provider_payload_present"])
    return {
        "payment": payment,
        "booking": {
            "booking_number": row["booking_number"],
            "status": row["booking_status"],
            "teacher_public_name": row["teacher_public_name"],
            "student_display_name": row["student_display_name"],
            "subject_code": row["subject_code"],
            "subject_name": row["subject_name"],
            "academic_level_code": row["academic_level_code"],
            "academic_level_name": row["academic_level_name"],
        },
        "refunds": _serialize_row_rows(refunds),
        "provider_events": _serialize_row_rows(events),
    }


# ---- R12 (VS10 plan candidate F2) In-app notification core ----
#
# Authority: API Architecture v1.0 section 20 (notifications table = source
# of truth; endpoints GET /notifications + POST /notifications/:id/read;
# creation "should usually occur in the same transaction as the business
# event"); UX Flows v1.1 Patch section 16 'Updated Notification Requirements'
# (approved recipient + message set):
#   REFUND_REJECTED   -> Parent                       'Refund request rejected'
#   REFUND_CANCELLED  -> Parent                       'Refund process cancelled'
#   PAYOUT_FAILED or payout failure metadata -> Teacher + OPS/Admin
#                                            'Payout failed; support/ops reviewing'
#   TEACHER_VERIFIED  -> Teacher                      'Verification approved'
#   TEACHER_REJECTED  -> Teacher                      'Verification rejected'
#
# Documented constraints (reported, not decided):
# - notifications.event_type is the event_type ENUM; REFUND_REJECTED /
#   REFUND_CANCELLED / payout-failure are NOT enum members and no new enum
#   value is authorized -> those rows store event_type NULL (title/body +
#   entity_type/entity_id identify them). TEACHER_VERIFIED / TEACHER_REJECTED
#   are enum members and are stored as such.
# - Rows are created with channel IN_APP and status PENDING (schema
#   default) inside the business transaction. PENDING -> SENT/DELIVERED/
#   FAILED is NotificationWorker (R15/R16) / channel-policy (OPS-POL-009,
#   OPEN; in-app-only is the non-production behavior) territory — not
#   implemented here. No external-channel rows are ever created.
# - The other section 20.2 events (booking confirmed/cancelled, session
#   approaching/completed, report available, payment confirmed/failed,
#   review requested, dispute update) have no itemized recipient+message
#   approval -> NOT created (owner lock, see slice report).

# Extension (owner-approved defaults, 2026-08 — "choose sensible default
# recipients and copy yourself"): the remaining Architecture 20.2 events that
# have an implemented trigger, mapped to recipients + copy:
#   PAYMENT_CONFIRMED (normal confirm, booking -> BOOKED) -> parent "Booking
#       confirmed"; teacher "New booking" (one notification per recipient —
#       the booking and its payment are a single business fact)
#   PAYMENT_FAILED -> parent "Payment failed"
#   SESSION_COMPLETED -> parent + teacher "Session completed"
#   REPORT_CREATED -> parent "Session report available"
#   DISPUTE_OPENED -> every OPS/ADMIN user "New dispute opened" (triage; the
#       dispute may be unassigned at open)
#   DISPUTE_RESOLVED -> the dispute opener "Dispute resolved"
#   BOOKING_CANCELLED (R4) -> parent + teacher "Booking cancelled"
# NOT covered (no implemented trigger — documented, not decided): session
# approaching (needs a scheduled job — R15/R16), review requested (no
# review-request action exists in the approved flow). The LATE-payment
# confirm branch (booking EXPIRED, auto-refund) creates no notification: its
# edge-case copy is a separate decision; the refund lifecycle is visible in
# payment reads.
_IN_APP_COPY = {
    "REFUND_REJECTED": "Refund request rejected",
    "REFUND_CANCELLED": "Refund process cancelled",
    "TEACHER_VERIFIED": "Verification approved",
    "TEACHER_REJECTED": "Verification rejected",
    "PAYOUT_FAILED": "Payout failed; support/ops reviewing",
    "PAYMENT_CONFIRMED": "Booking confirmed",
    "PAYMENT_FAILED": "Payment failed",
    "SESSION_COMPLETED": "Session completed",
    "REPORT_CREATED": "Session report available",
    "DISPUTE_OPENED": "New dispute opened",
    "DISPUTE_RESOLVED": "Dispute resolved",
    "BOOKING_CANCELLED": "Booking cancelled",
    "BOOKING_RESCHEDULED": "Booking rescheduled",
    # R2 dispute completion (P5/P6 decided).
    "DISPUTE_REJECTED": "Dispute rejected",
    "DISPUTE_UNDER_REVIEW": "Dispute under review",
    "DISPUTE_CANCELLED": "Dispute cancelled",
    "ACCOUNT_SUSPENSION_RECOMMENDED": "Account suspension recommended",
    # R-AD account deletion.
    "ACCOUNT_DELETED": "Account deleted",
}

_EVENT_TYPE_ENUM_VALUES = frozenset({
    "USER_REGISTERED", "USER_LOGIN", "STUDENT_PROFILE_CREATED", "STUDENT_PROFILE_UPDATED",
    "TEACHER_PROFILE_CREATED", "TEACHER_PROFILE_UPDATED", "TEACHER_VERIFICATION_SUBMITTED",
    "TEACHER_VERIFIED", "TEACHER_REJECTED", "SLOT_CREATED", "SLOT_UPDATED", "SLOT_BLOCKED",
    "BOOKING_CREATED", "BOOKING_HELD", "BOOKING_CONFIRMED", "BOOKING_CANCELLED",
    "PAYMENT_INITIATED", "PAYMENT_CONFIRMED", "PAYMENT_FAILED", "PAYMENT_REFUNDED",
    "SESSION_STARTED", "SESSION_COMPLETED", "SESSION_NO_SHOW", "REPORT_CREATED",
    "REVIEW_CREATED", "DISPUTE_OPENED", "DISPUTE_RESOLVED", "REFUND_ISSUED",
    "PAYOUT_ELIGIBLE", "PAYOUT_PROCESSED", "ADMIN_ACTION", "SECURITY_EVENT",
})


def _notify_in_app(user_id: str, event_key: str, entity_type: str, entity_id: str, copy: str | None = None) -> None:
    """Insert one IN_APP notification (title/body = approved UX copy; `copy`
    overrides the per-event default for recipient-specific wording).
    Called inside the caller's business transaction (Architecture 20.4)."""
    copy = copy or _IN_APP_COPY[event_key]
    event_type = event_key if event_key in _EVENT_TYPE_ENUM_VALUES else None
    execute(
        """
        INSERT INTO edutrust.notifications (user_id, channel, event_type, entity_type, entity_id, title, body, status)
        VALUES (%s, 'IN_APP', %s::edutrust.event_type, %s, %s, %s, %s, 'PENDING')
        """,
        [user_id, event_type, entity_type, entity_id, copy, copy],
    )


def _notify_refund_close(event_key: str, refund_id: str) -> None:
    row = fetchone(
        """
        SELECT pp.user_id::text
        FROM edutrust.refunds r
        JOIN edutrust.bookings b ON b.id=r.booking_id
        JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
        WHERE r.id=%s
        """,
        [refund_id],
    )
    if row:
        _notify_in_app(row["user_id"], event_key, "refund", refund_id)


def _notify_payout_failed(payout_id: str) -> None:
    """UX Patch 16: 'PAYOUT_FAILED or payout failure metadata' -> Teacher +
    OPS/Admin (the implemented failure path writes ADMIN_ACTION with
    action=PAYOUT_PROCESS_FAILED — the 'payout failure metadata' clause)."""
    rows = fetchall(
        """
        SELECT u.id::text AS uid
        FROM edutrust.payouts p
        JOIN edutrust.teacher_profiles tp ON tp.id=p.teacher_id
        JOIN edutrust.users u ON u.id=tp.user_id
        WHERE p.id=%s
        UNION
        SELECT ur.user_id::text FROM edutrust.user_roles ur WHERE ur.role IN ('OPS','ADMIN')
        """,
        [payout_id],
    )
    for r in rows:
        _notify_in_app(r["uid"], "PAYOUT_FAILED", "payout", payout_id)


def _notify_teacher_verification(event_key: str, teacher_profile_id: str, verification_id: str) -> None:
    row = fetchone("SELECT user_id::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher_profile_id])
    if row:
        _notify_in_app(row["user_id"], event_key, "teacher_verification", verification_id)


def _payment_recipients(payment_id: str) -> dict | None:
    return fetchone(
        """
        SELECT p.booking_id::text, pp.user_id::text AS parent_user, tp.user_id::text AS teacher_user
        FROM edutrust.payments p
        JOIN edutrust.bookings b ON b.id=p.booking_id
        JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        WHERE p.id=%s
        """,
        [payment_id],
    )


def _notify_payment_confirmed(payment_id: str) -> None:
    """Normal payment confirmation (booking -> BOOKED): parent + teacher."""
    p = _payment_recipients(payment_id)
    if not p:
        return
    if p["parent_user"]:
        _notify_in_app(p["parent_user"], "PAYMENT_CONFIRMED", "booking", p["booking_id"])
    if p["teacher_user"]:
        _notify_in_app(p["teacher_user"], "PAYMENT_CONFIRMED", "booking", p["booking_id"], copy="New booking")


def _notify_payment_failed(payment_id: str) -> None:
    p = _payment_recipients(payment_id)
    if p and p["parent_user"]:
        _notify_in_app(p["parent_user"], "PAYMENT_FAILED", "payment", payment_id)


def _notify_session_completed(session_id: str) -> None:
    s = fetchone(
        """
        SELECT pp.user_id::text AS parent_user, tp.user_id::text AS teacher_user
        FROM edutrust.sessions s
        JOIN edutrust.parent_profiles pp ON pp.id=s.parent_id
        JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
        WHERE s.id=%s
        """,
        [session_id],
    )
    if not s:
        return
    for u in (s["parent_user"], s["teacher_user"]):
        if u:
            _notify_in_app(u, "SESSION_COMPLETED", "session", session_id)


def _notify_report_created(report_id: str, session_id: str) -> None:
    s = fetchone(
        """
        SELECT pp.user_id::text
        FROM edutrust.sessions s JOIN edutrust.parent_profiles pp ON pp.id=s.parent_id
        WHERE s.id=%s
        """,
        [session_id],
    )
    if s:
        _notify_in_app(s["user_id"], "REPORT_CREATED", "session_report", report_id)


def _notify_ops_admin_all(event_key: str, entity_type: str, entity_id: str) -> None:
    rows = fetchall("SELECT user_id::text FROM edutrust.user_roles WHERE role IN ('OPS','ADMIN')")
    for r in rows:
        _notify_in_app(r["user_id"], event_key, entity_type, entity_id)


def _notify_dispute_resolved(dispute_id: str) -> None:
    d = fetchone("SELECT opened_by_user_id::text FROM edutrust.disputes WHERE id=%s", [dispute_id])
    if d and d["opened_by_user_id"]:
        _notify_in_app(d["opened_by_user_id"], "DISPUTE_RESOLVED", "dispute", dispute_id)


def list_own_notifications(user_id: str, params: dict, request_id: str | None = None) -> dict:
    """GET /notifications (Architecture 20.4): the authenticated user's own
    in-app notifications, newest first, keyset pagination (same convention
    as the other lists). No audit event (user self-service read)."""
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    cursor = str(params.get("cursor") or "").strip()
    conds = ["n.user_id=%s"]
    sql_params: list = [user_id]
    if cursor:
        conds.append("n.created_at < (SELECT created_at FROM edutrust.notifications WHERE id=%s)")
        sql_params.append(cursor)
    rows = fetchall(
        f"""
        SELECT n.id::text, n.event_type::text, n.entity_type, n.entity_id::text, n.title, n.body,
               n.status::text, n.read_at, n.created_at
        FROM edutrust.notifications n
        WHERE {' AND '.join(conds)}
        ORDER BY n.created_at DESC
        LIMIT {limit + 1}
        """,
        sql_params,
    )
    has_more = len(rows) > limit
    items = _serialize_row_rows(rows[:limit])
    return {
        "data": items,
        "pagination": {"limit": limit, "next_cursor": items[-1]["id"] if has_more else None, "has_more": has_more},
    }


# ---- R11 (VS10 plan candidate B, reads-only sub-scope) Ledger administration
# READS. Authority: API Architecture v1.0 14.5 'Suggested endpoints' — the two
# reads are APPROVED for implementation by the owner (2026-08, session
# instruction to pick the most sensible list):
#   GET /admin/ledger/transactions      OPS/ADMIN — search ledger transactions
#   GET /admin/ledger/transactions/:id  OPS/ADMIN — view transaction + entries
# NOT approved / NOT implemented: POST /admin/ledger/reversals (ADMIN) —
# reversal semantics are unspecified (which statuses are reversible, period
# locking, authorization policy) and it is a financial mutation; it remains
# blocked on owner decisions. "All admin ledger access/actions are audited"
# (14.5) -> both reads are audited (ADMIN_ACTION + ADMIN_ACCESS security
# event), matching the R13 admin-read precedent. Read-only: no writes.

def list_admin_ledger_transactions(user_id: str, roles: list[str], params: dict, request_id: str | None = None) -> dict:
    """GET /admin/ledger/transactions (Architecture 14.5, OPS/ADMIN). Filters:
    transaction_type, status, booking_id, payment_id, payout_id, from/to
    (created_at). Keyset pagination (limit default 20 max 100, cursor)."""
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "ledger_transactions", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_ADMIN_LEDGER", "admin_list": True})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "ledger_transactions", "request_id": request_id})
    conds: list[str] = []
    sql_params: list = []
    for field, column in (("transaction_type", "lt.transaction_type::text"), ("status", "lt.status::text"),
                          ("booking_id", "lt.booking_id::text"), ("payment_id", "lt.payment_id::text"),
                          ("payout_id", "lt.payout_id::text")):
        value = str(params.get(field) or "").strip()
        if value:
            conds.append(f"{column}=%s")
            sql_params.append(value)
    frm = str(params.get("from") or "").strip()
    to = str(params.get("to") or "").strip()
    if frm:
        conds.append("lt.created_at >= %s")
        sql_params.append(frm)
    if to:
        conds.append("lt.created_at <= %s")
        sql_params.append(to)
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    cursor = str(params.get("cursor") or "").strip()
    if cursor:
        conds.append("lt.created_at < (SELECT created_at FROM edutrust.ledger_transactions WHERE id=%s)")
        sql_params.append(cursor)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = fetchall(
        f"""
        SELECT lt.id::text, lt.transaction_type::text, lt.status::text,
               lt.booking_id::text, lt.payment_id::text, lt.payout_id::text, lt.reference, lt.created_at,
               COUNT(le.id)::int AS entry_count
        FROM edutrust.ledger_transactions lt
        LEFT JOIN edutrust.ledger_entries le ON le.ledger_transaction_id=lt.id
        {where}
        GROUP BY lt.id
        ORDER BY lt.created_at DESC
        LIMIT {limit + 1}
        """,
        sql_params,
    )
    has_more = len(rows) > limit
    items = _serialize_row_rows(rows[:limit])
    return {
        "data": items,
        "pagination": {"limit": limit, "next_cursor": items[-1]["id"] if has_more else None, "has_more": has_more},
    }


def get_admin_ledger_transaction(user_id: str, roles: list[str], transaction_id: str, request_id: str | None = None) -> dict:
    """GET /admin/ledger/transactions/:id (Architecture 14.5, OPS/ADMIN):
    transaction + entries. Read-only, audited. 404 for unknown ids."""
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "ledger_transaction", transaction_id, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_LEDGER_TRANSACTION"})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "ledger_transaction", "entity_id": transaction_id, "request_id": request_id})
    row = fetchone(
        """
        SELECT id::text, transaction_type::text, status::text,
               booking_id::text, payment_id::text, payout_id::text, reference, created_at
        FROM edutrust.ledger_transactions WHERE id=%s
        """,
        [transaction_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Ledger transaction not found.", 404)
    entries = fetchall(
        """
        SELECT id::text, account_type::text, direction::text, amount::text, currency, memo, created_at
        FROM edutrust.ledger_entries WHERE ledger_transaction_id=%s ORDER BY created_at, id
        """,
        [transaction_id],
    )
    return {"transaction": _serialize_row_rows([row])[0], "entries": _serialize_row_rows(entries)}


def mark_notification_read(user_id: str, notification_id: str, request_id: str | None = None) -> dict:
    """POST /notifications/:id/read (Architecture 20.4): mark OWN
    notification READ (status + read_at). Foreign/unknown ids -> 404
    (ownership isolation, same convention as other own-resource reads).
    Re-reading an already-READ notification is a no-op (idempotent)."""
    with tx():
        row = fetchone(
            "SELECT id::text, status::text, read_at FROM edutrust.notifications WHERE id=%s AND user_id=%s FOR UPDATE",
            [notification_id, user_id],
        )
        if not row:
            raise ApiError("RESOURCE_NOT_FOUND", "Notification not found.", 404)
        if row["status"] != "READ":
            execute(
                "UPDATE edutrust.notifications SET status='READ', read_at=COALESCE(read_at, now()), updated_at=now() WHERE id=%s",
                [notification_id],
            )
    n = fetchone(
        """
        SELECT n.id::text, n.event_type::text, n.entity_type, n.entity_id::text, n.title, n.body,
               n.status::text, n.read_at, n.created_at
        FROM edutrust.notifications n WHERE n.id=%s
        """,
        [notification_id],
    )
    return {"notification": _serialize_row_rows([n])[0]}

# ---- R15 (notification dispatch job — in-app DEV subset of Planning §11's
# eight background jobs) — POST /internal/notifications/send-pending ----
#
# Authority: API Architecture v1.0 §20.4 ('POST /internal/notifications/
# send-pending — Internal/OPS — Worker trigger for pending notifications');
# §20.3 statuses (PENDING, SENT, DELIVERED, FAILED, READ); OPS-POL-009
# ('what happens if unset: in-app only in non-production'); State Machines
# v1.0 §20 ('Notification failures must not roll back core business state.
# They should be retried separately while tracking notification status.').
#
# Recorded decisions (2026-08 session instruction — "most sensible default,
# note the decision in your report"):
# - Role: OPS or ADMIN manual trigger. There is no separate internal service
#   identity in DEV; 'Internal/OPS' is modeled as a manual ops trigger, the
#   same convention as the other manual-ops endpoints (payout process, refund
#   reconcile). Audited (ADMIN_ACTION + ADMIN_ACCESS) like all admin reads.
# - IN_APP 'send' in DEV has no external transport: the worker marks the row
#   PENDING -> DELIVERED in one guarded update, setting sent_at and
#   delivered_at together (the row already sits in the user's inbox —
#   list_own_notifications does not filter on status — so delivery is
#   implicit; a separate observable SENT hop only exists for external
#   channels, which are out of DEV scope per OPS-POL-009).
# - PENDING rows on other channels (SMS/EMAIL/PUSH) can never be sent in DEV
#   (in-app only in non-production): the worker marks them FAILED with a
#   descriptive error_message so the queue drains cleanly. The R12 business
#   code never creates such rows, so this path is defensive.
# - Rows with a future scheduled_for stay PENDING (counted, not failed).
# - Per-run cap: 100 rows, oldest first; each update is guarded on
#   status='PENDING', so repeated/concurrent triggers cannot double-process.
# - The endpoint is a pure command: no Idempotency-Key requirement (the
#   status guard makes it idempotent); response = run summary.

def send_pending_notifications(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """POST /internal/notifications/send-pending (Architecture 20.4, OPS/ADMIN):
    the in-app delivery worker trigger. Drains up to 100 PENDING notifications
    (oldest first): IN_APP due now -> DELIVERED (sent_at+delivered_at); other
    channels -> FAILED (disabled in DEV, OPS-POL-009); future scheduled_for ->
    left PENDING. Idempotent (guarded updates); audited."""
    # R21: the scheduler has no human actor; a NULL actor_role (+ NULL
    # actor_user_id) is how the ledger distinguishes a scheduled run from a
    # person clicking Run. The role_name enum has no SYSTEM member, so NULL is
    # the honest encoding rather than inventing a fake OPS user.
    actor_role = None if "SYSTEM" in (roles or []) else ("ADMIN" if "ADMIN" in roles else "OPS")
    write_event("ADMIN_ACTION", "notifications", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "SEND_PENDING_NOTIFICATIONS", "worker": True})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "notifications_worker", "request_id": request_id})
    delivered_ids: list[str] = []
    failed_ids: list[str] = []
    skipped_scheduled = 0
    with tx():
        rows = fetchall(
            """
            SELECT n.id::text, n.channel::text, n.scheduled_for
            FROM edutrust.notifications n
            WHERE n.status='PENDING'
            ORDER BY n.created_at
            LIMIT 100
            """
        )
        for row in rows:
            if row["channel"] != "IN_APP":
                if execute(
                    "UPDATE edutrust.notifications SET status='FAILED', "
                    "error_message='channel not enabled in DEV (OPS-POL-009: in-app only in non-production)', "
                    "updated_at=now() WHERE id=%s AND status='PENDING'", [row["id"]]
                ):
                    failed_ids.append(row["id"])
                continue
            if row["scheduled_for"] is not None and row["scheduled_for"] > timezone.now():
                skipped_scheduled += 1
                continue
            if execute(
                "UPDATE edutrust.notifications SET status='DELIVERED', "
                "sent_at=COALESCE(sent_at, now()), delivered_at=COALESCE(delivered_at, now()), updated_at=now() "
                "WHERE id=%s AND status='PENDING'", [row["id"]]
            ):
                delivered_ids.append(row["id"])
    return {
        "processed": len(delivered_ids) + len(failed_ids),
        "delivered": len(delivered_ids),
        "failed": len(failed_ids),
        "skipped_scheduled": skipped_scheduled,
        "delivered_ids": delivered_ids,
        "failed_ids": failed_ids,
    }

# ---- R10 (VS10 plan candidate) User status admin — API Architecture 21.6 ----
#
#   POST /admin/users/:id/suspend     ADMIN — Suspend user
#   POST /admin/users/:id/reactivate  ADMIN — Reactivate user
#
# Authority: Architecture 21.6 (authoritative endpoint spec) + 'Every admin
# operation: verify permission -> perform action -> insert event_ledger
# ADMIN_ACTION'. The `user_status` enum (PENDING/ACTIVE/SUSPENDED/DELETED)
# and `users.status` already exist; login already requires status ACTIVE.
#
# Recorded decisions (2026-08 session instruction — most sensible defaults):
# - Enforcement: JWTAuthentication rejects SUSPENDED/DELETED users on every
#   authenticated request (auth.py), so suspension takes effect immediately
#   for existing sessions without revoking auth_sessions — reactivation
#   restores access with no re-login. DELETED is rejected the same way
#   (defensive; no delete endpoint exists in DEV).
# - Transitions: suspend ACTIVE|PENDING -> SUSPENDED (PENDING users can never
#   authenticate anyway — suspending pre-empts a first login); reactivate
#   SUSPENDED -> ACTIVE only. Re-applying the current state is an idempotent
#   no-op (200, changed=false); every other transition (incl. anything from
#   DELETED) is 409 (DELETED is terminal).
# - Optional `reason` (suspend) / `reason` (reactivate) recorded in the
#   ADMIN_ACTION metadata; no new columns (updated_at + event ledger are the
#   audit trail — no schema change).
# - Audited: ADMIN_ACTION (action USER_SUSPENDED / USER_REACTIVATED) +
#   ADMIN_ACCESS security event, matching the admin-action precedent.

def _set_user_status(admin_user_id: str, roles: list[str], target_user_id: str,
                     target_status: str, action: str, allowed_from: tuple[str, ...],
                     reason: str | None, request_id: str | None = None) -> dict:
    target = fetchone("SELECT id::text, status::text FROM edutrust.users WHERE id=%s", [target_user_id])
    if not target:
        raise ApiError("RESOURCE_NOT_FOUND", "User not found.", 404)
    changed = False
    with tx():
        if target["status"] == target_status:
            changed = False  # idempotent no-op
        elif target["status"] in allowed_from:
            execute("UPDATE edutrust.users SET status=%s, updated_at=now() WHERE id=%s AND status=%s",
                    [target_status, target_user_id, target["status"]])
            changed = True
        else:
            raise ApiError("CONFLICT",
                           f"User status {target['status']} cannot transition to {target_status}.", 409)
    write_event("ADMIN_ACTION", "user", target_user_id, actor_user_id=admin_user_id, actor_role="ADMIN",
                request_id=request_id, metadata={"action": action, "target_status": target_status,
                                                 "changed": changed, "reason": reason})
    write_security_event("ADMIN_ACCESS", user_id=admin_user_id, severity=2,
                         metadata={"entity": "user_status", "target_user_id": target_user_id,
                                   "action": action, "request_id": request_id})
    return {"user": {"id": target_user_id, "status": target_status if changed else target["status"]}, "changed": changed}


def suspend_user(admin_user_id: str, roles: list[str], target_user_id: str, reason: str | None, request_id: str | None = None) -> dict:
    return _set_user_status(admin_user_id, roles, target_user_id, "SUSPENDED", "USER_SUSPENDED",
                            ("ACTIVE", "PENDING"), reason, request_id)


def reactivate_user(admin_user_id: str, roles: list[str], target_user_id: str, reason: str | None, request_id: str | None = None) -> dict:
    return _set_user_status(admin_user_id, roles, target_user_id, "ACTIVE", "USER_REACTIVATED",
                            ("SUSPENDED",), reason, request_id)


# ---- Admin user management (R10M: list/detail/update around the R10 status ops) ----

USER_STATUSES = ("PENDING", "ACTIVE", "SUSPENDED", "DELETED")
USER_ROLE_NAMES = ("TEACHER", "PARENT", "SUPPORT", "OPS", "ADMIN")


def _user_roles_text(target_user_id: str) -> list[str]:
    return [r["role"] for r in fetchall("SELECT role::text AS role FROM edutrust.user_roles WHERE user_id=%s ORDER BY role", [target_user_id])]


def list_admin_users(user_id: str, roles: list[str], params: dict, request_id: str | None = None) -> dict:
    """GET /admin/users (R10M — NOTE'd default: the API spec has no users-list
    endpoint, but §21.6 suspend/reactivate is unusable at scale without a user
    lookup, and every admin monitor surface (§21.2/§21.3/§21.4) follows this
    audited-read + keyset-pagination pattern). Filters: status, role, q
    (name/email ILIKE). Reads audited (ADMIN_ACTION READ_USER_LIST +
    ADMIN_ACCESS, R13 precedent)."""
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else "SUPPORT")
    write_event("ADMIN_ACTION", "users", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_USER_LIST", "admin_list": True})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "users", "request_id": request_id})
    conds: list[str] = []
    sql_params: list = []
    status = str(params.get("status") or "").strip().upper()
    if status:
        if status not in USER_STATUSES:
            raise ApiError("VALIDATION_ERROR", f"status must be one of {sorted(USER_STATUSES)}.", 400, {"field": "status"})
        conds.append("u.status::text=%s")
        sql_params.append(status)
    role = str(params.get("role") or "").strip().upper()
    if role:
        if role not in USER_ROLE_NAMES:
            raise ApiError("VALIDATION_ERROR", f"role must be one of {sorted(USER_ROLE_NAMES)}.", 400, {"field": "role"})
        conds.append("EXISTS (SELECT 1 FROM edutrust.user_roles ur WHERE ur.user_id=u.id AND ur.role::text=%s)")
        sql_params.append(role)
    q = str(params.get("q") or "").strip()
    if q:
        conds.append("(u.full_name ILIKE %s OR u.email ILIKE %s)")
        like = f"%{q}%"
        sql_params.extend([like, like])
    cursor = str(params.get("cursor") or "").strip()
    if cursor:
        conds.append("u.created_at < (SELECT created_at FROM edutrust.users WHERE id=%s)")
        sql_params.append(cursor)
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    rows = fetchall(
        f"""
        SELECT u.id::text, u.full_name, u.email::text AS email, u.phone_e164::text AS phone_e164,
               u.status::text, u.created_at, u.updated_at
        FROM edutrust.users u
        {where}
        ORDER BY u.created_at DESC, u.id DESC
        LIMIT %s
        """,
        sql_params + [limit + 1],
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    for it in items:
        it["roles"] = _user_roles_text(it["id"])
    return {
        "data": items,
        "pagination": {"limit": limit, "next_cursor": items[-1]["id"] if has_more else None, "has_more": has_more},
    }


def get_admin_user(user_id: str, roles: list[str], target_user_id: str, request_id: str | None = None) -> dict:
    """GET /admin/users/:id (R10M) — identity + roles + profile refs + activity
    counts. Reads audited (ADMIN_ACTION READ_USER_DETAIL + ADMIN_ACCESS)."""
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else "SUPPORT")
    row = fetchone(
        """
        SELECT u.id::text, u.full_name, u.email::text AS email, u.phone_e164::text AS phone_e164,
               u.status::text, u.created_at, u.updated_at
        FROM edutrust.users u WHERE u.id=%s
        """,
        [target_user_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "User not found.", 404)
    write_event("ADMIN_ACTION", "user", target_user_id, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_USER_DETAIL", "target_user_id": target_user_id})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "user", "target_user_id": target_user_id, "request_id": request_id})
    parent_row = fetchone("SELECT id::text, preferred_language::text AS preferred_language FROM edutrust.parent_profiles WHERE user_id=%s", [target_user_id])
    teacher_row = fetchone("SELECT id::text, verification_status::text AS verification_status, listing_status::text AS listing_status FROM edutrust.teacher_profiles WHERE user_id=%s", [target_user_id])
    counts = fetchone(
        """
        SELECT
          (SELECT count(*) FROM edutrust.bookings b
             WHERE b.parent_id IN (SELECT id FROM edutrust.parent_profiles WHERE user_id=%s)
                OR b.teacher_id IN (SELECT id FROM edutrust.teacher_profiles WHERE user_id=%s)) AS bookings_count,
          (SELECT count(*) FROM edutrust.sessions s
             WHERE s.parent_id IN (SELECT id FROM edutrust.parent_profiles WHERE user_id=%s)
                OR s.teacher_id IN (SELECT id FROM edutrust.teacher_profiles WHERE user_id=%s)) AS sessions_count,
          (SELECT count(*) FROM edutrust.disputes d WHERE d.opened_by_user_id=%s) AS disputes_opened,
          (SELECT count(*) FROM edutrust.disputes d WHERE d.opened_by_user_id=%s AND d.status IN ('OPEN','UNDER_REVIEW')) AS disputes_open
        """,
        [target_user_id] * 6,
    )
    return {
        "data": {
            **row,
            "roles": _user_roles_text(target_user_id),
            "parent_profile": parent_row,
            "teacher_profile": teacher_row,
            "counts": dict(counts),
        }
    }


def update_admin_user(admin_user_id: str, roles: list[str], target_user_id: str, data: dict, request_id: str | None = None) -> dict:
    """PATCH /admin/users/:id (R10M) — ADMIN-only. NOTE'd default: `full_name`
    is the only mutable field. Roles/email/phone are intentionally immutable
    (role change = security-critical capability with no spec; email/phone =
    account-recovery flow). Status stays server-derived via suspend/reactivate
    — no client-supplied status (VS9 convention). Audited ADMIN_ACTION
    USER_UPDATED."""
    if "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "Updating user records requires ADMIN authority.", 403)
    full_name = (data.get("full_name") or "").strip()
    if not full_name:
        raise ApiError("VALIDATION_ERROR", "full_name is required (only mutable field).", 400, {"field": "full_name"})
    if len(full_name) < 3:
        raise ApiError("VALIDATION_ERROR", "full_name must be at least 3 characters.", 400, {"field": "full_name"})
    with tx():
        target = fetchone("SELECT id::text, full_name FROM edutrust.users WHERE id=%s FOR UPDATE", [target_user_id])
        if not target:
            raise ApiError("RESOURCE_NOT_FOUND", "User not found.", 404)
        execute("UPDATE edutrust.users SET full_name=%s, updated_at=now() WHERE id=%s", [full_name, target_user_id])
    write_event("ADMIN_ACTION", "user", target_user_id, actor_user_id=admin_user_id, actor_role="ADMIN",
                request_id=request_id, metadata={"action": "USER_UPDATED", "target_user_id": target_user_id,
                                                 "fields": ["full_name"], "before": target["full_name"], "after": full_name})
    write_security_event("ADMIN_ACCESS", user_id=admin_user_id, severity=2,
                         metadata={"entity": "user", "target_user_id": target_user_id, "action": "USER_UPDATED", "request_id": request_id})
    row = fetchone("SELECT id::text, full_name, email::text AS email, phone_e164::text AS phone_e164, status::text, created_at, updated_at FROM edutrust.users WHERE id=%s", [target_user_id])
    row["roles"] = _user_roles_text(target_user_id)
    return {"user": row}


# ---- Account deletion (R-AD: soft delete + erasure, Security plan §12) ----

ACCOUNT_DELETION_BLOCK_STATUSES = {
    "bookings": ("HELD", "PAYMENT_PENDING", "BOOKED"),
    "refunds": ("REQUESTED", "APPROVED", "PROVIDER_PENDING"),
    "payouts": ("PENDING", "ELIGIBLE", "PROCESSING"),
}


def _account_deletion_blockers(target_user_id: str) -> dict:
    """Active obligations that must be closed before an account may be deleted
    (R-AD D3). Counts only — no data mutation."""
    counts = fetchone(
        """
        SELECT
          (SELECT count(*) FROM edutrust.bookings b
             WHERE b.status IN ('HELD','PAYMENT_PENDING','BOOKED')
               AND (b.parent_id IN (SELECT id FROM edutrust.parent_profiles WHERE user_id=%s)
                 OR b.teacher_id IN (SELECT id FROM edutrust.teacher_profiles WHERE user_id=%s))) AS active_bookings,
          (SELECT count(*) FROM edutrust.disputes d
             WHERE d.opened_by_user_id=%s AND d.status IN ('OPEN','UNDER_REVIEW')) AS open_disputes,
          (SELECT count(*) FROM edutrust.refunds r
             JOIN edutrust.payments p ON p.id=r.payment_id
             JOIN edutrust.bookings b ON b.id=p.booking_id
             JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
             WHERE pp.user_id=%s AND r.status IN ('REQUESTED','APPROVED','PROVIDER_PENDING')) AS pending_refunds,
          (SELECT count(*) FROM edutrust.payouts po
             WHERE po.teacher_id IN (SELECT id FROM edutrust.teacher_profiles WHERE user_id=%s)
               AND po.status IN ('PENDING','ELIGIBLE','PROCESSING')) AS pending_payouts
        """,
        [target_user_id, target_user_id, target_user_id, target_user_id, target_user_id],
    )
    return dict(counts)


def _erase_account(target_user_id: str) -> None:
    """Soft delete + PII erasure (R-AD D1): status DELETED, deleted_at stamped,
    identity fields erased. Every business row (bookings/payments/refunds/
    ledger/events/sessions/reviews/students/disputes) is preserved — the state
    machines forbid deleting financial/trust records. Teacher listings are
    delisted with anonymized display name. The users table CHECK requires at
    least one contact channel (`phone_e164 IS NOT NULL OR email IS NOT NULL`),
    so email becomes a deterministic non-deliverable tombstone
    `deleted-<user_id>@deleted.invalid` (.invalid = RFC 2606 reserved) and
    phone is NULLed; password_hash is NULLed (login impossible on top of the
    DELETED status)."""
    execute(
        """
        UPDATE edutrust.users
        SET status='DELETED', deleted_at=now(), full_name='Deleted User',
            email=%s, phone_e164=NULL, password_hash=NULL, updated_at=now()
        WHERE id=%s
        """,
        [f"deleted-{target_user_id}@deleted.invalid", target_user_id],
    )
    execute(
        """
        UPDATE edutrust.teacher_profiles
        SET public_name='Deleted Teacher', bio=NULL, service_area=NULL,
            listing_status='SUSPENDED', updated_at=now()
        WHERE user_id=%s
        """,
        [target_user_id],
    )


def _account_deletion_response(target_user_id: str, changed: bool) -> dict:
    row = fetchone("SELECT id::text, status::text, deleted_at FROM edutrust.users WHERE id=%s", [target_user_id])
    return {"user": {"id": row["id"], "status": row["status"], "deleted_at": row["deleted_at"]},
            "changed": changed, "anonymized": changed}


def delete_own_account(user_id: str, roles: list[str], data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    """POST /account/delete (R-AD) — self-service soft delete. NOTE'd defaults:
      - any authenticated role may delete their own account;
      - blockers (D3): active bookings / open disputes / pending refunds /
        pending payouts -> 409 ACCOUNT_DELETION_BLOCKED with per-reason counts;
      - DELETED is terminal (R10: JWT rejects DELETED everywhere); re-applying
        is an idempotent 200 changed:false (R10 status convention);
      - audited: ADMIN_ACTION ACCOUNT_DELETED + ADMIN_ACCESS security event
        (account lifecycle is security-relevant); OPS/ADMIN triage notified;
      - Idempotency-Key optional (SM 'Recommended' precedent), replay-safe."""
    import json
    reason = str(data.get("reason") or "").strip() or None
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else ("SUPPORT" if "SUPPORT" in roles else ("PARENT" if "PARENT" in roles else "TEACHER")))
    request_hash = hashlib.sha256(json.dumps({"user_id": user_id, "reason": reason}, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = None
        if idempotency_key:
            replay = _idempotency_begin("account_delete", user_id, idempotency_key, request_hash, "/api/v1/account/delete")
        if replay:
            return replay["response_body"]
        target = fetchone("SELECT id::text, status::text FROM edutrust.users WHERE id=%s FOR UPDATE", [user_id])
        if target["status"] == "DELETED":
            response = _account_deletion_response(user_id, changed=False)
        else:
            blockers = _account_deletion_blockers(user_id)
            if any(blockers.values()):
                raise ApiError("ACCOUNT_DELETION_BLOCKED",
                               "Close active obligations before deleting the account.", 409,
                               {k: v for k, v in blockers.items() if v})
            _erase_account(user_id)
            response = _account_deletion_response(user_id, changed=True)
        if response["changed"]:
            write_event("ADMIN_ACTION", "user", user_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"action": "ACCOUNT_DELETED", "target_user_id": user_id,
                                                         "self_service": True, "reason": reason})
            write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                                 metadata={"entity": "user", "target_user_id": user_id, "action": "ACCOUNT_DELETED",
                                           "self_service": True, "request_id": request_id})
            _notify_ops_admin_all("ACCOUNT_DELETED", "user", user_id)
        if idempotency_key:
            _idempotency_complete("account_delete", user_id, idempotency_key, 200, response, "user", user_id)
        return response


def admin_delete_user(admin_user_id: str, roles: list[str], target_user_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    """POST /admin/users/:id/delete (R-AD) — ADMIN-only account deletion.
    NOTE'd defaults: an ADMIN may not delete ANOTHER ADMIN account (privilege
    guard — no admin-kicks-admin escalation; self-deletion goes through the
    self-service path or is allowed here when target == actor); SUSPENDED
    accounts ARE deletable (moderation case); same blockers/erasure/audit as
    the self-service path (actor marked admin)."""
    import json
    if "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "Deleting user accounts requires ADMIN authority.", 403)
    # The URL converter passes user_id as a uuid.UUID; normalize to str for the
    # plain-json idempotency canonical (VS8/resolve_dispute convention).
    target_user_id = str(target_user_id)
    reason = str(data.get("reason") or "").strip() or None
    request_hash = hashlib.sha256(json.dumps({"target_user_id": target_user_id, "reason": reason}, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = None
        if idempotency_key:
            replay = _idempotency_begin("account_delete", admin_user_id, idempotency_key, request_hash,
                                        f"/api/v1/admin/users/{target_user_id}/delete")
        if replay:
            return replay["response_body"]
        target = fetchone("SELECT id::text, status::text FROM edutrust.users WHERE id=%s FOR UPDATE", [target_user_id])
        if not target:
            raise ApiError("RESOURCE_NOT_FOUND", "User not found.", 404)
        if target_user_id != admin_user_id and "ADMIN" in _user_roles_text(target_user_id):
            raise ApiError("FORBIDDEN", "An ADMIN account cannot be deleted by another ADMIN.", 403)
        if target["status"] == "DELETED":
            response = _account_deletion_response(target_user_id, changed=False)
        else:
            blockers = _account_deletion_blockers(target_user_id)
            if any(blockers.values()):
                raise ApiError("ACCOUNT_DELETION_BLOCKED",
                               "Close active obligations before deleting the account.", 409,
                               {k: v for k, v in blockers.items() if v})
            _erase_account(target_user_id)
            response = _account_deletion_response(target_user_id, changed=True)
        if response["changed"]:
            write_event("ADMIN_ACTION", "user", target_user_id, actor_user_id=admin_user_id, actor_role="ADMIN",
                        request_id=request_id, metadata={"action": "ACCOUNT_DELETED", "target_user_id": target_user_id,
                                                         "self_service": False, "reason": reason})
            write_security_event("ADMIN_ACCESS", user_id=admin_user_id, severity=2,
                                 metadata={"entity": "user", "target_user_id": target_user_id, "action": "ACCOUNT_DELETED",
                                           "self_service": False, "request_id": request_id})
        if idempotency_key:
            _idempotency_complete("account_delete", admin_user_id, idempotency_key, 200, response, "user", target_user_id)
        return response

# ---- Vertical Slice 3 session execution / report services ----

def _session_access_row(session_id: str) -> dict:
    row = fetchone(
        """
        SELECT s.id::text, s.booking_id::text, s.parent_id::text, s.student_id::text, s.teacher_id::text,
               s.subject_id::text, s.academic_level_id::text, s.scheduled_start, s.scheduled_end,
               s.actual_start, s.actual_end, s.status::text, s.attendance_status::text,
               pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id,
               b.status::text AS booking_status
        FROM edutrust.sessions s
        JOIN edutrust.parent_profiles pp ON pp.id=s.parent_id
        JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
        JOIN edutrust.bookings b ON b.id=s.booking_id
        WHERE s.id=%s
        """,
        [session_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
    return row


def _can_access_session(user_id: str, roles: list[str], row: dict) -> bool:
    return row["parent_user_id"] == user_id or row["teacher_user_id"] == user_id or "ADMIN" in roles or "OPS" in roles


def get_session_for_user(user_id: str, roles: list[str], session_id: str, request_id: str | None = None) -> dict:
    row = _session_access_row(session_id)
    if not _can_access_session(user_id, roles, row):
        raise ApiError("FORBIDDEN", "You do not have access to this session.", 403)
    if "ADMIN" in roles or "OPS" in roles:
        write_event("ADMIN_ACTION", "session", session_id, actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "READ_SESSION"})
        write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "session", "entity_id": session_id, "request_id": request_id})
    return row


def list_sessions_for_user(user_id: str, roles: list[str]) -> list[dict]:
    if "ADMIN" in roles or "OPS" in roles:
        return fetchall("SELECT id::text, booking_id::text, student_id::text, teacher_id::text, scheduled_start, scheduled_end, actual_start, actual_end, status::text, attendance_status::text FROM edutrust.sessions ORDER BY scheduled_start DESC LIMIT 100")
    if "TEACHER" in roles:
        teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [user_id])
        if not teacher:
            return []
        return fetchall("SELECT id::text, booking_id::text, student_id::text, teacher_id::text, scheduled_start, scheduled_end, actual_start, actual_end, status::text, attendance_status::text FROM edutrust.sessions WHERE teacher_id=%s ORDER BY scheduled_start DESC", [teacher["id"]])
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [user_id])
    if not parent:
        return []
    return fetchall("SELECT id::text, booking_id::text, student_id::text, teacher_id::text, scheduled_start, scheduled_end, actual_start, actual_end, status::text, attendance_status::text FROM edutrust.sessions WHERE parent_id=%s ORDER BY scheduled_start DESC", [parent["id"]])


def start_session(user_id: str, roles: list[str], session_id: str, request_id: str | None = None) -> dict:
    with tx():
        row = fetchone(
            """
            SELECT s.id::text, s.teacher_id::text, s.status::text, s.actual_start, tp.user_id::text AS teacher_user_id
            FROM edutrust.sessions s JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
            WHERE s.id=%s FOR UPDATE
            """,
            [session_id],
        )
        if not row:
            raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
        is_admin = "ADMIN" in roles or "OPS" in roles
        if row["teacher_user_id"] != user_id and not is_admin:
            raise ApiError("FORBIDDEN", "Only the assigned teacher can start this session.", 403)
        if row["status"] == "STARTED":
            return get_session_for_user(user_id, roles, session_id, request_id=request_id)
        if row["status"] != "SCHEDULED":
            raise ApiError("INVALID_STATE_TRANSITION", "Only scheduled sessions can be started.", 422, {"session_status": row["status"]})
        updated = fetchone("UPDATE edutrust.sessions SET status='STARTED', actual_start=COALESCE(actual_start, now()), updated_at=now() WHERE id=%s RETURNING id::text, status::text, actual_start, attendance_status::text", [session_id])
        write_event("SESSION_STARTED", "session", session_id, actor_user_id=user_id, actor_role="ADMIN" if is_admin else "TEACHER", request_id=request_id)
        return updated


def complete_session(user_id: str, roles: list[str], session_id: str, request_id: str | None = None) -> dict:
    with tx():
        row = fetchone(
            """
            SELECT s.id::text, s.teacher_id::text, s.status::text, s.actual_start, tp.user_id::text AS teacher_user_id
            FROM edutrust.sessions s JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
            WHERE s.id=%s FOR UPDATE
            """,
            [session_id],
        )
        if not row:
            raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
        is_admin = "ADMIN" in roles or "OPS" in roles
        if row["teacher_user_id"] != user_id and not is_admin:
            raise ApiError("FORBIDDEN", "Only the assigned teacher can complete this session.", 403)
        if row["status"] == "COMPLETED":
            return get_session_for_user(user_id, roles, session_id, request_id=request_id)
        if row["status"] != "STARTED":
            raise ApiError("INVALID_STATE_TRANSITION", "Only started sessions can be completed.", 422, {"session_status": row["status"]})
        updated = fetchone(
            """
            UPDATE edutrust.sessions
            SET status='COMPLETED', actual_end=now(), attendance_status='PRESENT', updated_at=now()
            WHERE id=%s
            RETURNING id::text, status::text, actual_start, actual_end, attendance_status::text, booking_id::text
            """,
            [session_id],
        )
        write_event("SESSION_COMPLETED", "session", session_id, actor_user_id=user_id, actor_role="ADMIN" if is_admin else "TEACHER", request_id=request_id, metadata={"attendance_status": "PRESENT"})
        # R12 extension: parent + teacher notified in-app (same tx).
        _notify_session_completed(session_id)
        return updated


def record_session_no_show(user_id: str, roles: list[str], session_id: str, no_show_type: str, request_id: str | None = None) -> dict:
    no_show_type = (no_show_type or "STUDENT").upper()
    if no_show_type not in ("STUDENT", "TEACHER"):
        raise ApiError("VALIDATION_ERROR", "no_show_type must be STUDENT or TEACHER.", 400)
    with tx():
        row = fetchone(
            """
            SELECT s.id::text, s.teacher_id::text, s.status::text, tp.user_id::text AS teacher_user_id
            FROM edutrust.sessions s JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
            WHERE s.id=%s FOR UPDATE
            """,
            [session_id],
        )
        if not row:
            raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
        is_admin = "ADMIN" in roles or "OPS" in roles
        if no_show_type == "STUDENT":
            if row["teacher_user_id"] != user_id and not is_admin:
                raise ApiError("FORBIDDEN", "Only the assigned teacher or admin can record student no-show.", 403)
            status = "NO_SHOW_STUDENT"; attendance = "STUDENT_ABSENT"
        else:
            if not is_admin:
                raise ApiError("FORBIDDEN", "Teacher no-show requires admin/ops authority.", 403)
            status = "NO_SHOW_TEACHER"; attendance = "TEACHER_ABSENT"
        if row["status"] in ("COMPLETED", "NO_SHOW_STUDENT", "NO_SHOW_TEACHER", "CANCELLED"):
            raise ApiError("INVALID_STATE_TRANSITION", "No-show cannot be recorded for the current session state.", 422, {"session_status": row["status"]})
        updated = fetchone("UPDATE edutrust.sessions SET status=%s::edutrust.session_status, attendance_status=%s::edutrust.attendance_status, updated_at=now() WHERE id=%s RETURNING id::text, status::text, attendance_status::text", [status, attendance, session_id])
        write_event("SESSION_NO_SHOW", "session", session_id, actor_user_id=user_id, actor_role="ADMIN" if is_admin else "TEACHER", request_id=request_id, metadata={"no_show_type": no_show_type, "attendance_status": attendance})
        return updated


def create_session_report(user_id: str, roles: list[str], session_id: str, data: dict, request_id: str | None = None) -> dict:
    topics = data.get("topics_covered") or []
    skills = data.get("skills_practiced") or []
    next_objectives = data.get("next_objectives") or []
    participation = data.get("participation")
    with tx():
        session = fetchone(
            """
            SELECT s.id::text, s.status::text, s.teacher_id::text, s.student_id::text, s.subject_id::text, tp.user_id::text AS teacher_user_id
            FROM edutrust.sessions s JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
            WHERE s.id=%s FOR UPDATE
            """,
            [session_id],
        )
        if not session:
            raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
        is_admin = "ADMIN" in roles or "OPS" in roles
        if session["teacher_user_id"] != user_id and not is_admin:
            raise ApiError("FORBIDDEN", "Only the assigned teacher can create this report.", 403)
        if session["status"] != "COMPLETED":
            raise ApiError("INVALID_STATE_TRANSITION", "Report can only be created for a completed session.", 422, {"session_status": session["status"]})
        existing = fetchone("SELECT id::text FROM edutrust.session_reports WHERE session_id=%s", [session_id])
        if existing:
            raise ApiError("DUPLICATE_REPORT", "A report already exists for this session.", 409)
        report = fetchone(
            """
            INSERT INTO edutrust.session_reports (session_id, teacher_id, student_id, subject_id, topics_covered, skills_practiced, participation, teacher_observations, homework, recommended_revision, next_objectives, progress_indicator)
            VALUES (%s,%s,%s,%s,%s,%s,%s::edutrust.participation_level,%s,%s,%s,%s,%s)
            RETURNING id::text, session_id::text, teacher_id::text, student_id::text, subject_id::text, topics_covered, skills_practiced, participation::text, teacher_observations, homework, recommended_revision, next_objectives, progress_indicator, created_at
            """,
            [session_id, session["teacher_id"], session["student_id"], session["subject_id"], topics, skills, participation, data.get("teacher_observations"), data.get("homework"), data.get("recommended_revision"), next_objectives, data.get("progress_indicator")],
        )
        progress_count = 0
        for topic in topics:
            execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, topic, created_by_user_id) VALUES (%s,%s,%s,%s,'TOPIC_COVERED','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], topic, user_id]); progress_count += 1
        for skill in skills:
            execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, topic, created_by_user_id) VALUES (%s,%s,%s,%s,'SKILL_PRACTICED','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], skill, user_id]); progress_count += 1
        if data.get("homework"):
            execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, note, created_by_user_id) VALUES (%s,%s,%s,%s,'HOMEWORK_ASSIGNED','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], data.get("homework"), user_id]); progress_count += 1
        for note in [data.get("teacher_observations"), data.get("recommended_revision")] + list(next_objectives):
            if note:
                execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, note, created_by_user_id) VALUES (%s,%s,%s,%s,'PROGRESS_NOTE','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], note, user_id]); progress_count += 1
        write_event("REPORT_CREATED", "session_report", report["id"], actor_user_id=user_id, actor_role="ADMIN" if is_admin else "TEACHER", request_id=request_id, metadata={"session_id": session_id, "progress_events_created": progress_count})
        # R12 extension: parent notified in-app (same tx).
        _notify_report_created(report["id"], session_id)
        report["progress_events_created"] = progress_count
        return report


def get_session_report_for_user(user_id: str, roles: list[str], session_id: str, request_id: str | None = None) -> dict:
    session = _session_access_row(session_id)
    if not _can_access_session(user_id, roles, session):
        raise ApiError("FORBIDDEN", "You do not have access to this session report.", 403)
    report = fetchone(
        """
        SELECT id::text, session_id::text, teacher_id::text, student_id::text, subject_id::text, topics_covered, skills_practiced, participation::text, teacher_observations, homework, recommended_revision, next_objectives, progress_indicator, created_at
        FROM edutrust.session_reports WHERE session_id=%s
        """,
        [session_id],
    )
    if not report:
        raise ApiError("RESOURCE_NOT_FOUND", "Session report not found.", 404)
    if "ADMIN" in roles or "OPS" in roles:
        write_event("ADMIN_ACTION", "session_report", report["id"], actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "READ_SESSION_REPORT"})
        write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "session_report", "entity_id": report["id"], "request_id": request_id})
    report["progress_events"] = fetchall("SELECT id::text, event_type::text, topic, note, session_id::text, report_id::text, created_at FROM edutrust.student_progress_events WHERE report_id=%s ORDER BY created_at, id", [report["id"]])
    return report


def update_session_report(user_id: str, roles: list[str], session_id: str, data: dict, request_id: str | None = None) -> dict:
    """R14 — PATCH /sessions/:id/report (teacher correction of an existing report).

    Recorded decisions (session instruction: most sensible defaults, noted here;
    closes the report-correction loop flagged as out of scope at dispute P2 —
    dispute 'edit' action = REPORT_CORRECTION_REQUIRED, Event = REPORT_UPDATED):
    - WHO: the assigned teacher (any time) or ADMIN/OPS (same convention as the
      other session endpoints; admin edits additionally audited ADMIN_ACTION +
      ADMIN_ACCESS). Parents read-only.
    - WHAT: PATCH semantics — absent fields keep current values; an explicit
      null clears a text field. Rejected: {} or only-unknown fields -> 400
      VALIDATION_ERROR (idempotent re-send of the same values -> 200, changed
      false — same convention as R7 student PATCH).
    - WHEN: session COMPLETED + report exists (422 / 404, same guards as create).
    - PROGRESS EVENTS: regenerated from the corrected report contents only when
      an event-producing field (topics/skills/observations/homework/recommended
      revision/next objectives) actually changed — keeps the student passport
      consistent with the latest report; no delete guards/triggers on
      student_progress_events (verified), and the corrected values (not the old
      ones) are what the passport should show.
    - EVENT: REPORT_UPDATED (entity session_report) on every edit;
      REPORT_CREATED is not re-emitted.
    """
    _LISTS = {"topics_covered", "skills_practiced", "next_objectives"}
    _TEXTS = {"teacher_observations", "homework", "recommended_revision"}
    _EVENT_FIELDS = _LISTS | _TEXTS
    UNSET = object()
    with tx():
        session = fetchone(
            """
            SELECT s.id::text, s.status::text, s.teacher_id::text, s.student_id::text, s.subject_id::text, tp.user_id::text AS teacher_user_id
            FROM edutrust.sessions s JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
            WHERE s.id=%s FOR UPDATE
            """,
            [session_id],
        )
        if not session:
            raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
        is_admin = "ADMIN" in roles or "OPS" in roles
        if session["teacher_user_id"] != user_id and not is_admin:
            raise ApiError("FORBIDDEN", "Only the assigned teacher can edit this report.", 403)
        if session["status"] != "COMPLETED":
            raise ApiError("INVALID_STATE_TRANSITION", "Report can only be edited for a completed session.", 422, {"session_status": session["status"]})
        old = fetchone(
            "SELECT id::text, topics_covered, skills_practiced, participation::text, teacher_observations, homework, recommended_revision, next_objectives, progress_indicator FROM edutrust.session_reports WHERE session_id=%s FOR UPDATE",
            [session_id],
        )
        if not old:
            raise ApiError("RESOURCE_NOT_FOUND", "No report exists for this session yet.", 404)
        changed: list[str] = []
        for field in ("topics_covered", "skills_practiced", "participation", "teacher_observations", "homework", "recommended_revision", "next_objectives", "progress_indicator"):
            if field in data:
                value = data[field]
                if value is None and field not in _TEXTS:
                    raise ApiError("VALIDATION_ERROR", f"{field} cannot be null.", 400)
                if field in _LISTS and not isinstance(value, list):
                    raise ApiError("VALIDATION_ERROR", f"{field} must be a list.", 400)
                if field == "participation" and value is not None:
                    value = str(value).upper()
                    if value not in ("LOW", "MEDIUM", "HIGH", "EXCELLENT"):
                        raise ApiError("VALIDATION_ERROR", f"Invalid participation value: {value}.", 400)
                if field == "progress_indicator" and value is not None and not (-5 <= int(value) <= 5):
                    raise ApiError("VALIDATION_ERROR", "progress_indicator must be between -5 and 5.", 400)
                if field == "progress_indicator" and value is not None:
                    value = int(value)
                if value != old[field]:
                    changed.append(field)
        if not changed:
            # Idempotent no-op re-send (R7 PATCH convention).
            result = dict(old)
            result["changed"] = False
            result["progress_events"] = fetchall("SELECT id::text, event_type::text, topic, note, session_id::text, report_id::text, created_at FROM edutrust.student_progress_events WHERE report_id=%s ORDER BY created_at, id", [old["id"]])
            return result
        sets = ", ".join(f"{f}=%s" for f in changed)
        params = [data[f] for f in changed]
        report = fetchone(
            f"UPDATE edutrust.session_reports SET {sets}, updated_at=now() WHERE id=%s RETURNING id::text, session_id::text, teacher_id::text, student_id::text, subject_id::text, topics_covered, skills_practiced, participation::text, teacher_observations, homework, recommended_revision, next_objectives, progress_indicator, created_at, updated_at",
            params + [old["id"]],
        )
        progress_events_created = 0
        if any(f in _EVENT_FIELDS for f in changed):
            execute("DELETE FROM edutrust.student_progress_events WHERE report_id=%s", [report["id"]])
            for topic in report["topics_covered"]:
                execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, topic, created_by_user_id) VALUES (%s,%s,%s,%s,'TOPIC_COVERED','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], topic, user_id]); progress_events_created += 1
            for skill in report["skills_practiced"]:
                execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, topic, created_by_user_id) VALUES (%s,%s,%s,%s,'SKILL_PRACTICED','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], skill, user_id]); progress_events_created += 1
            if report["homework"]:
                execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, note, created_by_user_id) VALUES (%s,%s,%s,%s,'HOMEWORK_ASSIGNED','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], report["homework"], user_id]); progress_events_created += 1
            for note in [report["teacher_observations"], report["recommended_revision"]] + list(report["next_objectives"]):
                if note:
                    execute("INSERT INTO edutrust.student_progress_events (student_id, session_id, report_id, subject_id, event_type, source_type, note, created_by_user_id) VALUES (%s,%s,%s,%s,'PROGRESS_NOTE','TEACHER_REPORT',%s,%s)", [session["student_id"], session_id, report["id"], session["subject_id"], note, user_id]); progress_events_created += 1
        write_event("REPORT_UPDATED", "session_report", report["id"], actor_user_id=user_id, actor_role="ADMIN" if is_admin else "TEACHER", request_id=request_id, metadata={"session_id": session_id, "changed_fields": changed, "progress_events_recreated": progress_events_created})
        if is_admin:
            write_event("ADMIN_ACTION", "session_report", report["id"], actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "UPDATE_SESSION_REPORT", "changed_fields": changed})
            write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "session_report", "entity_id": report["id"], "request_id": request_id})
        report["changed"] = True
        report["changed_fields"] = changed
        report["progress_events_recreated"] = progress_events_created
        report["progress_events"] = fetchall("SELECT id::text, event_type::text, topic, note, session_id::text, report_id::text, created_at FROM edutrust.student_progress_events WHERE report_id=%s ORDER BY created_at, id", [report["id"]])
        return report


# ---- Vertical Slice 4 verified review + basic dispute foundation services ----
#
# Baselines implemented here (no new business rules):
# - State Machines v1.0 section 10 (Review State Machine): eligibility =
#   session COMPLETED + booking COMPLETED + payment CONFIRMED + one review per
#   session + reviewer is the parent of the student + not the teacher.
#   Duplicate -> 409 DUPLICATE_REVIEW. Eligibility failure -> 422
#   REVIEW_NOT_ELIGIBLE.
# - State Machines v1.1 Addendum section 4 (Dispute Overlay Model): a dispute
#   is a procedural overlay. Opening a dispute MUST NOT set bookings.status or
#   sessions.status to DISPUTED. Payout blocking is already enforced at the
#   database level by validate_payout_item_eligibility().
# - API Architecture v1.0 section 19 (Dispute APIs): POST /disputes,
#   GET /disputes, GET /disputes/:id, SAFETY -> priority 1, actor must
#   participate in the referenced booking/session/payment.
# - Schema v1: reviews.session_id UNIQUE, is_verified CHECK (is_verified = TRUE)
#   (verification is derived server-side; clients cannot set it), and the
#   trg_reviews_validate_eligibility DB trigger as final consistency guard.

DISPUTE_CATEGORIES = {
    "TEACHER_NO_SHOW", "STUDENT_NO_SHOW", "SESSION_QUALITY",
    "PAYMENT_REFUND", "SAFETY", "REPORT_ISSUE", "OTHER",
}


def create_review(parent_user_id: str, session_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    from django.db import IntegrityError
    comment = data.get("comment")
    if comment is not None:
        comment = str(comment).strip() or None
    try:
        rating_value = int(data.get("rating"))
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", "rating must be an integer between 1 and 5.", 400)
    if rating_value < 1 or rating_value > 5:
        raise ApiError("VALIDATION_ERROR", "rating must be an integer between 1 and 5.", 400)
    # Verification is derived from the qualifying completed session. Any
    # client-provided "verified" flag is intentionally ignored.
    canonical = {"session_id": str(session_id), "rating": rating_value, "comment": comment}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = None
        if idempotency_key:
            replay = _idempotency_begin("review_create", parent_user_id, idempotency_key, request_hash, f"/api/v1/sessions/{session_id}/review")
        if replay:
            return replay["response_body"]
        parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [parent_user_id])
        if not parent:
            raise ApiError("FORBIDDEN", "Parent profile is required.", 403)
        # Lock the session row so concurrent creation attempts serialize here.
        row = fetchone(
            """
            SELECT s.id::text, s.booking_id::text, s.status::text,
                   s.parent_id::text, s.student_id::text, s.teacher_id::text,
                   pp.user_id::text AS parent_user_id,
                   b.status::text AS booking_status
            FROM edutrust.sessions s
            JOIN edutrust.parent_profiles pp ON pp.id=s.parent_id
            JOIN edutrust.bookings b ON b.id=s.booking_id
            WHERE s.id=%s FOR UPDATE
            """,
            [session_id],
        )
        if not row:
            raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404)
        if row["parent_user_id"] != parent_user_id:
            raise ApiError("FORBIDDEN", "Only the parent of this session can create a review.", 403)
        existing = fetchone("SELECT id::text FROM edutrust.reviews WHERE session_id=%s", [session_id])
        if existing:
            raise ApiError("DUPLICATE_REVIEW", "A review already exists for this session.", 409)
        if row["status"] != "COMPLETED" or row["booking_status"] != "COMPLETED":
            raise ApiError(
                "REVIEW_NOT_ELIGIBLE",
                "A review can only be created for a completed session with a completed booking.",
                422,
                {"session_status": row["status"], "booking_status": row["booking_status"]},
            )
        payment = fetchone(
            "SELECT 1 AS one FROM edutrust.payments WHERE booking_id=%s AND status='CONFIRMED' LIMIT 1",
            [row["booking_id"]],
        )
        if not payment:
            raise ApiError(
                "REVIEW_NOT_ELIGIBLE",
                "A review can only be created for a completed session with a completed booking and a confirmed payment.",
                422,
                {"session_status": row["status"], "booking_status": row["booking_status"]},
            )
        try:
            review = fetchone(
                """
                INSERT INTO edutrust.reviews (session_id, booking_id, parent_id, student_id, teacher_id, rating, comment)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id::text, session_id::text, booking_id::text, parent_id::text, student_id::text, teacher_id::text,
                          rating, comment, status::text, is_verified, created_at
                """,
                [session_id, row["booking_id"], row["parent_id"], row["student_id"], row["teacher_id"], rating_value, comment],
            )
        except IntegrityError:
            # reviews.session_id UNIQUE is the final consistency guard.
            raise ApiError("DUPLICATE_REVIEW", "A review already exists for this session.", 409)
        write_event(
            "REVIEW_CREATED", "review", review["id"],
            actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id,
            metadata={"session_id": session_id, "booking_id": row["booking_id"], "is_verified": True},
        )
        response = {"review": _serialize_row(review)}
        if idempotency_key:
            _idempotency_complete("review_create", parent_user_id, idempotency_key, 201, response, "review", review["id"])
        return response


def get_review_for_session(user_id: str, roles: list[str], session_id: str, request_id: str | None = None) -> dict:
    row = _session_access_row(session_id)
    if not _can_access_session(user_id, roles, row):
        raise ApiError("FORBIDDEN", "You do not have access to this review.", 403)
    review = fetchone(
        """
        SELECT r.id::text, r.session_id::text, r.booking_id::text, r.parent_id::text, r.student_id::text, r.teacher_id::text,
               r.rating, r.comment, r.status::text, r.is_verified, r.created_at,
               tp.public_name AS teacher_public_name, sp.display_name AS student_display_name
        FROM edutrust.reviews r
        JOIN edutrust.teacher_profiles tp ON tp.id=r.teacher_id
        JOIN edutrust.student_profiles sp ON sp.id=r.student_id
        WHERE r.session_id=%s
        """,
        [session_id],
    )
    if not review:
        raise ApiError("REVIEW_NOT_FOUND", "No review exists for this session yet.", 404)
    if "ADMIN" in roles or "OPS" in roles:
        write_event("ADMIN_ACTION", "review", review["id"], actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "READ_REVIEW"})
        write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "review", "entity_id": review["id"], "request_id": request_id})
    return _serialize_row(review)


def list_own_reviews(user_id: str, roles: list[str], request_id: str | None = None) -> list[dict]:
    if "ADMIN" in roles or "OPS" in roles:
        write_event("ADMIN_ACTION", "reviews", None, actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "READ_REVIEW_LIST"})
        write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "reviews", "request_id": request_id})
        return fetchall(
            """
            SELECT r.id::text, r.session_id::text, r.booking_id::text, r.rating, r.comment, r.status::text, r.is_verified, r.created_at,
                   tp.public_name AS teacher_public_name, sp.display_name AS student_display_name
            FROM edutrust.reviews r
            JOIN edutrust.teacher_profiles tp ON tp.id=r.teacher_id
            JOIN edutrust.student_profiles sp ON sp.id=r.student_id
            ORDER BY r.created_at DESC LIMIT 100
            """,
        )
    if "TEACHER" in roles:
        teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [user_id])
        if not teacher:
            return []
        return fetchall(
            """
            SELECT r.id::text, r.session_id::text, r.booking_id::text, r.rating, r.comment, r.status::text, r.is_verified, r.created_at,
                   sp.display_name AS student_display_name
            FROM edutrust.reviews r
            JOIN edutrust.student_profiles sp ON sp.id=r.student_id
            WHERE r.teacher_id=%s
            ORDER BY r.created_at DESC LIMIT 100
            """,
            [teacher["id"]],
        )
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [user_id])
    if not parent:
        return []
    return fetchall(
        """
        SELECT r.id::text, r.session_id::text, r.booking_id::text, r.rating, r.comment, r.status::text, r.is_verified, r.created_at,
               tp.public_name AS teacher_public_name
        FROM edutrust.reviews r
        JOIN edutrust.teacher_profiles tp ON tp.id=r.teacher_id
        WHERE r.parent_id=%s
        ORDER BY r.created_at DESC LIMIT 100
        """,
        [parent["id"]],
    )


def list_teacher_public_reviews(teacher_id: str) -> list[dict]:
    teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher_id])
    if not teacher:
        raise ApiError("RESOURCE_NOT_FOUND", "Teacher not found.", 404)
    # Public read: only visible verified reviews, no student-identifying data.
    return fetchall(
        """
        SELECT id::text, rating, comment, is_verified, created_at
        FROM edutrust.reviews
        WHERE teacher_id=%s AND status='VISIBLE' AND is_verified
        ORDER BY created_at DESC
        LIMIT 100
        """,
        [teacher_id],
    )


def _dispute_participation(user_id: str, booking_id: str | None, session_id: str | None, payment_id: str | None) -> dict:
    """Verify actor participation in every provided target (API Architecture section 19.3)."""
    refs = {"booking_id": None, "session_id": None, "payment_id": None}
    if session_id:
        srow = fetchone(
            """
            SELECT s.id::text, s.booking_id::text, pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
            FROM edutrust.sessions s
            JOIN edutrust.parent_profiles pp ON pp.id=s.parent_id
            JOIN edutrust.teacher_profiles tp ON tp.id=s.teacher_id
            WHERE s.id=%s
            """,
            [session_id],
        )
        if not srow:
            raise ApiError("RESOURCE_NOT_FOUND", "Referenced session not found.", 404)
        if srow["parent_user_id"] != user_id and srow["teacher_user_id"] != user_id:
            raise ApiError("FORBIDDEN", "You are not a participant in the referenced session.", 403)
        refs["session_id"] = session_id
        refs["booking_id"] = srow["booking_id"]
    if booking_id:
        brow = fetchone(
            """
            SELECT b.id::text, pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
            FROM edutrust.bookings b
            JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
            JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
            WHERE b.id=%s
            """,
            [booking_id],
        )
        if not brow:
            raise ApiError("RESOURCE_NOT_FOUND", "Referenced booking not found.", 404)
        if brow["parent_user_id"] != user_id and brow["teacher_user_id"] != user_id:
            raise ApiError("FORBIDDEN", "You are not a participant in the referenced booking.", 403)
        refs["booking_id"] = booking_id
    if payment_id:
        prow = fetchone(
            """
            SELECT p.id::text, p.booking_id::text, pp.user_id::text AS parent_user_id
            FROM edutrust.payments p
            JOIN edutrust.parent_profiles pp ON pp.id=p.parent_id
            WHERE p.id=%s
            """,
            [payment_id],
        )
        if not prow:
            raise ApiError("RESOURCE_NOT_FOUND", "Referenced payment not found.", 404)
        if prow["parent_user_id"] != user_id:
            raise ApiError("FORBIDDEN", "You are not a participant in the referenced payment.", 403)
        refs["booking_id"] = refs["booking_id"] or prow["booking_id"]
    if not any(refs.values()):
        raise ApiError("VALIDATION_ERROR", "At least one of booking_id, session_id, or payment_id is required.", 400)
    return refs


def open_dispute(user_id: str, roles: list[str], data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    if "PARENT" not in roles and "TEACHER" not in roles:
        raise ApiError("FORBIDDEN", "Only parents and teachers can open disputes.", 403)
    category = str(data.get("category") or "").upper()
    if category not in DISPUTE_CATEGORIES:
        raise ApiError("VALIDATION_ERROR", f"category must be one of {sorted(DISPUTE_CATEGORIES)}.", 400)
    description = (data.get("description") or "").strip() or None
    priority = data.get("priority")
    if category == "SAFETY":
        priority_value = 1  # Safety disputes always receive highest priority (State Machines section 11.2)
    else:
        if priority is None:
            priority_value = 3
        else:
            try:
                priority_value = int(priority)
            except (TypeError, ValueError):
                raise ApiError("VALIDATION_ERROR", "priority must be an integer between 1 and 5.", 400)
            if priority_value < 1 or priority_value > 5:
                raise ApiError("VALIDATION_ERROR", "priority must be an integer between 1 and 5.", 400)
    booking_id = str(data.get("booking_id")) if data.get("booking_id") is not None else None
    session_id = str(data.get("session_id")) if data.get("session_id") is not None else None
    payment_id = str(data.get("payment_id")) if data.get("payment_id") is not None else None
    canonical = {"booking_id": booking_id, "session_id": session_id, "payment_id": payment_id, "category": category, "priority": priority_value, "description": description}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = None
        if idempotency_key:
            replay = _idempotency_begin("dispute_open", user_id, idempotency_key, request_hash, "/api/v1/disputes")
        if replay:
            return replay["response_body"]
        refs = _dispute_participation(user_id, booking_id, session_id, payment_id)
        # Lock the derived booking row so concurrent openings for the same
        # interaction serialize here (State Machines section 11.3: lock target rows).
        fetchone("SELECT id::text FROM edutrust.bookings WHERE id=%s FOR UPDATE", [refs["booking_id"]])
        # Service-level duplicate invariant: at most one active dispute per
        # (actor, interaction). Every dispute row created through this service
        # carries the interaction's booking_id, so the interaction is keyed on it.
        duplicate = fetchone(
            "SELECT id::text, status::text FROM edutrust.disputes WHERE opened_by_user_id=%s AND status IN ('OPEN','UNDER_REVIEW') AND booking_id=%s LIMIT 1",
            [user_id, refs["booking_id"]],
        )
        if duplicate:
            raise ApiError("DUPLICATE_DISPUTE", "An open dispute already exists for this interaction.", 409, {"dispute_id": duplicate["id"]})
        dispute = fetchone(
            """
            INSERT INTO edutrust.disputes (booking_id, session_id, payment_id, opened_by_user_id, category, status, priority, description)
            VALUES (%s, %s, %s, %s, %s::edutrust.dispute_category, 'OPEN', %s, %s)
            RETURNING id::text, booking_id::text, session_id::text, payment_id::text, opened_by_user_id::text,
                      category::text, status::text, priority, description, assigned_admin_user_id::text,
                      resolution, resolved_at, created_at, updated_at
            """,
            [refs["booking_id"], session_id, payment_id, user_id, category, priority_value, description],
        )
        write_event(
            "DISPUTE_OPENED", "dispute", dispute["id"],
            actor_user_id=user_id, actor_role="PARENT" if "PARENT" in roles else "TEACHER", request_id=request_id,
            metadata={"category": category, "priority": priority_value, "booking_id": refs["booking_id"], "session_id": session_id, "payment_id": payment_id, "overlay_only": True,
                      # R2 (plan P7 decided): API §19.3 evidence[] stays accept-and-
                      # ignore (no column in the frozen schema), but the count is
                      # recorded in the opening event for audit visibility.
                      "evidence_count": len(data.get("evidence") or [])},
        )
        # R12 extension: OPS/ADMIN triage notified in-app (same tx).
        _notify_ops_admin_all("DISPUTE_OPENED", "dispute", dispute["id"])
        response = {"dispute": _serialize_row(dispute)}
        if idempotency_key:
            _idempotency_complete("dispute_open", user_id, idempotency_key, 201, response, "dispute", dispute["id"])
        return response


def _dispute_access_row(dispute_id: str) -> dict:
    row = fetchone(
        """
        SELECT d.id::text, d.booking_id::text, d.session_id::text, d.payment_id::text, d.opened_by_user_id::text,
               d.category::text, d.status::text, d.priority, d.description, d.assigned_admin_user_id::text,
               d.resolution, d.resolved_at, d.created_at, d.updated_at,
               pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
        FROM edutrust.disputes d
        JOIN edutrust.bookings b ON b.id=d.booking_id
        JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        WHERE d.id=%s
        """,
        [dispute_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Dispute not found.", 404)
    return row


def _can_access_dispute(user_id: str, roles: list[str], row: dict) -> bool:
    if "ADMIN" in roles or "OPS" in roles:
        return True
    if row["opened_by_user_id"] == user_id:
        return True
    # Opposing participants of the referenced interaction may read the dispute.
    return row["parent_user_id"] == user_id or row["teacher_user_id"] == user_id


def get_dispute_for_user(user_id: str, roles: list[str], dispute_id: str, request_id: str | None = None) -> dict:
    row = _dispute_access_row(dispute_id)
    if not _can_access_dispute(user_id, roles, row):
        raise ApiError("FORBIDDEN", "You do not have access to this dispute.", 403)
    if "ADMIN" in roles or "OPS" in roles:
        write_event("ADMIN_ACTION", "dispute", dispute_id, actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "READ_DISPUTE"})
        write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "dispute", "entity_id": dispute_id, "request_id": request_id})
    teacher = fetchone("SELECT public_name FROM edutrust.teacher_profiles WHERE id=(SELECT teacher_id FROM edutrust.bookings WHERE id=%s)", [row["booking_id"]])
    student = fetchone("SELECT display_name FROM edutrust.student_profiles WHERE id=(SELECT student_id FROM edutrust.bookings WHERE id=%s)", [row["booking_id"]])
    row["teacher_public_name"] = teacher["public_name"] if teacher else None
    row["student_display_name"] = student["display_name"] if student else None
    # VS8 (Addendum v1.1 section 8.3): linked_refunds when applicable.
    linked = fetchall(
        "SELECT id::text AS refund_id, status::text, approved_amount::text, currency FROM edutrust.refunds WHERE dispute_id=%s ORDER BY created_at",
        [dispute_id],
    )
    if linked:
        row["linked_refunds"] = _serialize_row_rows(linked)
    return _serialize_row(row)


def list_disputes_for_user(user_id: str, roles: list[str], request_id: str | None = None) -> list[dict]:
    base = """
        SELECT d.id::text, d.booking_id::text, d.session_id::text, d.payment_id::text, d.opened_by_user_id::text,
               d.category::text, d.status::text, d.priority, d.description, d.created_at,
               tp.public_name AS teacher_public_name, sp.display_name AS student_display_name
        FROM edutrust.disputes d
        JOIN edutrust.bookings b ON b.id=d.booking_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        JOIN edutrust.student_profiles sp ON sp.id=b.student_id
    """
    if "ADMIN" in roles or "OPS" in roles:
        write_event("ADMIN_ACTION", "disputes", None, actor_user_id=user_id, actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id, metadata={"action": "READ_DISPUTE_LIST"})
        write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "disputes", "request_id": request_id})
        return fetchall(base + " ORDER BY d.created_at DESC LIMIT 100")
    conds: list[str] = []
    sql_params: list = []
    if "TEACHER" in roles:
        teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [user_id])
        if teacher:
            conds.append("tp.id=%s")
            sql_params.append(teacher["id"])
    if "PARENT" in roles:
        parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id=%s", [user_id])
        if parent:
            conds.append("pp.id=%s")
            sql_params.append(parent["id"])
    conds.append("d.opened_by_user_id=%s")
    sql_params.append(user_id)
    return fetchall(
        base + " JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id WHERE (" + " OR ".join(conds) + ") ORDER BY d.created_at DESC LIMIT 100",
        sql_params,
    )

# ---- Vertical Slice 5 payout lifecycle services (MANUAL_OPS / MOCK execution) ----
#
# Baselines implemented here (no new business rules, no schema/state changes):
# - State Machines v1.0 section 12 (Payout State Machine): PENDING -> ELIGIBLE ->
#   PROCESSING -> PAID/FAILED, allowed/forbidden transitions, ledger behavior,
#   failure/compensation. PAID rows are DB-immutable via v1.4
#   trg_00_payouts_paid_immutable_v1_4 (recovery = separate adjustment/recovery
#   ledger transaction, never mutation).
# - State Machines v1.1 Addendum section 10 (authoritative net-payable
#   calculation: gross - approved/provider-pending/succeeded partial-refund
#   teacher adjustments - other approved deductions; net = 0 -> no item) and
#   section 11 (post-paid correction is adjustment/reversal only).
# - API Architecture section 15 (Payout APIs): GET /teacher/payouts,
#   GET /teacher/payouts/:id, POST /admin/payouts/process (OPS/ADMIN,
#   Idempotency-Key payout-<uuid>, two-transaction boundary), GET /admin/payouts.
# - U1 (approved): DEV execution is MANUAL_OPS/MOCK only - no real payout
#   provider, no money movement, no provider-specific behavior.
# - U2 (approved): PENDING batches are created through the authorized Admin/Ops
#   workflow; no scheduled jobs or automation.

PAYOUT_MOCK_PROVIDER_REFERENCE_PREFIX = "mock_payout_"


def _payout_session_row_for_update(session_id: str) -> dict:
    row = fetchone(
        """
        SELECT s.id::text AS session_id, s.booking_id::text, s.status::text, s.teacher_id::text,
               b.status::text AS booking_status, b.platform_commission_bps
        FROM edutrust.sessions s
        JOIN edutrust.bookings b ON b.id=s.booking_id
        WHERE s.id=%s FOR UPDATE
        """,
        [session_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Session not found.", 404, {"session_id": session_id})
    return row


def _payout_ineligibility_reasons(row: dict) -> tuple[list[dict], Decimal | None]:
    """Service-level eligibility per SM v1.0 section 12.2 + Addendum section 10.5.
    The DB trigger validate_payout_item_eligibility remains the final guard."""
    reasons: list[dict] = []
    sid = row["session_id"]
    if row["status"] != "COMPLETED":
        reasons.append({"session_id": sid, "reason": "SESSION_NOT_COMPLETED"})
    report = fetchone("SELECT 1 AS one FROM edutrust.session_reports WHERE session_id=%s", [sid])
    if not report:
        reasons.append({"session_id": sid, "reason": "NO_SESSION_REPORT"})
    payment = fetchone(
        "SELECT amount FROM edutrust.payments WHERE booking_id=%s AND status='CONFIRMED' ORDER BY created_at DESC LIMIT 1",
        [row["booking_id"]],
    )
    if not payment:
        reasons.append({"session_id": sid, "reason": "NO_CONFIRMED_PAYMENT"})
    dispute = fetchone(
        "SELECT 1 AS one FROM edutrust.disputes WHERE status IN ('OPEN','UNDER_REVIEW') AND (session_id=%s OR booking_id=%s) LIMIT 1",
        [sid, row["booking_id"]],
    )
    if dispute:
        reasons.append({"session_id": sid, "reason": "OPEN_DISPUTE"})
    # Strict reading of "no full refund exists" (Addendum 10.5): any FULL refund
    # row for the booking blocks the session (documented plan decision).
    full_refund = fetchone(
        "SELECT 1 AS one FROM edutrust.refunds WHERE booking_id=%s AND refund_type='FULL' LIMIT 1",
        [row["booking_id"]],
    )
    if full_refund:
        reasons.append({"session_id": sid, "reason": "FULL_REFUND_EXISTS"})
    return reasons, payment


def _calculate_session_net(row: dict, payment_amount: Decimal) -> Decimal:
    """Addendum section 10.1: gross - refund exposure - other approved deductions."""
    amount = Decimal(str(payment_amount))
    commission = (amount * Decimal(str(row["platform_commission_bps"])) / Decimal("10000")).quantize(Decimal("0.01"))
    gross = amount - commission
    exposure = fetchone(
        """
        SELECT COALESCE(SUM(teacher_adjustment_amount), 0) AS s
        FROM edutrust.refunds
        WHERE booking_id=%s AND refund_type='PARTIAL' AND status IN ('APPROVED','PROVIDER_PENDING','SUCCEEDED')
        """,
        [row["booking_id"]],
    )
    net = gross - Decimal(str(exposure["s"]))
    return net.quantize(Decimal("0.01"))


def create_and_process_payout(user_id: str, roles: list[str], data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    if "OPS" not in roles and "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "Only OPS/ADMIN can process payouts.", 403)
    teacher_id = str(data.get("teacher_id")) if data.get("teacher_id") is not None else None
    session_ids = data.get("session_ids") or []
    force_mock_failure = bool(data.get("force_mock_failure"))
    if not teacher_id or not isinstance(session_ids, list) or not session_ids:
        raise ApiError("VALIDATION_ERROR", "teacher_id and a non-empty session_ids list are required.", 400)
    if len(session_ids) != len(set(session_ids)):
        raise ApiError("VALIDATION_ERROR", "session_ids must be unique.", 400)
    session_ids = sorted(str(s) for s in session_ids)  # deterministic lock order
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    canonical = {"teacher_id": teacher_id, "session_ids": session_ids, "force_mock_failure": force_mock_failure}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()

    # TX1 — creation + eligibility (API Architecture 15.3 first transaction boundary).
    with tx():
        replay = _idempotency_begin("payout_process", user_id, idempotency_key, request_hash, "/api/v1/admin/payouts/process")
        if replay:
            return replay["response_body"]
        teacher = fetchone("SELECT id::text, public_name FROM edutrust.teacher_profiles WHERE id=%s FOR UPDATE", [teacher_id])
        if not teacher:
            raise ApiError("RESOURCE_NOT_FOUND", "Teacher not found.", 404)
        nets: list[tuple[str, Decimal]] = []
        ineligible: list[dict] = []
        for sid in session_ids:
            row = _payout_session_row_for_update(sid)
            if row["teacher_id"] != teacher_id:
                raise ApiError("PAYOUT_SESSION_NOT_OWNED", "Session does not belong to this teacher.", 422, {"session_id": sid})
            reasons, payment = _payout_ineligibility_reasons(row)
            if reasons:
                ineligible.extend(reasons)
                continue
            net = _calculate_session_net(row, payment["amount"])
            if net <= 0:
                ineligible.append({"session_id": sid, "reason": "NET_PAYABLE_ZERO"})
                continue
            existing_item = fetchone("SELECT 1 AS one FROM edutrust.payout_items WHERE session_id=%s", [sid])
            if existing_item:
                raise ApiError("PAYOUT_SESSION_ALREADY_PAYOUT", "Session already included in a payout item.", 409, {"session_id": sid})
            nets.append((sid, net))
        if ineligible:
            raise ApiError("PAYOUT_INELIGIBLE", "One or more sessions are not payout-eligible.", 422, {"details": ineligible})
        total = sum(net for _, net in nets)
        payout = fetchone(
            """
            INSERT INTO edutrust.payouts (teacher_id, amount, currency, status)
            VALUES (%s, %s, 'DZD', 'PENDING')
            RETURNING id::text, teacher_id::text, amount::text, currency, status::text, eligible_at, paid_at, provider_reference, created_at
            """,
            [teacher_id, total],
        )
        for sid, net in nets:
            execute(
                "INSERT INTO edutrust.payout_items (payout_id, teacher_id, session_id, amount, currency) VALUES (%s, %s, %s, %s, 'DZD')",
                [payout["id"], teacher_id, sid, net],
            )
        # PENDING -> ELIGIBLE (SM 12.3: authority PayoutService/OPS admin process).
        execute("UPDATE edutrust.payouts SET status='ELIGIBLE', eligible_at=now(), updated_at=now() WHERE id=%s", [payout["id"]])
        ledger_tx = fetchone(
            """
            INSERT INTO edutrust.ledger_transactions (transaction_type, status, payout_id, reference)
            VALUES ('TEACHER_PAYOUT', 'DRAFT', %s, %s)
            RETURNING id::text
            """,
            [payout["id"], f"payout:{payout['id']}"],
        )
        execute(
            """
            INSERT INTO edutrust.ledger_entries (ledger_transaction_id, account_type, direction, amount, memo)
            VALUES (%s, 'TEACHER_PAYABLE', 'DEBIT', %s, %s),
                   (%s, 'TEACHER_CASH', 'CREDIT', %s, %s)
            """,
            [ledger_tx["id"], total, f"payout {payout['id']}", ledger_tx["id"], total, f"payout {payout['id']}"],
        )
        write_event(
            "PAYOUT_ELIGIBLE", "payout", payout["id"],
            actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
            metadata={"session_ids": session_ids, "item_count": len(nets), "total": str(total), "dev_mock": True},
        )
        # ELIGIBLE -> PROCESSING (SM 12.3: OPS/Admin).
        execute("UPDATE edutrust.payouts SET status='PROCESSING', updated_at=now() WHERE id=%s", [payout["id"]])

    # MOCK EXECUTION — outside the DB transaction, per API Architecture 15.3.
    # U1: MANUAL_OPS/MOCK only. Deterministic DEV result; no provider call,
    # no credentials, no money movement, no provider-specific behavior.
    result = "FAILED" if force_mock_failure else "PAID"

    # TX2 — outcome (API Architecture 15.3 second transaction boundary).
    with tx():
        fetchone("SELECT id::text FROM edutrust.payouts WHERE id=%s FOR UPDATE", [payout["id"]])
        if result == "PAID":
            provider_reference = f"{PAYOUT_MOCK_PROVIDER_REFERENCE_PREFIX}{payout['id']}"
            execute(
                "UPDATE edutrust.payouts SET status='PAID', paid_at=now(), provider_reference=%s, updated_at=now() WHERE id=%s",
                [provider_reference, payout["id"]],
            )
            # Final TEACHER_PAYOUT ledger is posted only on success (SM 12.5.3).
            execute("UPDATE edutrust.ledger_transactions SET status='POSTED' WHERE id=%s", [ledger_tx["id"]])
            write_event(
                "PAYOUT_PROCESSED", "payout", payout["id"],
                actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                metadata={"provider_reference": provider_reference, "dev_mock": True},
            )
        else:
            execute("UPDATE edutrust.payouts SET status='FAILED', updated_at=now() WHERE id=%s", [payout["id"]])
            # DRAFT ledger was never posted -> no funds moved -> VOID, no reversal needed (SM 12.6).
            execute("UPDATE edutrust.ledger_transactions SET status='VOIDED' WHERE id=%s", [ledger_tx["id"]])
            write_event(
                "ADMIN_ACTION", "payout", payout["id"],
                actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                metadata={"action": "PAYOUT_PROCESS_FAILED", "dev_mock": True, "reason": "mock_failure_forced"},
            )
            # R12 (UX Patch 16): teacher + OPS/Admin notified in-app (same tx).
            _notify_payout_failed(payout["id"])
        response = {
            "payout": _serialize_row(payout),
            "items": _serialize_row_rows(
                fetchall(
                    "SELECT session_id::text, amount::text, currency FROM edutrust.payout_items WHERE payout_id=%s ORDER BY created_at, id",
                    [payout["id"]],
                )
            ),
            "ledger": {"transaction_id": ledger_tx["id"], "status": "POSTED" if result == "PAID" else "VOIDED"},
            "result": result,
        }
        # Refresh payout row for the response (final status/dates).
        response["payout"] = _serialize_row(
            fetchone(
                "SELECT id::text, teacher_id::text, amount::text, currency, status::text, eligible_at, paid_at, provider_reference, created_at FROM edutrust.payouts WHERE id=%s",
                [payout["id"]],
            )
        )
        _idempotency_complete("payout_process", user_id, idempotency_key, 201, response, "payout", payout["id"])
    return response


def _serialize_row_rows(rows: list[dict]) -> list[dict]:
    return [_serialize_row(r) for r in rows]


def public_taxonomy() -> dict:
    """GET /taxonomy (public). Frontend-flow support: teachers/search
    filters and the teacher subject form take subject_id /
    academic_level_id UUIDs, but no route previously listed the taxonomy
    (Frontend Flow Audit F1). Read-only, unauthenticated, no events."""
    return {
        "subjects": fetchall(
            "SELECT id::text, code, COALESCE(name_en, name_fr, name_ar) AS name FROM edutrust.subjects "
            "WHERE is_active ORDER BY code"
        ),
        "academic_levels": fetchall(
            "SELECT id::text, code, COALESCE(name_fr, name_ar) AS name FROM edutrust.academic_levels "
            "WHERE is_active ORDER BY sort_order, code"
        ),
    }


def _teacher_profile_id(user_id: str) -> str:
    teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [user_id])
    if not teacher:
        raise ApiError("FORBIDDEN", "Teacher profile is required.", 403)
    return teacher["id"]


def get_payout_for_teacher(user_id: str, payout_id: str) -> dict:
    teacher_id = _teacher_profile_id(user_id)
    row = fetchone(
        """
        SELECT p.id::text, p.teacher_id::text, p.amount::text, p.currency, p.status::text,
               p.eligible_at, p.paid_at, p.created_at,
               (SELECT count(*)::int FROM edutrust.payout_items pi WHERE pi.payout_id=p.id) AS item_count
        FROM edutrust.payouts p
        WHERE p.id=%s AND p.teacher_id=%s
        """,
        [payout_id, teacher_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Payout not found.", 404)
    row["items"] = fetchall(
        "SELECT id::text, session_id::text, amount::text, currency, created_at FROM edutrust.payout_items WHERE payout_id=%s ORDER BY created_at, id",
        [payout_id],
    )
    # provider_reference intentionally omitted from teacher views (internal mock identity).
    return _serialize_row(row)


def list_payouts_for_teacher(user_id: str) -> list[dict]:
    teacher_id = _teacher_profile_id(user_id)
    return fetchall(
        """
        SELECT p.id::text, p.teacher_id::text, p.amount::text, p.currency, p.status::text,
               p.eligible_at, p.paid_at, p.created_at,
               (SELECT count(*)::int FROM edutrust.payout_items pi WHERE pi.payout_id=p.id) AS item_count
        FROM edutrust.payouts p
        WHERE p.teacher_id=%s
        ORDER BY p.created_at DESC LIMIT 100
        """,
        [teacher_id],
    )


def list_admin_payouts(user_id: str, roles: list[str], request_id: str | None = None) -> list[dict]:
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "payouts", None, actor_user_id=user_id, actor_role=actor_role, request_id=request_id, metadata={"action": "READ_PAYOUT_LIST"})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "payouts", "request_id": request_id})
    return fetchall(
        """
        SELECT p.id::text, p.teacher_id::text, p.amount::text, p.currency, p.status::text,
               p.eligible_at, p.paid_at, p.provider_reference, p.created_at,
               tp.public_name AS teacher_public_name,
               (SELECT count(*)::int FROM edutrust.payout_items pi WHERE pi.payout_id=p.id) AS item_count
        FROM edutrust.payouts p
        JOIN edutrust.teacher_profiles tp ON tp.id=p.teacher_id
        ORDER BY p.created_at DESC LIMIT 100
        """,
    )

# ---- Vertical Slice 6 review moderation services ----
#
# Baselines implemented here (no new business rules, no schema/state changes):
# - State Machines v1.0 section 10.3: manual OPS/Admin moderation transitions
#   VISIBLE->FLAGGED (FLAG), FLAGGED->HIDDEN (HIDE), FLAGGED|HIDDEN->VISIBLE
#   (RESTORE), any-of-VISIBLE/FLAGGED/HIDDEN->REMOVED (REMOVE, Admin only);
#   "Lock review"; event ADMIN_ACTION; review record preserved.
# - State Machines v1.0 section 10.4: no physical deletion — status-based only.
# - API Architecture 18.1/18.4/21.4: POST /admin/reviews/:id/moderate (OPS/ADMIN,
#   "Moderation must be audited"), GET /admin/reviews (SUPPORT/OPS/ADMIN);
#   verified rating not silently deleted.
# - VS4 verified-review model preserved: is_verified stays server-derived
#   (DB CHECK is_verified = TRUE); moderation updates status only.
# - System/automatic flagging is OUT OF SCOPE (no approved detection spec).

MODERATION_TRANSITIONS = {
    "FLAG": {"from": {"VISIBLE"}, "to": "FLAGGED", "admin_only": False},
    "HIDE": {"from": {"FLAGGED"}, "to": "HIDDEN", "admin_only": False},
    "RESTORE": {"from": {"FLAGGED", "HIDDEN"}, "to": "VISIBLE", "admin_only": False},
    "REMOVE": {"from": {"VISIBLE", "FLAGGED", "HIDDEN"}, "to": "REMOVED", "admin_only": True},
}


def _moderation_review_row(review_id: str) -> dict:
    return fetchone(
        """
        SELECT r.id::text, r.session_id::text, r.booking_id::text, r.teacher_id::text, r.rating, r.comment,
               r.status::text, r.is_verified, r.created_at,
               tp.public_name AS teacher_public_name, sp.display_name AS student_display_name
        FROM edutrust.reviews r
        JOIN edutrust.teacher_profiles tp ON tp.id=r.teacher_id
        JOIN edutrust.student_profiles sp ON sp.id=r.student_id
        WHERE r.id=%s FOR UPDATE
        """,
        [review_id],
    )


def moderate_review(user_id: str, roles: list[str], review_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    action = str(data.get("action") or "").upper()
    reason = (data.get("reason") or "").strip()
    if action not in MODERATION_TRANSITIONS:
        raise ApiError("VALIDATION_ERROR", "action must be one of FLAG, HIDE, RESTORE, REMOVE.", 400)
    if not reason:
        raise ApiError("VALIDATION_ERROR", "reason is required.", 400)
    transition = MODERATION_TRANSITIONS[action]
    if transition["admin_only"] and "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "REMOVE requires ADMIN authority.", 403)
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    canonical = {"review_id": str(review_id), "action": action, "reason": reason}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("review_moderate", user_id, idempotency_key, request_hash, f"/api/v1/admin/reviews/{review_id}/moderate")
        if replay:
            return replay["response_body"]
        review = _moderation_review_row(review_id)
        if not review:
            raise ApiError("RESOURCE_NOT_FOUND", "Review not found.", 404)
        if review["status"] not in transition["from"]:
            raise ApiError(
                "INVALID_STATE_TRANSITION",
                f"Action {action} is not allowed from status {review['status']}.",
                422,
                {"current_status": review["status"]},
            )
        # Status-only update: rating/comment/is_verified/session linkage untouched.
        execute(
            "UPDATE edutrust.reviews SET status=%s::edutrust.review_status, updated_at=now() WHERE id=%s",
            [transition["to"], review_id],
        )
        write_event(
            "ADMIN_ACTION", "review", review_id,
            actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
            metadata={"action": f"MODERATE_{action}", "reason": reason, "from_status": review["status"], "to_status": transition["to"]},
        )
        response = {"review": _serialize_row(_moderation_review_row(review_id))}
        _idempotency_complete("review_moderate", user_id, idempotency_key, 200, response, "review", review_id)
    return response


def list_admin_reviews(user_id: str, roles: list[str], request_id: str | None = None) -> list[dict]:
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else "SUPPORT")
    write_event("ADMIN_ACTION", "reviews", None, actor_user_id=user_id, actor_role=actor_role, request_id=request_id, metadata={"action": "READ_REVIEW_LIST"})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "reviews", "request_id": request_id})
    return fetchall(
        """
        SELECT r.id::text, r.session_id::text, r.booking_id::text, r.teacher_id::text, r.rating, r.comment,
               r.status::text, r.is_verified, r.created_at,
               tp.public_name AS teacher_public_name, sp.display_name AS student_display_name
        FROM edutrust.reviews r
        JOIN edutrust.teacher_profiles tp ON tp.id=r.teacher_id
        JOIN edutrust.student_profiles sp ON sp.id=r.student_id
        ORDER BY r.created_at DESC LIMIT 100
        """,
    )

# ---- Vertical Slice 7 teacher verification services ----
#
# Baselines implemented here (no new business rules, no schema changes):
# - PRD 9.2 (P0/P1): levels 0-2 (Level 3 future — out of scope); submit, admin
#   review, status on profile, events logged; acceptance criteria: auditable
#   approval/rejection, parents distinguish verified vs unverified, document
#   access restricted.
# - API Architecture 8.4: submission contract (type + documents + metadata;
#   "API stores metadata and storage key only"; "Teacher cannot self-approve
#   verification"); 8.1 (verification_status/listing_status not freely
#   editable); 8.5 (per-type verified booleans); 21.1 admin endpoints.
# - Security/Privacy Plan 6: document access only through audited admin/OPS
#   flow; metadata-only in DEV (approved decision V6).
# - Approved plan decisions: V1 profile mapping, V2 no-demotion, V3
#   EXPERIENCE/BACKGROUND_CHECK rows without profile mapping, V4 additive
#   trust-profile booleans, V5 mandatory Idempotency-Key, V6 metadata-only
#   audited document access.
# - Out of scope (no approved mechanic): EXPIRED, SUSPENDED, real document
#   storage/upload, KYC/provider/AI/automatic verification, search filtering.

VERIFICATION_TYPES = {"IDENTITY", "QUALIFICATION", "EXPERIENCE", "BACKGROUND_CHECK"}
# V1/V2 profile-level mapping. Only IDENTITY/QUALIFICATION approvals carry an
# approved profile level; EXPERIENCE/BACKGROUND_CHECK rows never change the
# profile status (V3 — no approved level exists for them). SUSPENDED is never
# touched by this slice (owned by the user-suspension workstream).
_APPROVED_PROFILE_LEVELS = {"IDENTITY_VERIFIED", "QUALIFICATION_REVIEWED"}
_LEVEL_RANK = {
    "UNVERIFIED": 0,
    "REJECTED": 0,
    "SUBMITTED": 0,
    "IDENTITY_VERIFIED": 1,
    "QUALIFICATION_REVIEWED": 2,
    "SUSPENDED": 9,
}


def _verification_approved_levels(teacher_profile_id: str) -> set:
    """Types currently at APPROVED for the teacher (per-type results)."""
    rows = fetchall(
        "SELECT verification_type::text FROM edutrust.teacher_verifications WHERE teacher_id=%s AND status='APPROVED'",
        [teacher_profile_id],
    )
    return {r["verification_type"] for r in rows}


def _highest_profile_level(approved_types: set) -> str | None:
    if "QUALIFICATION" in approved_types:
        return "QUALIFICATION_REVIEWED"
    if "IDENTITY" in approved_types:
        return "IDENTITY_VERIFIED"
    return None


def _apply_profile_status_after_change(teacher_profile_id: str, changed_type: str, decision: str | None):
    """Approved profile-status mapping (V1) with the no-demotion rule (V2).

    - submission: UNVERIFIED/REJECTED -> SUBMITTED; never demotes SUBMITTED or
      an approved level.
    - APPROVED: profile rises to the highest approved level; an already
      approved level is never demoted by approving a lower type.
    - REJECTED: profile -> REJECTED only when no approved level remains (V1);
      an approved level is never demoted by rejecting a lower type (V2).
    """
    current = fetchone("SELECT verification_status::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher_profile_id])
    current_status = current["verification_status"]
    if current_status == "SUSPENDED":
        return

    def set_status(status: str):
        execute(
            "UPDATE edutrust.teacher_profiles SET verification_status=%s::edutrust.teacher_verification_status, updated_at=now() WHERE id=%s",
            [status, teacher_profile_id],
        )

    if decision is None:  # submission (any type)
        if current_status in ("UNVERIFIED", "REJECTED"):
            set_status("SUBMITTED")
        return

    approved = _verification_approved_levels(teacher_profile_id)
    if decision == "APPROVED":
        approved.add(changed_type)
    # (REJECTED rows were SUBMITTED, so the approved set is unchanged.)
    target = _highest_profile_level(approved)
    if decision == "APPROVED":
        if target is None:  # EXPERIENCE/BACKGROUND_CHECK: no profile level (V3)
            return
        if current_status in _APPROVED_PROFILE_LEVELS and _LEVEL_RANK[current_status] > _LEVEL_RANK[target]:
            return  # V2: never demote an approved higher level
        set_status(target)
    else:  # REJECTED
        if target is not None:
            return  # an approved level remains; profile already reflects it (V2)
        if current_status in _APPROVED_PROFILE_LEVELS:
            return  # defensive: never demote an approved level
        set_status("REJECTED")


# ---------------------------------------------------------------------------
# Verification documents — real upload/storage (readiness §3.4)
# ---------------------------------------------------------------------------
DOCUMENT_TYPES = {
    "NATIONAL_ID", "PASSPORT", "DEGREE_CERTIFICATE", "TEACHING_LICENSE",
    "EXPERIENCE_LETTER", "BACKGROUND_CHECK", "SELFIE",
}


def upload_verification_document(teacher_user_id: str, document_type: str,
                                 content: bytes, declared_mime: str | None = None,
                                 request_id: str | None = None) -> dict:
    """PUT the bytes first; the verification submission then links them by token.

    Two-phase on purpose: a teacher filling a form may upload three documents and
    abandon it, and a verification row that references files which were never
    stored is exactly the defect this closes. Uploads are unlinked
    (`verification_id IS NULL`) until a submission claims them, and the cleanup
    job sweeps the abandoned ones.
    """
    from . import document_storage

    dtype = str(document_type or "").strip().upper()
    if not dtype:
        raise ApiError("VALIDATION_ERROR", "document_type is required.", 400)
    if dtype not in DOCUMENT_TYPES:
        raise ApiError("VALIDATION_ERROR",
                       f"document_type must be one of {sorted(DOCUMENT_TYPES)}.", 400,
                       {"field": "document_type"})
    teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [teacher_user_id])
    if not teacher:
        raise ApiError("FORBIDDEN", "Teacher profile is required.", 403)

    sniffed = document_storage.sniff_mime(content)
    if declared_mime and sniffed and declared_mime.split(";")[0].strip().lower() != sniffed:
        # the client's Content-Type is a claim; the magic number is evidence
        raise ApiError("VALIDATION_ERROR",
                       "The declared content type does not match the file's actual content.",
                       400, {"declared": declared_mime, "detected": sniffed})

    storage_key, sha256_hash, size = document_storage.store_upload(content)
    token = generate_token()
    row = fetchone(
        """
        INSERT INTO edutrust.verification_documents
          (verification_id, teacher_id, uploaded_by_user_id, document_type, storage_key,
           sha256_hash, file_mime_type, file_size_bytes, encrypted, status, upload_token_hash)
        VALUES (NULL, %s, %s, %s, %s, %s, %s, %s, true, 'UPLOADED', %s)
        RETURNING id::text, document_type, file_mime_type, file_size_bytes, created_at
        """,
        [teacher["id"], teacher_user_id, dtype, storage_key, sha256_hash,
         sniffed, size, hash_token(token)],
    )
    write_event("TEACHER_VERIFICATION_SUBMITTED", "verification_document", row["id"],
                actor_user_id=teacher_user_id, actor_role="TEACHER", request_id=request_id,
                metadata={"action": "DOCUMENT_UPLOADED", "document_type": dtype,
                          "size_bytes": size, "mime": sniffed})
    return {
        "document_id": row["id"],
        "document_type": row["document_type"],
        "upload_token": token,          # returned exactly once
        "file_mime_type": row["file_mime_type"],
        "file_size_bytes": row["file_size_bytes"],
        "sha256_hash": sha256_hash,
        "created_at": row["created_at"],
    }


def _claim_uploaded_documents(teacher_id: str, teacher_user_id: str, verification_id: str,
                              doc_rows: list[tuple[str, str]]) -> None:
    """Link uploaded-but-unclaimed documents to a verification, by token.

    Fails closed: an unknown, already-claimed, expired or wrong-teacher token is
    a 400, never a silently-created metadata-only row.
    """
    from . import document_storage

    for dtype, token in doc_rows:
        token_hash = hash_token(token)
        pending = fetchone(
            """
            SELECT id::text, teacher_id::text, document_type, storage_key, created_at
            FROM edutrust.verification_documents
            WHERE upload_token_hash = %s AND verification_id IS NULL AND deleted_at IS NULL
            FOR UPDATE
            """,
            [token_hash],
        )
        if not pending:
            raise ApiError(
                "VALIDATION_ERROR",
                "An upload token is unknown, already used, or its document was deleted. "
                "Upload the document again.",
                400,
                {"field": "documents", "document_type": dtype},
            )
        if pending["teacher_id"] != teacher_id:
            raise ApiError("FORBIDDEN",
                           "An uploaded document belongs to a different teacher.", 403)
        # token hygiene: consume it so it can never be replayed onto a second
        # verification (two verifications pointing at one file would make the
        # audit trail ambiguous about what was approved)
        execute(
            """
            UPDATE edutrust.verification_documents
            SET verification_id = %s, uploaded_by_user_id = %s, upload_token_hash = NULL,
                document_type = %s,
                file_size_bytes = COALESCE(file_size_bytes, NULL)
            WHERE id = %s
            """,
            [verification_id, teacher_user_id, dtype, pending["id"]],
        )


def account_verification_documents_for_admin(user_id: str, roles: list[str], teacher_id: str,
                                             request_id: str | None = None) -> dict:
    """Admin view of a teacher's documents, each with a fresh signed URL.

    This is the fix for the actual defect: the operator who is about to approve
    an ID can open it. Access is audited at this point (they asked for the
    handle) and again on every read of the content endpoint.
    """
    from . import document_storage

    rows = fetchall(
        """
        SELECT d.id::text, d.verification_id::text, d.document_type, d.file_mime_type,
               d.file_size_bytes, d.sha256_hash, d.status::text, d.created_at,
               d.access_count, d.last_accessed_at,
               v.verification_type::text, v.status::text AS verification_status
        FROM edutrust.verification_documents d
        LEFT JOIN edutrust.teacher_verifications v ON v.id = d.verification_id
        WHERE d.teacher_id = %s AND d.deleted_at IS NULL
        ORDER BY d.created_at DESC
        """,
        [teacher_id],
    )
    for row in rows:
        row["signed_url"] = document_storage.sign_document_url(row["id"], teacher_id)
    write_event("ADMIN_ACTION", "verification_documents", None, actor_user_id=user_id,
                actor_role="ADMIN" if "ADMIN" in roles else "OPS", request_id=request_id,
                metadata={"action": "READ_VERIFICATION_DOCUMENTS", "teacher_id": teacher_id,
                          "count": len(rows)})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "verification_documents",
                                   "teacher_id": teacher_id, "request_id": request_id})
    return {"documents": rows}


def open_document_content(user_id: str | None, roles: list[str], document_id: str,
                          expires_at: str | None, sig: str | None,
                          request_id: str | None = None) -> dict:
    """Validate the signed URL, authorise, decrypt, and audit. Returns bytes+meta.

    Two ways in, and only two:

    * **A valid signed URL** — self-sufficient, because the whole point is that an
      operator can paste it into a new tab where no bearer token travels. The
      signature is bound to (document id, teacher id, purpose, expiry), so it
      cannot be re-pointed at another document, and it expires in
      DOCUMENT_URL_TTL_SECONDS (5 min default).
    * **An authenticated owner** — the teacher who uploaded it, opening their own
      document, needs no signature.

    Everyone else is refused. A guessed document id gets nothing: without a
    signature the caller would have to already be the owning teacher.
    """
    from . import document_storage

    doc = document_storage.document_row(document_id)
    if doc is None or doc["deleted_at"] is not None:
        raise ApiError("RESOURCE_NOT_FOUND", "Document not found.", 404)
    if doc["verification_id"] is None:
        raise ApiError("RESOURCE_NOT_FOUND", "Document is not part of a verification.", 404)

    teacher_user_id = document_storage.teacher_user_id_for_document(doc["teacher_id"])
    is_teacher_owner = user_id is not None and teacher_user_id == user_id
    signed_ok = False
    if sig:
        document_storage.verify_signed_url(document_id, doc["teacher_id"], "download",
                                           expires_at, sig)
        signed_ok = True

    if not (signed_ok or is_teacher_owner):
        # authenticated but not entitled, or anonymous with no signature
        raise ApiError(
            "FORBIDDEN" if user_id else "AUTH_REQUIRED",
            "You do not have permission to open this document." if user_id
            else "This document needs a signed link. Open it from the admin console.",
            403 if user_id else 401,
        )

    content = document_storage.read_document(doc["storage_key"], doc["sha256_hash"])
    execute(
        """
        UPDATE edutrust.verification_documents
        SET access_count = access_count + 1, last_accessed_at = now()
        WHERE id = %s
        """,
        [document_id],
    )
    # DOCUMENT_ACCESS is the security event the schema defined for exactly this
    # and nothing had ever written one.
    # DOCUMENT_ACCESS is the security event the schema defined for exactly this
    # and nothing had ever written one. A signed-URL read by an anonymous caller
    # (no bearer token) is still fully recorded — the operator who minted the URL
    # is identified in the ADMIN_ACTION row from the listing endpoint.
    accessor_role = ("TEACHER" if is_teacher_owner else
                     ("ADMIN" if "ADMIN" in roles else
                      ("OPS" if "OPS" in roles else
                       ("SUPPORT" if "SUPPORT" in roles else "SIGNED_URL"))))
    write_security_event(
        "DOCUMENT_ACCESS", user_id=user_id, severity=2,
        metadata={"document_id": document_id, "teacher_id": doc["teacher_id"],
                  "verification_id": doc["verification_id"],
                  "accessor_role": accessor_role,
                  "signed": signed_ok, "request_id": request_id},
    )
    return {"content": content, "mime_type": doc["file_mime_type"],
            "filename": (doc["storage_key"].rsplit("/", 1)[-1]), "document": doc}


def purge_stale_document_uploads(older_than_hours: int = 48) -> dict:
    """Sweep unclaimed uploads (a form filled in and abandoned). Used by cleanup."""
    from . import document_storage

    rows = fetchall(
        """
        SELECT id::text, storage_key FROM edutrust.verification_documents
        WHERE verification_id IS NULL AND upload_token_hash IS NOT NULL
          AND created_at < now() - make_interval(hours => %s)
        """,
        [older_than_hours],
    )
    for row in rows:
        document_storage.delete_document_file(row["storage_key"])
    if rows:
        execute(
            """
            DELETE FROM edutrust.verification_documents
            WHERE verification_id IS NULL AND upload_token_hash IS NOT NULL
              AND created_at < now() - make_interval(hours => %s)
            """,
            [older_than_hours],
        )
    return {"purged_document_uploads": len(rows)}


def submit_verification(teacher_user_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    vtype = str(data.get("verification_type") or "").upper()
    if vtype not in VERIFICATION_TYPES:
        raise ApiError("VALIDATION_ERROR", f"verification_type must be one of {sorted(VERIFICATION_TYPES)}.", 400)
    documents = data.get("documents")
    doc_rows = []
    if documents is not None:
        if not isinstance(documents, list):
            raise ApiError("VALIDATION_ERROR", "documents must be a list.", 400)
        for d in documents:
            if not isinstance(d, dict):
                raise ApiError("VALIDATION_ERROR", "each document must be an object.", 400)
            dtype = str(d.get("document_type") or "").strip()
            token = str(d.get("upload_token") or "").strip()
            if not dtype or not token:
                raise ApiError("VALIDATION_ERROR", "document_type and upload_token are required for each document.", 400)
            doc_rows.append((dtype, token))
    metadata = data.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        raise ApiError("VALIDATION_ERROR", "metadata must be an object.", 400)
    teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [teacher_user_id])
    if not teacher:
        raise ApiError("FORBIDDEN", "Teacher profile is required.", 403)
    canonical = {"verification_type": vtype,
                 "documents": [{"document_type": d[0], "upload_token": d[1]} for d in doc_rows],
                 "metadata": metadata}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True, default=str).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("verification_submit", teacher_user_id, idempotency_key, request_hash, "/api/v1/teachers/verifications")
        if replay:
            return replay["response_body"]
        verification = fetchone(
            """
            INSERT INTO edutrust.teacher_verifications (teacher_id, verification_type, status, metadata)
            VALUES (%s, %s::edutrust.verification_type, 'SUBMITTED', %s::jsonb)
            RETURNING id::text, teacher_id::text, verification_type::text, status::text, submitted_at,
                      reviewed_by_user_id::text, reviewed_at, reviewer_note, rejection_reason, metadata
            """,
            [teacher["id"], vtype, json.dumps(metadata or {}, default=str)],
        )
        # Readiness §3.4: link the files that were really uploaded. No synthetic
        # keys — an unclaimed/unknown token is a 400, so a verification can never
        # reference a document that does not exist.
        if doc_rows:
            _claim_uploaded_documents(teacher["id"], teacher_user_id, verification["id"], doc_rows)
        _apply_profile_status_after_change(teacher["id"], vtype, None)
        write_event(
            "TEACHER_VERIFICATION_SUBMITTED", "teacher_verification", verification["id"],
            actor_user_id=teacher_user_id, actor_role="TEACHER", request_id=request_id,
            metadata={"verification_type": vtype, "document_count": len(doc_rows)},
        )
        verification["documents"] = _serialize_row_rows(verification_documents(verification["id"]))
        response = {"verification": _serialize_row(_decode_metadata(verification)),
                    "profile_verification_status": fetchone("SELECT verification_status::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher["id"]])["verification_status"]}
        _idempotency_complete("verification_submit", teacher_user_id, idempotency_key, 201, response, "teacher_verification", verification["id"])
    return response


def verification_documents(verification_id: str, *, with_urls_for_user: str | None = None) -> list[dict]:
    """Documents attached to a verification.

    `storage_key` is deliberately NOT exposed: clients address a document by its
    id + a signed URL, so the storage layout stays private. When
    `with_urls_for_user` is given, each row carries a fresh signed URL the caller
    can open (the teacher viewing their own submission).
    """
    from . import document_storage

    rows = fetchall(
        """
        SELECT id::text, verification_id::text, teacher_id::text, document_type, sha256_hash,
               file_mime_type, file_size_bytes, encrypted, status::text, created_at,
               access_count, verified_at
        FROM edutrust.verification_documents
        WHERE verification_id=%s AND deleted_at IS NULL
        ORDER BY created_at, id
        """,
        [verification_id],
        )
    for row in rows:
        if with_urls_for_user is not None:
            row["signed_url"] = document_storage.sign_document_url(row["id"], row["teacher_id"])
    return rows


def _decode_metadata(row: dict) -> dict:
    import json
    m = row.get("metadata")
    if isinstance(m, str):
        try:
            row["metadata"] = json.loads(m)
        except (TypeError, ValueError):
            pass
    return row


def _verification_with_documents(verification_id: str) -> dict:
    row = fetchone(
        """
        SELECT id::text, teacher_id::text, verification_type::text, status::text, submitted_at,
               reviewed_by_user_id::text, reviewed_at, reviewer_note, rejection_reason, metadata
        FROM edutrust.teacher_verifications WHERE id=%s
        """,
        [verification_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Verification not found.", 404)
    row["documents"] = verification_documents(verification_id)
    return _serialize_row(_decode_metadata(row))


def list_verifications_for_teacher(teacher_user_id: str) -> dict:
    teacher = fetchone("SELECT id::text, verification_status::text FROM edutrust.teacher_profiles WHERE user_id=%s", [teacher_user_id])
    if not teacher:
        raise ApiError("FORBIDDEN", "Teacher profile is required.", 403)
    rows = fetchall(
        """
        SELECT id::text, verification_type::text, status::text, submitted_at, reviewed_at, reviewer_note, rejection_reason, metadata
        FROM edutrust.teacher_verifications WHERE teacher_id=%s ORDER BY submitted_at DESC, id DESC LIMIT 100
        """,
        [teacher["id"]],
    )
    return {"profile_verification_status": teacher["verification_status"],
            "verifications": [_serialize_row(_decode_metadata(r)) for r in rows]}


def list_pending_verifications(user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "teacher_verifications", None, actor_user_id=user_id, actor_role=actor_role, request_id=request_id, metadata={"action": "READ_PENDING_VERIFICATIONS"})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "teacher_verifications", "request_id": request_id})
    teachers = fetchall(
        """
        SELECT tp.id::text, tp.public_name, tp.verification_status::text,
               (SELECT count(*)::int FROM edutrust.teacher_verifications tv WHERE tv.teacher_id=tp.id AND tv.status='SUBMITTED') AS pending_count
        FROM edutrust.teacher_profiles tp
        WHERE EXISTS (SELECT 1 FROM edutrust.teacher_verifications tv WHERE tv.teacher_id=tp.id AND tv.status='SUBMITTED')
        ORDER BY tp.created_at DESC LIMIT 100
        """,
    )
    for t in teachers:
        t["pending"] = fetchall(
            "SELECT id::text, verification_type::text, submitted_at FROM edutrust.teacher_verifications WHERE teacher_id=%s AND status='SUBMITTED' ORDER BY submitted_at",
            [t["id"]],
        )
        t["pending"] = _serialize_row_rows(t["pending"])
    return {"teachers": _serialize_row_rows(teachers)}


def get_verifications_for_admin(user_id: str, roles: list[str], teacher_id: str, request_id: str | None = None) -> dict:
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "teacher_verification", None, actor_user_id=user_id, actor_role=actor_role, request_id=request_id, metadata={"action": "READ_VERIFICATION_DETAIL", "teacher_id": teacher_id})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "teacher_verification", "teacher_id": teacher_id, "request_id": request_id})
    teacher = fetchone(
        "SELECT id::text, public_name, verification_status::text, listing_status::text, experience_years, languages, base_wilaya_code FROM edutrust.teacher_profiles WHERE id=%s",
        [teacher_id],
    )
    if not teacher:
        raise ApiError("RESOURCE_NOT_FOUND", "Teacher not found.", 404)
    rows = fetchall(
        """
        SELECT id::text, verification_type::text, status::text, submitted_at, reviewed_at, reviewer_note, rejection_reason, metadata
        FROM edutrust.teacher_verifications WHERE teacher_id=%s ORDER BY submitted_at DESC, id DESC LIMIT 100
        """,
        [teacher_id],
    )
    verifications = []
    for r in rows:
        rr = _serialize_row(_decode_metadata(r))
        rr["documents"] = _serialize_row_rows(verification_documents(r["id"]))
        verifications.append(rr)
    return {"teacher": _serialize_row(teacher), "verifications": verifications}


def review_verification(user_id: str, roles: list[str], teacher_id: str, verification_id: str, decision: str, reason: str | None, request_id: str | None = None) -> dict:
    """Shared core for E5 verify (APPROVED) and E6 reject (REJECTED).
    decision: 'APPROVED' | 'REJECTED'. reason: reviewer_note (APPROVED) or
    rejection_reason (REJECTED, required non-empty)."""
    if decision not in ("APPROVED", "REJECTED"):
        raise ApiError("VALIDATION_ERROR", "decision must be APPROVED or REJECTED.", 400)
    if decision == "REJECTED" and not (reason and reason.strip()):
        raise ApiError("VALIDATION_ERROR", "rejection_reason is required.", 400)
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    with tx():
        teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE id=%s FOR UPDATE", [teacher_id])
        if not teacher:
            raise ApiError("RESOURCE_NOT_FOUND", "Teacher not found.", 404)
        row = fetchone(
            "SELECT id::text, teacher_id::text, verification_type::text, status::text FROM edutrust.teacher_verifications WHERE id=%s AND teacher_id=%s FOR UPDATE",
            [verification_id, teacher_id],
        )
        if not row:
            raise ApiError("RESOURCE_NOT_FOUND", "Verification not found for this teacher.", 404)
        if row["status"] != "SUBMITTED":
            raise ApiError("INVALID_STATE_TRANSITION", f"Verification cannot be reviewed from status {row['status']}.", 422, {"current_status": row["status"]})
        note = reason.strip() if reason and reason.strip() else None
        if decision == "APPROVED":
            execute(
                "UPDATE edutrust.teacher_verifications SET status='APPROVED'::edutrust.verification_review_status, reviewed_by_user_id=%s, reviewed_at=now(), reviewer_note=%s WHERE id=%s",
                [user_id, note, verification_id],
            )
        else:
            execute(
                "UPDATE edutrust.teacher_verifications SET status='REJECTED'::edutrust.verification_review_status, reviewed_by_user_id=%s, reviewed_at=now(), rejection_reason=%s WHERE id=%s",
                [user_id, reason.strip(), verification_id],
            )
        _apply_profile_status_after_change(teacher_id, row["verification_type"], decision)
        event = "TEACHER_VERIFIED" if decision == "APPROVED" else "TEACHER_REJECTED"
        write_event(event, "teacher_verification", verification_id, actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                    metadata={"verification_type": row["verification_type"], "reviewer_note": note, "rejection_reason": reason.strip() if decision == "REJECTED" else None})
        write_event("ADMIN_ACTION", "teacher_verification", verification_id, actor_user_id=user_id, actor_role=actor_role, request_id=request_id,
                    metadata={"action": "VERIFICATION_APPROVED" if decision == "APPROVED" else "VERIFICATION_REJECTED", "verification_type": row["verification_type"]})
        # R12 (UX Patch 16): the teacher is notified in-app (same tx).
        _notify_teacher_verification(event, teacher_id, verification_id)
    result = _verification_with_documents(verification_id)
    status = fetchone("SELECT verification_status::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher_id])["verification_status"]
    return {"verification": result, "profile_verification_status": status}

# ---- Vertical Slice 8 refund operations services (DEV mock only) ----
#
# Baselines implemented here (no new business rules, no schema/state changes):
# - API Architecture section 12.6 (POST /payments/:id/refund, OPS under
#   policy / ADMIN elevated, two-transaction boundary, provider call
#   outside the DB transaction) and section 24 (idempotency required).
# - API Contract Addendum v1.1 sections 7.1/7.2 (admin refund reads) and
#   7.3 (POST /admin/refunds/:id/reconcile, verbatim contract) and section 8
#   (refund summaries in payment/booking/dispute reads).
# - State Machines v1.0 section 14 (refund lifecycle: 7 states, transition
#   matrix, partial/full behavior) and v1.1 Addendum sections 7 (states,
#   event semantics, forbidden semantics), 8.4 (provider_refund_id linked to
#   refunds.id), 13.1/13.2/13.3 (event list, REFUND_ISSUED deprecation,
#   event timing), 15.4 (over-refund prevention).
# - Schema v1.1 (refunds table, allocation + integrity trigger,
#   api_idempotency_keys, payment_provider_events with refund linkage),
#   v1.2 (lifecycle guard, reconciliation proof), v1.3 (hardening).
# - D1 (approved): DEV mock initiation via the existing
#   MockPaymentProvider.initiate_refund() primitive. D2 (approved):
#   deterministic mock SUCCESS/FAILURE only. D3 (approved): reuse
#   payment_provider_events; no new table; no new event enum values;
#   REFUND_ISSUED is never emitted. D9 (approved): allocation explicitly
#   supplied by the authorized Admin/OPS actor at approval; no formula.
# - REAL REFUND / REAL PAYMENT / REAL PAYOUT remain FORBIDDEN; DEV mock only.

REFUND_TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "REJECTED", "CANCELLED")
REFUND_ACTIVE_STATUSES = ("REQUESTED", "APPROVED", "PROVIDER_PENDING")


def _refund_amount(value, field: str) -> "Decimal":
    try:
        amount = Decimal(str(value).strip())
    except Exception:
        raise ApiError("VALIDATION_ERROR", f"{field} must be a decimal string amount.", 400)
    if not amount.is_finite() or amount <= 0:
        raise ApiError("VALIDATION_ERROR", f"{field} must be a positive decimal amount.", 400)
    return amount.quantize(Decimal("0.01"))


def _refund_nonnegative_amount(value, field: str) -> "Decimal":
    try:
        amount = Decimal(str(value).strip())
    except Exception:
        raise ApiError("VALIDATION_ERROR", f"{field} must be a decimal string amount.", 400)
    if not amount.is_finite() or amount < 0:
        raise ApiError("VALIDATION_ERROR", f"{field} must be a non-negative decimal amount.", 400)
    return amount.quantize(Decimal("0.01"))


def _refund_require_key(idempotency_key: str | None) -> None:
    if idempotency_key is not None and len(str(idempotency_key)) < 16:
        raise ApiError("VALIDATION_ERROR", "Idempotency-Key must be at least 16 characters.", 400)


def _refund_payment_for_update(payment_id: str) -> dict:
    payment = fetchone(
        """
        SELECT id::text, booking_id::text, amount::text, currency, status::text, provider::text
        FROM edutrust.payments WHERE id=%s FOR UPDATE
        """,
        [payment_id],
    )
    if not payment:
        raise ApiError("RESOURCE_NOT_FOUND", "Payment not found.", 404)
    return payment


def _refund_row_for_update(refund_id: str) -> dict:
    refund = fetchone(
        """
        SELECT r.id::text, r.payment_id::text, r.booking_id::text, r.dispute_id::text,
               r.provider::text, r.refund_type::text, r.status::text, r.requested_amount::text,
               r.approved_amount::text, r.currency, r.teacher_adjustment_amount::text,
               r.platform_adjustment_amount::text, r.reason, r.reason_code, r.provider_refund_id,
               r.metadata, r.reconciliation_source, r.reconciliation_reference, r.reconciled_at,
               r.reconciled_by_user_id::text, r.created_at
        FROM edutrust.refunds r WHERE r.id=%s FOR UPDATE
        """,
        [refund_id],
    )
    if not refund:
        raise ApiError("RESOURCE_NOT_FOUND", "Refund not found.", 404)
    return refund


def _refund_reserved_amount(payment_id: str, exclude_refund_id: str | None = None) -> "Decimal":
    params: list = [payment_id]
    sql = "SELECT COALESCE(SUM(approved_amount),0) AS s FROM edutrust.refunds WHERE payment_id=%s AND status IN ('APPROVED','PROVIDER_PENDING','SUCCEEDED')"
    if exclude_refund_id:
        sql += " AND id<>%s"
        params.append(exclude_refund_id)
    return Decimal(str(fetchone(sql, params)["s"]))


def _refund_ledger_form(booking_id: str) -> str:
    """PLAN-LOCK (D10): L = late/unfulfillable (zero sessions), D = direct
    reversal (fulfilled, no PAID payout), A = post-paid recovery (PAID payout
    covering the booking exists). Determined at approval, recorded on the tx."""
    paid = fetchone(
        """
        SELECT 1 AS one FROM edutrust.payouts p
        JOIN edutrust.payout_items pi ON pi.payout_id=p.id
        JOIN edutrust.sessions s ON s.id=pi.session_id
        WHERE p.status='PAID' AND s.booking_id=%s LIMIT 1
        """,
        [booking_id],
    )
    if paid:
        return "A"
    session = fetchone("SELECT 1 AS one FROM edutrust.sessions WHERE booking_id=%s LIMIT 1", [booking_id])
    if not session:
        return "L"
    return "D"


def _create_refund_ledger_draft(refund_id: str, payment_id: str, booking_id: str, form: str,
                                approved: "Decimal", teacher_adj: "Decimal", platform_adj: "Decimal") -> str:
    tx_row = fetchone(
        "INSERT INTO edutrust.ledger_transactions (transaction_type, status, booking_id, payment_id, reference) "
        "VALUES ('REFUND','DRAFT',%s,%s,%s) RETURNING id::text",
        [booking_id, payment_id, f"refund-{refund_id}"],
    )
    entries: list[tuple[str, str, "Decimal"]] = []
    if form == "L":
        entries.append(("REFUND_PAYABLE", "DEBIT", approved))
    else:
        if teacher_adj > 0:
            entries.append(("TEACHER_PAYABLE" if form == "D" else "TEACHER_RECOVERABLE", "DEBIT", teacher_adj))
        if platform_adj > 0:
            entries.append(("PLATFORM_REVENUE" if form == "D" else "PLATFORM_REFUND_EXPENSE", "DEBIT", platform_adj))
    entries.append(("PAYMENT_PROVIDER_CLEARING", "CREDIT", approved))
    for account, direction, amount in entries:
        execute(
            "INSERT INTO edutrust.ledger_entries (ledger_transaction_id, account_type, direction, amount, memo) "
            "VALUES (%s,%s::edutrust.ledger_account_type,%s::edutrust.ledger_direction,%s,%s)",
            [tx_row["id"], account, direction, str(amount), f"refund {refund_id} form {form}"],
        )
    return tx_row["id"]


def _set_refund_ledger_status(refund_id: str, status: str) -> None:
    execute("UPDATE edutrust.ledger_transactions SET status=%s WHERE reference=%s",
            [status, f"refund-{refund_id}"])


def _refund_cumulative_succeeded(payment_id: str) -> "Decimal":
    return Decimal(str(fetchone(
        "SELECT COALESCE(SUM(approved_amount),0) AS s FROM edutrust.refunds WHERE payment_id=%s AND status='SUCCEEDED'",
        [payment_id],
    )["s"]))


def _refund_payment_status_after_success(payment_id: str) -> str:
    payment_amount = Decimal(str(fetchone("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])["amount"]))
    return "REFUNDED" if _refund_cumulative_succeeded(payment_id) >= payment_amount else "PARTIALLY_REFUNDED"


def _apply_full_refund_booking_transition(booking_id: str, new_payment_status: str, refund_id: str,
                                          user_id: str, actor_role: str, request_id: str | None = None) -> bool:
    """Owner-approved booking transition on full-refund success (owner decision, 2026-08).

    Per State Machines v1.1 Addendum section 5.4: booking.status = REFUNDED is used
    only when a full financial reversal closes an UNFULFILLED booking flow, and
    section 5.5 forbids COMPLETED -> REFUNDED when the session factually occurred.
    Rules applied:
    - full success (payment -> REFUNDED) + booking BOOKED + session not factually
      occurred (status not STARTED/COMPLETED) -> booking REFUNDED; the existing
      trg_bookings_sync_slot_status trigger releases the slot (no manual slot write);
    - session factually occurred (STARTED/COMPLETED) -> no transition (booking keeps
      its factual state; payment/refund states carry the financial reversal);
    - partial success (payment -> PARTIALLY_REFUNDED) -> never transition
      (Addendum section 5.3: booking keeps BOOKED/COMPLETED);
    - any other booking state (HELD/PAYMENT_PENDING/EXPIRED/CANCELLED/REFUNDED) ->
      no transition (slot already released or no refundable payment can exist).
    Idempotent by state guard: a replay can never re-transition.
    Returns True when the booking transitioned to REFUNDED.
    """
    if new_payment_status != "REFUNDED":
        return False
    row = fetchone(
        "SELECT id::text, status::text FROM edutrust.bookings WHERE id=%s FOR UPDATE",
        [booking_id],
    )
    if not row or row["status"] != "BOOKED":
        return False
    # A booking has at most one session (created at payment confirmation).
    session_row = fetchone(
        "SELECT status::text AS session_status FROM edutrust.sessions WHERE booking_id=%s",
        [booking_id],
    )
    session_status = session_row["session_status"] if session_row else None
    if session_status in ("STARTED", "COMPLETED"):
        return False
    execute("UPDATE edutrust.bookings SET status='REFUNDED', updated_at=now() WHERE id=%s", [row["id"]])
    write_event("ADMIN_ACTION", "booking", row["id"], actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id,
                metadata={"action": "BOOKING_REFUNDED_ON_FULL_REFUND", "refund_id": refund_id,
                          "session_status": session_status})
    return True


def _refund_prior_payment_status(refund: dict) -> str:
    import json
    meta = refund.get("metadata")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (TypeError, ValueError):
            meta = {}
    prior = (meta or {}).get("payment_status_before_refund")
    return prior if prior in ("CONFIRMED", "DISPUTED") else "CONFIRMED"


def _refund_detail(refund_id: str) -> dict:
    row = fetchone(
        """
        SELECT r.id::text AS refund_id, r.status::text, r.refund_type::text, r.payment_id::text,
               r.booking_id::text, r.dispute_id::text, r.provider::text, r.requested_amount::text,
               r.approved_amount::text, r.currency, r.teacher_adjustment_amount::text,
               r.platform_adjustment_amount::text, r.reason, r.reason_code, r.provider_refund_id,
               r.requested_by_user_id::text, r.requested_by_role::text, r.approved_by_user_id::text,
               r.approved_by_role::text, r.reconciliation_source, r.reconciliation_reference,
               r.reconciled_at, r.reconciled_by_user_id::text, r.failure_code, r.failure_message,
               r.created_at, r.approved_at, r.provider_submitted_at, r.completed_at, r.failed_at,
               r.rejected_at, r.cancelled_at, p.status::text AS payment_status, p.amount::text AS payment_amount
        FROM edutrust.refunds r JOIN edutrust.payments p ON p.id=r.payment_id
        WHERE r.id=%s
        """,
        [refund_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Refund not found.", 404)
    row["timeline"] = {
        "created_at": row.pop("created_at"),
        "approved_at": row.pop("approved_at"),
        "provider_submitted_at": row.pop("provider_submitted_at"),
        "completed_at": row.pop("completed_at"),
        "failed_at": row.pop("failed_at"),
        "rejected_at": row.pop("rejected_at"),
        "cancelled_at": row.pop("cancelled_at"),
    }
    row["reconciliation"] = (
        {
            "source": row["reconciliation_source"],
            "reference": row["reconciliation_reference"],
            "reconciled_at": row["reconciled_at"],
            "reconciled_by_user_id": row["reconciled_by_user_id"],
        }
        if row["reconciliation_source"] is not None
        else None
    )
    return _serialize_row(row)


def _refund_list_item(row: dict) -> dict:
    return {
        "refund_id": row["id"],
        "payment_id": row["payment_id"],
        "booking_id": row["booking_id"],
        "dispute_id": row["dispute_id"],
        "provider": row["provider"],
        "refund_type": row["refund_type"],
        "status": row["status"],
        "requested_amount": row["requested_amount"],
        "approved_amount": row["approved_amount"],
        "currency": row["currency"],
        "reason_code": row["reason_code"],
        "created_at": row["created_at"],
    }


def create_refund(user_id: str, roles: list[str], payment_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    amount = _refund_amount(data.get("amount"), "amount")
    currency = str(data.get("currency") or "DZD")
    reason = str(data.get("reason") or "").strip()
    dispute_id = data.get("dispute_id") or None
    if currency != "DZD":
        raise ApiError("VALIDATION_ERROR", "currency must be DZD.", 400)
    if len(reason) < 3:
        raise ApiError("VALIDATION_ERROR", "reason must be at least 3 characters.", 400)
    _refund_require_key(idempotency_key)
    canonical = {"payment_id": str(payment_id), "amount": str(amount), "currency": currency, "reason": reason, "dispute_id": dispute_id}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("refund_create", user_id, idempotency_key, request_hash, f"/api/v1/payments/{payment_id}/refund")
        if replay:
            return replay["response_body"]
        payment = _refund_payment_for_update(payment_id)
        fetchone("SELECT id::text FROM edutrust.bookings WHERE id=%s FOR UPDATE", [payment["booking_id"]])
        if payment["status"] not in ("CONFIRMED", "DISPUTED"):
            raise ApiError("REFUND_INVALID_STATE", f"Payment status {payment['status']} is not refundable.", 409, {"payment_status": payment["status"]})
        if dispute_id is not None:
            dispute = fetchone("SELECT booking_id::text FROM edutrust.disputes WHERE id=%s", [dispute_id])
            if not dispute or dispute["booking_id"] != payment["booking_id"]:
                raise ApiError("VALIDATION_ERROR", "dispute_id must belong to this payment's booking.", 400)
        if _refund_reserved_amount(payment_id) + amount > Decimal(payment["amount"]):
            raise ApiError("OVER_REFUND", "Refund request would exceed the payment amount.", 409, {"payment_amount": payment["amount"]})
        refund_type = "FULL" if amount == Decimal(payment["amount"]) else "PARTIAL"
        refund = fetchone(
            """
            INSERT INTO edutrust.refunds (payment_id, booking_id, dispute_id, provider, refund_type, status,
                                          requested_amount, currency, reason, idempotency_key,
                                          requested_by_user_id, requested_by_role)
            VALUES (%s,%s,%s,%s::edutrust.payment_provider,%s::edutrust.refund_type,'REQUESTED',%s,%s,%s,%s,%s,%s)
            RETURNING id::text
            """,
            [payment_id, payment["booking_id"], dispute_id, payment["provider"], refund_type,
             str(amount), currency, reason, idempotency_key, user_id, actor_role],
        )
        write_event("REFUND_REQUESTED", "refund", refund["id"], actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"requested_amount": str(amount), "dev_mock": payment["provider"] == "OTHER"})
        write_event("ADMIN_ACTION", "refund", refund["id"], actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": "REFUND_CREATED", "payment_id": payment_id})
        response = {"refund": _refund_detail(refund["id"]), "payment_status": payment["status"]}
        _idempotency_complete("refund_create", user_id, idempotency_key, 201, response, "refund", refund["id"])
    return response


def approve_refund(user_id: str, roles: list[str], refund_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    from .payments import MockPaymentProvider
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    approved = _refund_amount(data.get("approved_amount"), "approved_amount")
    teacher_adj = _refund_nonnegative_amount(data.get("teacher_adjustment_amount"), "teacher_adjustment_amount")
    platform_adj = _refund_nonnegative_amount(data.get("platform_adjustment_amount"), "platform_adjustment_amount")
    reason_code = str(data.get("reason_code") or "").strip() or None
    # D9: allocation is actor-supplied; the only validation is the approved
    # accounting constraint (sum must equal approved_amount). No formula.
    if teacher_adj + platform_adj != approved:
        raise ApiError("VALIDATION_ERROR",
                       "teacher_adjustment_amount + platform_adjustment_amount must equal approved_amount.",
                       400, {"teacher": str(teacher_adj), "platform": str(platform_adj), "approved": str(approved)})
    _refund_require_key(idempotency_key)
    canonical = {"refund_id": str(refund_id), "approved_amount": str(approved),
                 "teacher_adjustment_amount": str(teacher_adj), "platform_adjustment_amount": str(platform_adj),
                 "reason_code": reason_code}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    # TX1: approve + DRAFT ledger (balanced), payment -> REFUND_PENDING.
    with tx():
        replay = _idempotency_begin("refund_approve", user_id, idempotency_key, request_hash, f"/api/v1/admin/refunds/{refund_id}/approve")
        if replay:
            return replay["response_body"]
        refund_payment_row = fetchone("SELECT payment_id::text FROM edutrust.refunds WHERE id=%s", [refund_id])
        if not refund_payment_row:
            raise ApiError("RESOURCE_NOT_FOUND", "Refund not found.", 404)
        payment_id = refund_payment_row["payment_id"]
        payment = _refund_payment_for_update(payment_id)
        refund = _refund_row_for_update(refund_id)
        if refund["status"] != "REQUESTED":
            raise ApiError("REFUND_INVALID_STATE", f"Refund must be REQUESTED to approve (current: {refund['status']}).", 409, {"refund_status": refund["status"]})
        if approved > Decimal(refund["requested_amount"]):
            raise ApiError("VALIDATION_ERROR", "approved_amount cannot exceed requested_amount.", 400)
        if refund["refund_type"] == "FULL" and approved != Decimal(payment["amount"]):
            raise ApiError("VALIDATION_ERROR", "FULL refund must approve the full payment amount.", 400)
        if refund["refund_type"] == "PARTIAL" and approved >= Decimal(payment["amount"]):
            raise ApiError("VALIDATION_ERROR", "PARTIAL refund must approve less than the payment amount.", 400)
        if _refund_reserved_amount(payment_id, refund_id) + approved > Decimal(payment["amount"]):
            raise ApiError("OVER_REFUND", "Refund approval would exceed the payment amount.", 409, {"payment_amount": payment["amount"]})
        prior_status = payment["status"]
        form = _refund_ledger_form(payment["booking_id"])
        execute(
            """
            UPDATE edutrust.refunds
            SET status='APPROVED', approved_amount=%s, approved_at=now(), approved_by_user_id=%s,
                approved_by_role=%s, teacher_adjustment_amount=%s, platform_adjustment_amount=%s,
                reason_code=COALESCE(%s, reason_code),
                metadata = metadata || jsonb_build_object('payment_status_before_refund', %s::text)
            WHERE id=%s
            """,
            [str(approved), user_id, actor_role, str(teacher_adj), str(platform_adj), reason_code, prior_status, refund_id],
        )
        execute("UPDATE edutrust.payments SET status='REFUND_PENDING', updated_at=now() WHERE id=%s", [payment_id])
        _create_refund_ledger_draft(refund_id, payment_id, payment["booking_id"], form, approved, teacher_adj, platform_adj)
        write_event("REFUND_APPROVED", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id,
                    metadata={"approved_amount": str(approved), "teacher_adjustment_amount": str(teacher_adj),
                              "platform_adjustment_amount": str(platform_adj), "ledger_form": form})
        write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": "REFUND_APPROVED", "ledger_form": form})
    # Outside the DB transaction (API 12.6): DEV mock provider call (D1).
    submission = MockPaymentProvider().initiate_refund(payment_id=payment_id, amount=str(approved), currency=payment["currency"])
    # TX2: record provider event + PROVIDER_PENDING + REFUND_PROVIDER_SUBMITTED.
    with tx():
        refund = _refund_row_for_update(refund_id)
        if refund["status"] != "APPROVED":
            raise ApiError("REFUND_INVALID_STATE",
                           "Refund is no longer APPROVED; submission aborted. Operator may cancel and create a new refund.",
                           409, {"refund_status": refund["status"]})
        event = fetchone(
            """
            INSERT INTO edutrust.payment_provider_events (provider, provider_event_id, provider_refund_id,
                                                          event_type, status, refund_id, amount, currency, normalized_payload)
            VALUES (%s::edutrust.payment_provider, %s, %s, 'refund.initiated', 'RECEIVED', %s, %s, %s, %s::jsonb)
            RETURNING id::text
            """,
            [payment["provider"], f"mock_evt_{uuid.uuid4()}", submission["provider_refund_id"],
             refund_id, str(approved), payment["currency"], '{"provider":"MockPaymentProvider"}'],
        )
        execute("UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=processing_attempts+1, updated_at=now() WHERE id=%s", [event["id"]])
        execute("UPDATE edutrust.refunds SET status='PROVIDER_PENDING', provider_refund_id=%s, provider_submitted_at=now(), updated_at=now() WHERE id=%s",
                [submission["provider_refund_id"], refund_id])
        execute("UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now(), updated_at=now() WHERE id=%s", [event["id"]])
        write_event("REFUND_PROVIDER_SUBMITTED", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"provider_refund_id": submission["provider_refund_id"], "dev_mock": True})
        response = {"refund": _refund_detail(refund_id), "payment_status": "REFUND_PENDING"}
        _idempotency_complete("refund_approve", user_id, idempotency_key, 200, response, "refund", refund_id)
    return response


def _refund_close_simple(user_id: str, roles: list[str], refund_id: str, data: dict, idempotency_key: str | None,
                         scope: str, transition: str, to_status: str, from_status: tuple[str, ...],
                         reason_field: str, event_type: str, action: str, metadata_key: str,
                         request_id: str | None = None) -> dict:
    import json
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    reason = str(data.get(reason_field) or "").strip()
    if len(reason) < 3:
        raise ApiError("VALIDATION_ERROR", f"{reason_field} must be at least 3 characters.", 400)
    _refund_require_key(idempotency_key)
    canonical = {"refund_id": str(refund_id), reason_field: reason}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin(scope, user_id, idempotency_key, request_hash, f"/api/v1/admin/refunds/{refund_id}/{transition}")
        if replay:
            return replay["response_body"]
        refund_payment_row = fetchone("SELECT payment_id::text FROM edutrust.refunds WHERE id=%s", [refund_id])
        if not refund_payment_row:
            raise ApiError("RESOURCE_NOT_FOUND", "Refund not found.", 404)
        payment_id = refund_payment_row["payment_id"]
        payment = _refund_payment_for_update(payment_id)
        refund = _refund_row_for_update(refund_id)
        if refund["status"] not in from_status:
            raise ApiError("REFUND_INVALID_STATE",
                           f"Refund must be one of {', '.join(from_status)} for {transition} (current: {refund['status']}).",
                           409, {"refund_status": refund["status"]})
        timestamp = "rejected_at" if transition == "reject" else "cancelled_at"
        execute(
            f"""
            UPDATE edutrust.refunds
            SET status=%s, {timestamp}=now(),
                metadata = metadata || jsonb_build_object(%s, %s::text)
            WHERE id=%s
            """,
            [to_status, metadata_key, reason, refund_id],
        )
        payment_status = payment["status"]
        if transition == "cancel" and refund["status"] == "APPROVED":
            # Payment was moved to REFUND_PENDING at approval; restore it
            # (SM 7.6 refund-failure handling) and void the draft ledger.
            prior = _refund_prior_payment_status(refund)
            execute("UPDATE edutrust.payments SET status=%s, updated_at=now() WHERE id=%s", [prior, payment_id])
            payment_status = prior
            _set_refund_ledger_status(refund_id, "VOIDED")
        write_event(event_type, "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={metadata_key: reason})
        write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": action, "refund_status": to_status})
        # R12 (UX Patch 16): affected parent notified in-app (same tx).
        _notify_refund_close(event_type, refund_id)
        response = {"refund": _refund_detail(refund_id), "payment_status": payment_status}
        _idempotency_complete(scope, user_id, idempotency_key, 200, response, "refund", refund_id)
    return response


def reject_refund(user_id: str, roles: list[str], refund_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    return _refund_close_simple(user_id, roles, refund_id, data, idempotency_key,
                                 "refund_reject", "reject", "REJECTED", ("REQUESTED",), "reason",
                                 "REFUND_REJECTED", "REFUND_REJECTED", "rejection_reason", request_id)


def cancel_refund(user_id: str, roles: list[str], refund_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    return _refund_close_simple(user_id, roles, refund_id, data, idempotency_key,
                                 "refund_cancel", "cancel", "CANCELLED", ("REQUESTED", "APPROVED"), "reason",
                                 "REFUND_CANCELLED", "REFUND_CANCELLED", "cancellation_reason", request_id)


def process_mock_refund_result(user_id: str, roles: list[str], refund_id: str, outcome: str,
                               provider_event_id: str | None = None, request_id: str | None = None) -> dict:
    if not settings.MOCK_PAYMENT_PROVIDER_ENABLED or settings.REAL_PAYMENT_ENABLED:
        raise ApiError("FORBIDDEN", "Mock provider controls are DEV-only.", 403)
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    if outcome not in ("succeeded", "failed"):
        raise ApiError("VALIDATION_ERROR", "outcome must be succeeded or failed.", 400)
    provider_event_id = str(provider_event_id or f"mock_evt_{uuid.uuid4()}")
    event_kind = "refund.succeeded" if outcome == "succeeded" else "refund.failed"
    conflict_ctx: dict | None = None
    try:
      with tx():
        # Event identity first (Addendum 15.1), VS2 pattern: provider fixed
        # to 'OTHER' (the mock provider identity in this DEV deployment).
        existing_event = fetchone(
            "SELECT id::text, status::text, refund_id::text, provider_refund_id FROM edutrust.payment_provider_events "
            "WHERE provider='OTHER' AND provider_event_id=%s FOR UPDATE",
            [provider_event_id],
        )
        # Deadlock hardening (R9 report §6): global lock order is PAYMENT ->
        # REFUND (-> booking), the same order create/approve/reject/reconcile
        # use. Previously this path locked the refund row first and the
        # payment later, so a concurrent reconcile (payment -> refund) could
        # deadlock (AB-BA) and 500. Plain-read the payment id, lock the
        # payment row, then the refund row.
        refund_payment_row = fetchone("SELECT payment_id::text FROM edutrust.refunds WHERE id=%s", [refund_id])
        if not refund_payment_row:
            raise ApiError("RESOURCE_NOT_FOUND", "Refund not found.", 404)
        payment = _refund_payment_for_update(refund_payment_row["payment_id"])
        refund = _refund_row_for_update(refund_id)
        # Identity conflict first (SM 7.8): the provider event identity is
        # already linked to a different refund (or is a non-refund event).
        if existing_event and str(existing_event["refund_id"]) != str(refund_id):
            # REJECTED is only settable from non-terminal states (v1.2 lifecycle
            # guard); terminal rows are already the audit trail.
            if existing_event["status"] in ("RECEIVED", "PROCESSING"):
                execute("UPDATE edutrust.payment_provider_events SET status='REJECTED', last_error_code='PAYMENT_PROVIDER_CONFLICT', updated_at=now() WHERE id=%s", [existing_event["id"]])
            conflict_ctx = {"refund_id": refund_id, "provider_event_id": provider_event_id}
            raise ApiError("PAYMENT_PROVIDER_CONFLICT", "Provider event identity is already linked to a different refund.", 409)
        # SM 7.8: an already-PROCESSED provider event replays as 200 with the
        # recorded outcome, no state re-mutation — checked before any
        # refund-state precondition.
        if existing_event and existing_event["status"] == "PROCESSED":
            payment_now = fetchone("SELECT status::text FROM edutrust.payments WHERE id=%s", [refund["payment_id"]])
            return {
                "duplicate": True,
                "provider_event_id": provider_event_id,
                "refund_id": refund_id,
                "refund_status": refund["status"],
                "payment_status": payment_now["status"],
            }
        if refund["status"] != "PROVIDER_PENDING":
            raise ApiError("REFUND_INVALID_STATE", f"Refund must be PROVIDER_PENDING for a provider result (current: {refund['status']}).", 409, {"refund_status": refund["status"]})
        if existing_event:
            if existing_event["status"] in ("RECEIVED", "PROCESSING"):
                raise ApiError("PAYMENT_PROVIDER_EVENT_IN_PROGRESS", "Provider event is already being processed or rejected.", 409)
            event_id = existing_event["id"]
            execute("UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=processing_attempts+1, updated_at=now() WHERE id=%s", [event_id])
        else:
            event = fetchone(
                """
                INSERT INTO edutrust.payment_provider_events (provider, provider_event_id, provider_refund_id,
                                                              event_type, status, refund_id, amount, currency, normalized_payload)
                VALUES ('OTHER', %s, %s, %s, 'RECEIVED', %s, %s, %s, %s::jsonb)
                RETURNING id::text
                """,
                [provider_event_id, refund["provider_refund_id"], event_kind, refund_id,
                 refund["approved_amount"], refund["currency"], '{"provider":"MockPaymentProvider"}'],
            )
            event_id = event["id"]
            execute("UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=processing_attempts+1, updated_at=now() WHERE id=%s", [event_id])
        if outcome == "succeeded":
            execute("UPDATE edutrust.refunds SET status='SUCCEEDED', completed_at=now(), updated_at=now() WHERE id=%s", [refund_id])
            new_payment_status = _refund_payment_status_after_success(payment["id"])
            execute("UPDATE edutrust.payments SET status=%s, refunded_at=now(), updated_at=now() WHERE id=%s", [new_payment_status, payment["id"]])
            _set_refund_ledger_status(refund_id, "POSTED")
            write_event("REFUND_SUCCEEDED", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"provider_event_id": provider_event_id, "dev_mock": True})
            payment_event = "PAYMENT_REFUNDED" if new_payment_status == "REFUNDED" else "PAYMENT_PARTIALLY_REFUNDED"
            write_event(payment_event, "payment", payment["id"], actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"refund_id": refund_id, "dev_mock": True})
            write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"action": "REFUND_MOCK_SUCCEEDED", "provider_event_id": provider_event_id})
            # Owner decision + Addendum 5.4/5.5: a fully SUCCEEDED refund closes an
            # unfulfilled booking (booking REFUNDED; slot released by the existing
            # trg_bookings_sync_slot_status trigger). Factually-occurred sessions and
            # partial refunds are not touched.
            _apply_full_refund_booking_transition(payment["booking_id"], new_payment_status, refund_id,
                                                  user_id, actor_role, request_id=request_id)
            refund_status, payment_status = "SUCCEEDED", new_payment_status
        else:
            prior = _refund_prior_payment_status(refund)
            execute(
                "UPDATE edutrust.refunds SET status='FAILED', failed_at=now(), failure_code='PROVIDER_REFUND_FAILED', "
                "failure_message='Mock provider refund failure (DEV).', updated_at=now() WHERE id=%s",
                [refund_id],
            )
            execute("UPDATE edutrust.payments SET status=%s, updated_at=now() WHERE id=%s", [prior, payment["id"]])
            _set_refund_ledger_status(refund_id, "VOIDED")
            write_event("REFUND_FAILED", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"failure_code": "PROVIDER_REFUND_FAILED", "provider_event_id": provider_event_id})
            write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"action": "REFUND_MOCK_FAILED", "provider_event_id": provider_event_id})
            refund_status, payment_status = "FAILED", prior
        execute("UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now(), updated_at=now() WHERE id=%s", [event_id])
      return {
        "duplicate": False,
        "provider_event_id": provider_event_id,
        "refund_id": refund_id,
        "refund_status": refund_status,
        "payment_status": payment_status,
    }
    except ApiError as exc:
        if conflict_ctx is not None:
            # Audit the conflict in its own committed transaction (the main
            # transaction rolled back).
            try:
                with tx():
                    write_security_event("SUSPICIOUS_ACTIVITY", user_id=user_id, severity=2,
                                         metadata={"entity": "refund", "entity_id": conflict_ctx["refund_id"],
                                                   "provider_event_id": conflict_ctx["provider_event_id"],
                                                   "request_id": request_id})
            except Exception:
                pass
        raise


def reconcile_refund(user_id: str, roles: list[str], refund_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    from django.utils import dateparse
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    result = str(data.get("result") or "").upper()
    source = str(data.get("reconciliation_source") or "").strip()
    reference = str(data.get("reconciliation_reference") or "").strip()
    reconciled_at_raw = data.get("reconciled_at")
    reason = str(data.get("reason") or "").strip()
    evidence = data.get("supporting_evidence") or []
    if result not in ("SUCCEEDED", "FAILED"):
        raise ApiError("VALIDATION_ERROR", "result must be SUCCEEDED or FAILED.", 400)
    if not source:
        raise ApiError("REFUND_RECONCILIATION_PROOF_REQUIRED", "reconciliation_source is required.", 400)
    if not reference:
        raise ApiError("REFUND_RECONCILIATION_PROOF_REQUIRED", "reconciliation_reference must be non-empty.", 400)
    if not reconciled_at_raw:
        raise ApiError("REFUND_RECONCILIATION_PROOF_REQUIRED", "reconciled_at is required.", 400)
    reconciled_at = dateparse.parse_datetime(str(reconciled_at_raw))
    if reconciled_at is None:
        raise ApiError("VALIDATION_ERROR", "reconciled_at must be an ISO-8601 timestamp.", 400)
    if len(reason) < 3:
        raise ApiError("VALIDATION_ERROR", "reason must be at least 3 characters.", 400)
    if not isinstance(evidence, list):
        raise ApiError("VALIDATION_ERROR", "supporting_evidence must be a list of references.", 400)
    if source == "ADMIN_OVERRIDE" and "ADMIN" not in roles:
        raise ApiError("FORBIDDEN", "ADMIN_OVERRIDE reconciliation requires ADMIN authority.", 403)
    _refund_require_key(idempotency_key)
    canonical = {"refund_id": str(refund_id), "result": result, "reconciliation_source": source,
                 "reconciliation_reference": reference, "reconciled_at": str(reconciled_at), "reason": reason,
                 "supporting_evidence": evidence}
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    # PLAN-LOCK: reconcile is allowed from PROVIDER_PENDING only (the only
    # state that legally reaches a terminal state via reconciliation).
    with tx():
        replay = _idempotency_begin("refund_reconcile", user_id, idempotency_key, request_hash, f"/api/v1/admin/refunds/{refund_id}/reconcile")
        if replay:
            return replay["response_body"]
        refund_payment_row = fetchone("SELECT payment_id::text FROM edutrust.refunds WHERE id=%s", [refund_id])
        if not refund_payment_row:
            raise ApiError("RESOURCE_NOT_FOUND", "Refund not found.", 404)
        payment_id = refund_payment_row["payment_id"]
        payment = _refund_payment_for_update(payment_id)
        refund = _refund_row_for_update(refund_id)
        if refund["status"] != "PROVIDER_PENDING":
            raise ApiError("REFUND_INVALID_STATE", f"Refund must be PROVIDER_PENDING to reconcile (current: {refund['status']}).", 409, {"refund_status": refund["status"]})
        if result == "SUCCEEDED":
            execute(
                "UPDATE edutrust.refunds SET status='SUCCEEDED', completed_at=now(), reconciliation_source=%s, "
                "reconciliation_reference=%s, reconciled_at=%s, reconciled_by_user_id=%s, updated_at=now() WHERE id=%s",
                [source, reference, reconciled_at, user_id, refund_id],
            )
            new_payment_status = _refund_payment_status_after_success(payment["id"])
            execute("UPDATE edutrust.payments SET status=%s, refunded_at=now(), updated_at=now() WHERE id=%s", [new_payment_status, payment["id"]])
            _set_refund_ledger_status(refund_id, "POSTED")
            write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"action": "REFUND_RECONCILED", "reconciliation_source": source,
                                                         "reconciliation_reference": reference})
            write_event("REFUND_SUCCEEDED", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"reconciliation_source": source})
            payment_event = "PAYMENT_REFUNDED" if new_payment_status == "REFUNDED" else "PAYMENT_PARTIALLY_REFUNDED"
            write_event(payment_event, "payment", payment["id"], actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"refund_id": refund_id})
            # Owner decision + Addendum 5.4/5.5: same booking transition as the mock
            # provider path so manual reconciliation and provider success behave alike.
            _apply_full_refund_booking_transition(payment["booking_id"], new_payment_status, refund_id,
                                                  user_id, actor_role, request_id=request_id)
            payment_status = new_payment_status
        else:
            prior = _refund_prior_payment_status(refund)
            execute(
                "UPDATE edutrust.refunds SET status='FAILED', failed_at=now(), failure_code='RECONCILIATION_FAILED', "
                "failure_message=%s, reconciliation_source=%s, reconciliation_reference=%s, reconciled_at=%s, "
                "reconciled_by_user_id=%s, updated_at=now() WHERE id=%s",
                [reason, source, reference, reconciled_at, user_id, refund_id],
            )
            execute("UPDATE edutrust.payments SET status=%s, updated_at=now() WHERE id=%s", [prior, payment["id"]])
            _set_refund_ledger_status(refund_id, "VOIDED")
            write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"action": "REFUND_RECONCILED", "reconciliation_source": source,
                                                         "reconciliation_reference": reference})
            write_event("REFUND_FAILED", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                        request_id=request_id, metadata={"reconciliation_source": source})
            payment_status = prior
        response = {"refund": _refund_detail(refund_id), "payment_status": payment_status}
        _idempotency_complete("refund_reconcile", user_id, idempotency_key, 200, response, "refund", refund_id)
    return response


def list_admin_refunds(user_id: str, roles: list[str], params: dict, request_id: str | None = None) -> dict:
    # Addendum 7.1: ordinary list read generates no event; sensitive
    # drilldown is audited in the detail endpoint.
    conds: list[str] = []
    sql_params: list = []
    for field, column in (("status", "r.status::text"), ("provider", "r.provider::text"),
                          ("dispute_id", "r.dispute_id::text"), ("payment_id", "r.payment_id::text")):
        value = str(params.get(field) or "").strip()
        if value:
            conds.append(f"{column}=%s")
            sql_params.append(value)
    frm = str(params.get("from") or "").strip()
    to = str(params.get("to") or "").strip()
    if frm:
        conds.append("r.created_at >= %s")
        sql_params.append(frm)
    if to:
        conds.append("r.created_at <= %s")
        sql_params.append(to)
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    cursor = str(params.get("cursor") or "").strip()
    if cursor:
        conds.append("r.created_at < (SELECT created_at FROM edutrust.refunds WHERE id=%s)")
        sql_params.append(cursor)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = fetchall(
        f"""
        SELECT r.id::text, r.payment_id::text, r.booking_id::text, r.dispute_id::text, r.provider::text,
               r.refund_type::text, r.status::text, r.requested_amount::text, r.approved_amount::text,
               r.currency, r.reason_code, r.created_at
        FROM edutrust.refunds r{where}
        ORDER BY r.created_at DESC, r.id
        LIMIT {limit + 1}
        """,
        sql_params,
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [_serialize_row(_refund_list_item(r)) for r in rows]
    return {
        "data": items,
        "pagination": {"limit": limit, "next_cursor": items[-1]["refund_id"] if has_more else None, "has_more": has_more},
    }


def get_admin_refund(user_id: str, roles: list[str], refund_id: str, request_id: str | None = None) -> dict:
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    write_event("ADMIN_ACTION", "refund", refund_id, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_REFUND_DETAIL"})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2,
                         metadata={"entity": "refund", "entity_id": refund_id, "request_id": request_id})
    detail = _refund_detail(refund_id)
    events = fetchall(
        """
        SELECT provider_event_id, provider_refund_id, event_type, status::text, received_at, processed_at
        FROM edutrust.payment_provider_events WHERE refund_id=%s ORDER BY received_at
        """,
        [refund_id],
    )
    detail["provider_event_summary"] = _serialize_row_rows(events)
    return detail


# ---- Vertical Slice 9: dispute resolution (CORE — RESOLVED path, nine actions) ----
#
# Baselines: State Machines v1.0 section 11 (transitions/actions/effects/forbidden/audit),
# API Architecture section 19.4 (resolve contract) and section 21.3 (admin list),
# State Machines v1.1 Addendum section 4.1 (overlay — booking/session never DISPUTED),
# PRD section 17 (dispute flow v0), VS9 Implementation Plan v1.0 decisions:
#   P1: two-step refund — resolve creates the REQUESTED refund (dispute-linked); the
#       operator completes it through the existing VS8 approve endpoint with allocation.
#       No allocation field is accepted on the resolve request (contract-pure).
#   P2: REPORT_CORRECTION_REQUIRED is record-only (correction workflow = R14, out of scope).
#   P3: GET /admin/disputes is a dedicated route (SUPPORT/OPS/ADMIN per API 21.3); reads audited.
#   P4: OPS may resolve non-SAFETY refund actions; ADMIN required for SAFETY disputes and
#       for FULL_REFUND after a COMPLETED session (SM section 18.2 ADMIN-override class).
#   P5: REJECTED / CANCELLED outcomes and the UNDER_REVIEW assignment mechanism are DEFERRED
#       (contract gaps — not implemented in VS9).
# Excluded: account actions (R10 — spec UNKNOWN), suspension effects, real provider, production UI.
# Lock order (acyclic, refined per plan section 19 — session locked before payment so the
# no-show path never inverts VS5 payout's session-first order):
#   dispute -> session (no-show actions) -> payment -> booking (inside VS8 create_refund)

DISPUTE_RESOLVE_ACTIONS = {
    "NO_ACTION", "WARNING", "FULL_REFUND", "PARTIAL_REFUND",
    "PAYOUT_BLOCKED", "PAYOUT_RELEASED",
    "TEACHER_NO_SHOW_CONFIRMED", "STUDENT_NO_SHOW_CONFIRMED",
    "REPORT_CORRECTION_REQUIRED",
    # R2 (plan P6 decided): the two account actions (SM §11.4).
    "ACCOUNT_SUSPENSION_RECOMMENDED", "ACCOUNT_SUSPENDED",
}
DISPUTE_REFUND_ACTIONS = {"FULL_REFUND", "PARTIAL_REFUND"}
DISPUTE_NOSHOW_ACTIONS = {
    "TEACHER_NO_SHOW_CONFIRMED": "TEACHER",
    "STUDENT_NO_SHOW_CONFIRMED": "STUDENT",
}
DISPUTE_ACCOUNT_ACTIONS = {"ACCOUNT_SUSPENSION_RECOMMENDED", "ACCOUNT_SUSPENDED"}
DISPUTE_RESOLVABLE_STATUSES = ("OPEN", "UNDER_REVIEW")


def _dispute_resolve_row_for_update(dispute_id: str) -> dict:
    row = fetchone(
        """
        SELECT d.id::text, d.booking_id::text, d.session_id::text, d.payment_id::text,
               d.opened_by_user_id::text, d.category::text, d.status::text, d.priority,
               d.description, d.assigned_admin_user_id::text, d.resolution, d.resolved_at,
               d.created_at, d.updated_at
        FROM edutrust.disputes d WHERE d.id=%s FOR UPDATE
        """,
        [dispute_id],
    )
    if not row:
        raise ApiError("RESOURCE_NOT_FOUND", "Dispute not found.", 404)
    return row


def _linked_payment_for_dispute(dispute: dict) -> dict:
    """Identify the payment a dispute refund must target. The dispute always carries a
    derived booking_id (VS4 open_dispute). The refundable-payment state check itself is
    left to the VS8 create_refund service (do not bypass VS8 validation)."""
    if dispute["payment_id"]:
        payment = fetchone(
            "SELECT id::text, booking_id::text, amount::text, status::text FROM edutrust.payments WHERE id=%s",
            [dispute["payment_id"]],
        )
    else:
        payment = fetchone(
            "SELECT id::text, booking_id::text, amount::text, status::text FROM edutrust.payments "
            "WHERE booking_id=%s ORDER BY created_at DESC LIMIT 1",
            [dispute["booking_id"]],
        )
    if not payment:
        raise ApiError("REFUND_INVALID_STATE", "No payment found for this dispute.", 409, {"detail": "no payment on dispute or booking"})
    return payment


def _dispute_detail_payload(dispute_id: str) -> dict:
    """Response payload for a resolved dispute (VS4/VS8 read shape: access row + party
    names + linked_refunds). No read-audit event here — the resolving operation is
    itself audited (DISPUTE_RESOLVED + ADMIN_ACTION)."""
    row = _dispute_access_row(dispute_id)
    teacher = fetchone("SELECT public_name FROM edutrust.teacher_profiles WHERE id=(SELECT teacher_id FROM edutrust.bookings WHERE id=%s)", [row["booking_id"]])
    student = fetchone("SELECT display_name FROM edutrust.student_profiles WHERE id=(SELECT student_id FROM edutrust.bookings WHERE id=%s)", [row["booking_id"]])
    row["teacher_public_name"] = teacher["public_name"] if teacher else None
    row["student_display_name"] = student["display_name"] if student else None
    linked = fetchall(
        "SELECT id::text AS refund_id, status::text, approved_amount::text, currency FROM edutrust.refunds WHERE dispute_id=%s ORDER BY created_at",
        [dispute_id],
    )
    if linked:
        row["linked_refunds"] = _serialize_row_rows(linked)
    return _serialize_row(row)


def resolve_dispute(user_id: str, roles: list[str], dispute_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    import json
    # The URL converter passes dispute_id as a uuid.UUID; the service normalizes to str
    # once, before the plain-json idempotency canonical (VS8 convention: create_refund /
    # approve_refund stringify their id in the canonical). Every downstream use (row lock,
    # nested create_refund data, path f-string, idempotency resource_id) then sees a str.
    dispute_id = str(dispute_id)
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    resolution = str(data.get("resolution") or "").strip()
    action = str(data.get("action") or "").upper()
    outcome = str(data.get("outcome") or "RESOLVED").upper()
    refund_amount_raw = data.get("refund_amount")
    account_action = data.get("account_action")
    target_user_id = str(data.get("target_user_id")) if data.get("target_user_id") is not None else None
    if outcome not in ("RESOLVED", "REJECTED"):
        raise ApiError("VALIDATION_ERROR", "outcome must be RESOLVED or REJECTED.", 400, {"field": "outcome"})
    if action not in DISPUTE_RESOLVE_ACTIONS:
        raise ApiError("VALIDATION_ERROR", f"action must be one of {sorted(DISPUTE_RESOLVE_ACTIONS)}.", 400, {"actions": sorted(DISPUTE_RESOLVE_ACTIONS)})
    if len(resolution) < 3:
        raise ApiError("VALIDATION_ERROR", "resolution must be at least 3 characters.", 400)
    # R2 (plan P6 decided): account_action is accepted only as a mirror of
    # action (API §19.4 carries both fields; action is operative).
    if account_action is not None:
        account_action = str(account_action).upper()
        if account_action not in DISPUTE_ACCOUNT_ACTIONS or account_action != action:
            raise ApiError("VALIDATION_ERROR", "account_action must match action and be one of the account actions.", 400, {"field": "account_action"})
    if outcome == "REJECTED":
        # SM §11.3 row 4: claim invalid or insufficient evidence — reason
        # recorded, no consequences (R2/plan P5 decided).
        if action != "NO_ACTION":
            raise ApiError("VALIDATION_ERROR", "REJECTED outcome requires action NO_ACTION.", 400, {"field": "action"})
        if refund_amount_raw is not None:
            raise ApiError("VALIDATION_ERROR", "refund_amount is not valid for a REJECTED outcome.", 400)
        if account_action is not None or target_user_id is not None:
            raise ApiError("VALIDATION_ERROR", "account actions are not valid for a REJECTED outcome.", 400)
    refund_amount = None
    if action in DISPUTE_REFUND_ACTIONS:
        refund_amount = _refund_amount(refund_amount_raw, "refund_amount")
    elif refund_amount_raw is not None:
        raise ApiError("VALIDATION_ERROR", "refund_amount is only valid for FULL_REFUND and PARTIAL_REFUND actions.", 400)
    _refund_require_key(idempotency_key)
    canonical = {
        "dispute_id": str(dispute_id),
        "resolution": resolution,
        "action": action,
        "outcome": outcome,
        "refund_amount": str(refund_amount) if refund_amount is not None else None,
        "account_action": account_action,
        "target_user_id": target_user_id,
    }
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = _idempotency_begin("dispute_resolve", user_id, idempotency_key, request_hash, f"/api/v1/admin/disputes/{dispute_id}/resolve")
        if replay:
            return replay["response_body"]
        dispute = _dispute_resolve_row_for_update(dispute_id)
        if dispute["status"] not in DISPUTE_RESOLVABLE_STATUSES:
            raise ApiError("DISPUTE_INVALID_STATE", f"Dispute must be OPEN or UNDER_REVIEW to resolve (current: {dispute['status']}).", 409, {"dispute_status": dispute["status"]})
        # P4: SAFETY disputes require ADMIN (API 19.4).
        if dispute["category"] == "SAFETY" and "ADMIN" not in roles:
            raise ApiError("FORBIDDEN", "SAFETY disputes require ADMIN authority to resolve.", 403)
        # R2 (plan P6 decided): account actions (SM §11.4 ACCOUNT_SUSPENSION_RECOMMENDED /
        # ACCOUNT_SUSPENDED). Target defaults to the dispute's non-opener party and may be
        # overridden with target_user_id — restricted to the two booking parties.
        account_target = None
        if action in DISPUTE_ACCOUNT_ACTIONS:
            parties = fetchone(
                """
                SELECT pp.user_id::text AS parent_user_id, tp.user_id::text AS teacher_user_id
                FROM edutrust.bookings b
                JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id
                JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
                WHERE b.id=%s
                """,
                [dispute["booking_id"]],
            )
            candidates = {parties["parent_user_id"], parties["teacher_user_id"]}
            if target_user_id is None:
                account_target = next(
                    (u for u in (parties["teacher_user_id"], parties["parent_user_id"]) if u != dispute["opened_by_user_id"]),
                    parties["teacher_user_id"],
                )
            elif target_user_id in candidates:
                account_target = target_user_id
            else:
                raise ApiError("VALIDATION_ERROR", "target_user_id must be one of the dispute's parties.", 400, {"field": "target_user_id"})
            if action == "ACCOUNT_SUSPENDED":
                # SM §18.2 / matrix: suspend user is ADMIN-only (R10 primitive).
                if "ADMIN" not in roles:
                    raise ApiError("FORBIDDEN", "ACCOUNT_SUSPENDED requires ADMIN authority.", 403)
                suspend_user(user_id, roles, account_target, resolution, request_id=request_id)
        # Session lock BEFORE payment (lock-order refinement, plan section 19).
        session_row = None
        if dispute["session_id"]:
            if action in DISPUTE_NOSHOW_ACTIONS:
                session_row = fetchone("SELECT id::text, status::text FROM edutrust.sessions WHERE id=%s FOR UPDATE", [dispute["session_id"]])
            else:
                session_row = fetchone("SELECT id::text, status::text FROM edutrust.sessions WHERE id=%s", [dispute["session_id"]])
            if not session_row:
                raise ApiError("RESOURCE_NOT_FOUND", "Dispute session not found.", 404)
        # P4 (SM 18.2): FULL_REFUND after a COMPLETED session is ADMIN-override class.
        if action == "FULL_REFUND" and session_row is not None and session_row["status"] == "COMPLETED" and "ADMIN" not in roles:
            raise ApiError("FORBIDDEN", "Full refund after a completed session requires ADMIN authority.", 403)
        # No-show confirmations: reuse the existing VS3 no-show path only when the
        # session is SCHEDULED (plan section 9); otherwise record-only.
        if action in DISPUTE_NOSHOW_ACTIONS and session_row is not None and session_row["status"] == "SCHEDULED":
            record_session_no_show(user_id, roles, dispute["session_id"], DISPUTE_NOSHOW_ACTIONS[action], request_id=request_id)
        refund_id = None
        refund_detail = None
        if action in DISPUTE_REFUND_ACTIONS:
            payment = _linked_payment_for_dispute(dispute)
            if action == "FULL_REFUND" and refund_amount != Decimal(payment["amount"]):
                raise ApiError("VALIDATION_ERROR", "FULL_REFUND refund_amount must equal the payment amount.", 400, {"payment_amount": payment["amount"], "refund_amount": str(refund_amount)})
            if action == "PARTIAL_REFUND" and refund_amount >= Decimal(payment["amount"]):
                raise ApiError("VALIDATION_ERROR", "PARTIAL_REFUND refund_amount must be less than the payment amount.", 400, {"payment_amount": payment["amount"], "refund_amount": str(refund_amount)})
            # P1 two-step: the VS8 create is nested (savepoint). Any VS8 error
            # (state/over-refund/booking mismatch) rolls back the whole resolution —
            # no half-resolved dispute, no duplicate refund. The deterministic derived
            # key is defense-in-depth against a second refund row for this dispute.
            refund_resp = create_refund(
                user_id, roles, payment["id"],
                {"amount": str(refund_amount), "currency": "DZD", "reason": resolution, "dispute_id": dispute_id},
                idempotency_key=f"dispute-resolve-{dispute_id}",
                request_id=request_id,
            )
            refund_id = refund_resp["refund"]["refund_id"]
            refund_detail = refund_resp["refund"]
        execute(
            "UPDATE edutrust.disputes SET status=%s, resolution=%s, resolved_at=now(), assigned_admin_user_id=%s, updated_at=now() WHERE id=%s",
            [outcome, resolution, user_id, dispute_id],
        )
        write_event("DISPUTE_RESOLVED", "dispute", dispute_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": action, "outcome": outcome, "refund_id": refund_id,
                                                     "account_action": action if action in DISPUTE_ACCOUNT_ACTIONS else None,
                                                     "account_target_user_id": account_target})
        write_event("ADMIN_ACTION", "dispute", dispute_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": f"DISPUTE_{outcome}:{action}", "dispute_id": dispute_id, "refund_id": refund_id, "request_id": request_id})
        # R12/R2: the dispute opener is notified in-app (same tx); REJECTED gets
        # its own copy (SM §11.3 row 4 notification); account recommendations
        # notify OPS/ADMIN triage (row 6/7 notification).
        if outcome == "REJECTED":
            _notify_in_app(dispute["opened_by_user_id"], "DISPUTE_REJECTED", "dispute", dispute_id)
        else:
            _notify_dispute_resolved(dispute_id)
        if action == "ACCOUNT_SUSPENSION_RECOMMENDED":
            _notify_ops_admin_all("ACCOUNT_SUSPENSION_RECOMMENDED", "dispute", dispute_id)
        response = {"dispute": _dispute_detail_payload(dispute_id)}
        if refund_detail is not None:
            response["refund"] = refund_detail
        _idempotency_complete("dispute_resolve", user_id, idempotency_key, 200, response, "dispute", dispute_id)
    return response


def review_dispute(user_id: str, roles: list[str], dispute_id: str, idempotency_key: str | None, request_id: str | None = None) -> dict:
    """R2 (plan P5 decided) — OPEN → UNDER_REVIEW (SM §11.3 row 2: 'Admin
    review action', 'Dispute assigned'). Recorded decision: the acting
    OPS/ADMIN user self-assigns (`assigned_admin_user_id` = actor) — no
    contract exposes an assignee parameter and the column is single-valued.
    From OPEN only (row 2). Event ADMIN_ACTION (row 2). Notification: opener
    'Dispute under review' (row 2 'Status update'). Idempotency-Key optional
    (SM 'Recommended'), enforced for replay when present (open_dispute
    precedent)."""
    import json
    dispute_id = str(dispute_id)
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    request_hash = hashlib.sha256(json.dumps({"dispute_id": dispute_id}, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = None
        if idempotency_key:
            replay = _idempotency_begin("dispute_review", user_id, idempotency_key, request_hash, f"/api/v1/admin/disputes/{dispute_id}/review")
        if replay:
            return replay["response_body"]
        dispute = _dispute_resolve_row_for_update(dispute_id)
        if dispute["status"] != "OPEN":
            raise ApiError("DISPUTE_INVALID_STATE", f"Dispute must be OPEN to start review (current: {dispute['status']}).", 409, {"dispute_status": dispute["status"]})
        execute(
            "UPDATE edutrust.disputes SET status='UNDER_REVIEW', assigned_admin_user_id=%s, updated_at=now() WHERE id=%s",
            [user_id, dispute_id],
        )
        write_event("ADMIN_ACTION", "dispute", dispute_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": "DISPUTE_UNDER_REVIEW", "dispute_id": dispute_id})
        _notify_in_app(dispute["opened_by_user_id"], "DISPUTE_UNDER_REVIEW", "dispute", dispute_id)
        response = {"dispute": _dispute_detail_payload(dispute_id)}
        if idempotency_key:
            _idempotency_complete("dispute_review", user_id, idempotency_key, 200, response, "dispute", dispute_id)
        return response


def cancel_dispute(user_id: str, roles: list[str], dispute_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> dict:
    """R2 (plan P5 decided) — OPEN → CANCELLED (SM §11.3 row 5: 'Opener or
    Admin, except safety rules'). Recorded decisions:
      - authority: the opener (any role) OR an ADMIN — OPS is NOT an authority
        on this transition (matrix row 5 says 'Opener or Admin');
      - from OPEN only (once under review the process is underway — the
        supported exits are resolve/reject);
      - SAFETY disputes can never be cancelled by anyone ('Safety dispute
        cancellation without review' is a forbidden transition, SM §11.6) —
        they must be concluded via the reviewed resolve/reject path (409);
      - reason ≥3 (row 5 'Cancellation reason') stored in `resolution` with
        resolved_at + assigned_admin_user_id = actor (SM §11.7 audit fields;
        the frozen schema has no separate cancel_reason column);
      - payout unblocks via the status trigger (row 5 'Payout may unblock');
      - event ADMIN_ACTION DISPUTE_CANCELLED (row 5);
      - when an ADMIN cancels, the opener is notified 'Dispute cancelled';
        an opener cancelling their own dispute needs no notification (row 5
        notification 'Optional'). Idempotency-Key optional (SM 'Recommended')."""
    import json
    dispute_id = str(dispute_id)
    actor_role = "ADMIN" if "ADMIN" in roles else ("PARENT" if "PARENT" in roles else "TEACHER")
    reason = str(data.get("reason") or "").strip()
    if len(reason) < 3:
        raise ApiError("VALIDATION_ERROR", "reason must be at least 3 characters.", 400, {"field": "reason"})
    request_hash = hashlib.sha256(json.dumps({"dispute_id": dispute_id, "reason": reason}, sort_keys=True).encode()).hexdigest()
    with tx():
        replay = None
        if idempotency_key:
            replay = _idempotency_begin("dispute_cancel", user_id, idempotency_key, request_hash, f"/api/v1/disputes/{dispute_id}/cancel")
        if replay:
            return replay["response_body"]
        dispute = _dispute_resolve_row_for_update(dispute_id)
        if dispute["opened_by_user_id"] != user_id and "ADMIN" not in roles:
            raise ApiError("FORBIDDEN", "Only the dispute opener or an ADMIN can cancel a dispute.", 403)
        if dispute["category"] == "SAFETY":
            raise ApiError("SAFETY_DISPUTE_REQUIRES_REVIEW", "SAFETY disputes cannot be cancelled; they must be concluded by the reviewed resolve/reject path.", 409, {"dispute_status": dispute["status"]})
        if dispute["status"] != "OPEN":
            raise ApiError("DISPUTE_INVALID_STATE", f"Dispute must be OPEN to cancel (current: {dispute['status']}).", 409, {"dispute_status": dispute["status"]})
        execute(
            "UPDATE edutrust.disputes SET status='CANCELLED', resolution=%s, resolved_at=now(), assigned_admin_user_id=%s, updated_at=now() WHERE id=%s",
            [reason, user_id, dispute_id],
        )
        write_event("ADMIN_ACTION", "dispute", dispute_id, actor_user_id=user_id, actor_role=actor_role,
                    request_id=request_id, metadata={"action": "DISPUTE_CANCELLED", "dispute_id": dispute_id, "reason": reason})
        if dispute["opened_by_user_id"] != user_id:
            _notify_in_app(dispute["opened_by_user_id"], "DISPUTE_CANCELLED", "dispute", dispute_id)
        response = {"dispute": _dispute_detail_payload(dispute_id)}
        if idempotency_key:
            _idempotency_complete("dispute_cancel", user_id, idempotency_key, 200, response, "dispute", dispute_id)
        return response


def list_admin_disputes(user_id: str, roles: list[str], params: dict, request_id: str | None = None) -> dict:
    """Admin/OPS/SUPPORT dispute monitoring list (API 21.3; plan P3 — reads audited,
    matching the VS4 dispute-list audit precedent and the API section 21 admin-operation
    audit rule). The UX-patch resolution_action filter is NOT supported (no action
    column in the approved schema — plan P3)."""
    actor_role = "ADMIN" if "ADMIN" in roles else ("OPS" if "OPS" in roles else "SUPPORT")
    write_event("ADMIN_ACTION", "disputes", None, actor_user_id=user_id, actor_role=actor_role,
                request_id=request_id, metadata={"action": "READ_DISPUTE_LIST", "admin_list": True})
    write_security_event("ADMIN_ACCESS", user_id=user_id, severity=2, metadata={"entity": "disputes", "request_id": request_id})
    conds: list[str] = []
    sql_params: list = []
    for field, column, is_int in (("status", "d.status::text", False), ("category", "d.category::text", False), ("priority", "d.priority", True)):
        value = str(params.get(field) or "").strip()
        if value:
            if is_int:
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise ApiError("VALIDATION_ERROR", "priority filter must be an integer between 1 and 5.", 400)
            conds.append(f"{column}=%s")
            sql_params.append(value)
    frm = str(params.get("from") or "").strip()
    to = str(params.get("to") or "").strip()
    if frm:
        conds.append("d.created_at >= %s")
        sql_params.append(frm)
    if to:
        conds.append("d.created_at <= %s")
        sql_params.append(to)
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    cursor = str(params.get("cursor") or "").strip()
    if cursor:
        conds.append("d.created_at < (SELECT created_at FROM edutrust.disputes WHERE id=%s)")
        sql_params.append(cursor)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = fetchall(
        f"""
        SELECT d.id::text, d.booking_id::text, d.session_id::text, d.payment_id::text, d.opened_by_user_id::text,
               d.category::text, d.status::text, d.priority, d.description, d.assigned_admin_user_id::text,
               d.resolution, d.resolved_at, d.created_at,
               tp.public_name AS teacher_public_name, sp.display_name AS student_display_name
        FROM edutrust.disputes d
        JOIN edutrust.bookings b ON b.id=d.booking_id
        JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id
        JOIN edutrust.student_profiles sp ON sp.id=b.student_id
        {where}
        ORDER BY d.created_at DESC
        LIMIT {limit + 1}
        """,
        sql_params,
    )
    has_more = len(rows) > limit
    items = _serialize_row_rows(rows[:limit])
    return {
        "data": items,
        "pagination": {"limit": limit, "next_cursor": items[-1]["id"] if has_more else None, "has_more": has_more},
    }


# ---- DEV Vertical Slice 10: R6 Auth completion (approved: VS10 R6 Implementation
# Authorization v1.0 — D1/D2 locks + D3a baseline) ----
#
# POST /auth/refresh (D1) and POST /auth/revoke-sessions (D2).
# D3a baseline: strict one-use rotation over the EXISTING auth_sessions schema
# (one current hash per session; no previous-hash column, no token history, no
# session family, no schema change). A rotated-out token is unrecoverable as
# "this session's old token" — it fails verification exactly like any unknown
# token (uniform 401). That is the schema-supported extent of API §3.5 bullet 5
# under its own "where supported" clause; the limitation is documented in the
# slice report (compliance note). No security downgrade: the old token is dead
# by hash replacement in the same transaction.

REVOKE_SCOPES = ("CURRENT", "OTHERS", "ALL")


def refresh_tokens(refresh_token: str, request_id: str | None = None) -> dict:
    """POST /api/v1/auth/refresh (D1). Atomically rotate the refresh token of an
    active session; re-issue the access token for the SAME session (sid preserved,
    roles re-read server-side, existing TTL conventions)."""
    if not isinstance(refresh_token, str) or not refresh_token.strip():
        raise ApiError("AUTH_INVALID_REFRESH_TOKEN", "Invalid or expired refresh token.", 401)
    token_hash = hash_token(refresh_token.strip())
    with tx():
        session = fetchone(
            "SELECT id::text, user_id::text, revoked_at, expires_at "
            "FROM edutrust.auth_sessions WHERE refresh_token_hash = %s FOR UPDATE",
            [token_hash],
        )
        # Uniform 401 for every token-validation outcome (D1.5/D3.3): unknown hash,
        # revoked session, expired session, rotated-out (old) token — indistinguishable,
        # no existence oracle (D3.4).
        if not session or session["revoked_at"] is not None or session["expires_at"] <= timezone.now():
            raise ApiError("AUTH_INVALID_REFRESH_TOKEN", "Invalid or expired refresh token.", 401)
        session_id = session["id"]
        user_id = session["user_id"]
        # D1.3: rotation PRESERVES the session's existing expires_at (no extension).
        # §3.5 bullets 2-4: rotate + store new hash + revoke the old token in the SAME
        # transaction (the hash replacement is the old token's invalidation).
        new_token = generate_token()
        execute(
            "UPDATE edutrust.auth_sessions SET refresh_token_hash = %s WHERE id = %s",
            [hash_token(new_token), session_id],
        )
    # No event on successful rotation (D1.6). Access token: existing structure,
    # same sid claim, existing TTL (make_access_token unchanged). Roles re-read
    # server-side (never taken from the prior token).
    roles = get_roles(user_id)
    return {
        "access_token": make_access_token(user_id, roles, session_id),
        "refresh_token": new_token,
        "expires_in": settings.JWT_ACCESS_TTL_SECONDS,
    }


def revoke_sessions(user_id: str, scope: str, current_session_id: str | None, request_id: str | None = None) -> dict:
    """POST /api/v1/auth/revoke-sessions (D2). Self-service only: acts exclusively on
    the CALLER's sessions (ownership enforced server-side; the contract carries no
    user/session-id parameters, so cross-user targeting is structurally impossible).
    Only sessions that actually transition to revoked emit events (D2.3)."""
    if scope not in REVOKE_SCOPES:
        raise ApiError(
            "VALIDATION_ERROR",
            'scope must be one of "CURRENT", "OTHERS", "ALL".',
            400,
            {"scopes": list(REVOKE_SCOPES)},
        )
    with tx():
        if scope == "CURRENT":
            candidates = fetchall(
                "SELECT id::text FROM edutrust.auth_sessions "
                "WHERE id = %s AND user_id = %s AND revoked_at IS NULL FOR UPDATE",
                [current_session_id, user_id],
            )
        elif scope == "OTHERS":
            candidates = fetchall(
                "SELECT id::text FROM edutrust.auth_sessions "
                "WHERE user_id = %s AND id <> %s AND revoked_at IS NULL FOR UPDATE",
                [user_id, current_session_id],
            )
        else:  # ALL
            candidates = fetchall(
                "SELECT id::text FROM edutrust.auth_sessions "
                "WHERE user_id = %s AND revoked_at IS NULL FOR UPDATE",
                [user_id],
            )
        revoked = 0
        for cand in candidates:
            sid = cand["id"]
            # Guarded flip (logout convention); idempotent — a session already revoked
            # by a concurrent call is not re-flipped and emits no duplicate event (D2.4).
            flipped = execute(
                "UPDATE edutrust.auth_sessions SET revoked_at = now() "
                "WHERE id = %s AND user_id = %s AND revoked_at IS NULL",
                [sid, user_id],
            )
            if flipped:
                revoked += 1
                write_security_event(
                    "TOKEN_REVOKED", user_id=user_id, severity=1,
                    metadata={"request_id": request_id, "session_id": sid},
                )
                write_event(
                    "SECURITY_EVENT", "auth_session", sid,
                    actor_user_id=user_id, actor_role=None,
                    request_id=request_id, metadata={"event": "TOKEN_REVOKED"},
                )
    # D2.2: self-count only — no session identifiers, no token values, no details.
    return {"revoked": revoked}


# ---- R7 (VS10 candidate 2) Student Management Completion — Executor A (A1–A3) ----
# Authorization: EduTrust_VS10_R7_Implementation_Authorization_v1.0.md
# (locks D1/D1e, D2, D6, D7, D9; Executor A scope: list / patch / archive only).
#
# Conventions reused (not duplicated):
#  - VS1 ownership no-oracle: uniform 403 STUDENT_ACCESS_DENIED for foreign AND unknown ids.
#  - student-row FOR UPDATE locking — leaf object, acyclic (R7 doc §11).
#  - STUDENT_PROFILE_UPDATED (pre-existing enum value) only on actual transitions
#    (R6 guarded-transition convention, D9); no events for the list read (D9).
# No schema change; no new event values; zero financial surface.

STUDENT_UPDATABLE_FIELDS = (
    "display_name",
    "birth_year",
    "academic_level_id",
    "school_year",
    "primary_goal",
    "preferred_mode",
    "consent_status",
)
TEACHING_MODE_VALUES = ("ONLINE", "IN_PERSON", "HYBRID")
CONSENT_STATUS_VALUES = ("PENDING", "GRANTED", "REVOKED")
BIRTH_YEAR_MIN, BIRTH_YEAR_MAX = 1990, 2035  # §7.3 parity; schema CHECK is the backstop

STUDENT_OBJECT_COLUMNS = """id::text, display_name, birth_year::int, academic_level_id::text,
       school_year, primary_goal, preferred_mode::text, consent_status::text,
       status::text, parent_id::text, created_at, updated_at"""


def _student_parent_profile_id(user_id: str) -> str:
    """Acting parent's profile id (VS1 convention: 403 FORBIDDEN if the JWT user has no parent profile)."""
    parent = fetchone("SELECT id::text FROM edutrust.parent_profiles WHERE user_id = %s", [user_id])
    if not parent:
        raise ApiError("FORBIDDEN", "Parent profile is required.", 403)
    return parent["id"]


def _student_object_row(student_id: str) -> dict:
    """Full student object (the PATCH/DELETE response shape per D1 'updated student object')."""
    row = fetchone(
        f"SELECT {STUDENT_OBJECT_COLUMNS} FROM edutrust.student_profiles WHERE id = %s",
        [student_id],
    )
    if row is None:
        raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
    return row


def list_students(parent_user_id: str, request_id: str | None = None) -> list[dict]:
    """A1 — GET /students (D6): own students only; item = get_student field set + created_at;
    ordered created_at DESC; no pagination; no event (read)."""
    parent_id = _student_parent_profile_id(parent_user_id)
    return fetchall(
        """
        SELECT id::text, display_name, status::text, parent_id::text, created_at
        FROM edutrust.student_profiles
        WHERE parent_id = %s
        ORDER BY created_at DESC
        """,
        [parent_id],
    )


def _validate_student_patch_fields(data: dict) -> dict:
    """D1/D1e — §7.3 validation parity. Returns {field: value} for provided updatable fields
    only; server-owned fields (id, parent_id, status, timestamps) and unknown fields are
    ignored (D1). Explicit null clears a nullable column; NOT NULL fields must be valid."""
    updates: dict = {}
    for key, value in (data or {}).items():
        if key not in STUDENT_UPDATABLE_FIELDS:
            continue
        if key == "display_name":
            text = str(value or "").strip()
            if not text:
                raise ApiError("VALIDATION_ERROR", "display_name must be a non-empty string.", 400, {"field": "display_name"})
            updates["display_name"] = text
        elif key == "birth_year":
            if value is None:
                updates["birth_year"] = None
            elif isinstance(value, bool) or not isinstance(value, int) or not (BIRTH_YEAR_MIN <= value <= BIRTH_YEAR_MAX):
                raise ApiError("VALIDATION_ERROR", f"birth_year must be an integer between {BIRTH_YEAR_MIN} and {BIRTH_YEAR_MAX}.", 400, {"field": "birth_year"})
            else:
                updates["birth_year"] = value
        elif key == "academic_level_id":
            if value is None:
                updates["academic_level_id"] = None
            else:
                try:
                    level_uuid = str(uuid.UUID(str(value)))
                except (ValueError, AttributeError, TypeError):
                    raise ApiError("VALIDATION_ERROR", "academic_level_id must be a UUID.", 400, {"field": "academic_level_id"})
                level = fetchone("SELECT 1 AS ok FROM edutrust.academic_levels WHERE id = %s AND is_active", [level_uuid])
                if not level:
                    raise ApiError("VALIDATION_ERROR", "academic_level_id must reference an active academic level.", 400, {"field": "academic_level_id"})
                updates["academic_level_id"] = level_uuid
        elif key in ("school_year", "primary_goal"):
            if value is None:
                updates[key] = None
            elif not isinstance(value, str) or not value.strip():
                raise ApiError("VALIDATION_ERROR", f"{key} must be a non-empty string.", 400, {"field": key})
            else:
                updates[key] = value
        elif key == "preferred_mode":
            if value is None:
                updates["preferred_mode"] = None
            else:
                mode = str(value).upper()
                if mode not in TEACHING_MODE_VALUES:
                    raise ApiError("VALIDATION_ERROR", "preferred_mode must be ONLINE, IN_PERSON, or HYBRID.", 400, {"field": "preferred_mode"})
                updates["preferred_mode"] = mode
        elif key == "consent_status":
            if value is None:
                raise ApiError("VALIDATION_ERROR", "consent_status must be PENDING, GRANTED, or REVOKED.", 400, {"field": "consent_status"})
            status = str(value).upper()
            if status not in CONSENT_STATUS_VALUES:
                raise ApiError("VALIDATION_ERROR", "consent_status must be PENDING, GRANTED, or REVOKED.", 400, {"field": "consent_status"})
            updates["consent_status"] = status
    return updates


def update_student(parent_user_id: str, student_id: str, data: dict, request_id: str | None = None) -> dict:
    """A2 — PATCH /students/:id (D1): updatable field set per lock D1; server-owned fields are
    ignored if sent; §7.3 validation parity (D1e); last-writer-wins under the student-row lock
    (D1d); STUDENT_PROFILE_UPDATED per actual update (D9). No updatable field provided →
    no-op 200 returning the current row, no event (D1 'ignored if sent' + R6 guarded-transition
    silence)."""
    parent_id = _student_parent_profile_id(parent_user_id)
    updates = _validate_student_patch_fields(data or {})
    with tx():
        student = fetchone(
            """
            SELECT id::text, display_name, status::text, parent_id::text
            FROM edutrust.student_profiles
            WHERE id = %s AND parent_id = %s
            FOR UPDATE
            """,
            [student_id, parent_id],
        )
        if not student:
            raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
        if updates:
            set_parts, params = [], []
            for key, value in updates.items():
                # column → enum-type mapping (preferred_mode column is of type teaching_mode)
                if key == "preferred_mode":
                    set_parts.append("preferred_mode = %s::edutrust.teaching_mode")
                elif key == "consent_status":
                    set_parts.append("consent_status = %s::edutrust.consent_status")
                else:
                    set_parts.append(f"{key} = %s")
                params.append(value)
            set_parts.append("updated_at = now()")
            params.append(student["id"])
            execute(
                f"""
                UPDATE edutrust.student_profiles
                SET {', '.join(set_parts)}
                WHERE id = %s
                """,
                params,
            )
            write_event("STUDENT_PROFILE_UPDATED", "student", student["id"], actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id)
    return _student_object_row(student["id"])


def archive_student(parent_user_id: str, student_id: str, request_id: str | None = None) -> dict:
    """A3 — DELETE /students/:id (D2): soft-archive ACTIVE → ARCHIVED; repeated DELETE is an
    idempotent no-op (200, no second event — R6 guarded-transition convention); the row is
    always retained (no hard delete — bookings RESTRICT FK + minimized-data retention);
    STUDENT_PROFILE_UPDATED on the first transition only (D9)."""
    parent_id = _student_parent_profile_id(parent_user_id)
    with tx():
        student = fetchone(
            """
            SELECT id::text, status::text
            FROM edutrust.student_profiles
            WHERE id = %s AND parent_id = %s
            FOR UPDATE
            """,
            [student_id, parent_id],
        )
        if not student:
            raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
        if student["status"] != "ARCHIVED":
            execute(
                "UPDATE edutrust.student_profiles SET status = 'ARCHIVED'::edutrust.student_status, updated_at = now() WHERE id = %s",
                [student_id],
            )
            write_event("STUDENT_PROFILE_UPDATED", "student", student_id, actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id)
    return _student_object_row(student_id)


# ============================================================
# R7 (VS10 candidate 2) — Executor B: Student Passport + Student Permissions
# Contract: EduTrust_VS10_R7_Implementation_Authorization_v1.0.md
#   (locks D3 passport aggregation, D4 grant, D5 revoke, D7 booking triple, D9 events;
#    idempotency per §10; lock order per §11; API §7.2 uniform no-oracle 403).
# Additive only — no existing function modified; no schema change; no financial surface.
# ============================================================


def _permission_row(permission_id: str) -> dict:
    return fetchone(
        """
        SELECT id::text, student_id::text, parent_id::text, teacher_id::text,
               granted_for_booking_id::text, scope, starts_at, expires_at, revoked_at, created_at
        FROM edutrust.student_permissions WHERE id = %s
        """,
        [permission_id],
    )


def get_student_passport(parent_user_id: str, student_id: str, request_id: str | None = None) -> dict:
    """B1 — GET /students/:id/passport (authorization D3; API §7.4 exact shape).

    Read-only aggregation over the existing VS3-populated sources only (sessions,
    session_reports, student_progress_events; subject names from subjects). MVCC read:
    no locks, no events, no AI-generated claims. Ownership per §7.2: uniform
    no-oracle 403 STUDENT_ACCESS_DENIED for foreign AND unknown student ids.
    D3 mapping: completed_sessions = COUNT(sessions.status COMPLETED) per subject;
    recent_topics = distinct TOPIC_COVERED topics, latest 10 per subject, recency order;
    recurring_weaknesses = topics with >= 2 WEAKNESS_OBSERVED events per subject;
    recent_progress_notes = latest 5 PROGRESS_NOTE + PARTICIPATION_NOTE notes per subject;
    subject_name = subjects.name_en with name_ar fallback.
    """
    parent_id = _student_parent_profile_id(parent_user_id)
    student = fetchone(
        "SELECT id::text FROM edutrust.student_profiles WHERE id = %s AND parent_id = %s",
        [student_id, parent_id],
    )
    if not student:
        raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)

    subjects = fetchall(
        """
        SELECT s.id::text, COALESCE(NULLIF(s.name_en, ''), s.name_ar) AS subject_name
        FROM edutrust.subjects s
        WHERE s.id IN (
            SELECT ses.subject_id FROM edutrust.sessions ses
            WHERE ses.student_id = %s AND ses.status = 'COMPLETED' AND ses.subject_id IS NOT NULL
            UNION
            SELECT sr.subject_id FROM edutrust.session_reports sr
            WHERE sr.student_id = %s AND sr.subject_id IS NOT NULL
            UNION
            SELECT spe.subject_id FROM edutrust.student_progress_events spe
            WHERE spe.student_id = %s AND spe.subject_id IS NOT NULL
        )
        ORDER BY subject_name, s.id
        """,
        [student_id, student_id, student_id],
    )

    completed = {
        r["subject_id"]: r["count"]
        for r in fetchall(
            """
            SELECT subject_id::text, count(*)::int AS count
            FROM edutrust.sessions
            WHERE student_id = %s AND status = 'COMPLETED' AND subject_id IS NOT NULL
            GROUP BY subject_id
            """,
            [student_id],
        )
    }

    topic_rows = fetchall(
        """
        SELECT subject_id::text, topic FROM (
            SELECT DISTINCT ON (subject_id, topic) subject_id, topic, created_at, id
            FROM edutrust.student_progress_events
            WHERE student_id = %s AND event_type = 'TOPIC_COVERED'
              AND subject_id IS NOT NULL AND topic IS NOT NULL
            ORDER BY subject_id, topic, created_at DESC, id DESC
        ) latest
        ORDER BY subject_id, created_at DESC, id DESC
        """,
        [student_id],
    )
    recent_topics: dict[str, list[str]] = {}
    for row in topic_rows:
        bucket = recent_topics.setdefault(row["subject_id"], [])
        if len(bucket) < 10:
            bucket.append(row["topic"])

    weakness_rows = fetchall(
        """
        SELECT subject_id::text, topic
        FROM edutrust.student_progress_events
        WHERE student_id = %s AND event_type = 'WEAKNESS_OBSERVED'
          AND subject_id IS NOT NULL AND topic IS NOT NULL
        GROUP BY subject_id, topic
        HAVING count(*) >= 2
        ORDER BY subject_id, topic
        """,
        [student_id],
    )
    recurring_weaknesses: dict[str, list[str]] = {}
    for row in weakness_rows:
        recurring_weaknesses.setdefault(row["subject_id"], []).append(row["topic"])

    note_rows = fetchall(
        """
        SELECT subject_id::text, note FROM (
            SELECT subject_id, note, created_at, id
            FROM edutrust.student_progress_events
            WHERE student_id = %s AND event_type IN ('PROGRESS_NOTE', 'PARTICIPATION_NOTE')
              AND subject_id IS NOT NULL AND note IS NOT NULL
            ORDER BY subject_id, created_at DESC, id DESC
        ) recent
        ORDER BY subject_id, created_at DESC, id DESC
        """,
        [student_id],
    )
    recent_progress_notes: dict[str, list[str]] = {}
    for row in note_rows:
        bucket = recent_progress_notes.setdefault(row["subject_id"], [])
        if len(bucket) < 5:
            bucket.append(row["note"])

    return {
        "student_id": student_id,
        "subjects": [
            {
                "subject_id": s["id"],
                "subject_name": s["subject_name"],
                "completed_sessions": completed.get(s["id"], 0),
                "recent_topics": recent_topics.get(s["id"], []),
                "recurring_weaknesses": recurring_weaknesses.get(s["id"], []),
                "recent_progress_notes": recent_progress_notes.get(s["id"], []),
            }
            for s in subjects
        ],
    }


def _grant_uuid_or_400(value, field: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ApiError("VALIDATION_ERROR", f"{field} must be a valid UUID.", 400)


def grant_student_permission(parent_user_id: str, student_id: str, data: dict, idempotency_key: str | None, request_id: str | None = None) -> tuple[dict, int]:
    """B2 — POST /students/:id/permissions (authorization D4 + D7; API §7.5).

    Returns (response_body, http_status): 201 on creation; 200 on idempotent replay
    (§10 replay convention). Idempotency reuses _idempotency_begin/_complete verbatim
    with scope 'student_permission_grant'; canonical identity = {student_id, teacher_id,
    scope, granted_for_booking_id, expires_at} (stringified; nulls as null).
    Concurrency (§11): the owning student row is locked FOR UPDATE inside the idempotency
    transaction, so the duplicate-active check serializes C-1/C-2 races with no schema
    change and no unique index. Errors: 403 STUDENT_ACCESS_DENIED uniform (student
    ownership / foreign-parent booking); 400 VALIDATION_ERROR (unknown teacher, unknown
    scope, malformed ids, missing booking, booking-student/teacher mismatch, past or
    unparseable expires_at); 409 DUPLICATE_PERMISSION (active canonical duplicate under a
    different key, D4); 400/409 idempotency classes per §10. Event per D9:
    STUDENT_PROFILE_UPDATED (entity student, actor PARENT) on creation only.
    """
    import json
    from datetime import datetime as _dt
    from datetime import timezone as _dtz

    def _iso(value):
        # Render timestamps exactly as the API envelope renders them, so an idempotent
        # replay (§10: stored body) is byte-identical to the original 201 response.
        return value.isoformat().replace("+00:00", "Z") if value is not None else None

    teacher_raw = data.get("teacher_id")
    scope = str(data.get("scope") or "")
    booking_raw = data.get("granted_for_booking_id")
    expires_raw = data.get("expires_at")

    canonical = {
        "student_id": str(student_id),
        "teacher_id": str(teacher_raw) if teacher_raw else None,
        "scope": scope or None,
        "granted_for_booking_id": str(booking_raw) if booking_raw else None,
        "expires_at": str(expires_raw) if expires_raw else None,
    }
    request_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()

    with tx():
        if not idempotency_key:
            # Same precondition and error class as _idempotency_begin (§10), checked before
            # the student lock so the required-key contract keeps its precedence.
            raise ApiError("IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required.", 400)
        parent_id = _student_parent_profile_id(parent_user_id)
        # §11 lock order: the owning student row is locked FIRST, inside the idempotency
        # transaction — all grants/revokes for one student serialize here, so a concurrent
        # same-key replay observes the COMPLETED idempotency row (200) instead of racing the
        # idempotency INSERT (C-1), and concurrent different-key duplicates serialize to one
        # active row (C-2). student_permissions rows are leaves (no reverse edges — §11).
        student = fetchone(
            "SELECT id::text FROM edutrust.student_profiles WHERE id = %s AND parent_id = %s FOR UPDATE",
            [student_id, parent_id],
        )
        if not student:
            raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
        replay = _idempotency_begin(
            "student_permission_grant", parent_user_id, idempotency_key, request_hash,
            f"/api/v1/students/{student_id}/permissions",
        )
        if replay:
            return replay["response_body"], 200

        if not teacher_raw:
            raise ApiError("VALIDATION_ERROR", "teacher_id and scope are required.", 400)
        if scope != "SESSION_CONTEXT":
            raise ApiError("VALIDATION_ERROR", "scope must be SESSION_CONTEXT.", 400)
        teacher_id = _grant_uuid_or_400(teacher_raw, "teacher_id")
        teacher = fetchone("SELECT id::text FROM edutrust.teacher_profiles WHERE id = %s", [teacher_id])
        if not teacher:
            raise ApiError("VALIDATION_ERROR", "Teacher does not exist.", 400)

        expires_at = None
        if expires_raw:
            try:
                parsed = _dt.fromisoformat(str(expires_raw).replace("Z", "+00:00"))
            except ValueError:
                raise ApiError("VALIDATION_ERROR", "expires_at must be an ISO-8601 timestamp.", 400)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=_dtz.utc)
            if parsed <= timezone.now():
                raise ApiError("VALIDATION_ERROR", "expires_at must be in the future.", 400)
            expires_at = parsed

        granted_for_booking_id = None
        if booking_raw:
            granted_for_booking_id = _grant_uuid_or_400(booking_raw, "granted_for_booking_id")
            booking = fetchone(
                "SELECT id::text, parent_id::text, student_id::text, teacher_id::text FROM edutrust.bookings WHERE id = %s",
                [granted_for_booking_id],
            )
            if not booking:
                raise ApiError("VALIDATION_ERROR", "Booking does not exist.", 400)
            # D7: booking must belong to the acting parent (foreign parent → uniform 403) and
            # match student + teacher server-side (mismatch → 400). No client-supplied trust.
            if booking["parent_id"] != parent_id:
                raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
            if booking["student_id"] != str(student_id) or booking["teacher_id"] != teacher_id:
                raise ApiError("VALIDATION_ERROR", "Booking does not match this student and teacher.", 400)

        duplicate = fetchone(
            """
            SELECT id::text FROM edutrust.student_permissions
            WHERE student_id = %s AND teacher_id = %s AND scope = %s
              AND granted_for_booking_id IS NOT DISTINCT FROM %s
              AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
            """,
            [student_id, teacher_id, scope, granted_for_booking_id],
        )
        if duplicate:
            raise ApiError("DUPLICATE_PERMISSION", "An active permission already exists for this teacher, scope, and booking.", 409)

        permission = fetchone(
            """
            INSERT INTO edutrust.student_permissions
                (student_id, parent_id, teacher_id, granted_for_booking_id, scope, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id::text, student_id::text, parent_id::text, teacher_id::text,
                      granted_for_booking_id::text, scope, starts_at, expires_at, revoked_at, created_at
            """,
            [student_id, parent_id, teacher_id, granted_for_booking_id, scope, expires_at],
        )
        write_event(
            "STUDENT_PROFILE_UPDATED", "student", student_id,
            actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id,
            metadata={"action": "PERMISSION_GRANTED", "permission_id": permission["id"]},
        )
        response = {"permission": {k: (_iso(v) if k in ("starts_at", "expires_at", "revoked_at", "created_at") else v)
                                   for k, v in permission.items()}}
        _idempotency_complete(
            "student_permission_grant", parent_user_id, idempotency_key, 201, response,
            "student_permission", permission["id"],
        )
        return response, 201


def revoke_student_permission(parent_user_id: str, student_id: str, permission_id: str, request_id: str | None = None) -> dict:
    """B3 — DELETE /students/:id/permissions/:permission_id (authorization D5).

    Guarded terminal transition (R6 revoke precedent): no Idempotency-Key; a repeated
    revoke is a 200 no-op with revoked_at unchanged and no second event; foreign,
    unknown, and wrong-student permissions are uniform 403 STUDENT_ACCESS_DENIED
    (§7.2 no oracle). The row is never deleted (UPDATE revoked_at only); re-grant
    creates a new row. §11 lock order: student row first, then the permission row.
    Event per D9: STUDENT_PROFILE_UPDATED (entity student, actor PARENT) on the first
    successful transition only.
    """
    with tx():
        parent_id = _student_parent_profile_id(parent_user_id)
        student = fetchone(
            "SELECT id::text FROM edutrust.student_profiles WHERE id = %s AND parent_id = %s FOR UPDATE",
            [student_id, parent_id],
        )
        if not student:
            raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
        permission = fetchone(
            """
            SELECT id::text, student_id::text, revoked_at
            FROM edutrust.student_permissions WHERE id = %s FOR UPDATE
            """,
            [permission_id],
        )
        if not permission or permission["student_id"] != str(student_id):
            raise ApiError("STUDENT_ACCESS_DENIED", "You do not have access to this student profile.", 403)
        if permission["revoked_at"] is not None:
            return _permission_row(permission_id)  # idempotent no-op — no second event (D5)
        execute(
            "UPDATE edutrust.student_permissions SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
            [permission_id],
        )
        write_event(
            "STUDENT_PROFILE_UPDATED", "student", student_id,
            actor_user_id=parent_user_id, actor_role="PARENT", request_id=request_id,
            metadata={"action": "PERMISSION_REVOKED", "permission_id": permission_id},
        )
        return _permission_row(permission_id)
