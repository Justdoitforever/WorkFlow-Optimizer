"""news alerts: watchlist, per-company checks, items, schedule state

Revision ID: 0006_news_alerts
Revises: 0005_run_all_updates
Create Date: 2026-12-30 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_news_alerts"
down_revision = "0005_run_all_updates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_watch",
        sa.Column("ticker", sa.String(length=20), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_news_watch")),
    )
    op.create_table(
        "news_company",
        sa.Column("ticker", sa.String(length=20), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sic", sa.String(length=120), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("since", sa.String(length=10), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_news_company")),
    )
    op.create_table(
        "news_item",
        sa.Column("item_id", sa.String(length=40), nullable=False),
        sa.Column("ticker", sa.String(length=20), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("importance", sa.Integer(), nullable=False),
        sa.Column("headline", sa.Text(), nullable=False),
        sa.Column("event_date", sa.String(length=10), nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("form", sa.String(length=20), nullable=False),
        sa.Column("accession", sa.String(length=25), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("item_id", name=op.f("pk_news_item")),
    )
    with op.batch_alter_table("news_item", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_news_item_ticker"), ["ticker"], unique=False)
        batch_op.create_index(batch_op.f("ix_news_item_event_date"), ["event_date"], unique=False)
    op.create_table(
        "news_state",
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_news_state")),
    )


def downgrade() -> None:
    op.drop_table("news_state")
    with op.batch_alter_table("news_item", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_news_item_event_date"))
        batch_op.drop_index(batch_op.f("ix_news_item_ticker"))
    op.drop_table("news_item")
    op.drop_table("news_company")
    op.drop_table("news_watch")
