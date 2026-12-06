from __future__ import annotations

from django.conf import settings
from django.db import connection
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from .audit import write_event, write_security_event
from .db import fetchone
from .errors import ApiError
from .permissions import require_roles
from .services import create_student, get_student, login, logout, register_user

@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def health(request):
    return Response({"data": {"status": "ok"}, "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def ready(request):
    checks = {"database": False, "schema": False, "users_table": False}
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            checks["database"] = cur.fetchone()[0] == 1
            cur.execute("SELECT EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name='edutrust')")
            checks["schema"] = bool(cur.fetchone()[0])
            cur.execute("SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='edutrust' AND table_name='users')")
            checks["users_table"] = bool(cur.fetchone()[0])
    except Exception:
        return Response({"data": {"status": "not_ready", "checks": checks}, "request_id": getattr(request, "request_id", None)}, status=503)
    status = "ready" if all(checks.values()) else "not_ready"
    return Response({"data": {"status": status, "checks": checks}, "request_id": getattr(request, "request_id", None)}, status=200 if status == "ready" else 503)

@api_view(["POST"])
@authentication_classes([])
@permission_classes([])
def register(request):
    data = register_user(request.data or {}, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)

@api_view(["POST"])
@authentication_classes([])
@permission_classes([])
def login_view(request):
    identifier = request.data.get("identifier") or request.data.get("email") or request.data.get("phone_e164") or ""
    data = login(identifier, request.data.get("password") or "", request_id=getattr(request, "request_id", None), user_agent=request.headers.get("User-Agent"), ip_address=request.META.get("REMOTE_ADDR"))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
def logout_view(request):
    if not request.user or not request.user.is_authenticated:
        raise ApiError("AUTH_REQUIRED", "Authentication is required.", 401)
    logout(request.user.id, request.user.session_id, request_id=getattr(request, "request_id", None))
    return Response({"data": {"status": "logged_out"}, "request_id": getattr(request, "request_id", None)})

# ---- DEV Vertical Slice 10: R6 Auth completion views (VS10 R6 Authorization D1/D2) ----

@api_view(["POST"])
@authentication_classes([])
@permission_classes([])
def refresh_view(request):
    from .services import refresh_tokens
    # D1.1: single required field; the endpoint IS the re-authentication (no Bearer required).
    data = refresh_tokens(request.data.get("refresh_token") or "", request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
def revoke_sessions_view(request):
    from .services import revoke_sessions
    if not request.user or not request.user.is_authenticated:
        raise ApiError("AUTH_REQUIRED", "Authentication is required.", 401)
    # D2: self-service — the caller's own sessions only; the current session comes
    # from the verified JWT sid claim (server-derived), never from the request body.
    data = revoke_sessions(request.user.id, request.data.get("scope") or "", request.user.session_id, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("PARENT")
def students_create(request):
    data = create_student(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)

@api_view(["GET"])
@require_roles("PARENT")
def students_detail(request, student_id: str):
    data = get_student(request.user.id, student_id)
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
@require_roles("ADMIN")
def admin_security_events(request):
    # Admin sensitive-ish operational read. Log audit/security event foundation.
    write_security_event("ADMIN_ACCESS", user_id=request.user.id, severity=2, metadata={"path": request.path, "request_id": getattr(request, "request_id", None)})
    write_event("ADMIN_ACTION", "security_events", None, actor_user_id=request.user.id, actor_role="ADMIN", request_id=getattr(request, "request_id", None), metadata={"action": "READ_SECURITY_EVENTS"})
    count = fetchone("SELECT count(*)::int AS count FROM edutrust.security_events")
    return Response({"data": {"count": count["count"]}, "request_id": getattr(request, "request_id", None)})

@api_view(["GET", "PATCH"])
@require_roles("TEACHER")
def teachers_me(request):
    from .services import current_teacher_profile, update_teacher_profile
    if request.method == "GET":
        return Response({"data": current_teacher_profile(request.user.id), "request_id": getattr(request, "request_id", None)})
    data = update_teacher_profile(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# R8 — parent completion (API §6.2–6.3 + PRD §8.1).
@api_view(["GET", "PATCH"])
@require_roles("PARENT")
def parents_me(request):
    from .services import get_parent_me, update_parent_me
    if request.method == "GET":
        return Response({"data": get_parent_me(request.user.id), "request_id": getattr(request, "request_id", None)})
    data = update_parent_me(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("PARENT")
def parents_me_dashboard(request):
    from .services import get_parent_dashboard
    return Response({"data": get_parent_dashboard(request.user.id), "request_id": getattr(request, "request_id", None)})

@api_view(["POST", "GET"])
@require_roles("TEACHER")
def teacher_subjects(request):
    from .services import add_teacher_subject, list_teacher_subjects
    if request.method == "GET":
        return Response({"data": list_teacher_subjects(request.user.id), "request_id": getattr(request, "request_id", None)})
    return Response({"data": add_teacher_subject(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)}, status=201)


# R9 remainder — teacher-subject PATCH/DELETE (API §8.1).
@api_view(["PATCH", "DELETE"])
@require_roles("TEACHER")
def teacher_subject_detail(request, teacher_subject_id: str):
    from .services import update_teacher_subject, deactivate_teacher_subject
    if request.method == "PATCH":
        data = update_teacher_subject(request.user.id, teacher_subject_id, request.data or {},
                                      request_id=getattr(request, "request_id", None))
    else:
        data = deactivate_teacher_subject(request.user.id, teacher_subject_id,
                                          request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["POST", "GET"])
@require_roles("TEACHER")
def teacher_availability_slots(request):
    from .services import create_availability_slot, list_teacher_availability
    if request.method == "GET":
        return Response({"data": list_teacher_availability(request.user.id), "request_id": getattr(request, "request_id", None)})
    return Response({"data": create_availability_slot(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)}, status=201)

@api_view(["POST"])
@require_roles("TEACHER")
def teacher_availability_block(request, slot_id: str):
    from .services import block_unblock_slot
    return Response({"data": block_unblock_slot(request.user.id, slot_id, True, (request.data or {}).get("reason"), request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


# R9 availability rules (API §10.3–10.5) — teacher-scoped recurring rules.
@api_view(["POST", "GET"])
@require_roles("TEACHER")
def teacher_availability_rules(request):
    from .services import create_availability_rule, list_availability_rules
    if request.method == "GET":
        return Response({"data": list_availability_rules(request.user.id), "request_id": getattr(request, "request_id", None)})
    return Response({"data": create_availability_rule(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)}, status=201)


@api_view(["PATCH", "DELETE"])
@require_roles("TEACHER")
def teacher_availability_rule_detail(request, rule_id: str):
    from .services import update_availability_rule, deactivate_availability_rule
    if request.method == "DELETE":
        return Response({"data": deactivate_availability_rule(request.user.id, rule_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})
    return Response({"data": update_availability_rule(request.user.id, rule_id, request.data or {}, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("TEACHER")
def teacher_availability_unblock(request, slot_id: str):
    from .services import block_unblock_slot
    return Response({"data": block_unblock_slot(request.user.id, slot_id, False, (request.data or {}).get("reason"), request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

# Frontend Flow Audit F1: public taxonomy (subject/level IDs for search
# filters and the teacher subject form).
@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def taxonomy(request):
    from .services import public_taxonomy
    return Response({"data": public_taxonomy(), "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def teachers_search(request):
    from .services import search_teachers
    return Response({"data": search_teachers(request.query_params), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
def teachers_match(request):
    from .services import search_teachers
    return Response({"data": search_teachers(request.data or {}), "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def teacher_profile(request, teacher_id: str):
    from .services import teacher_public_profile
    return Response({"data": teacher_public_profile(teacher_id), "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def teacher_trust_profile(request, teacher_id: str):
    from .services import teacher_public_profile
    p = teacher_public_profile(teacher_id)
    return Response({"data": {"teacher_id": teacher_id, "verification_status": p["verification_status"], "identity_verified": p["identity_verified"], "qualifications_verified": p["qualifications_verified"], "completed_sessions_count": p["completed_sessions_count"], "verified_rating": p.get("verified_rating"), "review_count": p.get("review_count"), "attendance_rate": p.get("attendance_rate"), "cancellation_rate": p.get("cancellation_rate")}, "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("PARENT")
def bookings_hold(request):
    from .services import hold_booking
    data = hold_booking(request.user.id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)

@api_view(["POST"])
@require_roles("PARENT")
def bookings_confirm(request, booking_id: str):
    from .services import confirm_booking_dev_mock
    return Response({"data": confirm_booking_dev_mock(request.user.id, booking_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


# R4 — booking cancellation (API §11.6): parent/teacher own booking, OPS/ADMIN override.
@api_view(["POST"])
@require_roles("PARENT", "TEACHER", "OPS", "ADMIN")
def bookings_cancel(request, booking_id: str):
    from .services import cancel_booking
    data = cancel_booking(request.user.id, request.user.roles, booking_id, request.data or {},
                          request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# R5 — booking reschedule (API §11.7 option 1: cancel + new linked booking).
@api_view(["POST"])
@require_roles("PARENT", "TEACHER", "OPS", "ADMIN")
def bookings_reschedule(request, booking_id: str):
    from .services import reschedule_booking
    data = reschedule_booking(request.user.id, request.user.roles, booking_id, request.data or {},
                              request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
def bookings_list(request):
    from .services import list_bookings_for_user
    return Response({"data": list_bookings_for_user(request.user.id, request.user.roles, request.query_params.get("scope")), "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
def bookings_detail(request, booking_id: str):
    from .services import get_booking_for_user
    return Response({"data": get_booking_for_user(request.user.id, request.user.roles, booking_id), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("PARENT")
def payments_initiate(request):
    from .services import initiate_payment
    return Response({"data": initiate_payment(request.user.id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)}, status=201)

@api_view(["GET"])
def payments_detail(request, payment_id: str):
    from .services import get_payment_for_user
    return Response({"data": get_payment_for_user(request.user.id, request.user.roles, payment_id), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("PARENT", "ADMIN")
def payments_mock_succeed(request, payment_id: str):
    from .services import get_payment_for_user, process_mock_provider_event
    # parent/admin access check before DEV mock provider event
    get_payment_for_user(request.user.id, request.user.roles, payment_id)
    data = process_mock_provider_event(payment_id, "payment.confirmed", provider_event_id=(request.data or {}).get("provider_event_id"), force_session_failure=bool((request.data or {}).get("force_session_failure")), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("PARENT", "ADMIN")
def payments_mock_fail(request, payment_id: str):
    from .services import get_payment_for_user, process_mock_provider_event
    get_payment_for_user(request.user.id, request.user.roles, payment_id)
    data = process_mock_provider_event(payment_id, "payment.failed", provider_event_id=(request.data or {}).get("provider_event_id"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
@require_roles("ADMIN")
def admin_payments(request):
    from .services import list_admin_payments
    # A-50 Payment Monitoring: provider/status filters + refund/reconciliation
    # indicators (indicators computed in services; raw payload never exposed).
    return Response({"data": list_admin_payments(request.user.id, request.query_params, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


# ---- R13 (VS10 plan candidate F3) Admin monitoring completion ----
# Architecture API 21.2: GET /admin/bookings (SUPPORT/OPS/ADMIN) and the
# redacted GET /admin/payments/:id (OPS/ADMIN). Reads only; audited in services.
# These three reads back the approved A-49 (Booking Monitoring) and A-50
# (Payment Monitoring) admin screens (High-Fidelity UI Design v1.0): the
# bookings list exposes the active-dispute reference (A-49 dispute column),
# the payments list carries provider/status filters + refund/reconciliation
# indicators (A-50), and the payment detail is the audited redacted drilldown
# for both screens.

@api_view(["GET"])
@require_roles("SUPPORT", "OPS", "ADMIN")
def admin_bookings(request):
    from .services import list_admin_bookings
    result = list_admin_bookings(request.user.id, request.user.roles, request.query_params, request_id=getattr(request, "request_id", None))
    return Response({"data": result["data"], "pagination": result["pagination"], "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_payment_detail(request, payment_id: str):
    from .services import get_admin_payment_detail
    return Response({"data": get_admin_payment_detail(request.user.id, request.user.roles, payment_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


# ---- R12 (VS10 plan candidate F2) In-app notification core ----
# Architecture API 20.4: GET /notifications (own) + POST /notifications/:id/read (own).

@api_view(["GET"])
def notifications_list(request):
    from .services import list_own_notifications
    result = list_own_notifications(request.user.id, request.query_params, request_id=getattr(request, "request_id", None))
    return Response({"data": result["data"], "pagination": result["pagination"], "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
def notifications_mark_read(request, notification_id: str):
    from .services import mark_notification_read
    return Response({"data": mark_notification_read(request.user.id, notification_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


# ---- R15 (notification dispatch job — in-app DEV subset) ----
# Architecture API 20.4: POST /internal/notifications/send-pending
# (Internal/OPS — worker trigger for pending notifications). In DEV the
# 'internal' trigger is a manual OPS/ADMIN command (no separate service
# identity); in-app delivery is in-process, so the worker marks PENDING ->
# DELIVERED (sent_at+delivered_at). Audited; idempotent (status-guarded).
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_notifications_send_pending(request):
    from .services import send_pending_notifications
    result = send_pending_notifications(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# ---- R15 job 1: hold expiry (Planning §11) ----
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Idempotent; audited like the other job triggers.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_expire_held_bookings(request):
    from .services import run_hold_expiry_job
    result = run_hold_expiry_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# R15 job 2 of 8 — Planning §11 'Payment timeout/reconciliation job | Detect
# stale payment pending states | Do not auto-confirm without provider proof'.
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Idempotent; audited like the other job triggers.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_payment_timeout(request):
    from .services import run_payment_timeout_job
    result = run_payment_timeout_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# R15 job 5 of 8 (R16) — Planning §11 'Metrics worker | Recalculate teacher
# trust metrics | Only worker can update derived metrics' (SM §13.4).
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Idempotent (pure recalculation); audited like the other job triggers.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_recalc_trust_metrics(request):
    from .services import run_trust_metrics_job
    result = run_trust_metrics_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# R15 job 6 of 8 — Planning §11 'Payout eligibility job | Identify eligible
# payouts | Include refund exposure and disputes' (SM §12.2/12.3).
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Identification only: creates ELIGIBLE drafts; mock provider execution
# remains a manual OPS/ADMIN act. Idempotent; audited like the other jobs.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_payout_eligibility(request):
    from .services import run_payout_eligibility_job
    result = run_payout_eligibility_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# R15 job 7 of 8 — Planning §11 'Provider reconciliation job | Reconcile
# payment/refund/payout provider states | Must be auditable'.
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Verification only (no state changes — corrections stay the manual paths);
# every run audited.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_provider_reconciliation(request):
    from .services import run_provider_reconciliation_job
    result = run_provider_reconciliation_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# R15 job 8 of 8 — Planning §11 'Cleanup job | Expire idempotency keys /
# sessions per policy | Preserve audit/ledger history'.
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Deletes only expired api_idempotency_keys / auth_sessions rows; the
# audit/ledger tables are never touched. Every run audited.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_cleanup(request):
    from .services import run_cleanup_job
    result = run_cleanup_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# R15 job 3 of 8 — Planning §11 'Slot generation job | Generate concrete
# slots from availability rules | Do not alter booked slots silently'.
# Manual DEV trigger (no scheduler in DEV — recurring execution is R21).
# Insert-only extension of rule-generated slots (never alters existing
# slots); overlaps skipped and reported. Every run audited.
@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def internal_jobs_generate_slots(request):
    from .services import run_slot_generation_job
    result = run_slot_generation_job(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# ---- R10 (VS10 plan candidate) User status admin — Architecture API 21.6 ----
# POST /admin/users/:id/suspend | reactivate — ADMIN only. Suspended users are
# rejected by JWTAuthentication on every authenticated request (immediate
# effect on existing sessions; login already requires status ACTIVE). Audited.
@api_view(["POST"])
@require_roles("ADMIN")
def admin_users_suspend(request, user_id: str):
    from .services import suspend_user
    reason = str((request.data or {}).get("reason") or "").strip() or None
    result = suspend_user(request.user.id, request.user.roles, user_id, reason, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("ADMIN")
def admin_users_reactivate(request, user_id: str):
    from .services import reactivate_user
    reason = str((request.data or {}).get("reason") or "").strip() or None
    result = reactivate_user(request.user.id, request.user.roles, user_id, reason, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("ADMIN")
def admin_users_delete(request, user_id: str):
    from .services import admin_delete_user
    data = admin_delete_user(request.user.id, request.user.roles, user_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# ---- R-AD account deletion (self-service) ----

@api_view(["POST"])
@require_roles("PARENT", "TEACHER", "SUPPORT", "OPS", "ADMIN")
def account_delete(request):
    from .services import delete_own_account
    data = delete_own_account(request.user.id, request.user.roles, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# ---- R10M admin user management (list/detail/update) ----

@api_view(["GET"])
@require_roles("SUPPORT", "OPS", "ADMIN")
def admin_users_list(request):
    from .services import list_admin_users
    result = list_admin_users(request.user.id, request.user.roles, request.query_params, request_id=getattr(request, "request_id", None))
    return Response({"data": result["data"], "pagination": result["pagination"], "request_id": getattr(request, "request_id", None)})


@api_view(["GET", "PATCH"])
@require_roles("SUPPORT", "OPS", "ADMIN")
def admin_users_detail(request, user_id: str):
    from .services import get_admin_user, update_admin_user
    if request.method == "GET":
        result = get_admin_user(request.user.id, request.user.roles, user_id, request_id=getattr(request, "request_id", None))
        return Response({"data": result["data"], "request_id": getattr(request, "request_id", None)})
    # service enforces ADMIN-only for mutations (route is shared with the read)
    result = update_admin_user(request.user.id, request.user.roles, user_id, request.data or {}, request_id=getattr(request, "request_id", None))
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


# ---- R11 (reads-only sub-scope, approved 2026-08) Ledger administration reads ----
# Architecture API 14.5: GET /admin/ledger/transactions + GET /admin/ledger/transactions/:id
# (OPS/ADMIN, audited). POST /admin/ledger/reversals is NOT approved (reversal
# semantics unspecified; financial mutation) and is not implemented.

@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_ledger_transactions(request):
    from .services import list_admin_ledger_transactions
    result = list_admin_ledger_transactions(request.user.id, request.user.roles, request.query_params, request_id=getattr(request, "request_id", None))
    return Response({"data": result["data"], "pagination": result["pagination"], "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_ledger_transaction_detail(request, transaction_id: str):
    from .services import get_admin_ledger_transaction
    return Response({"data": get_admin_ledger_transaction(request.user.id, request.user.roles, transaction_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
@require_roles("ADMIN")
def admin_events(request):
    from .services import list_admin_events
    return Response({"data": list_admin_events(request.user.id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
def sessions_list(request):
    from .services import list_sessions_for_user
    return Response({"data": list_sessions_for_user(request.user.id, request.user.roles), "request_id": getattr(request, "request_id", None)})

@api_view(["GET"])
def sessions_detail(request, session_id: str):
    from .services import get_session_for_user
    return Response({"data": get_session_for_user(request.user.id, request.user.roles, session_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("TEACHER", "ADMIN")
def sessions_start(request, session_id: str):
    from .services import start_session
    return Response({"data": start_session(request.user.id, request.user.roles, session_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("TEACHER", "ADMIN")
def sessions_complete(request, session_id: str):
    from .services import complete_session
    return Response({"data": complete_session(request.user.id, request.user.roles, session_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["POST"])
@require_roles("TEACHER", "ADMIN")
def sessions_no_show(request, session_id: str):
    from .services import record_session_no_show
    return Response({"data": record_session_no_show(request.user.id, request.user.roles, session_id, (request.data or {}).get("no_show_type") or "STUDENT", request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

@api_view(["GET", "POST", "PATCH"])
def sessions_report(request, session_id: str):
    from .services import create_session_report, get_session_report_for_user, update_session_report
    if request.method == "GET":
        return Response({"data": get_session_report_for_user(request.user.id, request.user.roles, session_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})
    if request.method == "PATCH":
        # R14 — report correction (assigned teacher or ADMIN/OPS; audited).
        return Response({"data": update_session_report(request.user.id, request.user.roles, session_id, request.data or {}, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})
    if "TEACHER" not in request.user.roles and "ADMIN" not in request.user.roles:
        from .errors import ApiError
        raise ApiError("FORBIDDEN", "Only the assigned teacher can create this report.", 403)
    return Response({"data": create_session_report(request.user.id, request.user.roles, session_id, request.data or {}, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)}, status=201)

# ---- Vertical Slice 4 views: verified review + basic dispute foundation ----

@api_view(["GET", "POST"])
@require_roles("PARENT", "TEACHER", "ADMIN", "OPS")
def sessions_review(request, session_id: str):
    from .services import create_review, get_review_for_session
    if request.method == "POST":
        if "PARENT" not in request.user.roles:
            from .errors import ApiError
            raise ApiError("FORBIDDEN", "Only the parent of this session can create a review.", 403)
        data = create_review(request.user.id, session_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
        return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)
    return Response({"data": get_review_for_session(request.user.id, request.user.roles, session_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("PARENT", "TEACHER", "ADMIN", "OPS")
def reviews_list(request):
    from .services import list_own_reviews
    return Response({"data": list_own_reviews(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def teacher_reviews(request, teacher_id: str):
    from .services import list_teacher_public_reviews
    return Response({"data": list_teacher_public_reviews(teacher_id), "request_id": getattr(request, "request_id", None)})


@api_view(["GET", "POST"])
@require_roles("PARENT", "TEACHER", "ADMIN", "OPS")
def disputes(request):
    from .services import list_disputes_for_user, open_dispute
    if request.method == "POST":
        if "PARENT" not in request.user.roles and "TEACHER" not in request.user.roles:
            from .errors import ApiError
            raise ApiError("FORBIDDEN", "Only parents and teachers can open disputes.", 403)
        data = open_dispute(request.user.id, request.user.roles, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
        return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)
    if not ({"PARENT", "TEACHER", "ADMIN", "OPS"} & set(request.user.roles)):
        from .errors import ApiError
        raise ApiError("FORBIDDEN", "You do not have permission to view disputes.", 403)
    return Response({"data": list_disputes_for_user(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("PARENT", "TEACHER", "ADMIN", "OPS")
def disputes_detail(request, dispute_id: str):
    from .services import get_dispute_for_user
    return Response({"data": get_dispute_for_user(request.user.id, request.user.roles, dispute_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

# ---- Vertical Slice 5 views: payout lifecycle (MANUAL_OPS / MOCK) ----

@api_view(["GET"])
@require_roles("TEACHER")
def teacher_payouts_list(request):
    from .services import list_payouts_for_teacher
    return Response({"data": list_payouts_for_teacher(request.user.id), "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("TEACHER")
def teacher_payouts_detail(request, payout_id: str):
    from .services import get_payout_for_teacher
    return Response({"data": get_payout_for_teacher(request.user.id, payout_id), "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_payouts_process(request):
    from .services import create_and_process_payout
    data = create_and_process_payout(request.user.id, request.user.roles, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_payouts(request):
    from .services import list_admin_payouts
    return Response({"data": list_admin_payouts(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})

# ---- Vertical Slice 6 views: review moderation ----

@api_view(["GET"])
@require_roles("SUPPORT", "OPS", "ADMIN")
def admin_reviews(request):
    from .services import list_admin_reviews
    return Response({"data": list_admin_reviews(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_reviews_moderate(request, review_id: str):
    from .services import moderate_review
    data = moderate_review(request.user.id, request.user.roles, review_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

# ---- Vertical Slice 7 views: teacher verification ----

@api_view(["GET", "POST"])
@require_roles("TEACHER")
def teacher_verifications(request):
    from .services import list_verifications_for_teacher, submit_verification
    if request.method == "POST":
        data = submit_verification(request.user.id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
        return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)
    return Response({"data": list_verifications_for_teacher(request.user.id), "request_id": getattr(request, "request_id", None)})


# ---------------------------------------------------------------------------
# Verification document upload / access (readiness §3.4)
# ---------------------------------------------------------------------------
@api_view(["POST"])
@require_roles("TEACHER")
def teacher_document_upload(request):
    """POST /teachers/verifications/documents — raw bytes in, one-time token out.

    Raw body (not multipart) keeps the contract simple for a Next.js client and
    avoids a parser dependency; the mime type is sniffed from the bytes anyway,
    so a client-supplied Content-Type can only be *wrong*, never trusted.
    """
    from .services import upload_verification_document

    document_type = request.query_params.get("document_type") or (request.data or {}).get("document_type")
    content = request.body or b""
    if not content:
        raise ApiError("VALIDATION_ERROR", "The request body must contain the file bytes.", 400)
    data = upload_verification_document(
        request.user.id,
        document_type,
        content,
        declared_mime=request.META.get("CONTENT_TYPE"),
        request_id=getattr(request, "request_id", None),
    )
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)


@api_view(["GET"])
@require_roles("ADMIN", "OPS", "SUPPORT")
def admin_teacher_documents(request, teacher_id: str):
    """GET /admin/teachers/:id/documents — every document + a signed URL each."""
    from .services import account_verification_documents_for_admin

    data = account_verification_documents_for_admin(
        request.user.id, request.user.roles, teacher_id,
        request_id=getattr(request, "request_id", None),
    )
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@permission_classes([])
def document_content(request, document_id: str):
    """GET /documents/:id/content?expires=…&sig=…

    Authentication is OPTIONAL but honoured: the default JWT authenticator still
    runs, so a teacher with a bearer token is identified as the owner. A request
    with no Authorization header must not 401 at this layer — the signed URL *is*
    the credential, which is the whole point of linking a temporary handle into a
    new tab. Entitlement is decided inside the service, not here.

    (Note: `@authentication_classes([])` would disable the JWT class, silently
    turning every owner request into an anonymous one — the owner path only works
    because the authenticator stays enabled.)
    """
    from .services import open_document_content

    # Authentication is optional: a valid signature is itself the credential.
    user = getattr(request, "user", None)
    authenticated = bool(user and getattr(user, "is_authenticated", False))
    result = open_document_content(
        user.id if authenticated else None,
        getattr(user, "roles", []) if authenticated else [],
        document_id,
        request.query_params.get("expires"), request.query_params.get("sig"),
        request_id=getattr(request, "request_id", None),
    )
    from django.http import HttpResponse

    response = HttpResponse(result["content"], content_type=result["mime_type"] or "application/octet-stream")
    # these are private identity documents: never cache them anywhere
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = f'inline; filename="{result["filename"]}"'
    return response


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_teachers_pending_verification(request):
    from .services import list_pending_verifications
    return Response({"data": list_pending_verifications(request.user.id, request.user.roles, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_teacher_verifications(request, teacher_id: str):
    from .services import get_verifications_for_admin
    return Response({"data": get_verifications_for_admin(request.user.id, request.user.roles, teacher_id, request_id=getattr(request, "request_id", None)), "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_teacher_verify(request, teacher_id: str):
    from .services import review_verification
    data = review_verification(request.user.id, request.user.roles, teacher_id, (request.data or {}).get("verification_id"), "APPROVED", (request.data or {}).get("reviewer_note"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_teacher_reject(request, teacher_id: str):
    from .services import review_verification
    data = review_verification(request.user.id, request.user.roles, teacher_id, (request.data or {}).get("verification_id"), "REJECTED", (request.data or {}).get("rejection_reason"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

# ---- Vertical Slice 8 views: refund operations (DEV mock only) ----

@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def payments_refund(request, payment_id: str):
    from .services import create_refund
    data = create_refund(request.user.id, request.user.roles, payment_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_refunds(request):
    from .services import list_admin_refunds
    result = list_admin_refunds(request.user.id, request.user.roles, request.query_params, request_id=getattr(request, "request_id", None))
    return Response({"data": result["data"], "pagination": result["pagination"], "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("OPS", "ADMIN")
def admin_refund_detail(request, refund_id: str):
    from .services import get_admin_refund
    data = get_admin_refund(request.user.id, request.user.roles, refund_id, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_refund_approve(request, refund_id: str):
    from .services import approve_refund
    data = approve_refund(request.user.id, request.user.roles, refund_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_refund_reject(request, refund_id: str):
    from .services import reject_refund
    data = reject_refund(request.user.id, request.user.roles, refund_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_refund_cancel(request, refund_id: str):
    from .services import cancel_refund
    data = cancel_refund(request.user.id, request.user.roles, refund_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_refund_mock_succeed(request, refund_id: str):
    from .services import process_mock_refund_result
    data = process_mock_refund_result(request.user.id, request.user.roles, refund_id, "succeeded", provider_event_id=(request.data or {}).get("provider_event_id"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_refund_mock_fail(request, refund_id: str):
    from .services import process_mock_refund_result
    data = process_mock_refund_result(request.user.id, request.user.roles, refund_id, "failed", provider_event_id=(request.data or {}).get("provider_event_id"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_refund_reconcile(request, refund_id: str):
    from .services import reconcile_refund
    data = reconcile_refund(request.user.id, request.user.roles, refund_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})

# ---- Vertical Slice 9 views: dispute resolution (CORE) ----

@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_disputes_resolve(request, dispute_id: str):
    from .services import resolve_dispute
    data = resolve_dispute(request.user.id, request.user.roles, dispute_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# ---- R2 dispute completion (plan P5 decided) ----

@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_disputes_review(request, dispute_id: str):
    from .services import review_dispute
    data = review_dispute(request.user.id, request.user.roles, dispute_id, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("PARENT", "TEACHER", "ADMIN")
def disputes_cancel(request, dispute_id: str):
    from .services import cancel_dispute
    data = cancel_dispute(request.user.id, request.user.roles, dispute_id, request.data or {}, request.headers.get("Idempotency-Key"), request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["GET"])
@require_roles("SUPPORT", "OPS", "ADMIN")
def admin_disputes(request):
    from .services import list_admin_disputes
    result = list_admin_disputes(request.user.id, request.user.roles, request.query_params, request_id=getattr(request, "request_id", None))
    return Response({"data": result["data"], "pagination": result["pagination"], "request_id": getattr(request, "request_id", None)})


# ---- R7 (VS10 candidate 2) Student Management Completion — Executor A views (A1–A3) ----
# Authorization: EduTrust_VS10_R7_Implementation_Authorization_v1.0.md (D1/D2/D6/D9).
# The collection/item routes are combined views: the VS1 methods (POST create, GET detail)
# delegate to the SAME unchanged VS1 service functions with identical responses (behavior
# preservation — regression test T-19); the R7 methods (GET list, PATCH, DELETE) are additive.
# The pre-existing students_create / students_detail view functions remain in place, untouched.

@api_view(["GET", "POST"])
@require_roles("PARENT")
def students_collection(request):
    if request.method == "GET":
        from .services import list_students
        data = list_students(request.user.id, request_id=getattr(request, "request_id", None))
        return Response({"data": data, "request_id": getattr(request, "request_id", None)})
    data = create_student(request.user.id, request.data or {}, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)}, status=201)


@api_view(["GET", "PATCH", "DELETE"])
@require_roles("PARENT")
def students_item(request, student_id: str):
    if request.method == "PATCH":
        from .services import update_student
        data = update_student(request.user.id, student_id, request.data or {}, request_id=getattr(request, "request_id", None))
    elif request.method == "DELETE":
        from .services import archive_student
        data = archive_student(request.user.id, student_id, request_id=getattr(request, "request_id", None))
    else:
        data = get_student(request.user.id, student_id)
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# ============================================================
# R7 (VS10 candidate 2) — Executor B: Student Passport + Student Permissions
# (authorization D3/D4/D5/D7/D9). Additive only — Executor A management views,
# routes, and behavior untouched above.
# ============================================================


@api_view(["GET"])
@require_roles("PARENT")
def students_passport(request, student_id: str):
    from .services import get_student_passport
    data = get_student_passport(request.user.id, student_id, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


@api_view(["POST"])
@require_roles("PARENT")
def students_permissions(request, student_id: str):
    from .services import grant_student_permission
    payload, status = grant_student_permission(
        request.user.id, student_id, request.data or {}, request.headers.get("Idempotency-Key"),
        request_id=getattr(request, "request_id", None),
    )
    return Response({"data": payload, "request_id": getattr(request, "request_id", None)}, status=status)


@api_view(["DELETE"])
@require_roles("PARENT")
def students_permission_item(request, student_id: str, permission_id: str):
    from .services import revoke_student_permission
    data = revoke_student_permission(request.user.id, student_id, permission_id, request_id=getattr(request, "request_id", None))
    return Response({"data": data, "request_id": getattr(request, "request_id", None)})


# ---------------------------------------------------------------------------
# R21 — task scheduler surface (admin Jobs console)
# ---------------------------------------------------------------------------
# Reads are ADMIN/OPS (the same audience as the manual job triggers); enabling,
# pausing resets and cadence changes are audited like every other job action.
@api_view(["GET"])
@require_roles("ADMIN", "OPS")
def admin_jobs(request):
    from . import scheduler
    write_security_event("ADMIN_ACCESS", user_id=request.user.id, severity=2,
                         metadata={"entity": "scheduled_jobs",
                                   "request_id": getattr(request, "request_id", None)})
    return Response({
        "data": {
            "jobs": scheduler.list_jobs(),
            "heartbeat": scheduler.heartbeat_status(),
            "recent_runs": scheduler.recent_runs(limit=50),
            "scheduler_enabled": settings.SCHEDULER_ENABLED,
            "poll_interval_seconds": settings.SCHEDULER_POLL_SECONDS,
        },
        "request_id": getattr(request, "request_id", None),
    })


@api_view(["POST"])
@require_roles("OPS", "ADMIN")
def admin_job_run(request, job_key: str):
    """Run one job now, out of band. Same code path as the scheduler."""
    from . import scheduler
    try:
        result = scheduler.run_job(job_key, trigger="MANUAL", user_id=request.user.id,
                                   roles=request.user.roles,
                                   request_id=getattr(request, "request_id", None))
    except KeyError:
        raise ApiError("NOT_FOUND", "Unknown job.", 404, {"job_key": job_key})
    return Response({"data": result, "request_id": getattr(request, "request_id", None)})


@api_view(["PATCH"])
@require_roles("OPS", "ADMIN")
def admin_job_update(request, job_key: str):
    from . import scheduler
    data = request.data or {}
    request_id = getattr(request, "request_id", None)
    try:
        if "is_enabled" in data:
            result = scheduler.set_enabled(job_key, bool(data["is_enabled"]), request.user.id,
                                           request.user.roles, request_id=request_id)
        elif "interval_seconds" in data:
            result = scheduler.set_interval(job_key, int(data["interval_seconds"]),
                                            request.user.id, request.user.roles,
                                            request_id=request_id)
        elif data.get("action") == "reset":
            result = scheduler.reset_job(job_key, request.user.id, request.user.roles,
                                         request_id=request_id)
        else:
            raise ApiError("VALIDATION_ERROR",
                           "Send is_enabled, interval_seconds, or action=reset.", 400)
    except KeyError:
        raise ApiError("NOT_FOUND", "Unknown job.", 404, {"job_key": job_key})
    except ValueError as exc:
        raise ApiError("VALIDATION_ERROR", str(exc), 400)
    return Response({"data": result, "request_id": request_id})
