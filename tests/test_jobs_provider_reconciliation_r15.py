"""R15 job 7 (of 8, Planning §11) — Provider reconciliation job.

  POST /api/v1/internal/jobs/provider-reconciliation   OPS/ADMIN

Planning §11: 'Provider reconciliation job | Reconcile payment/refund/payout
provider states | Must be auditable'.

Recorded decisions (2026-08 session instruction — most sensible defaults):
manual OPS/ADMIN trigger (no scheduler in DEV; recurring is R21);
RECONCILIATION = VERIFICATION, not mutation — a read-only cluster-wide
cross-check of the stored business states against the stored provider proof
(PROCESSED rows in payment_provider_events; the DEV mock provider identity
is 'OTHER'; payout proof is the provider_reference set by the mock provider
on success). The job makes NO state changes: corrections stay the manual
paths already approved (job 2 reconciles stale open payments from proof;
reconcile_refund applies out-of-band proof; payout (re-)processing is a
manual act). Every run is audited (ADMIN_ACTION
RUN_PROVIDER_RECONCILIATION_JOB + ADMIN_ACCESS jobs_provider_reconciliation).
"""
import uuid

import django  # noqa: F401
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.test import Client

from tests.test_session_slice_3 import create_completed_session, report_payload
from tests.test_refund_service import seed_ops, seed_support
from tests.test_vertical_slice_1 import post_json

JOB_PATH = "/api/v1/internal/jobs/provider-reconciliation"


def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def audit_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='RUN_PROVIDER_RECONCILIATION_JOB'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_provider_reconciliation'"
    )[0]


def completed_session_with_report():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    ttok = teacher["teacher_auth"]["access_token"]
    res = post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", report_payload(), ttok)
    assert res.status_code == 201, res.content
    return teacher, parent_client, parent_auth, booking_id, payment_id, session_id


