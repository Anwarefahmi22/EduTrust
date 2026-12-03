"""R15 job 6 (of 8, Planning §11) — Payout eligibility job.

  POST /api/v1/internal/jobs/payout-eligibility   OPS/ADMIN

Planning §11: 'Payout eligibility job | Identify eligible payouts | Include
refund exposure and disputes'. Planning §10.5: 'gross_teacher_payable -
refund exposure from APPROVED/PROVIDER_PENDING/SUCCEEDED - other
deductions = net_teacher_payable'. SM §12.2/12.3: session eligibility
(COMPLETED + report + CONFIRMED payment + no OPEN/UNDER_REVIEW dispute) and
the PENDING->ELIGIBLE authority (PayoutService).

Recorded decisions (2026-08 session instruction — most sensible defaults):
manual OPS/ADMIN trigger (no scheduler in DEV; recurring is R21);
IDENTIFICATION ONLY — creates ELIGIBLE drafts (payouts + payout_items +
DRAFT TEACHER_PAYOUT ledger + PAYOUT_ELIGIBLE event, the creation half of
the existing manual flow) but never PROCESSING/PAID (mock execution stays a
manual act); eligibility = the exact SM §12.2 + Addendum 10.5 rules reused
from _payout_ineligibility_reasons (incl. the disputes check) + net>0 from
_calculate_session_net (refund exposure included); the DB trigger
validate_payout_item_eligibility stays the final guard; idempotent via
payout_items.session_id existence (no cancel path exists, items are
permanent).
"""
import uuid
from decimal import Decimal

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_session_slice_3 import create_completed_session, report_payload
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json

JOB_PATH = "/api/v1/internal/jobs/payout-eligibility"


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
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='RUN_PAYOUT_ELIGIBILITY_JOB'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_payout_eligibility'"
    )[0]


def payout_eligible_count(event: str = "PAYOUT_ELIGIBLE") -> int:
    return sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type=%s", [event])[0]


def completed_session_with_report():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    ttok = teacher["teacher_auth"]["access_token"]
    res = post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", report_payload(), ttok)
    assert res.status_code == 201, res.content
    return teacher, parent_client, parent_auth, booking_id, payment_id, session_id


def run_job(tok: str):
    res = post_json(Client(), JOB_PATH, {}, tok)
    assert res.status_code == 200, res.content
    return res.json()["data"]


def expected_net(booking_id: str) -> Decimal:
    price, bps = sql(
        "SELECT price_amount, platform_commission_bps FROM edutrust.bookings WHERE id=%s", [booking_id]
    )
    price = Decimal(str(price))
    commission = (price * Decimal(str(bps)) / Decimal("10000")).quantize(Decimal("0.01"))
    return price - commission


def insert_partial_approved_refund(payment_id: str, booking_id: str, approved: Decimal,
                                   teacher_adj: Decimal, platform_adj: Decimal) -> None:
    # Direct source-of-truth insertion (the full request/approve flow is
    # covered by the VS8 refund tests); trigger-enforced invariants:
    # approved < payment amount for PARTIAL, allocation sums to approved.
    sqlx(
        """
        INSERT INTO edutrust.refunds
          (payment_id, booking_id, provider, refund_type, status, requested_amount, approved_amount,
           teacher_adjustment_amount, platform_adjustment_amount, currency, reason, reason_code,
           idempotency_key, approved_by_role, approved_at)
        VALUES (%s, %s, 'OTHER', 'PARTIAL', 'APPROVED', %s, %s, %s, %s, 'DZD',
                'Test partial refund (payout job)', 'TEST_PARTIAL', %s, 'ADMIN', now())
        """,
        [payment_id, booking_id, approved, approved, teacher_adj, platform_adj, f"test-refund-{uuid.uuid4()}"],
    )


def test_job_creates_eligible_drafts_with_net_and_ledger():
    t1, p1c, p1a, b1, pay1, s1 = completed_session_with_report()
    t2, p2c, p2a, b2, pay2, s2 = completed_session_with_report()
    ev_base = payout_eligible_count()
    # The job scans the WHOLE cluster (other tests' completed sessions with
    # reports are also eligible), so assert on our teachers' payouts, not
    # global counts.
    d = run_job(seed_ops(Client()))
    assert d["payouts_created"] >= 2 and d["sessions_identified"] >= 2, d
    by_teacher = {p["teacher_id"]: p for p in d["payouts"]}
    assert set(by_teacher) >= {t1["teacher_id"], t2["teacher_id"]}
    for teacher_id, booking, session in ((t1["teacher_id"], b1, s1), (t2["teacher_id"], b2, s2)):
        payout_entry = by_teacher[teacher_id]
        row = sql("SELECT status::text, amount, eligible_at, paid_at FROM edutrust.payouts WHERE id=%s", [payout_entry["payout_id"]])
        status, amount, eligible_at, paid_at = row
        assert status == "ELIGIBLE" and eligible_at is not None and paid_at is None  # identification only
        assert Decimal(str(amount)) == expected_net(booking)
        item = sql("SELECT session_id::text, amount FROM edutrust.payout_items WHERE payout_id=%s", [payout_entry["payout_id"]])
        assert item[0] == session and Decimal(str(item[1])) == expected_net(booking)
        # DRAFT ledger, balanced, unposted (posted only on a successful PAID).
        ledger = sql(
            "SELECT lt.transaction_type::text, lt.status::text, "
            "SUM(le.amount) FILTER (WHERE le.direction='DEBIT') AS debits, "
            "SUM(le.amount) FILTER (WHERE le.direction='CREDIT') AS credits "
            "FROM edutrust.ledger_transactions lt JOIN edutrust.ledger_entries le ON le.ledger_transaction_id=lt.id "
            "WHERE lt.payout_id=%s GROUP BY 1,2",
            [payout_entry["payout_id"]],
        )
        assert ledger[0] == "TEACHER_PAYOUT" and ledger[1] == "DRAFT"
        assert Decimal(str(ledger[2])) == Decimal(str(ledger[3])) == Decimal(str(amount))
    assert payout_eligible_count() >= ev_base + 2


