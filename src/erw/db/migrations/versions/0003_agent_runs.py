"""agent runs

Revision ID: 0003_agent_runs
Revises: 0002_site_lab
Create Date: 2026-11-20 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_agent_runs"
down_revision = "0002_site_lab"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_run",
        sa.Column("agent_run_id", sa.String(length=40), nullable=False),
        sa.Column("run_id", sa.String(length=40), nullable=False),
        sa.Column("stage", sa.Integer(), nullable=False),
        sa.Column("output_id", sa.String(length=40), nullable=False),
        sa.Column("agent_id", sa.String(length=80), nullable=False),
        sa.Column("upstream_output_ids", sa.JSON(), nullable=False),
        sa.Column("proposals", sa.Integer(), nullable=False),
        sa.Column("suppressed", sa.JSON(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("ran_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("agent_run_id", name=op.f("pk_agent_run")),
    )
    with op.batch_alter_table("agent_run", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_agent_run_run_id"), ["run_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_run_ran_at"), ["ran_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("agent_run", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_run_ran_at"))
        batch_op.drop_index(batch_op.f("ix_agent_run_run_id"))
    op.drop_table("agent_run")
