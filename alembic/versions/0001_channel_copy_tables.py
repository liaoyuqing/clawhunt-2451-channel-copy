"""channel copy jobs, children, drafts and daily usage ledger

Revision ID: 0001_channel_copy
Revises:
Create Date: 2026-12-10

"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.models.base import GUID

revision = "0001_channel_copy"
down_revision = None
branch_labels = None
depends_on = None

TABLES = ("ops_copy_draft", "ops_channel_job", "ops_generation_job", "ops_daily_channel_usage")


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("org_id", GUID(), nullable=False),
        sa.Column("site_id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", GUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "ops_generation_job",
        *_common(),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("request_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("channel_count", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_ops_generation_job_org_id", "ops_generation_job", ["org_id"])
    op.create_index("ix_ops_generation_job_site_id", "ops_generation_job", ["site_id"])

    op.create_table(
        "ops_channel_job",
        *_common(),
        sa.Column("parent_job_id", GUID(), sa.ForeignKey("ops_generation_job.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("draft_id", GUID(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("parent_job_id", "channel", name="uq_ops_channel_job_parent_channel"),
    )
    op.create_index("ix_ops_channel_job_org_id", "ops_channel_job", ["org_id"])
    op.create_index("ix_ops_channel_job_site_id", "ops_channel_job", ["site_id"])
    op.create_index("ix_ops_channel_job_parent_job_id", "ops_channel_job", ["parent_job_id"])

    op.create_table(
        "ops_copy_draft",
        *_common(),
        sa.Column("channel_job_id", GUID(), sa.ForeignKey("ops_channel_job.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("tone", sa.String(16), nullable=False),
        sa.Column("review_status", sa.String(16), nullable=False),
        sa.Column("generation_meta", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    )
    op.create_index("ix_ops_copy_draft_org_id", "ops_copy_draft", ["org_id"])
    op.create_index("ix_ops_copy_draft_site_id", "ops_copy_draft", ["site_id"])
    op.create_index("ix_ops_copy_draft_channel_job_id", "ops_copy_draft", ["channel_job_id"])

    op.create_table(
        "ops_daily_channel_usage",
        *_common(),
        sa.Column("usage_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.Column("limit", sa.Integer(), nullable=False),
        sa.UniqueConstraint("org_id", "usage_date", name="uq_ops_daily_channel_usage_org_date"),
    )
    op.create_index("ix_ops_daily_channel_usage_org_id", "ops_daily_channel_usage", ["org_id"])
    op.create_index("ix_ops_daily_channel_usage_site_id", "ops_daily_channel_usage", ["site_id"])


def downgrade() -> None:
    for table in TABLES:
        op.drop_table(table)
