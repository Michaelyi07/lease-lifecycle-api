"""Lease lifecycle service — renewal, change, termination.

Every operation runs inside ONE database transaction: the lease write, the
lease_workstation changes, the change record, the workstation status history
and the outbox events commit together or not at all. The caller owns the
transaction boundaries (routes use `with session.begin()`; on any exception
the session rolls back and nothing is persisted).

Amounts are never computed here: they come exclusively from the rule functions
in `lease_lifecycle.rules` (S1-RULE stub interface).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from . import rules
from .models import (
    Lease,
    LeaseChangeRecord,
    LeaseWorkstation,
    OutboxEvent,
    Workstation,
    WorkstationStatusHistory,
)


class LeaseNotFoundError(Exception):
    pass


class LeaseAlreadyRenewedError(Exception):
    """The lease already has a successor renewal (chain integrity)."""


class LeaseNotActiveError(Exception):
    pass


class TermAlreadyEndedError(Exception):
    """Termination date lies after the lease's term already ended."""


class TermBeforeStartError(Exception):
    """Termination date lies before the lease even started."""


class WorkstationConflictError(Exception):
    def __init__(self, conflicting_workstation_ids: list[str]):
        self.conflicting_workstation_ids = conflicting_workstation_ids
        super().__init__(
            "reduction targets currently occupied workstations: "
            + ",".join(conflicting_workstation_ids)
        )


class WorkstationAlreadyOnLeaseError(Exception):
    pass


def _get_lease(session, lease_id: uuid.UUID, *, lock: bool = False) -> Lease:
    stmt = select(Lease).where(Lease.id == lease_id)
    if lock:
        stmt = stmt.with_for_update()
    lease = session.scalar(stmt)
    if lease is None or lease.deleted_at is not None:
        raise LeaseNotFoundError(f"lease {lease_id} not found")
    return lease


def _publish(session, event_type: str, aggregate_id, payload: dict, *,
             org_id, site_id) -> None:
    session.add(
        OutboxEvent(event_type=event_type, aggregate_id=aggregate_id,
                    payload=payload, org_id=org_id, site_id=site_id)
    )


# ---------------------------------------------------------------- renewal ----
def renew_lease(
    session,
    lease_id: uuid.UUID,
    override: dict | None = None,
    created_by: uuid.UUID | None = None,
) -> Lease:
    lease = _get_lease(session, lease_id, lock=True)

    if lease.status == "terminated":
        raise LeaseNotActiveError("cannot renew a terminated lease")
    successor = session.scalar(
        select(Lease.id).where(Lease.renewed_from_lease_id == lease.id)
    )
    if successor is not None:
        raise LeaseAlreadyRenewedError(
            f"lease {lease_id} has already been renewed (successor {successor})"
        )

    # amounts exclusively from the rule function
    terms = rules.compute_renewal_terms(lease, override)

    workstations = list(
        session.scalars(
            select(LeaseWorkstation).where(
                LeaseWorkstation.lease_id == lease.id,
                LeaseWorkstation.deleted_at.is_(None),
            )
        )
    )

    new_lease = Lease(
        org_id=lease.org_id,
        site_id=lease.site_id,
        created_by=created_by,
        lessee_name=lease.lessee_name,
        start_date=terms.start_date,
        end_date=terms.end_date,
        monthly_rent_cents=terms.monthly_rent_cents,
        status="active",
        renewed_from_lease_id=lease.id,
    )
    session.add(new_lease)
    session.flush()

    for lw in workstations:
        session.add(
            LeaseWorkstation(
                org_id=lease.org_id,
                site_id=lease.site_id,
                created_by=created_by,
                lease_id=new_lease.id,
                workstation_id=lw.workstation_id,
                start_date=terms.start_date,
                end_date=terms.end_date,
                occupancy_status=lw.occupancy_status,
            )
        )
        session.add(
            WorkstationStatusHistory(
                org_id=lease.org_id,
                site_id=lease.site_id,
                created_by=created_by,
                workstation_id=lw.workstation_id,
                lease_id=new_lease.id,
                status="occupied",
                effective_from=terms.start_date,
            )
        )

    _publish(
        session,
        "lease.renewed",
        new_lease.id,
        {
            "original_lease_id": str(lease.id),
            "new_lease_id": str(new_lease.id),
            "start_date": terms.start_date.isoformat(),
            "end_date": terms.end_date.isoformat(),
            "monthly_rent_cents": terms.monthly_rent_cents,
        },
        org_id=lease.org_id,
        site_id=lease.site_id,
    )
    return new_lease