def test_open_dispute_blocks_until_resolved():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = completed_session_with_report()
    ptok = parent_auth["access_token"]
    # Parent opens a dispute on the session (the 'disputes' part of the spec).
    opened = post_json(parent_client, "/api/v1/disputes",
                       {"session_id": session_id, "category": "SESSION_QUALITY", "description": "Payout-job dispute test"},
                       ptok, idem=f"dispute-{uuid.uuid4()}")
    assert opened.status_code == 201, opened.content
    d = run_job(seed_ops(Client()))
    # The disputed session is excluded: no payout item for it, and no payout
    # draft created for our teacher this run.
    assert sql("SELECT count(*)::int FROM edutrust.payout_items WHERE session_id=%s", [session_id])[0] == 0
    assert teacher["teacher_id"] not in {p["teacher_id"] for p in d["payouts"]}
    # Resolve the dispute -> the session becomes eligible on the next run.
    sqlx("UPDATE edutrust.disputes SET status='RESOLVED', resolution='Test resolution', resolved_at=now() "
         "WHERE session_id=%s AND status IN ('OPEN','UNDER_REVIEW')", [session_id])
    d2 = run_job(seed_ops(Client()))
    entry = next((p for p in d2["payouts"] if p["teacher_id"] == teacher["teacher_id"]), None)
    assert entry is not None, d2
    item = sql("SELECT session_id::text FROM edutrust.payout_items WHERE payout_id=%s", [entry["payout_id"]])
    assert item[0] == session_id


def test_refund_exposure_reduces_net_and_zero_net_is_skipped():
    # T1: partial APPROVED refund -> net reduced by the teacher's share.
    t1, p1c, p1a, b1, pay1, s1 = completed_session_with_report()
    net1 = expected_net(b1)
    insert_partial_approved_refund(pay1, b1, Decimal("500.00"), Decimal("400.00"), Decimal("100.00"))
    # T2: exposure >= gross -> NET_PAYABLE_ZERO skip (no draft created).
    t2, p2c, p2a, b2, pay2, s2 = completed_session_with_report()
    gross2 = expected_net(b2)
    price2 = Decimal(str(sql("SELECT price_amount FROM edutrust.bookings WHERE id=%s", [b2])[0]))
    assert gross2 < price2  # commission > 0 in the DEV seed
    insert_partial_approved_refund(pay2, b2, gross2 + Decimal("100.00"), gross2 + Decimal("100.00"), Decimal("0.00"))
    d = run_job(seed_ops(Client()))
    by_teacher = {p["teacher_id"]: p for p in d["payouts"]}
    # T1: draft created with the exposure reduced from the net.
    assert t1["teacher_id"] in by_teacher, d
    entry = by_teacher[t1["teacher_id"]]
    amount = Decimal(str(sql("SELECT amount FROM edutrust.payouts WHERE id=%s", [entry["payout_id"]])[0]))
    assert amount == net1 - Decimal("400.00"), (amount, net1)
    # T2: zero (negative) net -> skipped, no draft, no item.
    assert t2["teacher_id"] not in by_teacher, d
    assert d["skipped"].get("NET_PAYABLE_ZERO", 0) >= 1, d
    assert sql("SELECT count(*)::int FROM edutrust.payout_items WHERE session_id=%s", [s2])[0] == 0


def test_idempotent_rerun():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = completed_session_with_report()
    d1 = run_job(seed_ops(Client()))
    assert teacher["teacher_id"] in {p["teacher_id"] for p in d1["payouts"]}
    assert sql("SELECT count(*)::int FROM edutrust.payout_items WHERE session_id=%s", [session_id])[0] == 1
    d2 = run_job(seed_ops(Client()))
    # The session now has a payout_item -> no longer eligible; no new draft
    # for our teacher.
    assert teacher["teacher_id"] not in {p["teacher_id"] for p in d2["payouts"]}, d2
    assert sql("SELECT count(*)::int FROM edutrust.payouts WHERE teacher_id=%s", [teacher["teacher_id"]])[0] == 1


def test_role_matrix_and_audit():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = completed_session_with_report()
    ptok = parent_auth["access_token"]
    ttok = teacher["teacher_auth"]["access_token"]
    a_base, s_base = audit_count(), security_count()
    assert post_json(parent_client, JOB_PATH, {}, ptok).status_code == 403
    assert post_json(teacher["teacher_client"], JOB_PATH, {}, ttok).status_code == 403
    assert post_json(Client(), JOB_PATH, {}, seed_support(Client())).status_code == 403
    for tok in (seed_ops(Client()), admin_login(Client())):
        run_job(tok)
    assert audit_count() == a_base + 2
    assert security_count() == s_base + 2
