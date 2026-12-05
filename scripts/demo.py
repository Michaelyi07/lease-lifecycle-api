"""Scripted demo for the verification transcript.

Renewal -> printed dates; expansion; termination -> workstation history row;
injected rule-function failure -> row counts before/after (all unchanged).

Run with DATABASE_URL pointing at a scratch database:
    python scripts/demo.py
"""
import os
import sys
import uuid
from datetime import date
from pathlib import Path

import sqlalchemy
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from lease_lifecycle import rules
from lease_lifecycle.db import make_session_factory
from lease_lifecycle.models import (
    Lease,
    LeaseWorkstation,
    OutboxEvent,
    Workstation,
    WorkstationStatusHistory,
)
from lease_lifecycle.service import (
    change_workstations,
    renew_lease,
    terminate_lease,
    workstation_status_as_of,
)

ROOT = Path(__file__).resolve().parents[1]

AUDIT_TABLES = [
    "workstations",
    "leases",
    "lease_workstations",
    "lease_change_records",
    "workstation_status_history",
    "outbox_events",
]


def row_counts(session):
    return {t: session.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one()
            for t in AUDIT_TABLES}


def main():
    url = os.environ["DATABASE_URL"]
    print(f"DATABASE_URL host/port: {url.split('@')[-1]}")

    # fresh scratch database, schema via alembic (never create_all)
    admin = create_engine(
        url.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS lease_demo_scratch"))
        conn.execute(text("CREATE DATABASE lease_demo_scratch"))
    admin.dispose()

    demo_url = url.rsplit("/", 1)[0] + "/lease_demo_scratch"
    os.environ["DATABASE_URL"] = demo_url  # alembic env.py migrates the scratch DB
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")
    print("alembic upgrade head: done")

    factory = make_session_factory(demo_url)
    org, site = uuid.uuid4(), uuid.uuid4()
    ws1, ws2 = uuid.uuid4(), uuid.uuid4()
    lease_id = uuid.uuid4()

    with factory.begin() as s:
        for i, ws in enumerate((ws1, ws2)):
            s.add(Workstation(id=ws, org_id=org, site_id=site, code=f"WS-{i+1:03d}",
                              status="occupied"))
        s.flush()
        s.add(Lease(id=lease_id, org_id=org, site_id=site,
                    lessee_name="Fictional Member Co. Demo",
                    start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
                    monthly_rent_cents=120000, status="active"))
        s.flush()
        for ws in (ws1, ws2):
            s.add(LeaseWorkstation(id=uuid.uuid4(), org_id=org, site_id=site,
                                   lease_id=lease_id, workstation_id=ws,
                                   start_date=date(2026, 1, 1),
                                   end_date=date(2026, 12, 31),
                                   occupancy_status="occupied"))
            s.add(WorkstationStatusHistory(id=uuid.uuid4(), org_id=org, site_id=site,
                                           workstation_id=ws, lease_id=lease_id,
                                           status="occupied",
                                           effective_from=date(2026, 1, 1)))
    print("seeded: 1 lease (2026-01-01..2026-12-31, 2 workstations)")

    # 1) renewal
    with factory.begin() as s:
        new_lease = renew_lease(s, lease_id)
        print(f"renewal: new lease {new_lease.id}")
        print(f"  start_date={new_lease.start_date} (original end 2026-12-31 + 1 day)")
        print(f"  end_date={new_lease.end_date}  monthly_rent_cents={new_lease.monthly_rent_cents}")

    # 2) expansion (add a third seat)
    ws3 = uuid.uuid4()
    with factory.begin() as s:
        s.add(Workstation(id=ws3, org_id=org, site_id=site, code="WS-003", status="available"))
    with factory.begin() as s:
        record = change_workstations(s, lease_id, workstations_added=[ws3])
        print(f"expansion: change_type={record.change_type} "
              f"before={record.workstations_before} after={record.workstations_after} "
              f"amount_delta_cents={record.amount_delta_cents}")

    # 3) termination with rule-function days-of-use
    termination = date(2026, 6, 15)
    with factory.begin() as s:
        rec = terminate_lease(s, lease_id, termination, "early move-out")
        print(f"termination: status={s.get(Lease, lease_id).status} "
              f"days_of_use_in_termination_month={rec.days_of_use}")
        row = s.scalar(
            sqlalchemy.select(WorkstationStatusHistory)
            .where(WorkstationStatusHistory.workstation_id == ws1,
                   WorkstationStatusHistory.status == "available")
        )
        print(f"  workstation status history row: status={row.status} "
              f"effective_from={row.effective_from} (termination date + 1 day)")
        print(f"  workstation_status_as_of(ws1, 2026-06-15) = "
              f"{workstation_status_as_of(s, ws1, date(2026, 6, 15))}")
        print(f"  workstation_status_as_of(ws1, 2026-06-16) = "
              f"{workstation_status_as_of(s, ws1, date(2026, 6, 16))}")
    with factory() as s:
        events = s.scalars(sqlalchemy.select(OutboxEvent.event_type)).all()
        print(f"outbox events after the three operations: {events}")

    # 4) injected failure -> full rollback, row counts unchanged
    def boom(lease, termination_date):
        raise RuntimeError("injected rule function failure")

    real = rules.compute_termination_days_of_use
    rules.compute_termination_days_of_use = boom
    try:
        with factory.begin() as s:
            before = row_counts(s)
        print(f"row counts before failure: {before}")
        try:
            with factory.begin() as s:
                terminate_lease(s, new_lease.id, date(2027, 6, 1), "should fail")
        except RuntimeError as exc:
            print(f"failure injected as expected: {exc}")
        with factory() as s:
            after = row_counts(s)
        print(f"row counts after failure:  {after}")
        assert before == after, "rollback incomplete!"
        print("row-level assertion: lease/workstation/change-record/history/"
              "outbox all unchanged -> rollback verified")
    finally:
        rules.compute_termination_days_of_use = real


if __name__ == "__main__":
    main()