# ------------------------------------------------- expansion / reduction ----
def change_workstations(
    session,
    lease_id: uuid.UUID,
    workstations_added: list[uuid.UUID] | None = None,
    workstations_removed: list[uuid.UUID] | None = None,
    created_by: uuid.UUID | None = None,
) -> LeaseChangeRecord:
    lease = _get_lease(session, lease_id, lock=True)
    if lease.status == "terminated":
        raise LeaseNotActiveError("cannot change a terminated lease")

    workstations_added = list(dict.fromkeys(workstations_added or []))
    workstations_removed = list(dict.fromkeys(workstations_removed or []))

    current = list(
        session.scalars(
            select(LeaseWorkstation).where(
                LeaseWorkstation.lease_id == lease.id,
                LeaseWorkstation.deleted_at.is_(None),
            )
        )
    )
    current_ids = {lw.workstation_id for lw in current}
    occupied_ids = {
        lw.workstation_id
        for lw in current
        if lw.occupancy_status == "occupied"
    }

    # a reduction may never touch a currently occupied seat
    conflicts = [str(w) for w in workstations_removed if w in occupied_ids]
    if conflicts:
        raise WorkstationConflictError(conflicts)

    unknown = [str(w) for w in workstations_added if w in current_ids]
    if unknown:
        raise WorkstationAlreadyOnLeaseError(
            f"workstations already on the lease: {unknown}"
        )

    for w in workstations_added:
        ws = session.get(Workstation, w)
        if ws is None or ws.deleted_at is not None:
            raise ValueError(f"workstation {w} not found")
        session.add(
            LeaseWorkstation(
                org_id=lease.org_id,
                site_id=lease.site_id,
                created_by=created_by,
                lease_id=lease.id,
                workstation_id=w,
                start_date=lease.start_date,
                end_date=lease.end_date,
                occupancy_status="vacant",
            )
        )
        # the seat is allocated but not yet in use: no occupied history row —
        # workstation status history only records real occupancy transitions

    for lw in current:
        if lw.workstation_id in workstations_removed:
            lw.deleted_at = datetime.now(timezone.utc)  # soft delete per convention
            # a vacant seat was never occupied: no status history row

    delta = rules.compute_change_amount_delta(
        lease, len(workstations_added), len(workstations_removed)
    )

    after = len(current) - len(workstations_removed) + len(workstations_added)
    if after < 1:
        raise ValueError("a lease must keep at least one workstation; use termination")

    if len(workstations_added) > len(workstations_removed):
        change_type = "expansion"
    elif len(workstations_removed) > len(workstations_added):
        change_type = "reduction"
    else:
        change_type = "reassignment"

    record = LeaseChangeRecord(
        org_id=lease.org_id,
        site_id=lease.site_id,
        created_by=created_by,
        lease_id=lease.id,
        change_type=change_type,
        workstations_added=[str(w) for w in workstations_added],
        workstations_removed=[str(w) for w in workstations_removed],
        workstations_before=len(current),
        workstations_after=after,
        amount_delta_cents=delta,
    )
    session.add(record)

    _publish(
        session,
        "lease.changed",
        lease.id,
        {
            "lease_id": str(lease.id),
            "change_type": change_type,
            "workstations_added": [str(w) for w in workstations_added],
            "workstations_removed": [str(w) for w in workstations_removed],
            "amount_delta_cents": delta,
        },
        org_id=lease.org_id,
        site_id=lease.site_id,
    )
    return record


