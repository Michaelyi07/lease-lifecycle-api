"""Acceptance criteria tests (AC 1-3) verbatim from the order:
1. 续约后新租约起租日等于原到期日次日 (renewal start = day after expiry)
2. 提前终止后对应工位在终止日次日变为空置 (workstation vacant the day after termination)
3. 任一步骤失败时整体回滚 (any failure rolls back the whole operation)
"""
import uuid
from datetime import date, timedelta

from sqlalchemy import select

from lease_lifecycle import rules
from lease_lifecycle.models import (
    Lease,
    LeaseChangeRecord,
    LeaseWorkstation,
    OutboxEvent,
    WorkstationStatusHistory,
)
from lease_lifecycle.service import workstation_status_as_of

TABLES = [
    "workstations",
    "leases",
    "lease_workstations",
    "lease_change_records",
    "workstation_status_history",
    "outbox_events",
]


def row_counts(session) -> dict[str, int]:
    from sqlalchemy import text

    return {
        t: session.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one()
        for t in TABLES
    }


# ------------------------------------------------ AC1: renewal start = end+1 --
def test_c1_renewal_start_equals_day_after_expiry(seed, session_factory, client, monkeypatch):
    calls = []
    real = rules.compute_renewal_terms

    def spy(lease, override=None):
        calls.append(lease.id)
        return real(lease, override)

    monkeypatch.setattr(rules, "compute_renewal_terms", spy)

    resp = client.post(f"/api/v1/leases/{seed['lease_id']}/renewal", json={})
    assert resp.status_code == 201, resp.text
    body = resp.json()

    expected_start = seed["lease_end"] + timedelta(days=1)
    assert body["start_date"] == expected_start.isoformat()

    with session_factory() as session:
        new_lease = session.get(Lease, uuid.UUID(body["new_lease_id"]))
        assert new_lease is not None
        assert new_lease.renewed_from_lease_id == seed["lease_id"]
        assert new_lease.start_date == expected_start
        assert new_lease.status == "active"

        original = session.get(Lease, seed["lease_id"])
        # both leases coexist — contiguity is legal in the half-open range model
        assert original.status == "active"
        assert original.id != new_lease.id

        carried = session.scalars(
            select(LeaseWorkstation).where(LeaseWorkstation.lease_id == new_lease.id)
        ).all()
        assert len(carried) == 2
        assert all(lw.start_date == expected_start for lw in carried)

    # amounts come exclusively from the rule function (stub asserted called)
    assert len(calls) == 1 and calls[0] == seed["lease_id"]


def test_renewal_amounts_come_exclusively_from_rule_function(seed, session_factory, client, monkeypatch):
    from lease_lifecycle.rules import RenewalTerms

    def fake_terms(lease, override=None):
        assert override is None
        return RenewalTerms(
            monthly_rent_cents=999999,
            start_date=lease.end_date + timedelta(days=1),
            end_date=lease.end_date + timedelta(days=366),
        )

    monkeypatch.setattr(rules, "compute_renewal_terms", fake_terms)

    resp = client.post(f"/api/v1/leases/{seed['lease_id']}/renewal", json={})
    assert resp.status_code == 201
    body = resp.json()
    assert body["monthly_rent_cents"] == 999999

    with session_factory() as session:
        new_lease = session.get(Lease, uuid.UUID(body["new_lease_id"]))
        assert new_lease.monthly_rent_cents == 999999
        event = session.scalar(
            select(OutboxEvent).where(OutboxEvent.event_type == "lease.renewed")
        )
        assert event is not None
        assert event.payload["monthly_rent_cents"] == 999999
        assert event.published_at is None  # outbox: published asynchronously


# ------------------------------------ AC2: vacant the day after termination --
def test_c2_workstation_vacant_day_after_termination(seed, session_factory, client):
    termination = date(2026, 6, 15)
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/termination",
        json={"termination_date": termination.isoformat(), "reason": "early move-out"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "terminated"
    assert body["workstations_release_from"] == (termination + timedelta(days=1)).isoformat()

    ws = seed["workstation_ids"][0]
    with session_factory() as session:
        release_row = session.scalar(
            select(WorkstationStatusHistory)
            .where(
                WorkstationStatusHistory.workstation_id == ws,
                WorkstationStatusHistory.status == "available",
            )
            .order_by(WorkstationStatusHistory.effective_from.desc())
        )
        assert release_row is not None
        assert release_row.effective_from == termination + timedelta(days=1)

        # point-in-time: occupied through the termination day, vacant the next day
        assert workstation_status_as_of(session, ws, termination) == "occupied"
        assert workstation_status_as_of(session, ws, termination + timedelta(days=1)) == "available"

        record = session.scalar(
            select(LeaseChangeRecord).where(LeaseChangeRecord.change_type == "termination")
        )
        assert record.termination_date == termination
        assert record.reason == "early move-out"
        # termination month = June 2026 -> days June 1..15 inclusive = 15
        assert record.days_of_use == 15

        lease = session.get(Lease, seed["lease_id"])
        assert lease.status == "terminated"
        assert lease.termination_date == termination

        event = session.scalar(
            select(OutboxEvent).where(OutboxEvent.event_type == "lease.terminated")
        )
        assert event is not None
        assert event.payload["days_of_use_in_termination_month"] == 15


# -------------------------------------------------- AC3: all-or-nothing tx ----
def test_c3_rollback_on_rule_failure(seed, session_factory, client, monkeypatch):
    def boom(lease, termination_date):
        raise RuntimeError("injected rule function failure")

    monkeypatch.setattr(rules, "compute_termination_days_of_use", boom)

    with session_factory() as session:
        before = row_counts(session)

    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/termination",
        json={"termination_date": "2026-06-15", "reason": "early move-out"},
    )
    assert resp.status_code == 500  # nothing persisted on failure

    with session_factory() as session:
        after = row_counts(session)

    # row-level: lease, lease_workstation, change records, status history and
    # outbox are ALL unchanged — not just the HTTP status
    assert before == after


def test_rollback_on_mid_operation_exception_change(seed, session_factory, client, monkeypatch):
    # make a seat vacant first so the conflict check passes and the injected
    # failure happens mid-operation (after conflict validation)
    added = client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_added": [str(seed["workstation_ids"][2])]},
    )
    assert added.status_code == 201

    with session_factory() as session:
        baseline = row_counts(session)

    def boom(lease, added_count, removed_count):
        raise RuntimeError("injected rule failure mid-change")

    monkeypatch.setattr(rules, "compute_change_amount_delta", boom)

    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_removed": [str(seed["workstation_ids"][2])]},
    )
    assert resp.status_code == 500

    with session_factory() as session:
        after = row_counts(session)
    assert baseline == after
