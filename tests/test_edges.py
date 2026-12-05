"""Edge cases promised in the bid and DB-level guarantees."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from lease_lifecycle import rules
from lease_lifecycle.models import (
    Lease,
    LeaseChangeRecord,
    LeaseWorkstation,
    OutboxEvent,
    WorkstationStatusHistory,
)


def _make_lease(session_factory, org_id, site_id, ws_ids, start, end, rent=200000):
    lease_id = uuid.uuid4()
    with session_factory.begin() as session:
        from lease_lifecycle.models import Lease, LeaseWorkstation

        session.add(
            Lease(
                id=lease_id, org_id=org_id, site_id=site_id,
                lessee_name="Fictional Member Co. B",
                start_date=start, end_date=end,
                monthly_rent_cents=rent, status="active",
            )
        )
        session.flush()  # parent before dependent rows (plain-FK ordering)
        for ws in ws_ids:
            session.add(
                LeaseWorkstation(
                    id=uuid.uuid4(), org_id=org_id, site_id=site_id,
                    lease_id=lease_id, workstation_id=ws,
                    start_date=start, end_date=end,
                    occupancy_status="occupied",
                )
            )
    return lease_id


def test_renewing_an_already_renewed_lease_is_rejected(seed, client):
    first = client.post(f"/api/v1/leases/{seed['lease_id']}/renewal", json={})
    assert first.status_code == 201

    second = client.post(f"/api/v1/leases/{seed['lease_id']}/renewal", json={})
    assert second.status_code == 409
    assert second.json()["error"] == "lease_already_renewed"


def test_renewing_a_terminated_lease_is_rejected(seed, client):
    done = client.post(
        f"/api/v1/leases/{seed['lease_id']}/termination",
        json={"termination_date": "2026-06-15", "reason": "early move-out"},
    )
    assert done.status_code == 201

    again = client.post(f"/api/v1/leases/{seed['lease_id']}/renewal", json={})
    assert again.status_code == 409
    assert again.json()["error"] == "lease_not_active"


def test_renewal_with_override_copies_terms_only_when_absent(seed, session_factory, client):
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/renewal",
        json={"monthly_rent_cents": 150000, "term_months": 6},
    )
    assert resp.status_code == 201
    body = resp.json()
    # start unchanged, end = start + 6 months (stub rule)
    assert body["start_date"] == (seed["lease_end"] + timedelta(days=1)).isoformat()
    assert body["end_date"] == "2027-06-30"
    assert body["monthly_rent_cents"] == 150000


def test_terminating_a_lease_whose_term_already_ended_is_rejected(seed, client):
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/termination",
        json={"termination_date": "2027-01-05", "reason": "late notice"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "term_already_ended"


def test_future_termination_date_gets_expiring_status(seed, session_factory, client):
    # a separate lease that extends far beyond the run date so the termination
    # date is in the future relative to it (assumes the test runs before
    # 2027-06-30; if the environment clock passes that, update both dates)
    future_lease = _make_lease(
        session_factory, seed["org_id"], seed["site_id"],
        seed["workstation_ids"][2:3],
        date(2027, 1, 1), date(2027, 12, 31),
    )
    resp = client.post(
        f"/api/v1/leases/{future_lease}/termination",
        json={"termination_date": "2027-06-30", "reason": "planned exit"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "expiring"
    assert body["workstations_release_from"] == "2027-07-01"

    with session_factory() as session:
        lease = session.get(Lease, future_lease)
        assert lease.status == "expiring"
        ws = seed["workstation_ids"][2]
        row = session.scalar(
            select(WorkstationStatusHistory)
            .where(
                WorkstationStatusHistory.workstation_id == ws,
                WorkstationStatusHistory.status == "available",
            )
            .order_by(WorkstationStatusHistory.effective_from.desc())
        )
        assert row.effective_from == date(2027, 7, 1)


def test_reduction_targeting_occupied_seats_rejected_with_conflict_list(seed, client):
    ws_occupied = str(seed["workstation_ids"][0])
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_removed": [ws_occupied]},
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["error"] == "workstation_conflict"
    assert body["conflicting_workstation_ids"] == [ws_occupied]


def test_reduction_of_vacant_seat_allowed_and_recorded(seed, session_factory, client, monkeypatch):
    # expand first: ws[2] joins the lease as a vacant (allocated, not yet used) seat
    add = client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_added": [str(seed["workstation_ids"][2])]},
    )
    assert add.status_code == 201

    calls = []
    real = rules.compute_change_amount_delta

    def spy(lease, added, removed):
        calls.append((added, removed))
        return real(lease, added, removed)

    monkeypatch.setattr(rules, "compute_change_amount_delta", spy)

    # then reduce the vacant seat — allowed because it is not occupied
    reduce = client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_removed": [str(seed["workstation_ids"][2])]},
    )
    assert reduce.status_code == 201
    body = reduce.json()
    assert body["change_type"] == "reduction"
    assert body["workstations_before"] == 3 and body["workstations_after"] == 2
    # amounts exclusively from the rule function: net -1 seat * 120000 cents
    assert body["amount_delta_cents"] == -seed["monthly_rent_cents"]
    assert calls == [(0, 1)]

    with session_factory() as session:
        records = session.scalars(
            select(LeaseChangeRecord).order_by(LeaseChangeRecord.created_at)
        ).all()
        assert [r.change_type for r in records] == ["expansion", "reduction"]
        assert records[0].workstations_added == [str(seed["workstation_ids"][2])]
        assert records[1].workstations_removed == [str(seed["workstation_ids"][2])]


def test_expansion_adds_workstation_status_history_and_change_record(seed, session_factory, client):
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_added": [str(seed["workstation_ids"][3])]},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["change_type"] == "expansion"
    assert body["workstations_after"] == 3
    assert body["amount_delta_cents"] == seed["monthly_rent_cents"]

    with session_factory() as session:
        lw = session.scalar(
            select(LeaseWorkstation).where(
                LeaseWorkstation.workstation_id == seed["workstation_ids"][3]
            )
        )
        assert lw is not None and lw.occupancy_status == "vacant"
        event = session.scalar(
            select(OutboxEvent).where(OutboxEvent.event_type == "lease.changed")
        )
        assert event is not None
        assert event.payload["amount_delta_cents"] == seed["monthly_rent_cents"]


def test_outbox_event_published_per_operation(seed, session_factory, client):
    client.post(f"/api/v1/leases/{seed['lease_id']}/renewal", json={})
    client.post(
        f"/api/v1/leases/{seed['lease_id']}/changes",
        json={"workstations_added": [str(seed["workstation_ids"][2])]},
    )
    with session_factory() as session:
        types = session.scalars(select(OutboxEvent.event_type)).all()
    assert types == ["lease.renewed", "lease.changed"]


def test_exclusion_constraint_blocks_overlapping_workstation_lease(seed, session_factory):
    # DB-level guarantee: an overlapping occupancy for the same workstation
    # violates uq_no_overlapping_workstation_lease, while a contiguous renewal
    # row (starting the day after expiry) is legal by design
    from lease_lifecycle.models import LeaseWorkstation

    overlap = uuid.uuid4()
    with pytest.raises(IntegrityError):
        with session_factory.begin() as session:
            session.add(
                LeaseWorkstation(
                    id=overlap, org_id=seed["org_id"], site_id=seed["site_id"],
                    lease_id=seed["lease_id"],
                    workstation_id=seed["workstation_ids"][0],
                    start_date=date(2026, 6, 1), end_date=date(2026, 8, 1),
                    occupancy_status="occupied",
                )
            )

    # contiguous range is accepted
    with session_factory.begin() as session:
        session.add(
            LeaseWorkstation(
                id=uuid.uuid4(), org_id=seed["org_id"], site_id=seed["site_id"],
                lease_id=seed["lease_id"],
                workstation_id=seed["workstation_ids"][0],
                start_date=date(2027, 1, 1), end_date=date(2027, 6, 30),
                occupancy_status="occupied",
            )
        )


def test_unknown_lease_returns_404(client):
    resp = client.post(
        f"/api/v1/leases/{uuid.uuid4()}/renewal", json={}
    )
    assert resp.status_code == 404


def test_termination_date_before_lease_start_rejected(seed, client):
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/termination",
        json={"termination_date": "2025-12-31", "reason": "impossible"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "term_before_start"


def test_workstation_really_leasable_from_day_after_termination(seed, session_factory, client):
    """AC2 mechanism proof: after termination the exclusion-constraint range
    shrinks so the seat can actually be leased again from termination+1
    (not just a history row)."""
    termination = date(2026, 6, 15)
    resp = client.post(
        f"/api/v1/leases/{seed['lease_id']}/termination",
        json={"termination_date": termination.isoformat(), "reason": "early move-out"},
    )
    assert resp.status_code == 201

    from lease_lifecycle.models import Lease, LeaseWorkstation

    ws = seed["workstation_ids"][0]
    new_lease_id = uuid.uuid4()

    # the very next day the seat is leasable by a new lease (DB-level)
    with session_factory.begin() as session:
        session.add(
            Lease(
                id=new_lease_id, org_id=seed["org_id"], site_id=seed["site_id"],
                lessee_name="Fictional Member Co. C",
                start_date=termination + timedelta(days=1),
                end_date=date(2027, 6, 30),
                monthly_rent_cents=90000, status="active",
            )
        )
        session.flush()
        session.add(
            LeaseWorkstation(
                id=uuid.uuid4(), org_id=seed["org_id"], site_id=seed["site_id"],
                lease_id=new_lease_id, workstation_id=ws,
                start_date=termination + timedelta(days=1),
                end_date=date(2027, 6, 30),
                occupancy_status="occupied",
            )
        )
    with session_factory() as session:
        assert session.get(Lease, new_lease_id) is not None

    # one day earlier (the termination day itself) it is still occupied
    with pytest.raises(IntegrityError):
        with session_factory.begin() as session:
            session.add(
                LeaseWorkstation(
                    id=uuid.uuid4(), org_id=seed["org_id"], site_id=seed["site_id"],
                    lease_id=new_lease_id, workstation_id=seed["workstation_ids"][1],
                    start_date=termination,  # overlaps [start, termination+1)
                    end_date=date(2027, 6, 30),
                    occupancy_status="occupied",
                )
            )
