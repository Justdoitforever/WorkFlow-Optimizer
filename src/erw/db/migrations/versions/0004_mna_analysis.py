"""mna analyses

Revision ID: 0004_mna_analysis
Revises: 0003_agent_runs
Create Date: 2026-12-27 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_mna_analysis"
down_revision = "0003_agent_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mna_analysis",
        sa.Column("analysis_id", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("inputs", sa.JSON(), nullable=False),
        sa.Column("research", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("analysis_id", name=op.f("pk_mna_analysis")),
        sa.UniqueConstraint("name", name=op.f("uq_mna_analysis_name")),
    )
    with op.batch_alter_table("mna_analysis", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_mna_analysis_updated_at"), ["updated_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("mna_analysis", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_mna_analysis_updated_at"))
    op.drop_table("mna_analysis")
