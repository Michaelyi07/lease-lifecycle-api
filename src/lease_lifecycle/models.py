"""ORM models — business tables all carry the unified audit columns
id(UUID) / org_id / site_id / created_at / created_by / updated_at / deleted_at
and integer-cent amounts, per the platform's unified technical conventions."""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .db import Base


class AuditMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class Workstation(AuditMixin, Base):
    __tablename__ = "workstations"

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    # current snapshot status; point-in-time truth is workstation_status_history
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="available")
    # 'occupied' | 'available'


class Lease(AuditMixin, Base):
    __tablename__ = "leases"

    lessee_name: Mapped[str] = mapped_column(String(200), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    monthly_rent_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 'active' | 'expiring' (future-dated termination) | 'terminated'
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    renewed_from_lease_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("leases.id"), nullable=True, unique=True, index=True
    )
    termination_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    termination_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class LeaseWorkstation(AuditMixin, Base):
    __tablename__ = "lease_workstations"
    # Half-open date range: a renewal starting the day after the original expiry
    # is contiguous, and therefore legal, by design.
    __table_args__ = (
        ExcludeConstraint(
            ("workstation_id", "="),
            (text("tsrange(start_date, end_date, '[)')"), "&&"),
            using="gist",
            where=text("deleted_at IS NULL"),
            name="uq_no_overlapping_workstation_lease",
        ),
    )

    lease_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("leases.id"), nullable=False, index=True
    )
    workstation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("workstations.id"), nullable=False, index=True
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    # 'occupied' (seat actually in use) | 'vacant' (allocated, not yet in use)
    occupancy_status: Mapped[str] = mapped_column(String(16), nullable=False, default="occupied")


class LeaseChangeRecord(AuditMixin, Base):
    __tablename__ = "lease_change_records"

    lease_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("leases.id"), nullable=False, index=True
    )
    # 'expansion' | 'reduction' | 'termination'
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    workstations_added: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    workstations_removed: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    workstations_before: Mapped[int] = mapped_column(Integer, nullable=False)
    workstations_after: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_delta_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    termination_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    days_of_use: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkstationStatusHistory(AuditMixin, Base):
    __tablename__ = "workstation_status_history"

    workstation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("workstations.id"), nullable=False, index=True
    )
    lease_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("leases.id"), nullable=True, index=True
    )
    # 'occupied' | 'available' — effective_from uses a half-open timeline:
    # the row becomes authoritative from that day on.
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, index=True)


class OutboxEvent(AuditMixin, Base):
    __tablename__ = "outbox_events"

    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    aggregate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True, index=True)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
