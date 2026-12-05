"""R11 (VS10 plan candidate B) — Ledger administration, READS-ONLY sub-scope.

Authority: API Architecture v1.0 14.5 'Suggested endpoints' + owner decision
(2026-08, session): approve the two reads for implementation with the most
sensible scope:
  GET /api/v1/admin/ledger/transactions        OPS/ADMIN — search ledger transactions
  GET /api/v1/admin/ledger/transactions/:id    OPS/ADMIN — view transaction + entries
  POST /api/v1/admin/ledger/reversals          NOT approved (reversal semantics
                                               unspecified; financial mutation) —
                                               remains blocked, not implemented.

Conventions (R13 admin-read precedent): reads audited (ADMIN_ACTION
READ_ADMIN_LEDGER / READ_LEDGER_TRANSACTION + ADMIN_ACCESS security event,
severity 2); list filters transaction_type/status/booking_id/payment_id/
payout_id/from/to + keyset pagination (limit default 20 max 100, cursor).
No writes, no schema change, no new enum values.
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_refund_service import make_confirmed_payment, seed_ops, seed_support, admin_login
from tests.test_refund_booking_transition import create_full_refund_to_provider_pending
from tests.test_vertical_slice_1 import get_json, post_json, auth_user
from tests.test_vertical_slice_5 import completed_with_report, process_payout


def sql(sql: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchone()


def audit_count(action: str, entity: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND entity_type=%s AND metadata->>'action'=%s",
        [entity, action],
    )[0]


def security_access_count(entity: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'=%s",
        [entity],
    )[0]


def seed_roles(client: Client) -> dict:
    parent_client, parent_auth = auth_user("PARENT", "r11")
    teacher_client, teacher_auth = auth_user("TEACHER", "r11t")
    return {
        "parent_tok": parent_auth["access_token"],
        "teacher_tok": teacher_auth["access_token"],
        "support_tok": seed_support(client),
        "ops_tok": seed_ops(client),
        "admin_tok": admin_login(client),
    }


def list_ledger(tok: str, **params) -> tuple[int, dict]:
    client = Client()
    query = "&".join(f"{k}={v}" for k, v in params.items())
    res = get_json(client, f"/api/v1/admin/ledger/transactions?{query}".rstrip("?"), tok)
    return res.status_code, res.json()


def detail_ledger(tok: str, tx_id: str) -> tuple[int, dict]:
    res = get_json(Client(), f"/api/v1/admin/ledger/transactions/{tx_id}", tok)
    return res.status_code, res.json()


def mock_refund_success(client, tok: str, refund_id: str):
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, tok)
    assert r.status_code == 200, r.content
    assert r.json()["data"]["refund_status"] == "SUCCEEDED"


# ---------------------------------------------------------------------------
# role matrix + 404
# ---------------------------------------------------------------------------

def test_ledger_list_role_matrix():
    client = Client()
    roles = seed_roles(client)
    make_confirmed_payment()  # so at least one transaction exists
    for name, tok in (("parent", roles["parent_tok"]), ("teacher", roles["teacher_tok"]), ("support", roles["support_tok"])):
        st, body = list_ledger(tok)
        assert st == 403, (name, st, body)
        assert body["error"]["code"] == "FORBIDDEN"
    for name in ("ops", "admin"):
        st, body = list_ledger(roles[f"{name}_tok"])
        assert st == 200, (name, st, body)
        assert "data" in body and "pagination" in body


def test_ledger_detail_role_matrix_and_404():
    client = Client()
    roles = seed_roles(client)
    _, _, _, _, payment_id, _ = make_confirmed_payment()
    tx_id = sql("SELECT id::text FROM edutrust.ledger_transactions WHERE payment_id=%s ORDER BY created_at LIMIT 1", [payment_id])[0]
    for name, tok in (("parent", roles["parent_tok"]), ("teacher", roles["teacher_tok"]), ("support", roles["support_tok"])):
        st, body = detail_ledger(tok, tx_id)
        assert st == 403, (name, st, body)
        assert body["error"]["code"] == "FORBIDDEN"
    st, body = detail_ledger(roles["ops_tok"], tx_id)
    assert st == 200, body
    assert "transaction" in body["data"] and "entries" in body["data"]
    st, body = detail_ledger(roles["admin_tok"], str(uuid.uuid4()))
    assert st == 404
    assert body["error"]["code"] == "RESOURCE_NOT_FOUND"


# ---------------------------------------------------------------------------
# list: contents, filters, pagination, audit
# ---------------------------------------------------------------------------

def test_ledger_list_contents_filters_pagination_audit():
    client = Client()
    roles = seed_roles(client)
    ops_tok = roles["ops_tok"]

    # payment 1: confirmed -> one PARENT_PAYMENT tx (POSTED, 3 entries:
    # provider clearing / teacher payable / platform revenue)
    _, parent_client_1, _, _, payment_1, _ = make_confirmed_payment()
    tx_pp = sql("SELECT id::text FROM edutrust.ledger_transactions WHERE payment_id=%s AND transaction_type='PARENT_PAYMENT'", [payment_1])[0]
    assert tx_pp

    # refund on payment 1: create + approve -> REFUND DRAFT (no provider success)
    amount_1 = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_1])[0]
    atok = roles["admin_tok"]
    refund_draft = create_full_refund_to_provider_pending(parent_client_1, atok, payment_1, amount_1)
    tx_draft = sql("SELECT id::text FROM edutrust.ledger_transactions WHERE payment_id=%s AND transaction_type='REFUND' AND status='DRAFT'", [payment_1])[0]
    assert tx_draft

    # payment 2: full refund to provider success -> REFUND POSTED
    _, parent_client_2, _, _, payment_2, _ = make_confirmed_payment()
    amount_2 = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_2])[0]
    refund_posted = create_full_refund_to_provider_pending(parent_client_2, atok, payment_2, amount_2)
    mock_refund_success(parent_client_2, atok, refund_posted)
    tx_posted = sql("SELECT id::text FROM edutrust.ledger_transactions WHERE payment_id=%s AND transaction_type='REFUND' AND status='POSTED'", [payment_2])[0]
    assert tx_posted

    # filters scoped to payment 1
    st, body = list_ledger(ops_tok, payment_id=payment_1)
    assert st == 200, body
    ids = {i["id"] for i in body["data"]}
    assert ids == {tx_pp, tx_draft}, body["data"]
    by_id = {i["id"]: i for i in body["data"]}
    assert by_id[tx_pp]["status"] == "POSTED" and by_id[tx_pp]["entry_count"] == 3
    assert by_id[tx_draft]["status"] == "DRAFT"
    # transaction_type + status filters
    st, body = list_ledger(ops_tok, payment_id=payment_1, transaction_type="REFUND", status="DRAFT")
    assert st == 200 and [i["id"] for i in body["data"]] == [tx_draft], body
    st, body = list_ledger(ops_tok, payment_id=payment_1, transaction_type="REFUND", status="POSTED")
    assert st == 200 and body["data"] == [], body
    # the posted refund for payment 2 is findable by payment_id + type
    st, body = list_ledger(ops_tok, payment_id=payment_2, transaction_type="REFUND")
    assert st == 200 and [i["id"] for i in body["data"]] == [tx_posted], body
    # from/to window
    st, body = list_ledger(ops_tok, payment_id=payment_1, **{"from": "2000-01-01T00:00:00Z"})
    assert st == 200 and len(body["data"]) == 2
    st, body = list_ledger(ops_tok, payment_id=payment_1, to="2000-01-01T00:00:00Z")
    assert st == 200 and body["data"] == [] and body["pagination"]["has_more"] is False
    # pagination over payment 1 (2 rows)
    st, body = list_ledger(ops_tok, payment_id=payment_1, limit="1")
    assert st == 200 and len(body["data"]) == 1 and body["pagination"]["has_more"] is True
    cursor = body["pagination"]["next_cursor"]
    assert cursor == body["data"][-1]["id"]
    st, body = list_ledger(ops_tok, payment_id=payment_1, limit="1", cursor=cursor)
    assert st == 200 and len(body["data"]) == 1 and body["pagination"]["has_more"] is False
    assert body["pagination"]["next_cursor"] is None
    # invalid limit falls back to default
    st, body = list_ledger(ops_tok, payment_id=payment_1, limit="abc")
    assert st == 200 and body["pagination"]["limit"] == 20
    # audit: every list call in this function (9) wrote one ADMIN_ACTION + one
    # ADMIN_ACCESS security event (global counters; only this function's suite
    # calls are counted relative to its own calls)
    assert audit_count("READ_ADMIN_LEDGER", "ledger_transactions") >= 9
    assert security_access_count("ledger_transactions") >= 9


# ---------------------------------------------------------------------------
# detail: contents, entries, audit
# ---------------------------------------------------------------------------

def test_ledger_detail_contents_and_audit():
    client = Client()
    roles = seed_roles(client)
    ops_tok = roles["ops_tok"]

    # refund to provider success -> balanced POSTED REFUND tx
    _, parent_client, _, _, payment_id, _ = make_confirmed_payment()
    atok = roles["admin_tok"]
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])[0]
    refund_id = create_full_refund_to_provider_pending(parent_client, atok, payment_id, amount)
    mock_refund_success(parent_client, atok, refund_id)
    tx_id = sql("SELECT id::text FROM edutrust.ledger_transactions WHERE payment_id=%s AND transaction_type='REFUND' AND status='POSTED'", [payment_id])[0]

    before_audit = audit_count("READ_LEDGER_TRANSACTION", "ledger_transaction")
    before_sec = security_access_count("ledger_transaction")
    st, body = detail_ledger(ops_tok, tx_id)
    assert st == 200, body
    data = body["data"]
    t = data["transaction"]
    assert t["id"] == tx_id and t["transaction_type"] == "REFUND" and t["status"] == "POSTED"
    assert t["payment_id"] == payment_id and t["booking_id"]
    entries = data["entries"]
    assert len(entries) >= 2
    debits = sum(float(e["amount"]) for e in entries if e["direction"] == "DEBIT")
    credits = sum(float(e["amount"]) for e in entries if e["direction"] == "CREDIT")
    assert abs(debits - credits) < 1e-9  # double-entry balance
    # platform-allocation refund: provider clearing credited, burden debited
    assert any(e["account_type"] == "PAYMENT_PROVIDER_CLEARING" and e["direction"] == "CREDIT" for e in entries)
    # audit: exactly one detail read
    assert audit_count("READ_LEDGER_TRANSACTION", "ledger_transaction") == before_audit + 1
    assert security_access_count("ledger_transaction") == before_sec + 1


def test_ledger_detail_payout_transaction():
    client = Client()
    roles = seed_roles(client)
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = completed_with_report()
    atok = admin_login(parent_client)
    res = process_payout(parent_client, atok, teacher["teacher_id"], [session_id])
    assert res.status_code == 201, res.content
    payout_id = sql("SELECT id::text FROM edutrust.payouts WHERE teacher_id=%s ORDER BY created_at DESC LIMIT 1",
                    [teacher["teacher_id"]])[0]
    tx_id = sql("SELECT id::text FROM edutrust.ledger_transactions WHERE payout_id=%s AND transaction_type='TEACHER_PAYOUT'", [payout_id])[0]
    assert tx_id
    st, body = detail_ledger(roles["ops_tok"], tx_id)
    assert st == 200, body
    t = body["data"]["transaction"]
    assert t["status"] == "POSTED" and t["payout_id"] == payout_id
    assert len(body["data"]["entries"]) >= 1
