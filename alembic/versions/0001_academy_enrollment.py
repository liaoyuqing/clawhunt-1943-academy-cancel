"""Academy enrollment tables

Revision ID: 0001_academy_enrollment
Revises:
Create Date: 2026-02-10 10:00:00

Creates the four tables owned by the academy module. Amounts are integer
cents; every business table carries the platform-wide audit columns.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_academy_enrollment"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "academy_course_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=True),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("course_code", sa.String(64), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancel_deadline_hours", sa.Integer(), nullable=False, server_default="48"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_sessions_org", "academy_course_sessions", ["org_id"])
    op.create_index("ix_sessions_course", "academy_course_sessions", ["course_id"])
    op.create_index("ix_sessions_start_at", "academy_course_sessions", ["start_at"])

    op.create_table(
        "academy_enrollments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=True),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("member_openid", sa.String(64), nullable=False),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("academy_course_sessions.id"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("seat_no", sa.Integer(), nullable=True),
        sa.Column("entitlement_kind", sa.String(32), nullable=True),
        sa.Column("entitlement_amount_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("entitlement_charged", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("entitlement_refunded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("study_record_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("activity_registration_id", sa.String(64), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "session_id", "member_openid", "deleted_at", name="uq_enrollment_member_session"
        ),
    )
    op.create_index("ix_enrollments_org", "academy_enrollments", ["org_id"])
    op.create_index("ix_enrollments_member", "academy_enrollments", ["member_id"])
    op.create_index("ix_enrollments_openid", "academy_enrollments", ["member_openid"])
    op.create_index("ix_enrollments_session", "academy_enrollments", ["session_id"])
    op.create_index("ix_enrollment_status_session", "academy_enrollments", ["status", "session_id"])

    op.create_table(
        "academy_entitlement_transactions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("enrollment_id", sa.Uuid(), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("memo", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
    )
    op.create_index("ix_tx_org", "academy_entitlement_transactions", ["org_id"])
    op.create_index("ix_tx_member", "academy_entitlement_transactions", ["member_id"])
    op.create_index("ix_tx_enrollment", "academy_entitlement_transactions", ["enrollment_id"])
    op.create_index(
        "ix_entitlement_tx_enrollment_reason",
        "academy_entitlement_transactions",
        ["enrollment_id", "reason"],
    )

    op.create_table(
        "academy_activity_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("enrollment_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_outbox_org", "academy_activity_outbox", ["org_id"])
    op.create_index("ix_outbox_enrollment", "academy_activity_outbox", ["enrollment_id"])


def downgrade() -> None:
    op.drop_table("academy_activity_outbox")
    op.drop_table("academy_entitlement_transactions")
    op.drop_table("academy_enrollments")
    op.drop_table("academy_course_sessions")
