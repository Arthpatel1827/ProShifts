"""Workforce Rules Engine: labor policy per store, classifications, agreements, break kinds

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
"""
from alembic import op
import sqlalchemy as sa

revision = "c9d0e1f2a3b4"
down_revision = "b8c9d0e1f2a3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("app_user", sa.Column("birth_date", sa.Date(), nullable=True))
    op.add_column("employment", sa.Column("labor_classification", sa.Text(), nullable=False, server_default="standard"))
    op.add_column("employment", sa.Column("is_student", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("employment", sa.Column("daily_hours_agreement", sa.Numeric(4, 1), nullable=True))
    op.add_column("employment", sa.Column("weekly_hours_agreement", sa.Numeric(5, 1), nullable=True))
    op.add_column("employment", sa.Column("split_eating_agreement", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("employment", sa.Column("short_rest_agreement", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("break_entry", sa.Column("kind", sa.Text(), nullable=True))
    op.add_column("break_entry", sa.Column("paid", sa.Boolean(), nullable=True))
    op.create_table(
        "labor_policy",
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("jurisdiction", sa.Text(), nullable=False, server_default="CA-ON"),
        sa.Column("week_start_day", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("regular_workday_hours", sa.Numeric(4, 1), nullable=True),
        sa.Column("workplace_type", sa.Text(), nullable=False, server_default="other"),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "compliance_audit",
        sa.Column("audit_id", sa.BigInteger(), primary_key=True),
        sa.Column("comp_id", sa.BigInteger(), sa.ForeignKey("company.comp_id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("location.loc_id", ondelete="SET NULL"), nullable=True),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.BigInteger(), nullable=False),
        sa.Column("changed_by", sa.BigInteger(), sa.ForeignKey("app_user.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("old_value", sa.JSON(), nullable=True),
        sa.Column("new_value", sa.JSON(), nullable=False),
    )
    op.create_index("ix_compliance_audit_comp_id", "compliance_audit", ["comp_id"])


def downgrade():
    op.drop_table("compliance_audit")
    op.drop_table("labor_policy")
    op.drop_column("break_entry", "paid")
    op.drop_column("break_entry", "kind")
    for col in ("short_rest_agreement", "split_eating_agreement", "weekly_hours_agreement",
                "daily_hours_agreement", "is_student", "labor_classification"):
        op.drop_column("employment", col)
    op.drop_column("app_user", "birth_date")
