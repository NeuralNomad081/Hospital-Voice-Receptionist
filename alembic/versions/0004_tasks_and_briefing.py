"""tasks (to-dos and reminders) and the daily briefing settings

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("remind_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_tasks_remind_at", "tasks", ["remind_at"])
    op.create_index("ix_tasks_done_at", "tasks", ["done_at"])
    op.add_column(
        "owner_settings", sa.Column("briefing_time", sa.String(), nullable=False, server_default="08:00")
    )
    op.add_column("owner_settings", sa.Column("briefing_sent_on", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("owner_settings", "briefing_sent_on")
    op.drop_column("owner_settings", "briefing_time")
    op.drop_index("ix_tasks_done_at", table_name="tasks")
    op.drop_index("ix_tasks_remind_at", table_name="tasks")
    op.drop_table("tasks")
