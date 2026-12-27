"""run all, auto-accept log, earnings-update runs, new-filings check

Revision ID: 0005_run_all_updates
Revises: 0004_mna_analysis
Create Date: 2026-12-26 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_run_all_updates"
down_revision = "0004_mna_analysis"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_auto",
        sa.Column("run_id", sa.String(length=40), nullable=False),
        sa.Column("auto_accept", sa.Boolean(), nullable=False),
        sa.Column("job", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_run_auto")),
    )
    op.create_table(
        "auto_accept_log",
        sa.Column("log_id", sa.String(length=40), nullable=False),
        sa.Column("run_id", sa.String(length=40), nullable=False),
        sa.Column("stage", sa.Integer(), nullable=False),
        sa.Column("output_id", sa.String(length=40), nullable=False),
        sa.Column("proposal_id", sa.String(length=40), nullable=False),
        sa.Column("target_path", sa.String(length=200), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("figures", sa.Integer(), nullable=False),
        sa.Column("had_value", sa.Boolean(), nullable=False),
        sa.Column("old_value", sa.JSON(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("log_id", name=op.f("pk_auto_accept_log")),
    )
    with op.batch_alter_table("auto_accept_log", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_auto_accept_log_run_id"), ["run_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_auto_accept_log_accepted_at"), ["accepted_at"], unique=False)
    op.create_table(
        "run_update",
        sa.Column("run_id", sa.String(length=40), nullable=False),
        sa.Column("base_run_id", sa.String(length=40), nullable=False),
        sa.Column("ticker", sa.String(length=20), nullable=False),
        sa.Column("since", sa.String(length=10), nullable=False),
        sa.Column("filings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_run_update")),
    )
    with op.batch_alter_table("run_update", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_run_update_base_run_id"), ["base_run_id"], unique=False)
    op.create_table(
        "filing_check",
        sa.Column("ticker", sa.String(length=20), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("run_id", sa.String(length=40), nullable=False),
        sa.Column("since", sa.String(length=10), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("filings", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_filing_check")),
    )


def downgrade() -> None:
    op.drop_table("filing_check")
    with op.batch_alter_table("run_update", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_run_update_base_run_id"))
    op.drop_table("run_update")
    with op.batch_alter_table("auto_accept_log", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_auto_accept_log_accepted_at"))
        batch_op.drop_index(batch_op.f("ix_auto_accept_log_run_id"))
    op.drop_table("auto_accept_log")
    op.drop_table("run_auto")
