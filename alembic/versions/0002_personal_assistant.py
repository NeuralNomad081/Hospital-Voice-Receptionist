"""personal assistant — drop hospital tables, add owner_settings, contacts, calls, pending_bookings

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18

Downgrade recreates the new tables' absence only; hospital data is not restored.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("slot_reservations")
    op.drop_table("patients")
    op.drop_table("appointment_slots")
    op.drop_table("doctors")
    # Leftover RAG tables from langchain PGVector, if they were ever created.
    op.execute("DROP TABLE IF EXISTS langchain_pg_embedding")
    op.execute("DROP TABLE IF EXISTS langchain_pg_collection")

    op.create_table(
        "owner_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("google_refresh_token_enc", sa.Text(), nullable=True),
        sa.Column("timezone", sa.String(), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("work_days", sa.String(), nullable=False, server_default="0,1,2,3,4"),
        sa.Column("work_start", sa.String(), nullable=False, server_default="10:00"),
        sa.Column("work_end", sa.String(), nullable=False, server_default="19:00"),
        sa.Column("default_duration_min", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("buffer_min", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("max_per_day", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "contacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("phone_e164", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("auto_book", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_contacts_phone_e164", "contacts", ["phone_e164"], unique=True)
    op.create_table(
        "calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_call_id", sa.String(), nullable=False),
        sa.Column("from_e164", sa.String(), nullable=True),
        sa.Column("role", sa.String(), nullable=False, server_default="unknown"),
        sa.Column("contact_id", sa.Integer(), sa.ForeignKey("contacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("outcome", sa.String(), nullable=False, server_default="no_action"),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("callback_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_calls_provider_call_id", "calls", ["provider_call_id"], unique=True)
    op.create_table(
        "pending_bookings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("calls.id", ondelete="SET NULL"), nullable=True),
        sa.Column("caller_name", sa.String(), nullable=False),
        sa.Column("caller_e164", sa.String(), nullable=True),
        sa.Column("caller_email", sa.String(), nullable=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("event_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pending_bookings_status", "pending_bookings", ["status"])


def downgrade() -> None:
    op.drop_index("ix_pending_bookings_status", table_name="pending_bookings")
    op.drop_table("pending_bookings")
    op.drop_index("ix_calls_provider_call_id", table_name="calls")
    op.drop_table("calls")
    op.drop_index("ix_contacts_phone_e164", table_name="contacts")
    op.drop_table("contacts")
    op.drop_table("owner_settings")
