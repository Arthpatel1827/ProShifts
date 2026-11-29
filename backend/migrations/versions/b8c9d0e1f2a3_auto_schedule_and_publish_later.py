"""Auto-schedule per location and "publish later" for a week's schedule

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
"""
from alembic import op
import sqlalchemy as sa

revision = "b8c9d0e1f2a3"
down_revision = "a7b8c9d0e1f2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "auto_schedule",
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("weekday", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("publish_time", sa.String(5), nullable=False, server_default="17:00"),
        sa.Column("active_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_week", sa.Date(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "scheduled_publish",
        sa.Column("publish_id", sa.BigInteger(), primary_key=True),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("publish_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False, server_default="manual"),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.CheckConstraint("source IN ('manual','auto')", name="ck_scheduled_publish_source"),
        sa.CheckConstraint("status IN ('pending','done','failed','cancelled')", name="ck_scheduled_publish_status"),
    )
    op.create_index("ix_scheduled_publish_location_id", "scheduled_publish", ["location_id"])
    op.create_index("ix_scheduled_publish_publish_at", "scheduled_publish", ["publish_at"])
    # At most one waiting publish per store and week.
    op.create_index("uq_scheduled_publish_pending_week", "scheduled_publish", ["location_id", "week_start"],
                    unique=True, postgresql_where=sa.text("status = 'pending'"))


def downgrade():
    op.drop_table("scheduled_publish")
    op.drop_table("auto_schedule")