# ------------------------------------------------------------ termination ----
def terminate_lease(
    session,
    lease_id: uuid.UUID,
    termination_date: date,
    reason: str,
    created_by: uuid.UUID | None = None,
) -> LeaseChangeRecord:
    lease = _get_lease(session, lease_id, lock=True)
    if lease.status == "terminated":
        raise LeaseNotActiveError("lease is already terminated")
    if termination_date < lease.start_date:
        raise TermBeforeStartError(
            f"termination date {termination_date} is before the lease start "
            f"{lease.start_date}"
        )
    if termination_date > lease.end_date:
        raise TermAlreadyEndedError(
            f"lease term already ended on {lease.end_date}; "
            f"termination date {termination_date} is after it"
        )

    today = date.today()
    lease.status = "expiring" if termination_date > today else "terminated"
    lease.termination_date = termination_date
    lease.termination_reason = reason

    # row locks inside the transaction: concurrent lifecycle operations on the
    # same lease serialize here, and the exclusion constraint stays the
    # authoritative DB-level guarantee for seat occupancy
    rows = list(
        session.scalars(
            select(LeaseWorkstation)
            .where(
                LeaseWorkstation.lease_id == lease.id,
                LeaseWorkstation.deleted_at.is_(None),
            )
            .with_for_update()
        )
    )
    release_from = termination_date + timedelta(days=1)
    for lw in rows:
        lw.occupancy_status = "released"
        # shrink the exclusion-constraint range to [start, termination+1):
        # the seat stays occupied through the termination day and the range
        # frees up from the day AFTER the termination date, so a successor
        # lease can take it from then on (DB-level release)
        lw.end_date = release_from
        session.add(
            WorkstationStatusHistory(
                org_id=lease.org_id,
                site_id=lease.site_id,
                created_by=created_by,
                workstation_id=lw.workstation_id,
                lease_id=lease.id,
                status="available",
                effective_from=release_from,
            )
        )
        if release_from <= today:
            ws = session.get(Workstation, lw.workstation_id)
            if ws is not None:
                ws.status = "available"

    # days of use in the termination month — rule function only, called
    # mid-operation (after the writes above) so a failure here rolls back
    # everything in this transaction
    days_of_use = rules.compute_termination_days_of_use(lease, termination_date)

    record = LeaseChangeRecord(
        org_id=lease.org_id,
        site_id=lease.site_id,
        created_by=created_by,
        lease_id=lease.id,
        change_type="termination",
        workstations_added=[],
        workstations_removed=[str(lw.workstation_id) for lw in rows],
        workstations_before=len(rows),
        workstations_after=0,
        termination_date=termination_date,
        days_of_use=days_of_use,
        reason=reason,
    )
    session.add(record)

    _publish(
        session,
        "lease.terminated",
        lease.id,
        {
            "lease_id": str(lease.id),
            "termination_date": termination_date.isoformat(),
            "reason": reason,
            "days_of_use_in_termination_month": days_of_use,
            "workstations_release_from": release_from.isoformat(),
        },
        org_id=lease.org_id,
        site_id=lease.site_id,
    )
    return record


def workstation_status_as_of(session, workstation_id: uuid.UUID, on: date) -> str:
    """Point-in-time status of a workstation (latest effective history row)."""
    row = session.scalar(
        select(WorkstationStatusHistory)
        .where(
            WorkstationStatusHistory.workstation_id == workstation_id,
            WorkstationStatusHistory.effective_from <= on,
        )
        .order_by(WorkstationStatusHistory.effective_from.desc())
        .limit(1)
    )
    if row is None:
        ws = session.get(Workstation, workstation_id)
        return ws.status if ws else "unknown"
    return row.status
