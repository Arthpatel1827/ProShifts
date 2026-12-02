"""Pay periods, timesheet approvals and store pay-period settings

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
"""
from alembic import op
import sqlalchemy as sa

revision = "e1f2a3b4c5d6"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("labor_policy", sa.Column("pay_frequency", sa.Text(), nullable=False, server_default="biweekly"))
    op.add_column("labor_policy", sa.Column("pay_period_anchor", sa.Date(), nullable=True))
    op.create_table(
        "pay_period",
        sa.Column("period_id", sa.BigInteger(), primary_key=True),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="CASCADE"), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("closed_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("history", sa.JSON(), nullable=True),
        sa.UniqueConstraint("location_id", "start_date", name="uq_pay_period_location_start"),
        sa.CheckConstraint("status IN ('open','closed')", name="ck_pay_period_status"),
    )
    op.create_index("ix_pay_period_location_id", "pay_period", ["location_id"])
    op.create_table(
        "timesheet_approval",
        sa.Column("approval_id", sa.BigInteger(), primary_key=True),
        sa.Column("period_id", sa.BigInteger(), sa.ForeignKey("pay_period.period_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("approved_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.UniqueConstraint("period_id", "user_id", name="uq_timesheet_approval_period_user"),
    )
    op.create_index("ix_timesheet_approval_period_id", "timesheet_approval", ["period_id"])


def downgrade():
    op.drop_table("timesheet_approval")
    op.drop_table("pay_period")
    op.drop_column("labor_policy", "pay_period_anchor")
    op.drop_column("labor_policy", "pay_frequency")
