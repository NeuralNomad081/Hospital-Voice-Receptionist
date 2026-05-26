"""initial schema — doctors, appointment_slots, patients, slot_reservations

Revision ID: 0001
Revises:
Create Date: 2026-05-26

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "doctors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("specialty", sa.String(), nullable=False),
    )
    op.create_index("ix_doctors_specialty", "doctors", ["specialty"])

    op.create_table(
        "appointment_slots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("doctor_id", sa.Integer(), sa.ForeignKey("doctors.id"), nullable=False),
        sa.Column("slot_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_booked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("patient_name", sa.String(), nullable=True),
        sa.UniqueConstraint("doctor_id", "slot_datetime", name="uq_doctor_slot_time"),
    )
    op.create_index("ix_appointment_slots_doctor_id", "appointment_slots", ["doctor_id"])
    op.create_index("ix_appointment_slots_slot_datetime", "appointment_slots", ["slot_datetime"])
    op.create_index("ix_appointment_slots_is_booked", "appointment_slots", ["is_booked"])

    op.create_table(
        "patients",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("dob", sa.String(), nullable=True),
    )

    op.create_table(
        "slot_reservations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slot_id", sa.Integer(), sa.ForeignKey("appointment_slots.id"), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("slot_id", name="uq_reservation_slot"),
    )
    op.create_index("ix_slot_reservations_slot_id", "slot_reservations", ["slot_id"])
    op.create_index("ix_slot_reservations_user_id", "slot_reservations", ["user_id"])
    op.create_index("ix_slot_reservations_expires_at", "slot_reservations", ["expires_at"])


def downgrade() -> None:
    op.drop_table("slot_reservations")
    op.drop_table("patients")
    op.drop_index("ix_appointment_slots_is_booked", table_name="appointment_slots")
    op.drop_index("ix_appointment_slots_slot_datetime", table_name="appointment_slots")
    op.drop_index("ix_appointment_slots_doctor_id", table_name="appointment_slots")
    op.drop_table("appointment_slots")
    op.drop_index("ix_doctors_specialty", table_name="doctors")
    op.drop_table("doctors")
