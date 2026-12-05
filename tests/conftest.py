"""Test fixtures: real PostgreSQL 16 database + Alembic-migrated schema.

The schema is created by `alembic upgrade head` (never create_all) against a
dedicated test database; every test starts from truncated tables.
"""
import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]

PG_HOST = "127.0.0.1"
PG_PORT = "5433"
TEST_DB = "lease_lifecycle_test"
TEST_URL = os.environ.get(
    "TEST_DATABASE_URL",
    f"postgresql+psycopg://postgres@{PG_HOST}:{PG_PORT}/{TEST_DB}",
)
ADMIN_URL = f"postgresql+psycopg://postgres@{PG_HOST}:{PG_PORT}/postgres"

# the app reads configuration from the environment only
os.environ["DATABASE_URL"] = TEST_URL


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    """Create the test database if needed and migrate it with alembic."""
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": TEST_DB}
        ).scalar()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{TEST_DB}"'))
    admin.dispose()

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.upgrade(cfg, "head")
    yield TEST_URL


@pytest.fixture()
def session_factory(migrated_database):
    from lease_lifecycle.db import make_session_factory

    factory = make_session_factory(TEST_URL)
    # clean slate per test (alembic_version is preserved)
    engine = factory.kw["bind"]
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE workstations, leases, lease_workstations, "
                "lease_change_records, workstation_status_history, "
                "outbox_events RESTART IDENTITY CASCADE"
            )
        )
    yield factory


@pytest.fixture()
def client(session_factory):
    from fastapi.testclient import TestClient

    from lease_lifecycle.routes import create_app

    app = create_app(TEST_URL)
    # a real server turns unhandled exceptions into HTTP 500; mirror that so
    # rollback tests observe the response instead of a re-raised traceback
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture()
def seed(session_factory):
    """Seed one org/site, 4 workstations and one active lease (2 workstations).

    Returns dict with ids and the lease row handles.
    """
    org_id, site_id = uuid.uuid4(), uuid.uuid4()
    ws_ids = [uuid.uuid4() for _ in range(4)]
    lease_id = uuid.uuid4()
    lease_start, lease_end = date_range()

    with session_factory.begin() as session:
        from lease_lifecycle.models import (
            Lease,
            LeaseWorkstation,
            Workstation,
            WorkstationStatusHistory,
        )

        for i, ws in enumerate(ws_ids):
            session.add(
                Workstation(
                    id=ws, org_id=org_id, site_id=site_id,
                    code=f"WS-{i + 1:03d}", status="occupied",
                )
            )
        session.flush()  # parents before dependent rows (plain-FK ordering)
        session.add(
            Lease(
                id=lease_id, org_id=org_id, site_id=site_id,
                lessee_name="Fictional Member Co. A",
                start_date=lease_start, end_date=lease_end,
                monthly_rent_cents=120000,  # ¥1,200.00 in cents
                status="active",
            )
        )
        session.flush()  # lease before its status history / workstation links
        for ws in ws_ids:
            session.add(
                WorkstationStatusHistory(
                    id=uuid.uuid4(), org_id=org_id, site_id=site_id,
                    workstation_id=ws, lease_id=lease_id,
                    status="occupied", effective_from=lease_start,
                )
            )
        for ws in ws_ids[:2]:
            session.add(
                LeaseWorkstation(
                    id=uuid.uuid4(), org_id=org_id, site_id=site_id,
                    lease_id=lease_id, workstation_id=ws,
                    start_date=lease_start, end_date=lease_end,
                    occupancy_status="occupied",
                )
            )
    return {
        "org_id": org_id,
        "site_id": site_id,
        "workstation_ids": ws_ids,
        "lease_id": lease_id,
        "lease_start": lease_start,
        "lease_end": lease_end,
        "monthly_rent_cents": 120000,
    }


def date_range():
    """Deterministic in-term window: 2026-01-01 .. 2026-12-31."""
    from datetime import date

    return date(2026, 1, 1), date(2026, 12, 31)