def run_job(tok: str) -> dict:
    res = post_json(Client(), JOB_PATH, {}, tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    # Shape: three domains, each with checked/in_flight/mismatches; the
    # total is the sum of the per-domain mismatch lists.
    for dom in ("payment", "refund", "payout"):
        assert set(d[dom]) == {"checked", "in_flight", "mismatches"}, d[dom]
        for m in d[dom]["mismatches"]:
            assert set(m) == {"id", "status", "issue"}, m
    assert d["total_mismatches"] == sum(len(d[x]["mismatches"]) for x in ("payment", "refund", "payout")), d
    return d


def mismatch_ids(dom: dict) -> set:
    return {m["id"] for m in dom["mismatches"]}


def test_clean_states_not_flagged_roles_and_audit():
    t, pc, pa, b, pay, s = completed_session_with_report()
    ptok = pa["access_token"]
    a_base, s_base = audit_count(), security_count()
    assert post_json(Client(), JOB_PATH, {}, ptok).status_code == 403
    assert post_json(Client(), JOB_PATH, {}, seed_support(Client())).status_code == 403
    d = run_job(seed_ops(Client()))
    # Our payment is CONFIRMED with a PROCESSED 'payment.confirmed' proof ->
    # verified, not a mismatch. (The job scans the whole cluster, so assert
    # on our entities, not on global totals.)
    assert pay not in mismatch_ids(d["payment"]), d["payment"]["mismatches"]
    assert d["payment"]["checked"] >= 1
    assert audit_count() == a_base + 1
    assert security_count() == s_base + 1


def test_payment_proof_mismatches_flagged():
    _, pc1, pa1, b1, pay1, s1 = completed_session_with_report()
    _, pc2, pa2, b2, pay2, s2 = completed_session_with_report()
    # pay1: CONFIRMED, but its PROCESSED proof is gone (lost provider event)
    # -> MISSING_CONFIRMED_PROOF.
    sqlx("DELETE FROM edutrust.payment_provider_events WHERE payment_id=%s AND event_type='payment.confirmed'", [pay1])
    # pay2: flipped to FAILED without any 'payment.failed' proof
    # -> MISSING_FAILED_PROOF.
    sqlx("UPDATE edutrust.payments SET status='FAILED', failed_at=now() WHERE id=%s", [pay2])
    d = run_job(seed_ops(Client()))
    m1 = next(m for m in d["payment"]["mismatches"] if m["id"] == pay1)
    assert m1["status"] == "CONFIRMED" and m1["issue"] == "MISSING_CONFIRMED_PROOF"
    m2 = next(m for m in d["payment"]["mismatches"] if m["id"] == pay2)
    assert m2["status"] == "FAILED" and m2["issue"] == "MISSING_FAILED_PROOF"


def _seed_ops_user(client) -> tuple[str, str]:
    """Like tests.test_refund_service.seed_ops but keeps the user id (needed
    for the manual-reconciliation fixture)."""
    ops_id = str(uuid.uuid4())
    email = f"ops-vs8-{uuid.uuid4()}@example.com"
    sqlx("INSERT INTO edutrust.users (id, full_name, email, password_hash) VALUES (%s,'OPS User',%s,%s)",
         [ops_id, email, make_password("StrongPassword123!")])
    sqlx("INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s,'OPS')", [ops_id])
    login = post_json(client, "/api/v1/auth/login", {"identifier": email, "password": "StrongPassword123!"})
    assert login.status_code == 200, login.content
    return ops_id, login.json()["data"]["access_token"]


def test_refund_mismatch_flagged_then_resolved_and_recon_proof_accepted():
    t, pc, pa, b, pay, s = completed_session_with_report()
    t2, pc2, pa2, b2, pay2, s2 = completed_session_with_report()
    ops_id, ops_tok = _seed_ops_user(Client())
    # Refund 1: request + approve -> PROVIDER_PENDING with a PROCESSED
    # 'refund.initiated' event (submission, not a result).
    created = post_json(Client(), f"/api/v1/payments/{pay}/refund",
                        {"amount": "500.00", "currency": "DZD", "reason": "Recon-job refund test"},
                        ops_tok, idem=f"recon-refund-{uuid.uuid4()}")
    assert created.status_code == 201, created.content
    refund_id = created.json()["data"]["refund"]["refund_id"]
    approved = post_json(Client(), f"/api/v1/admin/refunds/{refund_id}/approve",
                         {"approved_amount": "500.00", "teacher_adjustment_amount": "400.00",
                          "platform_adjustment_amount": "100.00"},
                         ops_tok, idem=f"recon-approve-{uuid.uuid4()}")
    assert approved.status_code == 200, approved.content
    assert sql("SELECT status::text FROM edutrust.refunds WHERE id=%s", [refund_id])[0] == "PROVIDER_PENDING"
    # A PROCESSED result event while the refund is still PROVIDER_PENDING =
    # state not advanced despite proof -> PROOF_WITHOUT_STATE.
    prid = sql("SELECT provider_refund_id FROM edutrust.refunds WHERE id=%s", [refund_id])[0]
    ev_id = sql(
        """
        INSERT INTO edutrust.payment_provider_events
          (provider, provider_event_id, provider_refund_id, event_type, status, refund_id, amount, currency, normalized_payload)
        VALUES ('OTHER', %s, %s, 'refund.succeeded', 'RECEIVED', %s, '500.00', 'DZD', '{"provider":"MockPaymentProvider"}'::jsonb)
        RETURNING id::text
        """,
        [f"mock_evt_{uuid.uuid4()}", prid, refund_id],
    )[0]
    sqlx("UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=processing_attempts+1 WHERE id=%s", [ev_id])
    sqlx("UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now() WHERE id=%s", [ev_id])
    d = run_job(ops_tok)
    m = next(m for m in d["refund"]["mismatches"] if m["id"] == refund_id)
    assert m["status"] == "PROVIDER_PENDING" and m["issue"] == "PROOF_WITHOUT_STATE", d["refund"]["mismatches"]
    # Advance the state to match the proof (PROVIDER_PENDING->SUCCEEDED is a
    # legal v1.2 transition; provider_refund_id is set) -> no longer flagged.
    sqlx("UPDATE edutrust.refunds SET status='SUCCEEDED', completed_at=now() WHERE id=%s", [refund_id])
    d2 = run_job(ops_tok)
    assert refund_id not in mismatch_ids(d2["refund"]), d2["refund"]["mismatches"]

    # Refund 2: the manual out-of-band path (reconcile_refund) records
    # reconciliation_source/reference/reconciled_at on the row instead of a
    # provider result event — that IS legitimate proof and must not be
    # flagged.
    # Approving refund 1 moved pay to REFUND_PENDING, so refund 2 needs a
    # different payment (a second completed session).
    created2 = post_json(Client(), f"/api/v1/payments/{pay2}/refund",
                         {"amount": "300.00", "currency": "DZD", "reason": "Recon-job second refund"},
                         ops_tok, idem=f"recon-refund2-{uuid.uuid4()}")
    assert created2.status_code == 201, created2.content
    refund2 = created2.json()["data"]["refund"]["refund_id"]
    approved2 = post_json(Client(), f"/api/v1/admin/refunds/{refund2}/approve",
                          {"approved_amount": "300.00", "teacher_adjustment_amount": "200.00",
                           "platform_adjustment_amount": "100.00"},
                          ops_tok, idem=f"recon-approve2-{uuid.uuid4()}")
    assert approved2.status_code == 200, approved2.content
    sqlx(
        """
        UPDATE edutrust.refunds
        SET status='SUCCEEDED', completed_at=now(),
            reconciliation_source='MANUAL_RECONCILIATION',
            reconciliation_reference=%s,
            reconciled_at=now(), reconciled_by_user_id=%s
        WHERE id=%s
        """,
        [f"bank-statement-ref-{uuid.uuid4().hex[:8]}", ops_id, refund2],
    )
    d3 = run_job(ops_tok)
    assert refund2 not in mismatch_ids(d3["refund"]), d3["refund"]["mismatches"]


def test_payout_reference_mismatches_flagged():
    t1, *_ = completed_session_with_report()
    t2, *_ = completed_session_with_report()
    ops_tok = seed_ops(Client())
    elig = post_json(Client(), "/api/v1/internal/jobs/payout-eligibility", {}, ops_tok)
    assert elig.status_code == 200, elig.content
    p1 = sql("SELECT id::text FROM edutrust.payouts WHERE teacher_id=%s", [t1["teacher_id"]])[0]
    p2 = sql("SELECT id::text FROM edutrust.payouts WHERE teacher_id=%s", [t2["teacher_id"]])[0]
    assert p1 and p2
    # p1: PAID without a provider reference (crash residue / manual slip).
    sqlx("UPDATE edutrust.payouts SET status='PAID', paid_at=now() WHERE id=%s", [p1])
    # p2: PAID with the provider reference the mock provider sets on success.
    sqlx("UPDATE edutrust.payouts SET status='PAID', paid_at=now(), provider_reference=%s WHERE id=%s",
         [f"MOCK-PAYOUT-{p2}", p2])
    d = run_job(ops_tok)
    m = next(m for m in d["payout"]["mismatches"] if m["id"] == p1)
    assert m["status"] == "PAID" and m["issue"] == "MISSING_PROVIDER_REFERENCE", d["payout"]["mismatches"]
    assert p2 not in mismatch_ids(d["payout"]), d["payout"]["mismatches"]
