"""lease lifecycle tables (S2-SPACE-007)

Business tables all carry the unified audit columns:
id(UUID) / org_id / site_id / created_at / created_by / updated_at / deleted_at.
Amounts are stored as integer cents (BigInteger).

Revision ID: 0001_lease_lifecycle
Revises:
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ExcludeConstraint, JSONB, UUID
revision = "0001_lease_lifecycle"
down_revision = None
branch_labels = None
depends_on = None

AUDIT_COLUMNS = [
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("org_id", UUID(as_uuid=True), nullable=False),
    sa.Column("site_id", UUID(as_uuid=True), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.Column("created_by", UUID(as_uuid=True), nullable=True),
    sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
]


def upgrade() -> None:
    # btree_gist is required for the equality side of the exclusion constraint
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        "workstations",
        *AUDIT_COLUMNS,
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="available"),
    )
    op.create_index("ix_workstations_org_id", "workstations", ["org_id"])
    op.create_index("ix_workstations_site_id", "workstations", ["site_id"])
    op.create_index("ix_workstations_deleted_at", "workstations", ["deleted_at"])

    op.create_table(
        "leases",
        *AUDIT_COLUMNS,
        sa.Column("lessee_name", sa.String(200), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("monthly_rent_cents", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("renewed_from_lease_id", UUID(as_uuid=True), nullable=True),
        sa.Column("termination_date", sa.Date(), nullable=True),
        sa.Column("termination_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["renewed_from_lease_id"], ["leases.id"]),
        sa.UniqueConstraint("renewed_from_lease_id", name="uq_lease_single_successor"),
    )
    op.create_index("ix_leases_org_id", "leases", ["org_id"])
    op.create_index("ix_leases_site_id", "leases", ["site_id"])
    op.create_index("ix_leases_deleted_at", "leases", ["deleted_at"])
    op.create_index("ix_leases_renewed_from_lease_id", "leases", ["renewed_from_lease_id"])
    op.create_index("ix_leases_status", "leases", ["status"])

    op.create_table(
        "lease_workstations",
        *AUDIT_COLUMNS,
        sa.Column("lease_id", UUID(as_uuid=True), nullable=False),
        sa.Column("workstation_id", UUID(as_uuid=True), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("occupancy_status", sa.String(16), nullable=False, server_default="occupied"),
        sa.ForeignKeyConstraint(["lease_id"], ["leases.id"]),
        sa.ForeignKeyConstraint(["workstation_id"], ["workstations.id"]),
        ExcludeConstraint(
            ("workstation_id", "="),
            (text("tsrange(start_date, end_date, '[)')"), "&&"),
            using="gist",
            where=text("deleted_at IS NULL"),
            name="uq_no_overlapping_workstation_lease",
        ),
    )
    op.create_index("ix_lease_workstations_org_id", "lease_workstations", ["org_id"])
    op.create_index("ix_lease_workstations_site_id", "lease_workstations", ["site_id"])
    op.create_index("ix_lease_workstations_deleted_at", "lease_workstations", ["deleted_at"])
    op.create_index("ix_lease_workstations_lease_id", "lease_workstations", ["lease_id"])
    op.create_index("ix_lease_workstations_workstation_id", "lease_workstations", ["workstation_id"])

    op.create_table(
        "lease_change_records",
        *AUDIT_COLUMNS,
        sa.Column("lease_id", UUID(as_uuid=True), nullable=False),
        sa.Column("change_type", sa.String(16), nullable=False),
        sa.Column("workstations_added", JSONB(), nullable=True),
        sa.Column("workstations_removed", JSONB(), nullable=True),
        sa.Column("workstations_before", sa.Integer(), nullable=False),
        sa.Column("workstations_after", sa.Integer(), nullable=False),
        sa.Column("amount_delta_cents", sa.BigInteger(), nullable=True),
        sa.Column("termination_date", sa.Date(), nullable=True),
        sa.Column("days_of_use", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["lease_id"], ["leases.id"]),
    )
    op.create_index("ix_lease_change_records_org_id", "lease_change_records", ["org_id"])
    op.create_index("ix_lease_change_records_site_id", "lease_change_records", ["site_id"])
    op.create_index("ix_lease_change_records_deleted_at", "lease_change_records", ["deleted_at"])
    op.create_index("ix_lease_change_records_lease_id", "lease_change_records", ["lease_id"])

    op.create_table(
        "workstation_status_history",
        *AUDIT_COLUMNS,
        sa.Column("workstation_id", UUID(as_uuid=True), nullable=False),
        sa.Column("lease_id", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["workstation_id"], ["workstations.id"]),
        sa.ForeignKeyConstraint(["lease_id"], ["leases.id"]),
    )
    op.create_index("ix_workstation_status_history_org_id", "workstation_status_history", ["org_id"])
    op.create_index("ix_workstation_status_history_site_id", "workstation_status_history", ["site_id"])
    op.create_index("ix_workstation_status_history_deleted_at", "workstation_status_history", ["deleted_at"])
    op.create_index("ix_workstation_status_history_workstation_id", "workstation_status_history", ["workstation_id"])
    op.create_index("ix_workstation_status_history_lease_id", "workstation_status_history", ["lease_id"])
    op.create_index("ix_workstation_status_history_effective_from", "workstation_status_history", ["effective_from"])

    op.create_table(
        "outbox_events",
        *AUDIT_COLUMNS,
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_id", UUID(as_uuid=True), nullable=True),
        sa.Column("payload", JSONB(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outbox_events_org_id", "outbox_events", ["org_id"])
    op.create_index("ix_outbox_events_site_id", "outbox_events", ["site_id"])
    op.create_index("ix_outbox_events_deleted_at", "outbox_events", ["deleted_at"])
    op.create_index("ix_outbox_events_event_type", "outbox_events", ["event_type"])
    op.create_index("ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"])


def downgrade() -> None:
    for t in (
        "outbox_events",
        "workstation_status_history",
        "lease_change_records",
        "lease_workstations",
        "leases",
        "workstations",
    ):
        op.drop_table(t)
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
